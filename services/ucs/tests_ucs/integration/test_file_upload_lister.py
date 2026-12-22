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

"""Integration tests for the MongoDbFileUploadLister"""

from uuid import uuid4

import pytest
from pydantic import UUID4

from hexkit.correlation import set_correlation_id
from tests_ucs.fixtures import utils
from tests_ucs.fixtures.joint import JointFixture
from ucs.adapters.outbound.file_uploads import CHECKSUM_FIELDS, MongoDbFileUploadLister
from ucs.core.controller import UploadController
from ucs.core.models import FileUpload

pytestmark = pytest.mark.asyncio()


@pytest.fixture
def controller(joint_fixture: JointFixture) -> UploadController:
    """The fixture's controller, as the class whose internals the tests reach into."""
    controller = joint_fixture.upload_controller
    assert isinstance(controller, UploadController)
    return controller


@pytest.fixture
def lister(controller: UploadController) -> MongoDbFileUploadLister:
    """The fixture's FileUpload lister, the MongoDB one."""
    lister = controller._file_upload_lister
    assert isinstance(lister, MongoDbFileUploadLister)
    return lister


async def fill_box(
    controller: UploadController,
) -> tuple[UUID4, dict[str, FileUpload]]:
    """Write three FileUploads with checksums into a new box, plus a deleted one and
    one in another box, and return the box ID and the box's FileUploads by alias.

    The DAO writes them, so the documents have their real shape, with outbox metadata
    and the deleted FileUpload's tombstone.
    """
    file_upload_dao = controller._file_upload_dao
    box_id = uuid4()

    by_alias: dict[str, FileUpload] = {}
    async with set_correlation_id(uuid4()):
        for alias in ("c.bam", "a.bam", "b.bam", "deleted.bam", "other.bam"):
            file_upload = utils.make_file_upload(state="inbox")
            file_upload.box_id = box_id if alias != "other.bam" else uuid4()
            file_upload.alias = alias
            await file_upload_dao.insert(file_upload)
            by_alias[alias] = file_upload
        await file_upload_dao.delete(by_alias.pop("deleted.bam").id)
    del by_alias["other.bam"]
    assert all(x.encrypted_parts_md5 for x in by_alias.values())
    return box_id, by_alias


@pytest.mark.parametrize("with_checksums", [False, True])
async def test_list_box_uploads(
    controller: UploadController,
    lister: MongoDbFileUploadLister,
    with_checksums: bool,
):
    """The listing returns the box's FileUploads as stored, leaving the part checksums
    out unless asked for them.
    """
    box_id, by_alias = await fill_box(controller)

    file_uploads, total_count = await lister.list_box_uploads(
        box_id=box_id, skip=0, limit=None, sort=["alias"], with_checksums=with_checksums
    )

    assert total_count == 3
    update = {} if with_checksums else dict.fromkeys(CHECKSUM_FIELDS)
    assert file_uploads == [
        by_alias[alias].model_copy(update=update)
        for alias in ("a.bam", "b.bam", "c.bam")
    ]


@pytest.mark.parametrize(
    "skip, limit, sort, expected_aliases",
    [
        (1, 1, ["-alias"], ["b.bam"]),
        (0, 0, ["alias"], []),
    ],
    ids=["DescendingPage", "LimitZero"],
)
async def test_list_pages(
    controller: UploadController,
    lister: MongoDbFileUploadLister,
    skip: int,
    limit: int | None,
    sort: list[str],
    expected_aliases: list[str],
):
    """Skip, limit and sort select the page; the total counts the whole box."""
    box_id, _ = await fill_box(controller)

    file_uploads, total_count = await lister.list_box_uploads(
        box_id=box_id, skip=skip, limit=limit, sort=sort, with_checksums=False
    )

    assert total_count == 3
    assert [x.alias for x in file_uploads] == expected_aliases
