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

"""Tests for the metrics the service exports"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hexkit.utils import now_utc_ms_prec
from ifrs import inject
from ifrs.adapters.outbound.metrics import registered_file_counter
from ifrs.core.models import FileMetadata
from ifrs.inject import prepare_event_subscriber
from tests_ifrs.fixtures.config import get_config
from tests_ifrs.fixtures.example_data import EXAMPLE_ARCHIVABLE_FILE
from tests_ifrs.fixtures.joint import PERMANENT_BUCKET, JointFixture

pytestmark = pytest.mark.asyncio()


def make_file(*, storage_alias: str, bucket_id: str = PERMANENT_BUCKET):
    """Return registered file metadata in the given storage alias and bucket."""
    return FileMetadata(
        **EXAMPLE_ARCHIVABLE_FILE.model_dump(
            exclude={"id", "storage_alias", "bucket_id", "object_id"}
        ),
        id=uuid4(),
        storage_alias=storage_alias,
        bucket_id=bucket_id,
        object_id=uuid4(),
        archive_date=now_utc_ms_prec(),
    )


async def test_count_registered_files(joint_fixture: JointFixture):
    """Every registered file is counted once, per storage alias and bucket."""
    aliases = joint_fixture.storage_aliases
    files = [
        make_file(storage_alias=aliases.node0),
        make_file(storage_alias=aliases.node0),
        make_file(storage_alias=aliases.node1),
        make_file(storage_alias=aliases.node1, bucket_id="other-bucket"),
    ]
    for file in files:
        await joint_fixture.file_metadata_dao.insert(file)

    async with registered_file_counter(config=joint_fixture.config) as count:
        readings = await count()
    counted = {
        (
            reading.attributes["ghga.storage_alias"],
            reading.attributes["aws.s3.bucket"],
        ): reading.value
        for reading in readings
    }
    assert counted == {
        (aliases.node0, PERMANENT_BUCKET): 2,
        (aliases.node1, PERMANENT_BUCKET): 1,
        (aliases.node1, "other-bucket"): 1,
    }


async def test_count_registered_files_empty(joint_fixture: JointFixture):
    """Without registered files there are no readings."""
    async with registered_file_counter(config=joint_fixture.config) as count:
        assert await count() == []


@pytest.mark.parametrize("enabled", [True, False])
async def test_registered_files_gauge(monkeypatch: pytest.MonkeyPatch, enabled: bool):
    """The event consumer reports the file count only when metrics are enabled."""
    gauges: list[dict] = []

    @asynccontextmanager
    async def fake_refresh_gauge(**kwargs):
        gauges.append(kwargs)
        yield

    async def count() -> list:
        return []

    @asynccontextmanager
    async def fake_registered_file_counter(**kwargs):
        yield count

    @asynccontextmanager
    async def fake_construct(**kwargs):
        yield AsyncMock()

    monkeypatch.setattr(inject, "refresh_gauge", fake_refresh_gauge)
    monkeypatch.setattr(inject, "registered_file_counter", fake_registered_file_counter)
    monkeypatch.setattr(inject.KafkaEventPublisher, "construct", fake_construct)
    monkeypatch.setattr(inject.KafkaEventSubscriber, "construct", fake_construct)
    config = get_config(enable_opentelemetry=enabled, enable_otel_metrics=enabled)

    async with prepare_event_subscriber(config=config, core_override=AsyncMock()):
        pass

    if not enabled:
        assert gauges == []
        return
    assert len(gauges) == 1
    assert gauges[0]["name"] == "ifrs.registered_files"
    assert gauges[0]["read"] is count
