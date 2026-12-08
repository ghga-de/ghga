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

"""OpenTelemetry metrics helpers. Requires the `metrics` extra.

The metrics only go somewhere once a MeterProvider is set, for instance by
`hexkit.opentelemetry.configure_opentelemetry` with `enable_otel_metrics` on.
Until then the OpenTelemetry API records into a no-op meter.
"""

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from weakref import WeakKeyDictionary

from opentelemetry.metrics import (
    CallbackOptions,
    Counter,
    Meter,
    Observation,
    get_meter,
)
from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "METRIC_NAMESPACE",
    "AttributeValue",
    "GaugeReading",
    "create_counter",
    "refresh_gauge",
]

log = logging.getLogger(__name__)

# Goes in front of the name of every metric GHGA defines, to tell them apart from the
# metrics of libraries and auto-instrumentation, which keep their standard names.
# refresh_gauge and create_counter add it; histograms must name it themselves.
METRIC_NAMESPACE = "ghga"

# Prometheus turns every separator OpenTelemetry allows (".", "-", "/") into "_", so
# "ghga_x", "ghga-x" and "ghga/x" would show with the prefix twice just like
# "ghga.x"; a bare "ghga" would too
_PREFIXED_NAME = re.compile(rf"{METRIC_NAMESPACE}([._/-]|$)", re.IGNORECASE)

AttributeValue = str | bool | int | float


class GaugeReading(BaseModel):
    """A value for the gauge to report, with the attributes that label it."""

    model_config = ConfigDict(frozen=True)

    value: int | float = Field(..., description="The measured value.")
    attributes: dict[str, AttributeValue] = Field(
        default_factory=dict,
        description="Labels for the value, e.g. the topic it counts. Readings with"
        + " different attributes are reported as separate values; leave it empty"
        + " when the gauge reports only one value.",
    )


class _DefaultMeter:
    """Stands in for the meter from the global MeterProvider in `_names_by_meter`."""


# Before a MeterProvider is set, every get_meter call returns a new proxy, and all of
# them later forward to the same SDK meter, so they share one entry
_DEFAULT_METER = _DefaultMeter()

# The gauge names each meter has been given, lowercased as the SDK compares them. The
# SDK keeps the callback of the first observable gauge with a name and ignores later
# ones, even after the first context closed, so a second one would never report.
_names_by_meter: WeakKeyDictionary[object, set[str]] = WeakKeyDictionary()


def _namespaced(name: str, *, kind: str) -> str:
    """Return the name prefixed with `METRIC_NAMESPACE`.

    Raises a `ValueError` if the name already starts with it.
    """
    if _PREFIXED_NAME.match(name):
        raise ValueError(
            f"The {kind} name {name!r} must not start with {METRIC_NAMESPACE!r},"
            + " which is added to it"
        )
    return f"{METRIC_NAMESPACE}.{name}"


def create_counter(
    *, name: str, description: str, unit: str = "", meter: Meter | None = None
) -> Counter:
    """Create a counter to add up events inline, such as the bytes a task processed.

    A counter only grows: add a non-negative amount for each event. To get back the
    amount per event, divide the increase over a time window by that of a second
    counter, e.g. the seconds spent by the bytes processed.

    The metric name is prefixed with `METRIC_NAMESPACE`, e.g. `fis.interrogations`
    becomes `ghga.fis.interrogations`. A name that already starts with it, followed by
    `.`, `_`, `-`, `/` or nothing, raises a `ValueError`.

    A counter can be created at import time: until a MeterProvider is set, the default
    meter records into a proxy, which forwards to the provider once set.

    Args:
        name: The metric name, e.g. `fis.interrogations`.
        description: What the counter counts.
        unit: The unit of the amounts, following the UCUM codes OpenTelemetry uses.
        meter: The meter to create the counter with; defaults to one from the global
            MeterProvider.
    """
    meter = meter or get_meter(__name__)
    return meter.create_counter(
        _namespaced(name, kind="counter"), unit=unit, description=description
    )


@asynccontextmanager
async def refresh_gauge(  # noqa: PLR0913
    *,
    name: str,
    description: str,
    read: Callable[[], Awaitable[Iterable[GaugeReading]]],
    unit: str = "",
    interval: float = 30,
    timeout: float = 10,
    max_age: float | None = None,
    meter: Meter | None = None,
) -> AsyncIterator[None]:
    """Report the value of an async source as a gauge while the context is open.

    OpenTelemetry calls the callback of an observable gauge from its exporter thread,
    where it cannot await, so it cannot query an async source such as a database
    itself. Instead, a background task on the running event loop awaits `read` right
    after entry and then every `interval` seconds, and the callback only reports the
    last value that task read. Until the first call returns, the gauge reports nothing.

    `read` returns the gauge's current values as `GaugeReading`s. For a single value,
    it returns one reading without attributes. To report several values side by
    side, e.g. one per topic, it returns one reading for each, with the attributes
    that tell them apart. Each set of attributes may appear once per call, since
    OpenTelemetry keeps only the last value for a set. A value that is missing from
    the latest call is no longer reported: it goes absent rather than to 0. To keep
    it visible, return an explicit 0 for it.

    A call that fails or takes longer than `timeout` seconds is logged as a warning
    and keeps the previous value. Once the last successful read is older than
    `max_age` seconds, the gauge reports nothing, so the series goes absent instead
    of showing an outdated value. After the context closes it reports nothing either.

    The metric name is prefixed with `METRIC_NAMESPACE`, e.g. `dlqs.dead_letters`
    becomes `ghga.dlqs.dead_letters`. A name that already starts with it, followed
    by `.`, `_`, `-`, `/` or nothing, raises a `ValueError`.

    Each name can be used once per meter and process, ignoring case: OpenTelemetry
    cannot remove a gauge, so a second gauge with the same name would never report,
    and raises a `ValueError` instead. A meter passed as `meter` should come from the
    MeterProvider the service uses, so set that provider up first.

    Args:
        name: The metric name, e.g. `dlqs.dead_letters`.
        description: What the gauge measures.
        read: Returns the current values as `GaugeReading`s.
        unit: The unit of the value, following the UCUM codes OpenTelemetry uses.
        interval: Seconds between the end of one call to `read` and the next.
        timeout: Seconds after which a call to `read` is abandoned.
        max_age: Seconds after which a value is too old to report; defaults to three
            intervals.
        meter: The meter to create the gauge with; defaults to one from the global
            MeterProvider.
    """
    name = _namespaced(name, kind="gauge")
    names = _names_by_meter.setdefault(meter or _DEFAULT_METER, set())
    if name.lower() in names:
        raise ValueError(f"A gauge named {name!r} was already created on this meter")
    names.add(name.lower())
    meter = meter or get_meter(__name__)
    max_age = 3 * interval if max_age is None else max_age

    # The observations and the monotonic time they were read at, replaced as one
    # tuple, so the exporter thread never pairs them with the time of another read
    latest: tuple[tuple[Observation, ...], float] = ((), 0.0)

    def observe(_options: CallbackOptions) -> Iterable[Observation]:
        observations, read_at = latest
        if time.monotonic() - read_at <= max_age:
            yield from observations

    meter.create_observable_gauge(
        name, callbacks=[observe], unit=unit, description=description
    )

    async def refresh() -> None:
        nonlocal latest
        while True:
            try:
                async with asyncio.timeout(timeout):
                    observations = tuple(
                        Observation(r.value, dict(r.attributes)) for r in await read()
                    )
                latest = (observations, time.monotonic())
            except Exception as error:
                log.warning("Could not refresh gauge %s: %r", name, error)
            await asyncio.sleep(interval)

    task = asyncio.create_task(refresh(), name=f"refresh_gauge:{name}")
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        # OpenTelemetry cannot unregister the callback, so silence it instead
        latest = ((), 0.0)
