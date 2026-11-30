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

"""Test that the service's long-running commands set up OpenTelemetry."""

import inspect
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest

from dlqs.cli import cli
from dlqs.inject import prepare_rest_app
from ghga_service_commons.api.testing import AsyncTestClient
from hexkit.opentelemetry.testutils import (  # noqa: F401
    otel_fixture,
    otel_provider_fixture,
)
from tests.fixtures.config import get_config


def configures_otel(command: Callable[..., Any]) -> bool:
    """Tell whether a command runs a coroutine that calls `configure_opentelemetry`.

    It reads the names the code refers to, since running the command starts the service.
    """
    return any(
        "configure_opentelemetry" in inspect.getclosurevars(func).globals
        for func in inspect.getclosurevars(command).globals.values()
        if inspect.iscoroutinefunction(func)
    )


def test_long_running_commands_configure_otel():
    """A command that skips it emits no traces at all.

    `migrate-db` is excluded by convention: a one-off command, not a service.
    """
    commands = {
        info.name or info.callback.__name__: info.callback
        for info in cli.registered_commands
        if info.callback and info.name != "migrate-db"
    }
    missing = sorted(
        name for name, callback in commands.items() if not configures_otel(callback)
    )
    assert not missing, f"Commands not configuring OpenTelemetry: {missing}"


@pytest.mark.asyncio()
async def test_rest_app_is_instrumented(otel):
    """The request is traced by the FastAPI instrumentor.

    An app built from the class FastAPI had before the OpenTelemetry setup is traced
    by FastAPI's own tracing instead, which ignores
    `OTEL_PYTHON_EXCLUDED_URLS`, so health probes would become traces.
    """
    config = get_config()
    async with (
        prepare_rest_app(config=config, dlq_manager_override=AsyncMock()) as app,
        AsyncTestClient(app=app) as client,
    ):
        otel.reset()
        response = await client.get("/health")
    assert response.status_code == 200

    # FastAPI's own tracing names the request span the same, but reports its own scope.
    span = otel.assert_has_span("GET /health")
    assert span.instrumentation_scope
    assert span.instrumentation_scope.name == "opentelemetry.instrumentation.fastapi"
