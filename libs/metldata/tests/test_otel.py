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

"""Test that the API command sets up OpenTelemetry."""

import inspect

import pytest

from ghga_service_commons.api.testing import AsyncTestClient
from hexkit.opentelemetry.testutils import (  # noqa: F401
    otel_fixture,
    otel_provider_fixture,
)
from metldata.cli import run_api
from metldata.combined import get_app
from metldata.config import Config
from tests.fixtures.load.joint import JointFixture, joint_fixture  # noqa: F401


def test_run_api_configures_otel():
    """Without it the API emits no traces at all."""
    assert (
        "configure_opentelemetry" in inspect.getclosurevars(run_api.__wrapped__).globals
    )


@pytest.mark.asyncio()
async def test_api_is_instrumented(otel, joint_fixture: JointFixture):  # noqa: F811
    """The request is traced by the FastAPI instrumentor.

    An app built from the class FastAPI had before the OpenTelemetry setup is traced
    by FastAPI's own tracing instead, which ignores
    `OTEL_PYTHON_EXCLUDED_URLS`, so health probes would become traces.
    """
    # The fixture's config holds what the loader needs; the combined app takes the same.
    config = Config(**joint_fixture.config.model_dump())
    async with get_app(config=config) as app, AsyncTestClient(app=app) as client:
        otel.reset()
        response = await client.get("/health")
    assert response.status_code == 200

    # FastAPI's own tracing names the request span the same, but reports its own scope.
    span = otel.assert_has_span("GET /health")
    assert span.instrumentation_scope
    assert span.instrumentation_scope.name == "opentelemetry.instrumentation.fastapi"
