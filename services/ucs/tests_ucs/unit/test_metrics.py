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

"""Tests for the metrics the event consumer exports"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from tests_ucs.fixtures.config import get_config
from ucs import inject
from ucs.inject import prepare_event_subscriber

pytestmark = pytest.mark.asyncio()


@pytest.mark.parametrize("enabled", [True, False])
async def test_file_secrets_gauge(monkeypatch: pytest.MonkeyPatch, enabled: bool):
    """The event consumer reports the file secrets only when metrics are enabled."""
    gauges: list[dict] = []

    @asynccontextmanager
    async def fake_refresh_gauge(**kwargs):
        gauges.append(kwargs)
        yield

    async def count() -> list:
        return []

    @asynccontextmanager
    async def fake_file_secret_counter(**kwargs):
        yield count

    @asynccontextmanager
    async def fake_construct(**kwargs):
        yield AsyncMock()

    monkeypatch.setattr(inject, "refresh_gauge", fake_refresh_gauge)
    monkeypatch.setattr(inject, "file_secret_counter", fake_file_secret_counter)
    monkeypatch.setattr(inject.KafkaEventPublisher, "construct", fake_construct)
    monkeypatch.setattr(inject.KafkaEventSubscriber, "construct", fake_construct)
    config = get_config(enable_opentelemetry=enabled, enable_otel_metrics=enabled)

    async with prepare_event_subscriber(config=config, core_override=AsyncMock()):
        pass

    if not enabled:
        assert gauges == []
        return
    assert len(gauges) == 1
    assert gauges[0]["name"] == "ucs.file_secrets"
    assert gauges[0]["read"] is count
