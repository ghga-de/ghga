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

"""Tests for reading the metric values from MongoDB"""

from uuid import uuid4

import pytest

from hexkit.correlation import set_correlation_id
from tests_ucs.fixtures import utils
from tests_ucs.fixtures.joint import JointFixture
from ucs.adapters.outbound.metrics import file_secret_counter
from ucs.core.controller import UploadController

pytestmark = pytest.mark.asyncio()


async def test_count_file_secrets(joint_fixture: JointFixture):
    """Every FileUpload with a secret ID is counted once, per storage alias and state.

    FileUploads without a secret ID and deleted FileUploads are not counted.
    """
    controller = joint_fixture.upload_controller
    assert isinstance(controller, UploadController)
    file_upload_dao = controller._file_upload_dao

    with_secret = [
        ("HD01", "interrogated"),
        ("HD01", "archived"),
        ("HD01", "archived"),
        ("B01", "archived"),
        ("B01", "cancelled"),
    ]
    async with set_correlation_id(uuid4()):
        for storage_alias, state in with_secret:
            file_upload = utils.make_file_upload(
                storage_alias=storage_alias, state=state
            )
            file_upload.secret_id = f"secret-{uuid4()}"
            await file_upload_dao.insert(file_upload)
        await file_upload_dao.insert(
            utils.make_file_upload(storage_alias="HD01", state="inbox")
        )
        deleted = utils.make_file_upload(storage_alias="HD01", state="archived")
        deleted.secret_id = "deleted-secret"
        await file_upload_dao.insert(deleted)
        await file_upload_dao.delete(deleted.id)

    async with file_secret_counter(config=joint_fixture.config) as count:
        readings = await count()
    counted = {
        (
            reading.attributes["ghga.storage_alias"],
            reading.attributes["ghga.file_upload.state"],
        ): reading.value
        for reading in readings
    }
    assert counted == {
        ("HD01", "interrogated"): 1,
        ("HD01", "archived"): 2,
        ("B01", "archived"): 1,
        ("B01", "cancelled"): 1,
    }


async def test_count_file_secrets_empty(joint_fixture: JointFixture):
    """Without FileUploads holding a secret ID there are no readings."""
    async with file_secret_counter(config=joint_fixture.config) as count:
        assert await count() == []
