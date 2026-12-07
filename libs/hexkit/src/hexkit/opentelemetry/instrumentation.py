# Copyright 2021 - 2026 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
# for the German Human Genome-Phenome Archive (GHGA)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""OpenTelemetry specific configuration code. This is gated behind the opentelemetry extra."""

import importlib
import logging
import uuid
from collections.abc import Sequence
from typing import Annotated

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.dependencies import get_dependency_conflicts
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricReader,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import SERVICE_INSTANCE_ID, SERVICE_NAME, Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio
from pydantic import Field
from pydantic_settings import BaseSettings

__all__ = [
    "OpenTelemetryConfig",
    "configure_opentelemetry",
    "instrument_installed_libraries",
]

logger = logging.getLogger(__name__)

# Instrumentation modules corresponding to the `opentelemetry-*` optional extras.
# Each entry is only instrumented if both its module and the library it instruments
# are installed: `opentelemetry-base` brings the httpx2 instrumentation without
# httpx2, and `opentelemetry-fastapi` the FastAPI one without FastAPI.
_INSTRUMENTOR_MODULES: tuple[tuple[str, str], ...] = (
    ("opentelemetry.instrumentation.httpx", "HTTPX2ClientInstrumentor"),
    ("opentelemetry.instrumentation.aiokafka", "AIOKafkaInstrumentor"),
    ("opentelemetry.instrumentation.pymongo", "PymongoInstrumentor"),
    ("opentelemetry.instrumentation.fastapi", "FastAPIInstrumentor"),
    ("opentelemetry.instrumentation.botocore", "BotocoreInstrumentor"),
    ("opentelemetry.instrumentation.redis", "RedisInstrumentor"),
)


def instrument_installed_libraries() -> None:
    """Run `.instrument()` for every instrumentation library that is installed."""
    for module_name, class_name in _INSTRUMENTOR_MODULES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            logger.debug("'%s' not installed, skipping instrumentation.", module_name)
            continue
        try:
            instrumentor_class = getattr(module, class_name)
        except AttributeError:
            logger.warning(
                "Could not instrument '%s' for '%s'.", class_name, module_name
            )
            continue
        instrumentor = instrumentor_class()
        conflict = get_dependency_conflicts(instrumentor.instrumentation_dependencies())
        if conflict:
            if conflict.found or conflict.found_any:
                logger.error(
                    "Not instrumenting '%s': installed version %s does not satisfy %s.",
                    class_name,
                    conflict.found or conflict.found_any,
                    conflict.required or conflict.required_any,
                )
            else:
                logger.debug(
                    "Library for '%s' not installed, skipping instrumentation.",
                    class_name,
                )
            continue
        instrumentor.instrument()
        logger.info("Instrumented '%s' for '%s'.", class_name, module_name)


class OpenTelemetryConfig(BaseSettings):
    """OpenTelemetry specific configuration options"""

    enable_opentelemetry: bool = Field(
        default=False,
        description="If set to true, this will run necessary setup code."
        "If set to false, no setup code is run, which leaves tracing disabled.",
    )
    otel_trace_sampling_rate: Annotated[float, Field(strict=True, ge=0, le=1)] = Field(
        default=1.0,
        description="Determines which proportion of spans should be sampled. "
        "A value of 1.0 means all and is equivalent to the previous behaviour. "
        "Setting this to 0 will result in no spans being sampled, but this does not "
        "automatically set `enable_opentelemetry` to False.",
    )
    enable_otel_metrics: bool = Field(
        default=False,
        description="Also export metrics via OTLP. Requires `enable_opentelemetry` "
        "and a collector with a metrics pipeline.",
    )


def _build_resource(service_name: str) -> Resource:
    """Build the resource that identifies this process in traces and metrics.

    Each process needs its own `service.instance.id`: the metrics backend tells the
    replicas and workers of a service apart by it, and without one their metrics
    land in a single series that each push overwrites. `Resource.create` adds a
    random one in recent SDK versions; it is added here for those that lack it.
    `Resource.create` also merges `OTEL_RESOURCE_ATTRIBUTES`, so a deployment can
    set `k8s.pod.name` or a fixed instance ID there.
    """
    resource = Resource.create({SERVICE_NAME: service_name})
    if not resource.attributes.get(SERVICE_INSTANCE_ID):
        resource = resource.merge(Resource({SERVICE_INSTANCE_ID: str(uuid.uuid4())}))
    return resource


def configure_opentelemetry(
    *,
    service_name: str,
    config: OpenTelemetryConfig,
    span_processor: SpanProcessor | None = None,
    metric_readers: Sequence[MetricReader] | None = None,
):
    """Configure all needed parts of OpenTelemetry.

    This needs to be called before constructing any objects that are instrumented, e.g.
    construction a FastAPI app before running this, will result in missing instrumentation.

    Setup of the TracerProvider is done programmatically. If disabled, this is a no-op,
    leaving the default no-op TracerProvider from the OpenTelemetry API in place.

    By default, spans are exported via OTLP over HTTP using a `BatchSpanProcessor`.
    If `enable_otel_metrics` is set, a MeterProvider with the same resource is set up
    too, by default exporting via OTLP over HTTP on the interval given by the
    `OTEL_METRIC_EXPORT_INTERVAL` environment variable (60 seconds if unset).
    """
    if not config.enable_opentelemetry:
        logger.info("OpenTelemetry disabled via config.")
        return

    resource = _build_resource(service_name)
    # Replace the default static sampler with a probabilistic one that honors parent
    # span sampling decisions
    # This should consistently yield full traces within a service but not necessarily
    # across service boundaries
    # With the default sampling rate, behaviour does not change, but this allows to
    # introduce head sampling by adjusting a config option on the service side later on
    sampler = ParentBasedTraceIdRatio(rate=config.otel_trace_sampling_rate)

    # Initialize service specific TracerProvider
    trace_provider = TracerProvider(resource=resource, sampler=sampler)
    trace_provider.add_span_processor(
        span_processor or BatchSpanProcessor(OTLPSpanExporter())
    )
    trace.set_tracer_provider(trace_provider)

    # Set before instrumenting, so the instrumented libraries record their metrics
    # on this provider from the start
    if config.enable_otel_metrics:
        readers = (
            metric_readers
            if metric_readers is not None
            else [PeriodicExportingMetricReader(OTLPMetricExporter())]
        )
        metrics.set_meter_provider(
            MeterProvider(resource=resource, metric_readers=readers)
        )

    instrument_installed_libraries()
