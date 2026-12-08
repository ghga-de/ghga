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
from ucs.adapters.outbound.metrics import file_upload_counter
from ucs.core.controller import UploadController

pytestmark = pytest.mark.asyncio()


async def test_count_file_uploads(joint_fixture: JointFixture):
    """Every FileUpload is counted once, per storage alias and state, and by whether
    it holds a secret ID. Deleted FileUploads are not counted.
    """
    controller = joint_fixture.upload_controller
    assert isinstance(controller, UploadController)
    file_upload_dao = controller._file_upload_dao

    uploads = [
        ("HD01", "inbox", False),
        ("HD01", "inbox", False),
        ("HD01", "interrogated", True),
        ("HD01", "archived", True),
        ("HD01", "archived", True),
        ("B01", "archived", True),
        ("B01", "cancelled", True),
        ("B01", "cancelled", False),
    ]
    async with set_correlation_id(uuid4()):
        for storage_alias, state, has_secret in uploads:
            file_upload = utils.make_file_upload(
                storage_alias=storage_alias, state=state
            )
            # The helper sets a secret ID for every state after 'inbox'
            file_upload.secret_id = f"secret-{uuid4()}" if has_secret else None
            await file_upload_dao.insert(file_upload)
        deleted = utils.make_file_upload(storage_alias="HD01", state="archived")
        deleted.secret_id = "deleted-secret"
        await file_upload_dao.insert(deleted)
        await file_upload_dao.delete(deleted.id)

    async with file_upload_counter(config=joint_fixture.config) as count:
        readings = await count()
    counted = {
        (
            reading.attributes["ghga.storage_alias"],
            reading.attributes["ghga.file_upload.state"],
            reading.attributes["ghga.file_upload.has_secret"],
        ): reading.value
        for reading in readings
    }
    assert counted == {
        ("HD01", "inbox", False): 2,
        ("HD01", "interrogated", True): 1,
        ("HD01", "archived", True): 2,
        ("B01", "archived", True): 1,
        ("B01", "cancelled", True): 1,
        ("B01", "cancelled", False): 1,
    }


async def test_count_file_uploads_empty(joint_fixture: JointFixture):
    """Without FileUploads there are no readings."""
    async with file_upload_counter(config=joint_fixture.config) as count:
        assert await count() == []
