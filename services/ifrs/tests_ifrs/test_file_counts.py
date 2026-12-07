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
"""Tests counting the registered files for the file count gauge."""

from uuid import uuid4

import pytest

from hexkit.providers.mongodb import ConfiguredMongoClient
from hexkit.utils import now_utc_ms_prec
from ifrs.adapters.outbound.file_counts import count_registered_files
from ifrs.core.models import FileMetadata
from tests_ifrs.fixtures.example_data import EXAMPLE_ARCHIVABLE_FILE
from tests_ifrs.fixtures.joint import PERMANENT_BUCKET, JointFixture

pytestmark = pytest.mark.asyncio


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


async def test_count_per_storage_alias_and_bucket(joint_fixture: JointFixture):
    """Files are counted per storage alias and bucket."""
    aliases = joint_fixture.storage_aliases
    files = [
        make_file(storage_alias=aliases.node0),
        make_file(storage_alias=aliases.node0),
        make_file(storage_alias=aliases.node1),
        make_file(storage_alias=aliases.node1, bucket_id="other-bucket"),
    ]
    for file in files:
        await joint_fixture.file_metadata_dao.insert(file)

    async with ConfiguredMongoClient(config=joint_fixture.config) as client:
        readings = await count_registered_files(
            client=client, db_name=joint_fixture.config.db_name
        )

    counts = {
        (r.attributes["storage_alias"], r.attributes["bucket_id"]): r.value
        for r in readings
    }
    assert counts == {
        (aliases.node0, PERMANENT_BUCKET): 2,
        (aliases.node1, PERMANENT_BUCKET): 1,
        (aliases.node1, "other-bucket"): 1,
    }


async def test_count_without_files(joint_fixture: JointFixture):
    """Without registered files there are no readings."""
    async with ConfiguredMongoClient(config=joint_fixture.config) as client:
        readings = await count_registered_files(
            client=client, db_name=joint_fixture.config.db_name
        )

    assert readings == []
