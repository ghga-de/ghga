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

"""Tests for the UploadController class"""

import logging
import math
import time
from asyncio import sleep
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import UUID4

from ghga_event_schemas.pydantic_ import (
    FileInternallyRegistered,
    FileUploadState,
    InterrogationFailure,
    InterrogationSuccess,
)
from ghga_service_commons.utils.utc_dates import UTCDatetime
from hexkit.protocols.dao import ResourceNotFoundError, UniqueConstraintViolationError
from hexkit.protocols.objstorage import ObjectStorageProtocol
from hexkit.utils import now_utc_ms_prec
from tests_ucs.fixtures.joint import JointRig
from tests_ucs.fixtures.utils import (
    DECRYPTED_SIZE,
    ENCRYPTED_SIZE,
    PART_SIZE,
    TEST_MAX_BOX_SIZE,
    make_file_upload,
)
from ucs.constants import MAX_PART_COUNT, MAX_PART_SIZE, MIN_PART_SIZE
from ucs.core.models import BoxRequeueResult, FileUpload, UploadActivity
from ucs.ports.inbound.controller import UploadControllerPort

MIN_SLEEP = 0.001

pytestmark = pytest.mark.asyncio()


@pytest_asyncio.fixture(autouse=True)
async def create_default_bucket(rig: JointRig):
    """Create the `test-inbox` bucket automatically for tests."""
    await rig.object_storages.for_alias("test")[1].create_bucket("test-inbox")


async def _fail_interrogation(*, file_id: UUID4, rig: JointRig):
    """Process an interrogation failure for a FileUpload.

    Returns the updated FileUpload object.
    """
    await rig.controller.process_interrogation_failure(
        report=InterrogationFailure(
            file_id=file_id,
            storage_alias="test",
            interrogated_at=now_utc_ms_prec(),
            reason="Checksum mismatch reported by FIS",
        )
    )
    return await rig.file_upload_dao.get_by_id(file_id)


@contextmanager
def track_box_stats_marks(rig: JointRig) -> Iterator[list[UUID4]]:
    """Record the box ID of every `_mark_box_stats` call made inside the block.

    A box marked before the block is still queued, so the queue alone can't show that
    the block marked it again.
    """
    marked_box_ids: list[UUID4] = []
    mark_box_stats = rig.controller._mark_box_stats

    async def record_call(*, box_id: UUID4) -> None:
        marked_box_ids.append(box_id)
        await mark_box_stats(box_id=box_id)

    with patch.object(rig.controller, "_mark_box_stats", record_call):
        yield marked_box_ids


async def _complete_file_upload(*, file_upload: FileUpload, rig: JointRig):
    await rig.controller.complete_file_upload(
        box_id=file_upload.box_id,
        file_id=file_upload.id,
        unencrypted_checksum="unencrypted_checksum",
        encrypted_checksum=f"etag_for_{file_upload.object_id}",
        encrypted_parts_md5=["abc123"],
        encrypted_parts_sha256=["def456"],
    )
    return await rig.file_upload_dao.get_by_id(file_upload.id)


async def test_create_new_box(rig: JointRig):
    """Test creating a new FileUploadBox"""
    box_id = await rig.create_default_box()
    assert rig.file_upload_box_dao.latest.id == box_id
    assert rig.file_upload_box_dao.latest.version == 0
    assert rig.file_upload_box_dao.latest.state == "open"


async def test_create_new_file_upload(rig: JointRig):
    """Test creating a new FileUpload"""
    # First create a FileUploadBox
    file_upload_dao = rig.file_upload_dao
    box_id = await rig.create_default_box()

    # Then create a FileUpload within the box
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Verify the FileUpload was created with S3 fields populated
    assert file_upload_dao.latest.id == file_id
    assert file_upload_dao.latest.alias == "test_file"
    assert file_upload_dao.latest.decrypted_sha256 is None
    assert file_upload_dao.latest.decrypted_size == DECRYPTED_SIZE
    assert file_upload_dao.latest.storage_alias == "test"
    assert now_utc_ms_prec() - file_upload_dao.latest.initiated < timedelta(seconds=5)
    assert not file_upload_dao.latest.completed


async def test_get_part_url(rig: JointRig):
    """Test getting a file part upload URL"""
    # First create a FileUploadBox
    box_id = await rig.create_default_box()

    # Then create a FileUpload within the box
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Now get the part upload URL
    part_no = 1
    result_url = await rig.controller.get_part_upload_url(
        box_id=box_id, file_id=file_id, part_no=part_no
    )

    # Verify the URL was returned
    assert result_url.startswith("https://storage.test/test-inbox/")


async def test_complete_file_upload(rig: JointRig):
    """Test completing a multipart file upload"""
    # First create a FileUploadBox
    box_id = await rig.create_default_box()

    # Then create a FileUpload within the box
    controller = rig.controller
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Now complete the file upload
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    bucket_id, object_storage = rig.object_storages.for_alias("test")
    assert await object_storage.does_object_exist(
        bucket_id=bucket_id, object_id=str(rig.file_upload_dao.latest.object_id)
    )

    # Verify that the completed field was set on the FileUpload
    completed = now_utc_ms_prec()
    file_upload_dao = rig.file_upload_dao
    assert file_upload_dao.latest.id == file_id
    assert file_upload_dao.latest.completed is not None
    assert completed - file_upload_dao.latest.completed < timedelta(seconds=5)
    file_upload_box_dao = rig.file_upload_box_dao
    await rig.refresh_box_stats()
    assert file_upload_box_dao.latest.size == DECRYPTED_SIZE
    assert file_upload_box_dao.latest.file_count == 1

    # Now repeat the process to ensure the box stats are incremented, not overwritten
    await sleep(MIN_SLEEP)
    other_decrypted_size = DECRYPTED_SIZE * 2  # this file is bigger
    other_encrypted_size = int(other_decrypted_size * 1.05)
    file_id2, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file2",
        decrypted_size=other_decrypted_size,
        encrypted_size=other_encrypted_size,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    latest_file_upload = file_upload_dao.latest
    assert latest_file_upload.id == file_id2
    assert latest_file_upload.completed
    assert latest_file_upload.completed > completed
    await rig.refresh_box_stats()
    assert file_upload_box_dao.latest.file_count == 2
    assert file_upload_box_dao.latest.size == DECRYPTED_SIZE + other_decrypted_size


@pytest.mark.parametrize("complete_before_delete", [True, False])
@pytest.mark.parametrize("fail_interrogation", [True, False])
async def test_delete_file_upload(
    rig: JointRig, complete_before_delete: bool, fail_interrogation: bool
):
    """Test deleting a FileUpload from a FileUploadBox"""
    # Skip the auto-combo of these two since it's not possible
    if fail_interrogation and not complete_before_delete:
        return
    file_upload_box_dao = rig.file_upload_box_dao
    file_upload_dao = rig.file_upload_dao
    bucket_id, object_storage = rig.object_storages.for_alias("test")

    # First create a FileUploadBox
    box_id = await rig.create_default_box()

    # Then create a FileUpload within the box
    controller = rig.controller
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    object_id = str(rig.file_upload_dao.latest.object_id)

    assert await object_storage.list_multipart_uploads_for_object(
        bucket_id=bucket_id, object_id=object_id
    )

    if complete_before_delete:
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
        await rig.refresh_box_stats()
        assert file_upload_box_dao.latest.file_count == 1
        assert file_upload_box_dao.latest.size == DECRYPTED_SIZE
        assert await object_storage.does_object_exist(
            bucket_id=bucket_id, object_id=object_id
        )

    if fail_interrogation:
        await _fail_interrogation(file_id=file_id, rig=rig)

    # Now delete the file upload
    await controller.remove_file_upload(
        box_id=box_id, file_id=file_id, require_unlocked=True
    )
    assert not await object_storage.does_object_exist(
        bucket_id=bucket_id, object_id=object_id
    )

    assert not await object_storage.list_multipart_uploads_for_object(
        bucket_id=bucket_id, object_id=object_id
    )

    # FileUpload is set to "cancelled" (not removed from DB)
    assert len(file_upload_dao.resources) == 1
    assert file_upload_dao.latest.state == "cancelled"
    await rig.refresh_box_stats()
    assert file_upload_box_dao.latest.file_count == 0
    assert file_upload_box_dao.latest.size == 0


async def test_update_box_max_size(rig: JointRig):
    """Test updating the max_size of a FileUploadBox"""
    file_upload_box_dao = rig.file_upload_box_dao
    box_id = await rig.create_default_box()

    new_max_size = TEST_MAX_BOX_SIZE * 2
    await rig.controller.update_box_max_size(
        box_id=box_id, version=0, max_size=new_max_size
    )

    assert file_upload_box_dao.latest.max_size == new_max_size
    assert file_upload_box_dao.latest.version == 1


async def test_update_box_max_size_errors(rig: JointRig):
    """Test that update_box_max_size raises the expected errors."""
    # BoxNotFound
    with pytest.raises(UploadControllerPort.BoxNotFoundError):
        await rig.controller.update_box_max_size(
            box_id=uuid4(), version=0, max_size=1234
        )

    # BoxVersionOutdated
    box_id = await rig.create_default_box()
    with pytest.raises(UploadControllerPort.BoxVersionError):
        await rig.controller.update_box_max_size(
            box_id=box_id, version=6, max_size=1234
        )


async def test_update_box_max_size_below_committed(rig: JointRig):
    """Test that setting max_size below committed bytes raises BoxMaxSizeTooLowError."""
    controller = rig.controller
    box_id = await rig.create_default_box()

    _, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    box = rig.file_upload_box_dao.latest
    with pytest.raises(UploadControllerPort.BoxMaxSizeTooLowError):
        await controller.update_box_max_size(
            box_id=box_id, version=box.version, max_size=box.size - 1
        )


async def test_lock_file_upload_box(rig: JointRig):
    """Test locking an unlocked FileUploadBox.

    Both the lock itself and a repeat lock of an already locked box have to recompute
    the box stats, the latter so a stat update lost by an earlier crash is repaired.
    """
    # First create a FileUploadBox (starts open by default)
    file_upload_box_dao = rig.file_upload_box_dao
    box_id = await rig.create_default_box()

    # Verify the box starts open
    assert file_upload_box_dao.latest.state == "open"

    # Now lock the box
    with track_box_stats_marks(rig) as marked_box_ids:
        await rig.controller.lock_file_upload_box(box_id=box_id, version=0)

    # Verify the box is now locked and that its stats were recomputed
    assert file_upload_box_dao.latest.state == "locked"
    assert marked_box_ids == [box_id]

    # Make sure locking again will still recompute the stats
    with track_box_stats_marks(rig) as marked_box_ids:
        await rig.controller.lock_file_upload_box(box_id=box_id, version=1)

    assert file_upload_box_dao.latest.state == "locked"
    assert marked_box_ids == [box_id]


async def test_completion_recomputes_box_stats_from_truth(rig: JointRig):
    """Test that completing an upload derives box stats from the current FileUpload
    states, correcting any prior drift rather than blindly incrementing.

    A repeat completion returns early without touching the FileUpload, but recomputes
    all the same, so stats a crashed earlier call never wrote are repaired.
    """
    file_upload_box_dao = rig.file_upload_box_dao
    box_id = await rig.create_default_box()

    # Simulate out-of-sync size/file count on the box (version 0 -> 1)
    drifted_box = await file_upload_box_dao.get_by_id(box_id)
    drifted_box.file_count = 5
    drifted_box.size = 12345
    await file_upload_box_dao.update(drifted_box)

    # Complete one file upload so the box has real stats again
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    completed_upload = await _complete_file_upload(
        file_upload=rig.file_upload_dao.latest, rig=rig
    )
    assert completed_upload.state == "inbox"
    await rig.refresh_box_stats()
    assert file_upload_box_dao.latest.file_count == 1
    assert file_upload_box_dao.latest.size == DECRYPTED_SIZE

    # Modify the box stats (doesn't have to make sense here, just testing)
    drifted_box = await file_upload_box_dao.get_by_id(box_id)
    drifted_box.file_count = 5
    drifted_box.size = 12345
    await file_upload_box_dao.update(drifted_box)

    # Verify that re-completing the completion op recomputes the box stats
    with track_box_stats_marks(rig) as marked_box_ids:
        await _complete_file_upload(file_upload=completed_upload, rig=rig)

    assert marked_box_ids == [box_id]
    await rig.refresh_box_stats()
    assert file_upload_box_dao.latest.file_count == 1
    assert file_upload_box_dao.latest.size == DECRYPTED_SIZE

    # Finally, verify that the FileUpload is unchanged (mostly a sanity check)
    assert await rig.file_upload_dao.get_by_id(file_id) == completed_upload


async def test_lock_recomputes_box_stats(rig: JointRig):
    """Test that locking a box unconditionally recomputes its stats from the current
    FileUploads, correcting any prior drift in the same write that locks the box.
    """
    file_upload_box_dao = rig.file_upload_box_dao
    box_id = await rig.create_default_box()

    # Complete one upload so the box has a real, counted file (version 0 -> 1)
    _, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    await rig.refresh_box_stats()

    # Manufacture stat drift, then lock and confirm the lock write corrected it
    drifted_box = await file_upload_box_dao.get_by_id(box_id)
    drifted_box.file_count = 5
    drifted_box.size = 12345
    await file_upload_box_dao.update(drifted_box)

    await rig.controller.lock_file_upload_box(box_id=box_id, version=1)
    assert file_upload_box_dao.latest.state == "locked"
    await rig.refresh_box_stats()
    assert file_upload_box_dao.latest.file_count == 1
    assert file_upload_box_dao.latest.size == DECRYPTED_SIZE


async def test_unlock_file_upload_box(rig: JointRig):
    """Test unlocking a locked FileUploadBox.

    Both the unlock itself and a repeat unlock of an already open box have to recompute
    the box stats, the latter so a stat update lost by an earlier crash is repaired.
    """
    file_upload_box_dao = rig.file_upload_box_dao

    # First create a FileUploadBox
    box_id = await rig.create_default_box()

    # Lock the box first (version 0 → 1)
    await rig.controller.lock_file_upload_box(box_id=box_id, version=0)
    assert file_upload_box_dao.latest.state == "locked"

    # Now unlock the box (version 1 → 2)
    with track_box_stats_marks(rig) as marked_box_ids:
        await rig.controller.unlock_file_upload_box(box_id=box_id, version=1)

    # Verify the box is now unlocked and that its stats were recomputed
    assert file_upload_box_dao.latest.state == "open"
    assert marked_box_ids == [box_id]

    # Make sure unlocking again will still recompute the stats
    with track_box_stats_marks(rig) as marked_box_ids:
        await rig.controller.unlock_file_upload_box(box_id=box_id, version=2)

    assert file_upload_box_dao.latest.state == "open"
    assert marked_box_ids == [box_id]


async def test_lock_box_version_error(rig: JointRig):
    """Test that BoxVersionError is raised when the wrong version is supplied for lock."""
    box_id = await rig.create_default_box()

    with pytest.raises(UploadControllerPort.BoxVersionError) as exc_info:
        await rig.controller.lock_file_upload_box(box_id=box_id, version=99)

    assert str(box_id) in str(exc_info.value)
    # Box should remain unlocked
    assert rig.file_upload_box_dao.latest.state == "open"


async def test_unlock_box_version_error(rig: JointRig):
    """Test that BoxVersionError is raised when the wrong version is supplied for unlock."""
    box_id = await rig.create_default_box()
    await rig.controller.lock_file_upload_box(box_id=box_id, version=0)

    with pytest.raises(UploadControllerPort.BoxVersionError) as exc_info:
        await rig.controller.unlock_file_upload_box(box_id=box_id, version=0)

    assert str(box_id) in str(exc_info.value)
    # Box should remain locked
    assert rig.file_upload_box_dao.latest.state == "locked"


async def test_get_box_uploads(rig: JointRig):
    """Test getting file IDs for a given box ID"""
    # First create a FileUploadBox
    box_id = await rig.create_default_box()

    # Create multiple FileUploads within the box
    controller = rig.controller
    file_ids = []
    for i in range(3):
        file_id, _ = await controller.initiate_file_upload(
            box_id=box_id,
            alias=f"file{i}",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
        file_ids.append(file_id)

    # Create a second box with different files to test isolation
    other_box_id = await rig.create_default_box()
    other_file_ids = []
    for i in range(2):
        other_file_id, _ = await controller.initiate_file_upload(
            box_id=other_box_id,
            alias=f"file{i}",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
        other_file_ids.append(other_file_id)

    # Create a third, empty box
    empty_box_id = await rig.create_default_box()

    # Get the file uploads for the first box - should be sorted by alias by default
    file_uploads, total_count = await controller.get_box_file_info(box_id=box_id)
    assert len(file_uploads) == 3
    assert total_count == 3
    assert [r.alias for r in file_uploads] == ["file0", "file1", "file2"]
    assert all(r.id in file_ids for r in file_uploads)

    # The part checksum lists should be stripped by default
    assert all(r.encrypted_parts_md5 is None for r in file_uploads)
    assert all(r.encrypted_parts_sha256 is None for r in file_uploads)

    # The part checksum lists should be included when with_checksums is True,
    #  and stripping them must not have modified the stored data
    file_uploads, _ = await controller.get_box_file_info(
        box_id=box_id, with_checksums=True
    )
    assert all(r.encrypted_parts_md5 == ["abc123"] for r in file_uploads)
    assert all(r.encrypted_parts_sha256 == ["def456"] for r in file_uploads)

    # Get the file uploads sorted by alias in descending order
    file_uploads, total_count = await controller.get_box_file_info(
        box_id=box_id, sort=["-alias"]
    )
    assert total_count == 3
    assert [r.alias for r in file_uploads] == ["file2", "file1", "file0"]

    # When the sort spec doesn't reference alias, it should be appended. If it is
    #  included, then it shouldn't be appended.
    with patch.object(
        rig.file_upload_dao, "find_all", wraps=rig.file_upload_dao.find_all
    ) as find_all_spy:
        await controller.get_box_file_info(box_id=box_id, sort=["-state"])
        assert find_all_spy.call_args.kwargs["sort"] == ["-state", "alias"]
        await controller.get_box_file_info(
            box_id=box_id, sort=["-state", "-alias", "decrypted_size"]
        )
        assert find_all_spy.call_args.kwargs["sort"] == [
            "-state",
            "-alias",
            "decrypted_size",
        ]

    # Verify the other box returns only its own files
    other_uploads, other_total = await controller.get_box_file_info(box_id=other_box_id)
    assert len(other_uploads) == 2
    assert other_total == 2
    assert all(r.id in other_file_ids for r in other_uploads)

    # Verify that we get an empty list for the third box
    empty_uploads, empty_total = await controller.get_box_file_info(box_id=empty_box_id)
    assert empty_uploads == []
    assert empty_total == 0


async def test_get_box_uploads_retrieves_all_states(rig: JointRig):
    """Make sure that get_box_file_info() lists all files regardless of state"""
    # First create a FileUploadBox
    box_id = await rig.create_default_box()
    storage_alias = next(iter(rig.config.object_storages))
    states: list[FileUploadState] = sorted(
        [
            "interrogated",
            "awaiting_archival",
            "archived",
            "cancelled",
            "failed",
            "failed_interrogation",
            "inbox",
            "init",
        ]
    )
    for state in states:
        file_upload = FileUpload(
            id=uuid4(),
            box_id=box_id,
            alias=state,
            state=state,
            s3_upload_id=f"upload_for_{state}.vcf",
            state_updated=now_utc_ms_prec(),
            storage_alias=storage_alias,
            bucket_id="bucket1",
            object_id=uuid4(),
            decrypted_sha256="decrypted_hash",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
            initiated=now_utc_ms_prec(),
        )
        await rig.file_upload_dao.insert(file_upload)

    files, total = await rig.controller.get_box_file_info(box_id=box_id)
    assert [f.alias for f in files] == states
    assert total == len(states)


async def test_create_box_with_unknown_storage_alias(rig: JointRig):
    """Test for error handling when the user tries to create new FileUploadBox
    with a storage alias that isn't configured.
    """
    # Try to create a FileUploadBox with an unknown storage alias
    controller = rig.controller
    unknown_storage_alias = "unknown_storage_alias_that_does_not_exist"

    # Should raise UnknownStorageAliasError
    with pytest.raises(UploadControllerPort.UnknownStorageAliasError) as exc_info:
        await controller.create_file_upload_box(
            storage_alias=unknown_storage_alias, max_size=TEST_MAX_BOX_SIZE
        )

    # Verify the exception message contains the storage alias
    assert unknown_storage_alias in str(exc_info.value)

    # Verify no box was created in the DAO
    assert not rig.file_upload_box_dao.resources


async def test_create_file_upload_when_box_missing(rig: JointRig):
    """Test error handling in the case where the user tries to create a FileUpload
    for a box ID that doesn't exist.
    """
    controller = rig.controller

    # Try to create a FileUpload for a non-existent box
    non_existent_box_id = uuid4()

    # Should raise BoxNotFoundError
    with pytest.raises(UploadControllerPort.BoxNotFoundError) as exc_info:
        await controller.initiate_file_upload(
            box_id=non_existent_box_id,
            alias="test_file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )

    # Verify the exception contains the correct box_id
    assert str(non_existent_box_id) in str(exc_info.value)

    # Verify no FileUpload was created
    assert not rig.file_upload_dao.resources


async def test_create_file_upload_when_box_locked(rig: JointRig):
    """Test error handling in the case where the user tries to create a FileUpload
    in a locked FileUploadBox.
    """
    file_upload_box_dao = rig.file_upload_box_dao

    # First create a FileUploadBox and lock it (version 0 → 1)
    box_id = await rig.create_default_box()
    await rig.controller.lock_file_upload_box(box_id=box_id, version=0)
    assert file_upload_box_dao.latest.state == "locked"

    # Try to create a FileUpload in the locked box - should raise BoxStateError
    with pytest.raises(UploadControllerPort.BoxStateError) as exc_info:
        await rig.controller.initiate_file_upload(
            box_id=box_id,
            alias="test_file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )

    # Verify the exception contains the correct box_id
    assert str(box_id) in str(exc_info.value)

    # Verify no FileUpload was created
    assert not rig.file_upload_dao.resources


async def test_delete_file_upload_when_box_missing(rig: JointRig):
    """Test error handling in the case where the user tries to delete a FileUpload
    for a box ID that doesn't exist.
    """
    controller = rig.controller

    # Try to delete a FileUpload from a non-existent box
    non_existent_box_id = uuid4()
    fake_file_id = uuid4()

    # Should raise BoxNotFoundError
    with pytest.raises(UploadControllerPort.BoxNotFoundError) as exc_info:
        await controller.remove_file_upload(
            box_id=non_existent_box_id, file_id=fake_file_id, require_unlocked=True
        )

    # Verify the exception contains the correct box_id
    assert str(non_existent_box_id) in str(exc_info.value)

    # Verify no changes were made to DAOs
    assert not rig.file_upload_box_dao.resources
    assert not rig.file_upload_dao.resources


async def test_delete_file_upload_when_box_locked(rig: JointRig):
    """Test error handling in the case where the user tries to delete a FileUpload
    in a locked FileUploadBox.
    """
    controller = rig.controller
    file_upload_box_dao = rig.file_upload_box_dao
    file_upload_dao = rig.file_upload_dao

    # First create a FileUploadBox and FileUpload
    box_id = await rig.create_default_box()
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Lock the box manually by updating the state
    box = await file_upload_box_dao.get_by_id(box_id)
    box.state = "locked"
    await file_upload_box_dao.update(box)
    assert file_upload_box_dao.latest.state == "locked"

    # Try to delete the FileUpload from the locked box - should raise BoxStateError
    with pytest.raises(UploadControllerPort.BoxStateError) as exc_info:
        await controller.remove_file_upload(
            box_id=box_id, file_id=file_id, require_unlocked=True
        )

    # Verify the exception contains the correct box_id
    assert str(box_id) in str(exc_info.value)

    # Verify the FileUpload still exists (wasn't deleted)
    assert len(file_upload_dao.resources) == 1


@pytest.mark.parametrize(
    "state",
    [
        "interrogated",
        "awaiting_archival",
        "archived",
        "cancelled",
        "failed",
        "failed_interrogation",
        "inbox",
        "init",
    ],
)
async def test_remove_file_upload_skips_s3_for_terminal_states(
    rig: JointRig,
    monkeypatch: pytest.MonkeyPatch,
    state: FileUploadState,
):
    """Test that remove_file_upload makes no S3 calls for FileUploads in states that
    are past the multipart upload phase (interrogated, awaiting_archival, archived) or
    already in a terminal state (cancelled, failed).

    Also checks correct calls for inbox, failed_interrogation, and init states for
    completeness.
    """
    box_id = await rig.create_default_box()
    file_upload = make_file_upload(state=state)
    file_upload.box_id = box_id

    await rig.file_upload_dao.insert(file_upload)

    s3_calls: list[str] = []

    async def spy_delete_inbox_file(**kwargs):
        s3_calls.append("delete_inbox_file")

    async def spy_abort_multipart_upload(**kwargs):
        s3_calls.append("abort_multipart_upload")

    monkeypatch.setattr(rig.s3_client, "delete_inbox_file", spy_delete_inbox_file)
    monkeypatch.setattr(
        rig.s3_client, "abort_multipart_upload", spy_abort_multipart_upload
    )

    # Call remove_file_upload() and verify that the S3Client's delete method wasn't called
    await rig.controller.remove_file_upload(
        box_id=box_id, file_id=file_upload.id, require_unlocked=True
    )

    if state in ["inbox", "failed_interrogation", "init"]:
        assert s3_calls == (
            ["abort_multipart_upload"] if state == "init" else ["delete_inbox_file"]
        )
    else:
        assert not s3_calls, (
            f"Expected no S3 calls for state '{state}', but got: {s3_calls}"
        )
    updated_upload = await rig.file_upload_dao.get_by_id(file_upload.id)
    assert updated_upload.state == "cancelled"


async def test_remove_file_upload_when_upload_missing(rig: JointRig):
    """Test error handling in the case where the user tries to delete a FileUpload
    that doesn't exist.
    """
    # Create a FileUploadBox
    box_id = await rig.create_default_box()

    # Try to delete a FileUpload that doesn't exist - should raise FileUploadNotFound
    with pytest.raises(UploadControllerPort.FileUploadNotFound):
        await rig.controller.remove_file_upload(
            box_id=box_id, file_id=uuid4(), require_unlocked=True
        )


async def test_cross_box_deletion(rig: JointRig):
    """Test that deleting a FileUpload through a box it doesn't belong to raises
    FileUploadNotFound and leaves the FileUpload untouched.
    """
    # Create two boxes and put a FileUpload in the first one
    owning_box_id = await rig.create_default_box()
    other_box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=owning_box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Try to delete the FileUpload through the other box
    with pytest.raises(UploadControllerPort.FileUploadNotFound):
        await rig.controller.remove_file_upload(
            box_id=other_box_id, file_id=file_id, require_unlocked=True
        )

    # Verify the FileUpload was not cancelled
    file_upload = await rig.file_upload_dao.get_by_id(file_id)
    assert file_upload.state == "init"


async def test_cross_box_completion(rig: JointRig):
    """Test that completing a FileUpload through a box it doesn't belong to raises
    FileUploadNotFound and leaves the FileUpload untouched.
    """
    # Create two boxes and put a FileUpload in the first one
    owning_box_id = await rig.create_default_box()
    other_box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=owning_box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Try to complete the FileUpload through the other box
    with pytest.raises(UploadControllerPort.FileUploadNotFound):
        await rig.controller.complete_file_upload(
            box_id=other_box_id,
            file_id=file_id,
            unencrypted_checksum="unencrypted_checksum",
            encrypted_checksum="encrypted_checksum",
            encrypted_parts_md5=["abc123"],
            encrypted_parts_sha256=["def456"],
        )

    # Verify the FileUpload is still in progress and has no checksum
    file_upload = await rig.file_upload_dao.get_by_id(file_id)
    assert file_upload.state == "init"
    assert file_upload.decrypted_sha256 is None


async def test_cross_box_part_url(rig: JointRig, monkeypatch: pytest.MonkeyPatch):
    """Test that requesting a part upload URL through a box the FileUpload doesn't
    belong to raises FileUploadNotFound without asking S3 for a URL.
    """
    # Create two boxes and put a FileUpload in the first one
    owning_box_id = await rig.create_default_box()
    other_box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=owning_box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Record every part URL the S3 client is asked to sign
    signed_file_ids: list[UUID4] = []

    async def record_part_url(*, file_upload: FileUpload, part_no: int) -> str:
        signed_file_ids.append(file_upload.id)
        return "https://s3.invalid/part"

    monkeypatch.setattr(rig.s3_client, "get_part_upload_url", record_part_url)

    # Try to get a part URL for the FileUpload through the other box
    with pytest.raises(UploadControllerPort.FileUploadNotFound):
        await rig.controller.get_part_upload_url(
            box_id=other_box_id, file_id=file_id, part_no=1
        )

    # Verify no URL was signed
    assert not signed_file_ids


async def test_delete_file_upload_with_s3_error(rig: JointRig):
    """Test for error handling when the user tries to delete a FileUpload
    but gets an S3 error in the process of aborting an ongoing upload.
    """
    controller = rig.controller

    # Create a FileUploadBox and a FileUpload
    box_id = await rig.create_default_box()
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Set the mock to raise a MultiPartUploadAbortError
    # This simulates S3 failing to abort the multipart upload
    # Try to delete the file upload - should raise UploadAbortError
    storage = rig.object_storages.for_alias("test")[1]

    async def do_error(*args, **kwargs):
        raise ObjectStorageProtocol.MultiPartUploadAbortError("", "", "")

    storage.abort_multipart_upload = do_error
    with pytest.raises(UploadControllerPort.UploadAbortError) as exc_info:
        await controller.remove_file_upload(
            box_id=box_id, file_id=file_id, require_unlocked=True
        )

    # Verify the exception contains the S3 upload ID
    s3_upload_id = rig.file_upload_dao.latest.s3_upload_id
    assert s3_upload_id in str(exc_info.value)

    # Verify the FileUpload still exists (deletion failed)
    assert len(rig.file_upload_dao.resources) == 1


async def test_unlock_missing_box(rig: JointRig):
    """Test error handling for case where the user tries to unlock a missing box."""
    controller = rig.controller

    # Try to unlock a non-existent box
    non_existent_box_id = uuid4()
    with pytest.raises(UploadControllerPort.BoxNotFoundError) as exc_info:
        await controller.unlock_file_upload_box(box_id=non_existent_box_id, version=0)

    # Verify the exception contains the correct box_id
    assert str(non_existent_box_id) in str(exc_info.value)


async def test_lock_missing_box(rig: JointRig):
    """Test error handling for case where the user tries to lock a missing box."""
    controller = rig.controller

    # Try to lock a non-existent box
    non_existent_box_id = uuid4()

    # Should raise BoxNotFoundError
    with pytest.raises(UploadControllerPort.BoxNotFoundError) as exc_info:
        await controller.lock_file_upload_box(box_id=non_existent_box_id, version=0)

    # Verify the exception contains the correct box_id
    assert str(non_existent_box_id) in str(exc_info.value)


async def test_lock_box_with_incomplete_upload(rig: JointRig):
    """Test error handling for the scenario where the user tries to lock a box
    for which incomplete FileUpload(s) or FileUploads that failed interrogation exist.
    """
    controller = rig.controller
    file_upload_box_dao = rig.file_upload_box_dao

    # Create a FileUploadBox and a FileUpload
    box_id = await rig.create_default_box()

    file_id1, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    file_id2, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file2",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    # Attempt to lock the box while the upload is still incomplete
    with pytest.raises(UploadControllerPort.IncompleteOrFailedError) as exc_info:
        await controller.lock_file_upload_box(box_id=box_id, version=0)

    # Verify the exception carries the right IDs and aliases (sorted by alias)
    assert exc_info.value.incomplete_uploads == [
        (file_id1, "test_file"),
        (file_id2, "test_file2"),
    ]

    # Verify that the box is still open
    assert file_upload_box_dao.latest.state == "open"


@pytest.mark.parametrize("terminal_state", ["failed", "cancelled"])
async def test_lock_box_with_upload_not_uploaded(
    rig: JointRig, terminal_state: FileUploadState
):
    """Locking must be refused when the only blocking upload failed or was deleted,
    and succeed with force=True.
    """
    box_id = await rig.create_default_box()

    file_upload = make_file_upload(state=terminal_state)
    file_upload.box_id = box_id
    await rig.file_upload_dao.insert(file_upload)

    with pytest.raises(UploadControllerPort.IncompleteOrFailedError) as exc_info:
        await rig.controller.lock_file_upload_box(box_id=box_id, version=0)

    assert exc_info.value.incomplete_uploads == []
    assert exc_info.value.need_attention == []
    assert exc_info.value.not_uploaded == [(file_upload.id, file_upload.alias)]
    assert rig.file_upload_box_dao.latest.state == "open"

    await rig.controller.lock_file_upload_box(box_id=box_id, version=0, force=True)
    assert rig.file_upload_box_dao.latest.state == "locked"


async def test_lock_box_reports_blocking_uploads_separately(rig: JointRig):
    """Each blocking upload must be reported in the list for its state, sorted by
    alias, and uploads that arrived must not be reported at all.
    """
    box_id = await rig.create_default_box()

    states: dict[str, FileUploadState] = {
        "a": "interrogated",
        "b": "cancelled",
        "c": "init",
        "d": "failed_interrogation",
        "e": "failed",
        "f": "inbox",
    }
    ids = {}
    for alias in reversed(states):
        file_upload = make_file_upload(state=states[alias])
        file_upload.box_id = box_id
        file_upload.alias = alias
        ids[alias] = file_upload.id
        await rig.file_upload_dao.insert(file_upload)

    with pytest.raises(UploadControllerPort.IncompleteOrFailedError) as exc_info:
        await rig.controller.lock_file_upload_box(box_id=box_id, version=0)

    assert exc_info.value.incomplete_uploads == [(ids["c"], "c")]
    assert exc_info.value.need_attention == [(ids["d"], "d")]
    assert exc_info.value.not_uploaded == [(ids["b"], "b"), (ids["e"], "e")]


async def test_lock_box_force(rig: JointRig):
    """Test that setting the force parameter allows the box to be locked even
    when there are ongoing uploads and uploads that failed interrogation.
    Also verify that force-locking doesn't abort ongoing uploads.
    """
    box_id = await rig.create_default_box()

    # Create an unfinished upload
    ongoing_upload = make_file_upload(state="init")
    ongoing_upload.box_id = box_id
    await rig.file_upload_dao.insert(ongoing_upload)

    # Create an upload that failed interrogation
    failed_upload = make_file_upload(state="failed_interrogation")
    failed_upload.box_id = box_id
    await rig.file_upload_dao.insert(failed_upload)

    await rig.controller.lock_file_upload_box(box_id=box_id, version=0, force=True)
    assert rig.file_upload_box_dao.latest.state == "locked"

    # Verify that the states are the same (mostly affects 'ongoing' but check both anyway)
    assert (await rig.file_upload_dao.get_by_id(ongoing_upload.id)).state == "init"
    assert (
        await rig.file_upload_dao.get_by_id(failed_upload.id)
    ).state == "failed_interrogation"


@pytest.mark.parametrize("blocking_state", ["init", "inbox"])
async def test_archive_box_with_incomplete_upload(
    rig: JointRig, blocking_state: FileUploadState
):
    """Test error handling for the scenario where the user tries to archive a
    box for which an incomplete FileUpload (still in 'init' or 'inbox') exists.
    """
    box_id = await rig.create_default_box()
    await rig.controller.lock_file_upload_box(box_id=box_id, version=0)

    file_upload = make_file_upload(state=blocking_state)
    file_upload.box_id = box_id
    await rig.file_upload_dao.insert(file_upload)

    with pytest.raises(UploadControllerPort.IncompleteOrFailedError) as exc_info:
        await rig.controller.archive_file_upload_box(box_id=box_id, version=1)

    assert exc_info.value.incomplete_uploads == [(file_upload.id, file_upload.alias)]
    assert exc_info.value.need_attention == []
    assert rig.file_upload_box_dao.latest.state == "locked"


async def test_archive_box_with_failed_interrogation(rig: JointRig):
    """Test error handling for the scenario where the user tries to archive a
    box for which a FileUpload in the 'failed_interrogation' state exists. Such
    uploads need attention and must block archiving even though they aren't still
    actively uploading.
    """
    box_id = await rig.create_default_box()
    await rig.controller.lock_file_upload_box(box_id=box_id, version=0)

    failed_upload = make_file_upload(state="failed_interrogation")
    failed_upload.box_id = box_id
    await rig.file_upload_dao.insert(failed_upload)

    with pytest.raises(UploadControllerPort.IncompleteOrFailedError) as exc_info:
        await rig.controller.archive_file_upload_box(box_id=box_id, version=1)

    assert exc_info.value.incomplete_uploads == []
    assert exc_info.value.need_attention == [(failed_upload.id, failed_upload.alias)]
    assert rig.file_upload_box_dao.latest.state == "locked"


@pytest.mark.parametrize("terminal_state", ["failed", "cancelled"])
async def test_archive_box_ignores_terminal_uploads(
    rig: JointRig, terminal_state: FileUploadState
):
    """Archiving must succeed when the only non-interrogated uploads are in a
    terminal state (cancelled or failed). Those uploads are no longer active and
    don't need attention.

    Both the archival itself and a repeat archival of an already archived box have to
    recompute the box stats, the latter so a stat update lost by an earlier crash is
    repaired.
    """
    box_id = await rig.create_default_box()
    await rig.controller.lock_file_upload_box(box_id=box_id, version=0)

    file_upload = make_file_upload(state=terminal_state)
    file_upload.box_id = box_id
    await rig.file_upload_dao.insert(file_upload)

    with track_box_stats_marks(rig) as marked_box_ids:
        await rig.controller.archive_file_upload_box(box_id=box_id, version=1)

    assert rig.file_upload_box_dao.latest.state == "archived"
    assert marked_box_ids == [box_id]

    # Verify archiving again will still recompute the stats
    with track_box_stats_marks(rig) as marked_box_ids:
        await rig.controller.archive_file_upload_box(box_id=box_id, version=2)

    assert rig.file_upload_box_dao.latest.state == "archived"
    assert marked_box_ids == [box_id]


async def test_complete_file_upload_when_box_missing(rig: JointRig):
    """Test error handling in the case where the user tries to complete a FileUpload
    for a box ID that doesn't exist.
    """
    file_upload_box_dao = rig.file_upload_box_dao
    file_upload_dao = rig.file_upload_dao

    # Create a FileUploadBox and a FileUpload
    box_id = await rig.create_default_box()
    _, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Manually delete the box (simulating a scenario where the box was deleted
    # but the file upload and S3 details remain orphaned)
    await file_upload_box_dao.delete(box_id)

    # Verify the box is gone but file upload and S3 details remain
    assert not file_upload_box_dao.resources
    assert len(file_upload_dao.resources) == 1

    # Try to complete the file upload for the now missing box
    with pytest.raises(UploadControllerPort.BoxNotFoundError) as exc_info:
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    # Verify the exception contains the correct box_id
    assert str(box_id) in str(exc_info.value)


async def test_complete_file_upload_when_box_locked(rig: JointRig):
    """Verify that we can complete FileUploads when the box is already locked.

    This would be for the situation where a user has initiated uploads and then
    decided to lock the box without waiting for them to finish.
    """
    # Create a FileUploadBox and a FileUpload
    box_id = await rig.create_default_box()
    _, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Lock the box
    version = rig.file_upload_box_dao.latest.version
    await rig.controller.lock_file_upload_box(
        box_id=box_id, version=version, force=True
    )
    assert rig.file_upload_box_dao.latest.state == "locked"

    # Now complete the file upload
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    # Verify that the upload is now marked complete
    assert rig.file_upload_dao.latest.state == "inbox"


@pytest.mark.parametrize(
    "terminal_state", ["cancelled", "failed", "failed_interrogation"]
)
async def test_complete_file_upload_in_terminal_state(
    rig: JointRig, terminal_state: FileUploadState
):
    """Completing a cancelled, failed, or failed_interrogation FileUpload must raise
    FileUploadStateError rather than attempting the S3 operation on an already-aborted
    or invalid upload.
    """
    box_id = await rig.create_default_box()
    file_upload = make_file_upload(state=terminal_state)
    file_upload.box_id = box_id
    await rig.file_upload_dao.insert(file_upload)

    with pytest.raises(UploadControllerPort.FileUploadStateError) as exc_info:
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    assert str(file_upload.id) in str(exc_info.value)
    assert terminal_state in str(exc_info.value)


async def test_complete_missing_file_upload(rig: JointRig):
    """Test error handling in the case where the user tries to complete a FileUpload
    that doesn't exist.
    """
    # Create a box first
    box_id = await rig.create_default_box()

    # Try to complete a file upload that doesn't exist but is assigned to a real box
    file_upload = make_file_upload(file_id=uuid4())
    file_upload.box_id = box_id

    with pytest.raises(UploadControllerPort.FileUploadNotFound) as exc_info:
        await _complete_file_upload(file_upload=file_upload, rig=rig)
    assert not rig.file_upload_dao.resources

    # Verify the exception contains the correct file_id
    assert str(file_upload.id) in str(exc_info.value)


async def test_complete_file_upload_with_unknown_storage_alias(rig: JointRig):
    """Test for error handling when the user tries to complete a FileUpload
    with a storage alias that isn't configured.
    """
    file_upload_dao = rig.file_upload_dao
    controller = rig.controller

    # Create a FileUploadBox and a FileUpload with a valid storage alias
    box_id = await rig.create_default_box()
    _, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Verify the FileUpload was created
    assert len(file_upload_dao.resources) == 1

    # Manually modify the FileUpload to have an unknown storage alias
    # This simulates a scenario where configuration changed or data was corrupted
    file_upload = file_upload_dao.latest
    file_upload.storage_alias = "does_not_exist"
    await file_upload_dao.update(file_upload)

    # Try to complete the file upload - should raise UnknownStorageAliasError
    with pytest.raises(UploadControllerPort.UnknownStorageAliasError) as exc_info:
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    # Verify the exception message contains the unknown storage alias
    assert "does_not_exist" in str(exc_info.value)
    await rig.refresh_box_stats()
    assert rig.file_upload_box_dao.latest.size == 0
    assert rig.file_upload_box_dao.latest.file_count == 0


async def test_complete_file_upload_with_s3_error(rig: JointRig):
    """Test for error handling when the user tries to complete a FileUpload
    but gets an S3 error in the process.
    """
    file_upload_box_dao = rig.file_upload_box_dao
    file_upload_dao = rig.file_upload_dao
    controller = rig.controller

    # Create a FileUploadBox and a FileUpload
    box_id = await rig.create_default_box()
    _, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Set the mock to raise a MultiPartUploadConfirmError
    # This simulates S3 failing to complete the multipart upload
    # Try to complete the file upload - should raise UploadCompletionError
    storage = rig.object_storages.for_alias("test")[1]

    async def do_error(*args, **kwargs):
        raise ObjectStorageProtocol.MultiPartUploadConfirmError("", "", "")

    storage.complete_multipart_upload = do_error
    with pytest.raises(UploadControllerPort.UploadCompletionError) as exc_info:
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    # Verify the exception contains the S3 upload ID
    s3_upload_id = file_upload_dao.latest.s3_upload_id
    assert s3_upload_id in str(exc_info.value)
    assert not file_upload_dao.latest.completed
    await rig.refresh_box_stats()
    assert file_upload_box_dao.latest.size == 0
    assert file_upload_box_dao.latest.file_count == 0


async def test_complete_file_upload_size_mismatch(rig: JointRig):
    """Test that UploadSizeMismatchError is raised and the FileUpload is marked 'failed'
    when the actual S3 object size doesn't match the declared encrypted_size.
    """
    box_id = await rig.create_default_box()
    _, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    file_upload = rig.file_upload_dao.latest
    assert file_upload.state == "init"
    state_updated = file_upload.state_updated

    # Sleep so we can check for the timestamp difference
    await sleep(MIN_SLEEP)

    # Patch get_object_metadata to report a wrong size for this object
    _, storage = rig.object_storages.for_alias("test")
    object_id = rig.file_upload_dao.latest.object_id

    async def wrong_size(*args, **kwargs):
        return {
            "ETag": f"etag_for_{object_id}",
            "ContentLength": ENCRYPTED_SIZE + 1,
        }

    storage.get_object_metadata = wrong_size

    # Now try to complete the upload. Should get the UploadSizeMismatchError.
    with pytest.raises(UploadControllerPort.UploadSizeMismatchError):
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    # Make sure the FileUpload attributes are updated
    file_upload = rig.file_upload_dao.latest
    assert file_upload.state == "failed"
    assert file_upload.state_updated > state_updated
    assert not file_upload.completed
    await rig.refresh_box_stats()
    assert rig.file_upload_box_dao.latest.size == 0
    assert rig.file_upload_box_dao.latest.file_count == 0


async def test_complete_file_upload_checksum_mismatch(rig: JointRig):
    """Test to make sure the FileUpload is marked as 'failed' if the UploadController
    raises a ChecksumMismatchError.
    """
    file_upload_box_dao = rig.file_upload_box_dao
    controller = rig.controller

    # Create a FileUploadBox and a FileUpload
    box_id = await rig.create_default_box()
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    file_upload = rig.file_upload_dao.latest
    assert file_upload.state == "init"
    state_updated = file_upload.state_updated

    await sleep(MIN_SLEEP)  # short sleep for differentiating timestamps

    # Provide a wrong checksum to trigger a ChecksumMismatchError
    with pytest.raises(UploadControllerPort.ChecksumMismatchError):
        await controller.complete_file_upload(
            box_id=box_id,
            file_id=file_id,
            unencrypted_checksum="sha256:unencrypted_checksum_here",
            encrypted_checksum="wrong_checksum",
            encrypted_parts_md5=["abc123"],
            encrypted_parts_sha256=["def456"],
        )

    file_upload = rig.file_upload_dao.latest
    assert file_upload.state == "failed"
    assert file_upload.state_updated > state_updated
    assert not file_upload.completed
    await rig.refresh_box_stats()
    assert file_upload_box_dao.latest.size == 0
    assert file_upload_box_dao.latest.file_count == 0


async def test_get_part_upload_url_with_unknown_storage_alias(rig: JointRig):
    """Test for error handling when getting a part URL but the storage alias found in
    the FileUpload is unknown (maybe configuration changed or data was migrated wrong).
    """
    # Create a FileUploadBox and a FileUpload with a valid storage alias
    controller = rig.controller
    box_id = await rig.create_default_box()
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Manually modify the FileUpload to have an unknown storage alias
    # This simulates a scenario where configuration changed or data was corrupted
    file_upload = rig.file_upload_dao.latest
    file_upload.storage_alias = "unknown_storage_alias"
    await rig.file_upload_dao.update(file_upload)

    # Try to get a part upload URL - should raise UnknownStorageAliasError
    with pytest.raises(UploadControllerPort.UnknownStorageAliasError) as exc_info:
        await controller.get_part_upload_url(box_id=box_id, file_id=file_id, part_no=1)

    # Verify the exception message contains the unknown storage alias
    assert "unknown_storage_alias" in str(exc_info.value)


async def test_get_part_upload_url_skips_upload_check(rig: JointRig):
    """Test that a part URL is presigned without asking S3 whether the multipart
    upload still exists.
    """
    controller = rig.controller
    box_id = await rig.create_default_box()
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    storage = rig.object_storages.for_alias("test")[1]
    calls: list[dict] = []

    async def record(**kwargs):
        calls.append(kwargs)
        return "https://s3.invalid/part"

    storage.get_part_upload_url = record

    url = await controller.get_part_upload_url(
        box_id=box_id, file_id=file_id, part_no=1
    )

    assert url == "https://s3.invalid/part"
    [call] = calls
    assert call["verify_upload"] is False


@pytest.mark.parametrize("state", ["cancelled", "failed", "inbox"])
async def test_get_part_upload_url_refuses_upload_not_in_progress(
    rig: JointRig, state: str
):
    """Test that no part URL is issued once the FileUpload left the 'init' state,
    since its multipart upload is gone, and that S3 is not asked.
    """
    controller = rig.controller
    box_id = await rig.create_default_box()
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    file_upload = rig.file_upload_dao.latest
    file_upload.state = state
    await rig.file_upload_dao.update(file_upload)
    storage = rig.object_storages.for_alias("test")[1]

    async def fail(**kwargs):
        raise AssertionError("S3 must not be asked")

    storage.get_part_upload_url = fail

    with pytest.raises(UploadControllerPort.UploadSessionNotFoundError):
        await controller.get_part_upload_url(box_id=box_id, file_id=file_id, part_no=1)


async def test_get_file_ids_for_non_existent_box(rig: JointRig):
    """Test get_file_ids_for_box with a non-existent box ID."""
    with pytest.raises(UploadControllerPort.BoxNotFoundError):
        await rig.controller.get_box_file_info(box_id=uuid4())


async def test_get_box_file_info_pagination_error(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a ValueError raised by the DAO's find_all is translated to PaginationError."""
    box_id = await rig.create_default_box()
    with pytest.raises(UploadControllerPort.PaginationError):
        await rig.controller.get_box_file_info(box_id=box_id, skip=-1)


async def test_process_interrogation_success_no_file_upload(rig: JointRig):
    """Test the alt case where the file upload doesn't exist."""
    non_existent_file_id = uuid4()
    report = InterrogationSuccess(
        file_id=non_existent_file_id,
        secret_id="test-secret-456",
        storage_alias="test",
        bucket_id="test-inbox",
        object_id=uuid4(),
        interrogated_at=now_utc_ms_prec(),
        encrypted_parts_md5=["abc123"],
        encrypted_parts_sha256=["def456"],
        encrypted_size=ENCRYPTED_SIZE,
    )

    with pytest.raises(UploadControllerPort.FileUploadNotFound):
        await rig.controller.process_interrogation_success(report=report)


async def test_process_interrogation_failure_happy(rig: JointRig):
    """Ensure that when UCS consumes an InterrogationFailure event,
    the fields are updated and state set to `failed_interrogation`, but the S3 object
    is not deleted.
    """
    # Initiate and complete a FileUpload
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    completed_upload = await _complete_file_upload(
        file_upload=rig.file_upload_dao.latest, rig=rig
    )
    assert completed_upload.state == "inbox"

    await sleep(MIN_SLEEP)
    failed_upload = await _fail_interrogation(file_id=file_id, rig=rig)

    # Only state, state_updated, and failure_reason should change
    assert failed_upload.state == "failed_interrogation"
    assert failed_upload.failure_reason == "Checksum mismatch reported by FIS"
    assert failed_upload.state_updated > completed_upload.state_updated
    excluded = {"state", "failure_reason", "state_updated"}
    assert failed_upload.model_dump(exclude=excluded) == completed_upload.model_dump(
        exclude=excluded
    )

    # Make sure the object is still in the inbox
    bucket_id, object_storage = rig.object_storages.for_alias("test")
    assert await object_storage.does_object_exist(
        bucket_id=bucket_id, object_id=str(failed_upload.object_id)
    )


async def test_process_file_deletion_requested_with_failed_interrogation_files(
    rig: JointRig,
):
    """Verify that `process_file_deletion()` doesn't skip failed_interrogation files."""
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    file_upload = rig.file_upload_dao.latest
    await _complete_file_upload(file_upload=file_upload, rig=rig)
    await _fail_interrogation(file_id=file_id, rig=rig)

    # First, quickly check that the S3 object exists
    bucket_id, storage = rig.object_storages.for_alias(file_upload.storage_alias)
    assert await storage.does_object_exist(
        bucket_id=bucket_id, object_id=str(file_upload.object_id)
    )
    await rig.controller.process_file_deletion_requested(file_id=file_id)

    # Now verify that the object is gone
    assert not await storage.does_object_exist(
        bucket_id=bucket_id, object_id=str(file_upload.object_id)
    )


async def test_initiate_upload_after_failed(rig: JointRig):
    """Re-initiating an upload with the same alias is allowed when the existing
    FileUpload is in 'failed' state.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao

    box_id = await rig.create_default_box()
    file_id_1, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Simulate the "failed" state directly
    file_upload = await file_upload_dao.get_by_id(file_id_1)
    file_upload.state = "failed"
    await file_upload_dao.update(file_upload)

    # Patch insert to simulate the MongoDB compound-index constraint violation
    original_insert = file_upload_dao.insert
    call_count = 0

    async def patched_insert(dto):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise UniqueConstraintViolationError(
                unique_fields={"box_id": str(box_id), "alias": "test_file"}
            )
        return await original_insert(dto)

    file_upload_dao.insert = patched_insert

    file_id_2, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    assert file_id_2 != file_id_1
    assert len(file_upload_dao.resources) == 1
    new_upload = await file_upload_dao.get_by_id(file_id_2)
    assert new_upload.state == "init"
    assert new_upload.alias == "test_file"


async def test_initiate_upload_after_cancelled(rig: JointRig):
    """Re-initiating an upload with the same alias is allowed when the existing
    FileUpload is in 'cancelled' state.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao

    box_id = await rig.create_default_box()
    file_id_1, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await controller.remove_file_upload(
        box_id=box_id, file_id=file_id_1, require_unlocked=True
    )

    cancelled = await file_upload_dao.get_by_id(file_id_1)
    assert cancelled.state == "cancelled"

    original_insert = file_upload_dao.insert
    call_count = 0

    async def patched_insert(dto):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise UniqueConstraintViolationError(
                unique_fields={"box_id": str(box_id), "alias": "test_file"}
            )
        return await original_insert(dto)

    file_upload_dao.insert = patched_insert

    file_id_2, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    assert file_id_2 != file_id_1
    assert len(file_upload_dao.resources) == 1
    new_upload = await file_upload_dao.get_by_id(file_id_2)
    assert new_upload.state == "init"
    assert new_upload.s3_upload_id != cancelled.s3_upload_id


async def test_initiate_upload_blocked_for_inbox_state(rig: JointRig):
    """Re-initiating an upload with the same alias is blocked when the existing
    FileUpload is in 'inbox' state (active upload, not a retryable terminal state).
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao

    box_id = await rig.create_default_box()
    file_id_1, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    inbox_upload = await file_upload_dao.get_by_id(file_id_1)
    assert inbox_upload.state == "inbox"

    async def patched_insert(dto):
        raise UniqueConstraintViolationError(
            unique_fields={"box_id": str(box_id), "alias": "test_file"}
        )

    file_upload_dao.insert = patched_insert

    with pytest.raises(UploadControllerPort.FileUploadAlreadyExists):
        await controller.initiate_file_upload(
            box_id=box_id,
            alias="test_file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )

    # Original FileUpload must be untouched
    assert len(file_upload_dao.resources) == 1
    assert (await file_upload_dao.get_by_id(file_id_1)).state == "inbox"


@pytest.mark.parametrize("state", ["init", "inbox"])
async def test_overwrite_cancels_active_upload(
    rig: JointRig,
    state: FileUploadState,
):
    """Test that when overwrite=True, an active FileUpload in 'init' or 'inbox' state is
    cancelled and replaced by a new one for the same alias without raising an error.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao
    bucket_id, object_storage = rig.object_storages.for_alias("test")

    box_id = await rig.create_default_box()
    file_id_1, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    object_id_1 = str(rig.file_upload_dao.latest.object_id)

    if state == "inbox":
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
        assert (await file_upload_dao.get_by_id(file_id_1)).state == "inbox"

    file_id_2, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
        overwrite=True,
    )

    assert file_id_2 != file_id_1

    # Old upload should be cancelled now
    old_upload = await file_upload_dao.get_by_id(file_id_1)
    assert old_upload.state == "cancelled"

    # New upload should be in 'init' state
    new_upload = await file_upload_dao.get_by_id(file_id_2)
    assert new_upload.state == "init"
    assert new_upload.alias == "test_file"

    # S3 resources for the old upload should have been cleaned up
    if state == "init":
        assert not await object_storage.list_multipart_uploads_for_object(
            bucket_id=bucket_id, object_id=object_id_1
        )
    else:
        assert not await object_storage.does_object_exist(
            bucket_id=bucket_id, object_id=object_id_1
        )


@pytest.mark.parametrize(
    "state",
    ["interrogated", "awaiting_archival", "archived"],
)
async def test_overwrite_blocked_for_immutable_states(
    rig: JointRig,
    state: FileUploadState,
):
    """Test that when overwrite=True, uploads in 'interrogated', 'awaiting_archival', or
    'archived' state cannot be replaced and FileUploadAlreadyExists is raised.

    The InMemDao doesn't enforce compound unique indexes, so we simulate the
    MongoDB UniqueConstraintViolationError the same way existing idempotence tests do.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao

    box_id = await rig.create_default_box()

    # Insert a FileUpload directly in the non-overwritable state
    file_upload = make_file_upload(state=state)
    file_upload.box_id = box_id
    file_upload.alias = "test_file"
    await file_upload_dao.insert(file_upload)

    # Simulate the compound unique index violation MongoDB would raise on insert
    async def patched_insert(dto):
        raise UniqueConstraintViolationError(
            unique_fields={"box_id": str(box_id), "alias": "test_file"}
        )

    file_upload_dao.insert = patched_insert

    with pytest.raises(UploadControllerPort.FileUploadAlreadyExists):
        await controller.initiate_file_upload(
            box_id=box_id,
            alias="test_file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
            overwrite=True,
        )

    # Original FileUpload must be untouched
    assert len(file_upload_dao.resources) == 1
    assert (await file_upload_dao.get_by_id(file_upload.id)).state == state


@pytest.mark.parametrize("state", ["init", "inbox"])
async def test_overwrite_false_still_blocks_active_upload(
    rig: JointRig, state: FileUploadState
):
    """With overwrite=False (default), an active 'init' or 'inbox' upload still raises
    FileUploadAlreadyExists, confirming overwrite is opt-in.

    The InMemDao doesn't enforce compound unique indexes, so we simulate the
    MongoDB UniqueConstraintViolationError the same way existing idempotence tests do.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao

    box_id = await rig.create_default_box()
    file_id_1, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    if state == "inbox":
        file_upload = file_upload_dao.latest
        file_upload.state = "inbox"
        await file_upload_dao.update(file_upload)
        assert file_upload_dao.latest.state == "inbox"

    # Simulate the compound unique index violation MongoDB would raise on insert
    async def patched_insert(dto):
        raise UniqueConstraintViolationError(
            unique_fields={"box_id": str(box_id), "alias": "test_file"}
        )

    file_upload_dao.insert = patched_insert

    with pytest.raises(UploadControllerPort.FileUploadAlreadyExists):
        await controller.initiate_file_upload(
            box_id=box_id,
            alias="test_file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
            overwrite=False,
        )

    # First upload must be untouched and still in 'init'
    upload = await file_upload_dao.get_by_id(file_id_1)
    assert upload.state == state


async def test_rejected_overwrite_keeps_failed_interrogation_file(rig: JointRig):
    """Test that when an overwrite of a failed_interrogation file is rejected, the
    existing FileUpload and its S3 object are left in place so it can still be requeued.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao
    bucket_id, object_storage = rig.object_storages.for_alias("test")

    # Upload a file and fail its interrogation
    box_id = await rig.create_default_box()
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=file_upload_dao.latest, rig=rig)
    failed_upload = await _fail_interrogation(file_id=file_id, rig=rig)
    assert failed_upload.state == "failed_interrogation"
    object_id = str(failed_upload.object_id)

    # Use all of the box's in-flight quota so the overwrite gets rejected
    for i in range(rig.config.max_concurrent_uploads_per_box):
        _ = await controller.initiate_file_upload(
            box_id=box_id,
            alias=f"ongoing_{i}",
            decrypted_size=1,
            encrypted_size=1,
            part_size=PART_SIZE,
        )

    with pytest.raises(UploadControllerPort.TooManyOpenUploadsError):
        await controller.initiate_file_upload(
            box_id=box_id,
            alias="test_file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
            overwrite=True,
        )

    # The failed FileUpload and its S3 object must be untouched
    assert (await file_upload_dao.get_by_id(file_id)).state == "failed_interrogation"
    assert await object_storage.does_object_exist(
        bucket_id=bucket_id, object_id=object_id
    )


@pytest.mark.parametrize(
    "max_size, pre_existing_sizes, expect_error",
    [
        (DECRYPTED_SIZE, [], False),
        (DECRYPTED_SIZE - 1, [], True),
        (DECRYPTED_SIZE * 2, [DECRYPTED_SIZE, DECRYPTED_SIZE], True),
    ],
    ids=["at_exact_limit", "one_byte_over", "aggregate_exceeded"],
)
async def test_box_size_limit(
    rig: JointRig,
    max_size: int,
    pre_existing_sizes: list[int],
    expect_error: bool,
):
    """Box size limit: at the exact limit (no error), one byte over (error),
    and aggregate in-progress uploads that push the total over the limit (error).
    """
    controller = rig.controller
    box_id = await controller.create_file_upload_box(
        storage_alias="test", max_size=max_size
    )
    for i, size in enumerate(pre_existing_sizes):
        await controller.initiate_file_upload(
            box_id=box_id,
            alias=f"existing_{i}",
            decrypted_size=size,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )

    with (
        pytest.raises(UploadControllerPort.BoxMaxSizeExceededError)
        if expect_error
        else nullcontext()
    ):
        file_id, _ = await controller.initiate_file_upload(
            box_id=box_id,
            alias="new_file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )
        assert rig.file_upload_dao.latest.id == file_id


async def test_finished_uploads_count_toward_limit(rig: JointRig):
    """Test that when calculating the progress towards the size quota, completed uploads
    are also taken into account rather than only the in-progress uploads. Also check
    that we ignore files marked 'cancelled' or that never completed uploading.
    """
    controller = rig.controller
    # Box fits exactly 2 files
    box_id = await controller.create_file_upload_box(
        storage_alias="test", max_size=DECRYPTED_SIZE * 2
    )
    # Upload and complete file1 — now box.size == DECRYPTED_SIZE
    _, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="file1",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    await rig.refresh_box_stats()
    assert rig.file_upload_box_dao.latest.size == DECRYPTED_SIZE

    # file2 fits exactly (box.size + 0 init + DECRYPTED_SIZE == max_size)
    file_id2, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="file2",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # file3 would exceed: box.size (DECRYPTED_SIZE) + in_progress (DECRYPTED_SIZE) + new > max
    with pytest.raises(UploadControllerPort.BoxMaxSizeExceededError):
        await controller.initiate_file_upload(
            box_id=box_id,
            alias="file3",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )

    # Cancel file2. quota consumption stays at DECRYPTED_SIZE (only file1 counts now)
    await controller.remove_file_upload(
        box_id=box_id, file_id=file_id2, require_unlocked=True
    )
    await rig.refresh_box_stats()
    assert rig.file_upload_box_dao.latest.size == DECRYPTED_SIZE

    # Create an upload and mark it as failed to show failed uploads are also ignored.
    failed_file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="failed_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    failed_upload = await rig.file_upload_dao.get_by_id(failed_file_id)
    failed_upload.state = "failed"
    await rig.file_upload_dao.update(failed_upload)

    # file3 now fits: box.size (DECRYPTED_SIZE) + 0 in-progress + DECRYPTED_SIZE == max_size.
    # The cancelled file2 and the failed upload are both excluded from the calculation.
    file_id3, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="file3",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    assert rig.file_upload_dao.latest.id == file_id3


async def test_failed_interrogation_files_count_toward_limit(rig: JointRig):
    """Test that when calculating the progress towards the size quota, we still count
    files that failed interrogation.
    """
    controller = rig.controller

    # Box fits exactly 2 files
    box_id = await controller.create_file_upload_box(
        storage_alias="test", max_size=DECRYPTED_SIZE * 2
    )
    # Upload and complete file1 — now box.size == DECRYPTED_SIZE
    _, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="file1",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    await rig.refresh_box_stats()
    assert rig.file_upload_box_dao.latest.size == DECRYPTED_SIZE

    # add a second file that fills up the box to the byte and then fail it
    file_id2, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="file2",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    await _fail_interrogation(file_id=file_id2, rig=rig)

    # Try to add a new file. It should be rejected.
    with pytest.raises(UploadControllerPort.BoxMaxSizeExceededError):
        _, _ = await controller.initiate_file_upload(
            box_id=box_id,
            alias="file3",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )


async def test_concurrent_upload_cap(rig: JointRig):
    """Concurrent upload cap by trying to create a new FileUpload when the current
    file count is below the limit and at the limit.
    """
    limit = rig.config.max_concurrent_uploads_per_box
    box_id = await rig.controller.create_file_upload_box(
        storage_alias="test", max_size=TEST_MAX_BOX_SIZE
    )
    # Use all of our in-flight quota
    for i in range(limit):
        _ = await rig.controller.initiate_file_upload(
            box_id=box_id,
            alias=f"existing_{i}",
            decrypted_size=1,
            encrypted_size=1,
            part_size=PART_SIZE,
        )

    # Trigger the new error by trying to start another upload
    with pytest.raises(UploadControllerPort.TooManyOpenUploadsError):
        _ = await rig.controller.initiate_file_upload(
            box_id=box_id,
            alias="new_file",
            decrypted_size=1,
            encrypted_size=1,
            part_size=PART_SIZE,
        )

    # Now complete a file to free up a slot
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    # Test that we can now upload a file again
    _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="new_file",
        decrypted_size=1,
        encrypted_size=1,
        part_size=PART_SIZE,
    )

    # And finally check that crossing the limit once again triggers the error
    # Trigger the new error by trying to start another upload
    with pytest.raises(UploadControllerPort.TooManyOpenUploadsError):
        _ = await rig.controller.initiate_file_upload(
            box_id=box_id,
            alias="new_file",
            decrypted_size=1,
            encrypted_size=1,
            part_size=PART_SIZE,
        )


@pytest.mark.parametrize(
    "part_size, encrypted_size, expect_error",
    [
        (PART_SIZE, ENCRYPTED_SIZE, False),
        (0, ENCRYPTED_SIZE, True),
        (MIN_PART_SIZE - 1, ENCRYPTED_SIZE, True),
        (MAX_PART_SIZE + 1, ENCRYPTED_SIZE, True),
        (MIN_PART_SIZE, MIN_PART_SIZE * (MAX_PART_COUNT + 1), True),
    ],
    ids=["valid", "zero", "too_small", "too_large", "too_many_parts"],
)
async def test_part_size_validation(
    rig: JointRig,
    part_size: int,
    encrypted_size: int,
    expect_error: bool,
):
    """Test the part size validation with the happy path and the failure modes."""
    box_id = await rig.create_default_box()
    with (
        pytest.raises(UploadControllerPort.PartSizeError)
        if expect_error
        else nullcontext()
    ):
        _, _ = await rig.controller.initiate_file_upload(
            box_id=box_id,
            alias="test_file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=encrypted_size,
            part_size=part_size,
        )


def _make_file_internally_registered_event(
    file_upload: FileUpload,
) -> FileInternallyRegistered:
    """Create a FileInternallyRegistered event that matches the given FileUpload."""
    return FileInternallyRegistered(
        file_id=file_upload.id,
        archive_date=now_utc_ms_prec(),
        storage_alias=file_upload.storage_alias,
        bucket_id="permanent",
        secret_id=file_upload.secret_id,
        decrypted_size=file_upload.decrypted_size,
        encrypted_size=file_upload.encrypted_size,
        decrypted_sha256=file_upload.decrypted_sha256,
        encrypted_parts_md5=file_upload.encrypted_parts_md5,
        encrypted_parts_sha256=file_upload.encrypted_parts_sha256,
        part_size=file_upload.part_size,
    )


async def test_handle_internal_file_registration(rig: JointRig):
    """Test that process_internal_file_registration sets state to 'archived' and
    updates state_updated on a FileUpload that is in 'awaiting_archival' state.

    Then the method is re-run to test idempotence.
    """
    # Create the FileUpload and matching FileInternallyRegistered event, but don't
    #  insert the FileUpload just yet. First, check for error handling on absent FileUploads
    file_upload = make_file_upload(state="awaiting_archival")
    event = _make_file_internally_registered_event(file_upload)
    with pytest.raises(UploadControllerPort.FileUploadNotFound):
        await rig.controller.process_internal_file_registration(
            registration_metadata=event
        )

    # Now insert the FileUpload and run the event handling function
    await rig.file_upload_dao.insert(file_upload)

    await sleep(MIN_SLEEP)  # sleep so that timestamp comparisons are valid
    await rig.controller.process_internal_file_registration(registration_metadata=event)
    updated_file_upload = await rig.file_upload_dao.get_by_id(file_upload.id)
    assert updated_file_upload.state == "archived"
    assert updated_file_upload.state_updated > file_upload.state_updated

    # Now reprocess the event - should get no errors and timestamp should be unchanged
    await sleep(MIN_SLEEP)  # sleep so that timestamp comparisons are valid
    await rig.controller.process_internal_file_registration(registration_metadata=event)
    final_file_upload = await rig.file_upload_dao.get_by_id(file_upload.id)
    assert final_file_upload.state == "archived"
    assert final_file_upload.state_updated == updated_file_upload.state_updated


@pytest.mark.parametrize(
    "file_upload_state,bad_event_field,bad_event_value",
    [
        # Wrong states - FileUpload is not in 'awaiting_archival' or 'archived'
        ("init", None, None),
        ("inbox", None, None),
        ("interrogated", None, None),
        ("failed", None, None),
        ("failed_interrogation", None, None),
        ("cancelled", None, None),
        # Field mismatches - state is correct but event data doesn't match
        ("awaiting_archival", "decrypted_sha256", "wrong-sha256"),
        ("awaiting_archival", "encrypted_parts_md5", ["wrong-md5"]),
        ("awaiting_archival", "encrypted_parts_sha256", ["wrong-sha256"]),
        ("awaiting_archival", "storage_alias", "wrong-alias"),
        ("awaiting_archival", "secret_id", "wrong-secret"),
        ("awaiting_archival", "decrypted_size", DECRYPTED_SIZE + 1),
        ("awaiting_archival", "encrypted_size", ENCRYPTED_SIZE + 1),
    ],
)
async def test_handle_internal_file_registration_state_error(
    rig: JointRig,
    file_upload_state: FileUploadState,
    bad_event_field: str | None,
    bad_event_value,
):
    """Test that FileUploadStateError is raised when the FileUpload is in an unexpected
    state, or when any of the checked fields differ between the FileUpload and the event.
    """
    file_upload = make_file_upload(state="awaiting_archival")
    file_upload.state = file_upload_state
    await rig.file_upload_dao.insert(file_upload)

    event = _make_file_internally_registered_event(file_upload)
    if bad_event_field is not None:
        event = event.model_copy(update={bad_event_field: bad_event_value})

    with pytest.raises(UploadControllerPort.FileUploadStateError):
        await rig.controller.process_internal_file_registration(
            registration_metadata=event
        )


async def test_upload_activity_lifecycle(rig: JointRig):
    """Test that an UploadActivity entry is created when a FileUpload is initiated
    and deleted when the upload is completed.
    """
    assert not [x async for x in rig.upload_activity_dao.find_all(filter_={})]
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Verify that UploadActivity and FileUpload exist
    activity = await rig.upload_activity_dao.get_by_id(file_id)
    assert activity.file_id == file_id

    file_upload = rig.file_upload_dao.latest
    assert file_upload.id == file_id

    # Complete the upload
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    # UploadActivity entry should be gone
    with pytest.raises(ResourceNotFoundError):
        await rig.upload_activity_dao.get_by_id(file_id)


async def test_upload_activity_deleted_on_abort(rig: JointRig):
    """Test that the UploadActivity entry is deleted when a FileUpload is aborted."""
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Make sure the upload activity is there
    await rig.upload_activity_dao.get_by_id(file_id)

    # Remove the file upload
    await rig.controller.remove_file_upload(
        box_id=box_id, file_id=file_id, require_unlocked=True
    )

    # UploadActivity entry should be gone
    with pytest.raises(ResourceNotFoundError):
        await rig.upload_activity_dao.get_by_id(file_id)


async def test_cleanup_cancels_stale_file_upload(rig: JointRig):
    """Test that the cleanup job sets the FileUpload state to 'cancelled' when
    aborting a stale upload.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Backdate the activity entry so the upload appears stale (beyond the 72h TTL)
    stale_timestamp = now_utc_ms_prec() - timedelta(hours=73)
    await rig.upload_activity_dao.upsert(
        UploadActivity(file_id=file_id, last_activity=stale_timestamp)
    )

    # Run the cleanup job
    await rig.controller.cleanup_stale_uploads()

    # Verify the FileUpload state is set to "cancelled"
    file_upload = await rig.file_upload_dao.get_by_id(file_id)
    assert file_upload.state == "cancelled"

    # UploadActivity entry should be gone
    with pytest.raises(ResourceNotFoundError):
        await rig.upload_activity_dao.get_by_id(file_id)


async def test_cleanup_falls_back_to_initiated_when_no_activity(rig: JointRig):
    """Test that the cleanup job uses the FileUpload's initiated timestamp when no
    UploadActivity entry exists, and still cancels the upload if that timestamp is older
    than the cutoff allows.
    """
    file_upload = make_file_upload(state="init")
    file_upload.initiated = now_utc_ms_prec() - timedelta(hours=73)
    await rig.file_upload_dao.insert(file_upload)

    # No activity entry is created for this file
    assert not [x async for x in rig.upload_activity_dao.find_all(filter_={})]

    # Run the cleanup job and make sure the upload is still cancelled
    await rig.controller.cleanup_stale_uploads()
    refreshed = await rig.file_upload_dao.get_by_id(file_upload.id)
    assert refreshed.state == "cancelled"


async def test_cleanup_cancels_despite_s3_abort_failure(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that the cleanup job marks a stale upload as 'cancelled' even when the
    S3 abort call raises an error.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    stale_timestamp = now_utc_ms_prec() - timedelta(hours=73)
    await rig.upload_activity_dao.upsert(
        UploadActivity(file_id=file_id, last_activity=stale_timestamp)
    )

    # Patch the abort_multipart_upload() method on the S3Client so it raises an error
    file_upload = rig.file_upload_dao.latest

    async def failing_abort(**kwargs):
        raise rig.s3_client.S3UploadAbortError(
            s3_upload_id=file_upload.s3_upload_id,
            object_id=str(file_upload.object_id),
            bucket_id=file_upload.bucket_id,
        )

    monkeypatch.setattr(rig.s3_client, "abort_multipart_upload", failing_abort)

    # Run the cleanup job
    await rig.controller.cleanup_stale_uploads()

    # Make sure that the file upload is marked cancelled and activity entry removed
    file_upload = await rig.file_upload_dao.get_by_id(file_id)
    assert file_upload.state == "cancelled"
    with pytest.raises(ResourceNotFoundError):
        await rig.upload_activity_dao.get_by_id(file_id)


async def test_activity_refresh_prevents_stale_cancellation(rig: JointRig):
    """Test that requesting a part URL refreshes the activity timestamp, preventing
    the upload from being treated as stale in a subsequent cleanup run.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Backdate the activity so that it WOULD get cleaned up if nothing intervened
    stale_timestamp = now_utc_ms_prec() - timedelta(hours=73)
    await rig.upload_activity_dao.upsert(
        UploadActivity(file_id=file_id, last_activity=stale_timestamp)
    )

    # Refresh the activity timestamp
    await rig.controller.refresh_upload_activity(file_id=file_id)

    # Verify the activity timestamp has been updated
    activity = await rig.upload_activity_dao.get_by_id(file_id)
    assert activity.last_activity > stale_timestamp

    # Run the cleanup job
    await rig.controller.cleanup_stale_uploads()

    # Verify the upload has not been cancelled
    file_upload = await rig.file_upload_dao.get_by_id(file_id)
    assert file_upload.state == "init"


async def test_orphaned_abort_failure_does_not_stop_cleanup(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a failure aborting one orphaned S3 upload does not prevent the cleanup
    job from attempting to abort the remaining orphaned uploads.
    """
    # Any FileUpload will do, so that the empty-database safeguard does not trip
    await rig.controller.initiate_file_upload(
        box_id=await rig.create_default_box(),
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    bucket_id, object_storage = rig.object_storages.for_alias("test")

    # Create two orphaned S3 multipart uploads (no corresponding FileUpload records)
    await object_storage.init_multipart_upload(
        bucket_id=bucket_id, object_id=str(uuid4())
    )
    await object_storage.init_multipart_upload(
        bucket_id=bucket_id, object_id=str(uuid4())
    )

    call_count = 0

    async def always_failing_abort(**kwargs):
        nonlocal call_count
        call_count += 1
        raise rig.s3_client.S3UploadAbortError(
            s3_upload_id="some_id", object_id="some_object", bucket_id="some_bucket"
        )

    monkeypatch.setattr(rig.s3_client, "abort_multipart_upload", always_failing_abort)

    await rig.controller.cleanup_stale_uploads()

    # Both orphaned uploads were attempted despite the first failure
    assert call_count == 2


class SimulatedConnectionError(Exception):
    """Stand-in for the connection failures the S3 client raises.

    Those derive from `Exception` rather than from `ObjectStorageProtocolError`, so
    they pass straight through hexkit's error translation - which is precisely the
    case the cleanup job has to survive.
    """


@pytest.mark.parametrize(
    "connection_error",
    [
        SimulatedConnectionError(
            'Could not connect to the endpoint URL: "https://localhost:1"'
        ),
        SimulatedConnectionError(
            "SSL validation failed for https://localhost:1 certificate verify failed"
        ),
    ],
    ids=["endpoint_unreachable", "invalid_ssl"],
)
async def test_cleanup_skips_alias_when_s3_connection_fails(
    rig: JointRig,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    connection_error: Exception,
):
    """Test that a failed connection on the first S3 call skips the storage alias with
    a warning instead of crashing the cleanup job.
    """

    async def failing_list(**kwargs):
        raise connection_error

    orphan_cleanup_calls = 0

    async def counting_orphan_cleanup(**kwargs):
        nonlocal orphan_cleanup_calls
        orphan_cleanup_calls += 1

    monkeypatch.setattr(rig.s3_client, "list_all_multipart_uploads", failing_list)
    monkeypatch.setattr(rig.s3_client, "list_object_ids", counting_orphan_cleanup)
    monkeypatch.setattr(
        rig.s3_client, "delete_orphaned_objects", counting_orphan_cleanup
    )

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ucs.core.controller"):
        await rig.controller.cleanup_stale_uploads()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "Skipping stale upload cleanup for alias 'test'" in warnings[0].getMessage()

    # The alias was abandoned before any further S3 work was attempted
    assert orphan_cleanup_calls == 0


async def test_cleanup_continues_with_remaining_aliases(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that skipping an unreachable storage alias does not stop the cleanup job
    from processing the remaining configured aliases.
    """
    monkeypatch.setitem(
        rig.config.object_storages, "test2", rig.config.object_storages["test"]
    )

    async def failing_for_first_alias(*, storage_alias: str):
        if storage_alias == "test":
            raise SimulatedConnectionError(
                'Could not connect to the endpoint URL: "https://localhost:1"'
            )
        return {}

    cleaned_aliases: list[str] = []

    async def record_orphan_cleanup(
        *, storage_alias: str, object_ids: set[str], cutoff: UTCDatetime
    ):
        cleaned_aliases.append(storage_alias)

    monkeypatch.setattr(
        rig.s3_client, "list_all_multipart_uploads", failing_for_first_alias
    )
    monkeypatch.setattr(rig.s3_client, "delete_orphaned_objects", record_orphan_cleanup)

    await rig.controller.cleanup_stale_uploads()

    assert cleaned_aliases == ["test2"]


async def test_cleanup_skips_unknown_storage_alias(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """Test that a storage alias unknown to the S3 client is skipped rather than
    aborting cleanup for the remaining aliases.
    """
    monkeypatch.setitem(
        rig.config.object_storages, "test2", rig.config.object_storages["test"]
    )

    async def failing_for_first_alias(*, storage_alias: str):
        if storage_alias == "test":
            raise rig.s3_client.UnknownStorageAliasError(storage_alias=storage_alias)
        return {}

    cleaned_aliases: list[str] = []

    async def record_orphan_cleanup(
        *, storage_alias: str, object_ids: set[str], cutoff: UTCDatetime
    ):
        cleaned_aliases.append(storage_alias)

    monkeypatch.setattr(
        rig.s3_client, "list_all_multipart_uploads", failing_for_first_alias
    )
    monkeypatch.setattr(rig.s3_client, "delete_orphaned_objects", record_orphan_cleanup)

    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="ucs.core.controller"):
        await rig.controller.cleanup_stale_uploads()

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "Unknown storage alias 'test'" in errors[0].getMessage()
    assert cleaned_aliases == ["test2"]


async def test_cleanup_tolerates_orphaned_object_cleanup_failure(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """Test that a connection failure while removing orphaned objects is logged as a
    warning instead of crashing the cleanup job.

    This happens after the alias has already been reached successfully, so it is
    treated as potentially transient rather than as a reason to skip the alias.
    """

    async def failing_orphan_cleanup(**kwargs):
        raise SimulatedConnectionError(
            "SSL validation failed for https://localhost:1 certificate verify failed"
        )

    monkeypatch.setattr(
        rig.s3_client, "delete_orphaned_objects", failing_orphan_cleanup
    )

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ucs.core.controller"):
        await rig.controller.cleanup_stale_uploads()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert (
        "Could not clean up orphaned objects for alias 'test'"
        in warnings[0].getMessage()
    )


class OrphanCleanupSpy:
    """Records the calls the cleanup job makes to remove orphans."""

    def __init__(self) -> None:
        self.deleted_object_ids: list[set[str]] = []
        self.aborted_s3_upload_ids: list[str] = []

    async def delete_orphaned_objects(
        self, *, storage_alias: str, object_ids: set[str], cutoff: UTCDatetime
    ) -> None:
        """Record the object IDs passed for deletion."""
        self.deleted_object_ids.append(object_ids)

    async def abort_multipart_upload(
        self, *, storage_alias: str, object_id: str, s3_upload_id: str, **kwargs
    ) -> bool:
        """Record the S3 upload ID passed for abortion."""
        self.aborted_s3_upload_ids.append(s3_upload_id)
        return True


@pytest.fixture()
def orphan_spy(rig: JointRig, monkeypatch: pytest.MonkeyPatch) -> OrphanCleanupSpy:
    """Replace the S3 client's orphan removal methods with a spy."""
    spy = OrphanCleanupSpy()
    monkeypatch.setattr(
        rig.s3_client, "delete_orphaned_objects", spy.delete_orphaned_objects
    )
    monkeypatch.setattr(
        rig.s3_client, "abort_multipart_upload", spy.abort_multipart_upload
    )
    return spy


def list_objects_returning(object_ids: set[str]):
    """Return a stand-in for `S3Client.list_object_ids` that lists `object_ids`."""

    async def list_object_ids(*, storage_alias: str) -> set[str]:
        return object_ids

    return list_object_ids


async def init_orphaned_s3_upload(rig: JointRig) -> str:
    """Start a multipart upload in the inbox bucket that has no FileUpload."""
    bucket_id, object_storage = rig.object_storages.for_alias("test")
    return await object_storage.init_multipart_upload(
        bucket_id=bucket_id, object_id=str(uuid4())
    )


async def test_cleanup_safeguard_blocks_orphans_when_db_empty(
    rig: JointRig,
    orphan_spy: OrphanCleanupSpy,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """Test that an empty FileUpload collection blocks all orphan removal.

    This is the case of a second deployment that shares the inbox bucket but not the
    database, where every object in the bucket looks orphaned.
    """
    await init_orphaned_s3_upload(rig)
    monkeypatch.setattr(
        rig.s3_client, "list_object_ids", list_objects_returning({str(uuid4())})
    )

    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="ucs.core.controller"):
        await rig.controller.cleanup_stale_uploads()

    assert orphan_spy.deleted_object_ids == []
    assert orphan_spy.aborted_s3_upload_ids == []
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "the FileUpload collection is empty" in errors[0].getMessage()


async def test_cleanup_without_orphans_logs_no_error_when_db_empty(
    rig: JointRig, orphan_spy: OrphanCleanupSpy, caplog: pytest.LogCaptureFixture
):
    """Test that a fresh deployment with an empty DB and an empty bucket does not
    trip the empty-database safeguard.
    """
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="ucs.core.controller"):
        await rig.controller.cleanup_stale_uploads()

    assert [r for r in caplog.records if r.levelno == logging.ERROR] == []
    assert orphan_spy.deleted_object_ids == [set()]


@pytest.mark.parametrize("ignore_safeguards", [False, True])
async def test_cleanup_safeguard_limits_orphaned_objects(
    rig: JointRig,
    orphan_spy: OrphanCleanupSpy,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    ignore_safeguards: bool,
):
    """Test that more orphaned objects than `max_orphaned_objects` blocks both their
    deletion and the abortion of orphaned multipart uploads, unless the safeguards
    are ignored.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    known_object_id = str((await rig.file_upload_dao.get_by_id(file_id)).object_id)
    orphaned_s3_upload_id = await init_orphaned_s3_upload(rig)
    orphaned_object_ids = {str(uuid4()) for _ in range(3)}
    monkeypatch.setattr(
        rig.controller,
        "_config",
        rig.config.model_copy(update={"max_orphaned_objects": 2}),
    )
    monkeypatch.setattr(
        rig.s3_client,
        "list_object_ids",
        list_objects_returning({known_object_id, *orphaned_object_ids}),
    )

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ucs.core.controller"):
        await rig.controller.cleanup_stale_uploads(ignore_safeguards=ignore_safeguards)

    expected_level = logging.WARNING if ignore_safeguards else logging.ERROR
    records = [r for r in caplog.records if r.levelno == expected_level]
    assert len(records) == 1
    assert "3 orphaned objects exceed the limit of 2" in records[0].getMessage()
    if ignore_safeguards:
        assert orphan_spy.deleted_object_ids == [orphaned_object_ids]
        assert orphan_spy.aborted_s3_upload_ids == [orphaned_s3_upload_id]
    else:
        assert orphan_spy.deleted_object_ids == []
        assert orphan_spy.aborted_s3_upload_ids == []


@pytest.mark.parametrize("ignore_safeguards", [False, True])
async def test_cleanup_safeguard_blocks_s3_upload_abort_when_listing_fails(
    rig: JointRig,
    orphan_spy: OrphanCleanupSpy,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    ignore_safeguards: bool,
):
    """Test that orphaned multipart uploads are not aborted if the objects in the
    bucket can't be listed, unless the safeguards are ignored.

    Without the object list, the orphaned object count can't be checked against
    `max_orphaned_objects`.
    """
    box_id = await rig.create_default_box()
    await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    orphaned_s3_upload_id = await init_orphaned_s3_upload(rig)

    async def failing_listing(*, storage_alias: str) -> set[str]:
        raise SimulatedConnectionError("Connection reset while listing objects")

    monkeypatch.setattr(rig.s3_client, "list_object_ids", failing_listing)

    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="ucs.core.controller"):
        await rig.controller.cleanup_stale_uploads(ignore_safeguards=ignore_safeguards)

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    if ignore_safeguards:
        assert orphan_spy.aborted_s3_upload_ids == [orphaned_s3_upload_id]
        assert errors == []
    else:
        assert orphan_spy.aborted_s3_upload_ids == []
        assert len(errors) == 1
        assert "the objects in the bucket could not be listed" in errors[0].getMessage()


async def test_cleanup_lists_s3_before_reading_db(
    rig: JointRig, orphan_spy: OrphanCleanupSpy, monkeypatch: pytest.MonkeyPatch
):
    """Test that an upload whose FileUpload is created while the bucket is being
    listed is not treated as orphaned.

    The bucket must be listed before the database is read, so that every listed
    object already has its FileUpload when the known IDs are collected.
    """
    box_id = await rig.create_default_box()

    async def list_while_upload_starts(*, storage_alias: str) -> set[str]:
        file_id, _ = await rig.controller.initiate_file_upload(
            box_id=box_id,
            alias="test-file",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )
        file_upload = await rig.file_upload_dao.get_by_id(file_id)
        return {str(file_upload.object_id)}

    monkeypatch.setattr(rig.s3_client, "list_object_ids", list_while_upload_starts)

    await rig.controller.cleanup_stale_uploads()

    assert orphan_spy.deleted_object_ids == [set()]


async def test_cleanup_keeps_s3_upload_that_completes_during_listing(
    rig: JointRig, orphan_spy: OrphanCleanupSpy, monkeypatch: pytest.MonkeyPatch
):
    """Test that a multipart upload whose FileUpload moves to 'inbox' after the
    multipart uploads were listed is not aborted as orphaned.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    async def list_while_upload_completes(*, storage_alias: str) -> set[str]:
        file_upload = await rig.file_upload_dao.get_by_id(file_id)
        file_upload.state = "inbox"
        await rig.file_upload_dao.update(file_upload)
        return {str(file_upload.object_id)}

    monkeypatch.setattr(rig.s3_client, "list_object_ids", list_while_upload_completes)

    await rig.controller.cleanup_stale_uploads()

    assert orphan_spy.aborted_s3_upload_ids == []


async def test_refresh_activity_warns_and_recreates_when_missing(rig: JointRig):
    """Test that _refresh_upload_activity logs a warning and recreates the entry
    when the activity record is unexpectedly absent during a part URL request.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test-file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Manually delete the upload activity entry
    await rig.upload_activity_dao.delete(file_id)

    # Manually fetch a presigned part upload URL, which should recreate the entry
    await rig.controller.refresh_upload_activity(file_id=file_id)
    await sleep(0)  # yield to let the background task run

    # Verify the entry now exists again
    activity = await rig.upload_activity_dao.get_by_id(file_id)
    assert activity.file_id == file_id


async def test_initiate_file_upload_marks_failed_on_insert_kafka_error(
    rig: JointRig,
    caplog: pytest.LogCaptureFixture,
):
    """If a Kafka publishing error occurs during the FileUpload insert (or some other
    kind of equivalent error), the FileUpload must be marked "failed" so that a
    subsequent retry can replace it.

    The test `test_initiate_upload_after_failed()` covers the process of starting a new
    upload for the same essential file after a FileUpload is "failed".
    """
    box_id = await rig.create_default_box()

    # Simulate the outbox publisher scenario: MongoDB write succeeds (we call the real
    # insert), then Kafka raises an error (the reason doesn't matter)
    original_insert = rig.file_upload_dao.insert
    original_upsert = rig.file_upload_dao.upsert

    async def insert_then_fail(dto):
        await original_insert(dto)
        raise RuntimeError("First Error")

    async def upsert_then_fail(dto):
        await original_upsert(dto)
        raise RuntimeError("Follow-up Error")

    rig.file_upload_dao.insert = insert_then_fail
    rig.file_upload_dao.upsert = upsert_then_fail

    with caplog.at_level(logging.INFO, logger="ucs.core.controller"):
        with pytest.raises(RuntimeError, match="First Error"):
            await rig.controller.initiate_file_upload(
                box_id=box_id,
                alias="test-file",
                decrypted_size=DECRYPTED_SIZE,
                encrypted_size=ENCRYPTED_SIZE,
                part_size=PART_SIZE,
            )

    controller_logs = [r for r in caplog.records if r.name == "ucs.core.controller"]
    error_logs = [r for r in controller_logs if r.levelno == logging.ERROR]
    warning_logs = [r for r in controller_logs if r.levelno == logging.WARNING]
    info_logs = [r for r in controller_logs if r.levelno == logging.INFO]

    assert len(error_logs) == 1
    assert (
        "Encountered an error while inserting FileUpload" in error_logs[0].getMessage()
    )

    assert len(warning_logs) == 1
    assert "While marking FileUpload" in warning_logs[0].getMessage()

    assert len(info_logs) == 1
    assert "as 'failed' due to error during initiation" in info_logs[0].getMessage()

    # The FileUpload was written to the DB but must now be marked 'failed'
    assert len(rig.file_upload_dao.resources) == 1
    stuck_upload = rig.file_upload_dao.latest
    assert stuck_upload.state == "failed"
    assert stuck_upload.failure_reason == "Internal error during upload initiation"

    # Just double check that no UploadActivity was inserted
    assert not [x async for x in rig.upload_activity_dao.find_all(filter_={})]


@pytest.mark.parametrize("box_state", ["open", "locked"])
async def test_remove_file_upload_box_open_and_locked(rig: JointRig, box_state: str):
    """Test that a box in 'open' or 'locked' state can be successfully deleted."""
    box_id = await rig.create_default_box()
    if box_state == "locked":
        await rig.controller.lock_file_upload_box(box_id=box_id, version=0)

    await rig.controller.remove_file_upload_box(box_id=box_id)

    assert not rig.file_upload_box_dao.resources


async def test_remove_file_upload_box_version_check(rig: JointRig):
    """Test that supplying an outdated version raises BoxVersionError and leaves the
    box intact, while supplying the current version allows deletion.
    """
    box_id = await rig.create_default_box()

    with pytest.raises(UploadControllerPort.BoxVersionError) as exc_info:
        await rig.controller.remove_file_upload_box(box_id=box_id, version=99)

    assert str(box_id) in str(exc_info.value)
    assert rig.file_upload_box_dao.resources

    await rig.controller.remove_file_upload_box(box_id=box_id, version=0)
    assert not rig.file_upload_box_dao.resources


async def test_remove_file_upload_box_when_archived(rig: JointRig):
    """Test that BoxStateError is raised when attempting to delete an archived box."""
    box_id = await rig.create_default_box()
    box = await rig.file_upload_box_dao.get_by_id(box_id)
    box.state = "archived"
    await rig.file_upload_box_dao.update(box)

    with pytest.raises(UploadControllerPort.BoxStateError) as exc_info:
        await rig.controller.remove_file_upload_box(box_id=box_id)

    assert str(box_id) in str(exc_info.value)
    assert rig.file_upload_box_dao.resources


async def test_remove_file_upload_box_not_found(rig: JointRig):
    """Test that BoxNotFoundError is raised for a non-existent box ID."""
    non_existent_box_id = uuid4()

    with pytest.raises(UploadControllerPort.BoxNotFoundError) as exc_info:
        await rig.controller.remove_file_upload_box(box_id=non_existent_box_id)

    assert str(non_existent_box_id) in str(exc_info.value)


@pytest.mark.parametrize("bad_state", ["awaiting_archival", "archived"])
async def test_remove_file_upload_box_with_invalid_file_state(
    rig: JointRig, bad_state: FileUploadState
):
    """Test that FileUploadStateError is raised when a FileUpload is in 'awaiting_archival'
    or 'archived' state, which indicates a data inconsistency.
    """
    box_id = await rig.create_default_box()
    file_upload = make_file_upload(state=bad_state)
    file_upload.box_id = box_id
    await rig.file_upload_dao.insert(file_upload)

    with pytest.raises(UploadControllerPort.FileUploadStateError) as exc_info:
        await rig.controller.remove_file_upload_box(box_id=box_id)

    assert str(file_upload.id) in str(exc_info.value)
    assert rig.file_upload_box_dao.resources


async def test_remove_file_upload_box_success(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that removing a box correctly handles each FileUpload state:
    - 'init': S3 multipart upload is aborted
    - 'inbox', 'failed_interrogation': S3 object is deleted
    - 'interrogated', 'failed', 'cancelled': no S3 action

    The box and all its FileUploads are hard-deleted from the DB and the activity
    entry for the init file is removed as well.
    """
    box_id = await rig.create_default_box()
    storage_alias = next(iter(rig.config.object_storages))

    s3_calls: list[str] = []

    async def spy_delete_inbox_file(**kwargs):
        s3_calls.append("delete_inbox_file")

    async def spy_abort_multipart_upload(**kwargs):
        s3_calls.append("abort_multipart_upload")

    monkeypatch.setattr(rig.s3_client, "delete_inbox_file", spy_delete_inbox_file)
    monkeypatch.setattr(
        rig.s3_client, "abort_multipart_upload", spy_abort_multipart_upload
    )

    file_uploads_by_state: dict[str, FileUpload] = {}
    for state in [
        "init",
        "inbox",
        "interrogated",
        "failed",
        "failed_interrogation",
        "cancelled",
    ]:
        file_upload = make_file_upload(state=state, storage_alias=storage_alias)
        file_upload.box_id = box_id
        await rig.file_upload_dao.insert(file_upload)
        file_uploads_by_state[state] = file_upload

    init_file = file_uploads_by_state["init"]
    await rig.upload_activity_dao.upsert(
        UploadActivity(file_id=init_file.id, last_activity=now_utc_ms_prec())
    )

    # Call the box deletion method
    await rig.controller.remove_file_upload_box(box_id=box_id)

    # Verify the box is gone
    assert not rig.file_upload_box_dao.resources

    # Should have two file deletions due to 'inbox'/'failed interrogation'
    #  and one upload abort due to 'init'
    assert s3_calls.count("abort_multipart_upload") == 1
    assert s3_calls.count("delete_inbox_file") == 2

    # Verify that all FileUploads were hard-deleted regardless of state
    assert not rig.file_upload_dao.resources

    # Make sure the upload activity associated with the 'init' file is deleted
    with pytest.raises(ResourceNotFoundError):
        await rig.upload_activity_dao.get_by_id(init_file.id)


async def test_remove_file_upload_box_s3_abort_error(rig: JointRig):
    """Make sure an UploadAbortError is raised and the box is NOT deleted when S3 fails
    to abort a multipart upload for an 'init'-state file. The box is left locked
    because deletion locks open boxes before sweeping their uploads.
    """
    box_id = await rig.create_default_box()

    # Make an upload, we don't care about the file ID or upload ID
    _, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Hardwire the object storage to raise an error when we try to abort the upload
    storage = rig.object_storages.for_alias("test")[1]

    async def do_error(*args, **kwargs):
        raise ObjectStorageProtocol.MultiPartUploadAbortError("", "", "")

    storage.abort_multipart_upload = do_error

    # Call the box deletion method
    with pytest.raises(UploadControllerPort.UploadAbortError):
        await rig.controller.remove_file_upload_box(box_id=box_id)

    # Verify that the box is still there and still locked
    assert rig.file_upload_box_dao.resources
    surviving_box = await rig.file_upload_box_dao.get_by_id(box_id)
    assert surviving_box.state == "locked"


async def _upload_and_fail(rig: JointRig, alias: str, failure_reason: str):
    """Complete an upload, then simulate an interrogation failure."""
    controller = rig.controller
    box_id = await rig.create_default_box()
    file_id, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias=alias,
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    await controller.process_interrogation_failure(
        report=InterrogationFailure(
            file_id=file_id,
            storage_alias=rig.file_upload_dao.latest.storage_alias,
            interrogated_at=now_utc_ms_prec(),
            reason=failure_reason,
        )
    )
    return box_id, file_id, rig.file_upload_dao.latest


async def test_requeue_file_success(rig: JointRig):
    """Test that a single file can be requeued.

    Verify that `state` is set to `"inbox"`, `state_updated` is updated, and
    `failure_reason` is unset, while all other fields are unchanged.
    Also verify that UCS correctly processes a subsequent InterrogationSuccess
    event from FIS.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao
    bucket_id, object_storage = rig.object_storages.for_alias("test")

    # Requeue a failed_interrogation file and verify the resulting field changes
    box_id, file_id, failed_file_upload = await _upload_and_fail(
        rig, "test_file", "Checksum mismatch reported by FIS"
    )
    await sleep(MIN_SLEEP)
    await controller.requeue_single_file_upload(box_id=box_id, file_id=file_id)

    requeued = await file_upload_dao.get_by_id(file_id)
    assert requeued.state == "inbox"
    assert requeued.failure_reason == ""
    assert requeued.state_updated > failed_file_upload.state_updated

    # Verify that the other fields are unchanged
    excluded = {"state", "failure_reason", "state_updated"}
    assert requeued.model_dump(exclude=excluded) == failed_file_upload.model_dump(
        exclude=excluded
    )

    # Verify that the inbox object itself is untouched by the requeue
    assert await object_storage.does_object_exist(
        bucket_id=bucket_id, object_id=str(requeued.object_id)
    )

    # Verify that the subsequent InterrogationSuccess report is processed normally
    await sleep(MIN_SLEEP)
    success_report = InterrogationSuccess(
        file_id=file_id,
        secret_id="test-secret-789",
        storage_alias="test",
        bucket_id="interrogation",
        object_id=uuid4(),
        interrogated_at=now_utc_ms_prec(),
        encrypted_parts_md5=["aaa111"],
        encrypted_parts_sha256=["bbb222"],
        encrypted_size=requeued.encrypted_size,
    )
    await controller.process_interrogation_success(report=success_report)
    after_success = await file_upload_dao.get_by_id(file_id)
    assert after_success.state == "interrogated"
    assert after_success.secret_id == "test-secret-789"
    assert after_success.bucket_id == "interrogation"
    assert not await object_storage.does_object_exist(
        bucket_id=bucket_id, object_id=str(requeued.object_id)
    )


async def test_requeue_file_ignores_stale_interrogation_failure(rig: JointRig):
    """Test that after a file is requeued, a replayed InterrogationFailure
    event from before the requeue is ignored, while a genuinely new
    InterrogationFailure report is still processed normally.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao
    bucket_id, object_storage = rig.object_storages.for_alias("test")
    original_failure_reason = "Checksum mismatch reported by FIS"

    box_id, file_id, _ = await _upload_and_fail(
        rig, "test_file", original_failure_reason
    )
    stale_report = InterrogationFailure(
        file_id=file_id,
        storage_alias="test",
        interrogated_at=now_utc_ms_prec(),
        reason=original_failure_reason,
    )

    await sleep(MIN_SLEEP)
    await controller.requeue_single_file_upload(box_id=box_id, file_id=file_id)
    requeued = await file_upload_dao.get_by_id(file_id)

    # Verify that a replayed InterrogationFailure event is ignored
    await controller.process_interrogation_failure(report=stale_report)
    after_stale_replay = await file_upload_dao.get_by_id(file_id)
    assert after_stale_replay.state == "inbox"
    assert after_stale_replay.failure_reason == ""
    assert await object_storage.does_object_exist(
        bucket_id=bucket_id, object_id=str(requeued.object_id)
    )

    # Verify that a genuinely new InterrogationFailure event is still processed normally
    await sleep(MIN_SLEEP)
    new_failure_report = InterrogationFailure(
        file_id=file_id,
        storage_alias="test",
        interrogated_at=now_utc_ms_prec(),
        reason="Genuinely new failure",
    )
    await controller.process_interrogation_failure(report=new_failure_report)
    after_new_failure = await file_upload_dao.get_by_id(file_id)
    assert after_new_failure.state == "failed_interrogation"
    assert after_new_failure.failure_reason == "Genuinely new failure"

    # The object stays in the inbox so the file can be requeued again
    assert await object_storage.does_object_exist(
        bucket_id=bucket_id, object_id=str(requeued.object_id)
    )


async def test_requeue_file_box_not_found(rig: JointRig):
    """Test that `requeue_single_file_upload()` raises BoxNotFoundError when
    the box doesn't exist.
    """
    with pytest.raises(UploadControllerPort.BoxNotFoundError):
        await rig.controller.requeue_single_file_upload(box_id=uuid4(), file_id=uuid4())


async def test_requeue_file_box_already_archived(rig: JointRig):
    """Test that `requeue_single_file_upload()` raises BoxStateError if the
    box is already archived.
    """
    box_id = await rig.create_default_box()
    box = await rig.file_upload_box_dao.get_by_id(box_id)
    box.state = "archived"
    await rig.file_upload_box_dao.update(box)

    with pytest.raises(UploadControllerPort.BoxStateError):
        await rig.controller.requeue_single_file_upload(box_id=box_id, file_id=uuid4())


@pytest.mark.parametrize(
    "state",
    ["init", "inbox", "cancelled", "interrogated", "awaiting_archival", "archived"],
)
async def test_requeue_file_if_file_not_failed(rig: JointRig, state: FileUploadState):
    """Test that `requeue_single_file_upload()` raises a FileUploadStateError if
    the FileUpload is not in the `"failed_interrogation"` state.
    """
    box_id = await rig.create_default_box()
    file_id = uuid4()

    file_upload = make_file_upload(file_id=file_id, state=state)
    file_upload.box_id = box_id
    await rig.file_upload_dao.insert(file_upload)

    with pytest.raises(UploadControllerPort.FileUploadStateError):
        await rig.controller.requeue_single_file_upload(box_id=box_id, file_id=file_id)


async def test_requeue_file_if_file_not_found(rig: JointRig):
    """Test that `requeue_single_file_upload()` raises FileUploadNotFound if the
    FileUpload doesn't exist.
    """
    box_id = await rig.create_default_box()

    with pytest.raises(UploadControllerPort.FileUploadNotFound):
        await rig.controller.requeue_single_file_upload(box_id=box_id, file_id=uuid4())


async def test_cross_box_requeue(rig: JointRig):
    """Test that requeuing a FileUpload through a box it doesn't belong to raises
    FileUploadNotFound and leaves the FileUpload untouched.
    """
    # Fail a FileUpload's interrogation in one box and create a second box
    _, file_id, _ = await _upload_and_fail(
        rig, "test_file", "Checksum mismatch reported by FIS"
    )
    other_box_id = await rig.create_default_box()

    # Try to requeue the FileUpload through the other box
    with pytest.raises(UploadControllerPort.FileUploadNotFound):
        await rig.controller.requeue_single_file_upload(
            box_id=other_box_id, file_id=file_id
        )

    # Verify the FileUpload was not requeued
    file_upload = await rig.file_upload_dao.get_by_id(file_id)
    assert file_upload.state == "failed_interrogation"


async def test_requeue_file_never_reached_inbox(rig: JointRig):
    """Test that `requeue_single_file_upload()` raises FileUploadStateError if the
    file in question never successfully finished uploading to the inbox.

    Note that in this case, error during upload init and error at completion
    time are indistinguishable.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    # Mark the file as failed without completing the upload
    file_upload = await rig.file_upload_dao.get_by_id(file_id)
    file_upload.state = "failed"
    await rig.file_upload_dao.update(file_upload)

    # Make sure we get a FileUploadStateError
    with pytest.raises(UploadControllerPort.FileUploadStateError):
        await rig.controller.requeue_single_file_upload(box_id=box_id, file_id=file_id)


async def _setup_box_for_requeue_box_success(rig: JointRig):
    """Build a box with 10 uploads across 5 states, for test_requeue_box_success.

    2 'init', 2 'interrogated', 2 'failed' but not uploaded, 2 'failed_interrogation'
    that already had their S3 objects deleted, and 2 'failed_interrogation' that
    still have their data in S3.

    Returns (box_id, present_ids, deleted_ids, never_reached_inbox_ids,
    pre_snapshots), where pre_snapshots maps each present-category file_id to its
    FileUpload snapshot from just before the requeue.
    """
    controller = rig.controller
    file_upload_dao = rig.file_upload_dao
    _, object_storage = rig.object_storages.for_alias("test")
    box_id = await rig.create_default_box()

    # The rig's default get_object_metadata mock always succeeds, regardless of
    # whether the object actually exists (it exists only to fake the ETag/size).
    # Wrap it so a genuinely deleted object still raises ObjectNotFoundError,
    # which is required to distinguish the 'deleted' and 'present' categories below.
    original_get_object_metadata = object_storage.get_object_metadata

    async def _get_object_metadata_respecting_deletion(
        *, bucket_id: str, object_id: str
    ):
        if not await object_storage.does_object_exist(
            bucket_id=bucket_id, object_id=object_id
        ):
            raise ObjectStorageProtocol.ObjectNotFoundError(
                bucket_id=bucket_id, object_id=object_id
            )
        return await original_get_object_metadata(
            bucket_id=bucket_id, object_id=object_id
        )

    object_storage.get_object_metadata = _get_object_metadata_respecting_deletion

    async def _upload(alias: str):
        """Initiate and complete an upload, landing the file in 'inbox'."""
        file_id, _ = await controller.initiate_file_upload(
            box_id=box_id,
            alias=alias,
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )
        await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
        return file_id

    # 2 'init' uploads
    for i in range(2):
        await controller.initiate_file_upload(
            box_id=box_id,
            alias=f"init_{i}",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )

    # 2 'interrogated' uploads
    for i in range(2):
        file_id = await _upload(f"interrogated_{i}")
        success_report = InterrogationSuccess(
            file_id=file_id,
            secret_id=f"secret_{i}",
            storage_alias="test",
            bucket_id="interrogation",
            object_id=uuid4(),
            interrogated_at=now_utc_ms_prec(),
            encrypted_parts_md5=["aaa111"],
            encrypted_parts_sha256=["bbb222"],
            encrypted_size=ENCRYPTED_SIZE,
        )
        await controller.process_interrogation_success(report=success_report)

    # 2 'failed' uploads that never reached the inbox
    never_reached_inbox_ids: list = []
    for i in range(2):
        file_id, _ = await controller.initiate_file_upload(
            box_id=box_id,
            alias=f"never_reached_inbox_{i}",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )
        file_upload = await file_upload_dao.get_by_id(file_id)
        file_upload.state = "failed"
        await file_upload_dao.update(file_upload)
        never_reached_inbox_ids.append(file_id)

    # 2 'failed_interrogation' uploads whose inbox object is unexpectedly missing.
    #  Interrogation failures don't delete the object, so we do this manually
    deleted_ids: list = []
    for i in range(2):
        file_id = await _upload(f"deleted_{i}")
        failed_upload = await _fail_interrogation(file_id=file_id, rig=rig)
        await object_storage.delete_object(
            bucket_id=failed_upload.bucket_id, object_id=str(failed_upload.object_id)
        )
        deleted_ids.append(file_id)

    # 2 'failed_interrogation' uploads that still have their data in S3
    present_ids: list = []
    pre_snapshots: dict = {}
    for i in range(2):
        file_id = await _upload(f"present_{i}")
        present_ids.append(file_id)
        pre_snapshots[file_id] = await _fail_interrogation(file_id=file_id, rig=rig)

    return box_id, present_ids, deleted_ids, never_reached_inbox_ids, pre_snapshots


async def test_requeue_box_success(rig: JointRig):
    """Test that `requeue_all_box_uploads()` requeues all files in a
    box that failed interrogation.

    Use a box with 10 uploads: 2 'init', 2 'interrogated', 2 'failed' but
    not uploaded, 2 'failed_interrogation' that already had their S3
    objects deleted, and 2 'failed_interrogation' that still have their
    data in S3.

    Verify that the single-file criteria hold for multiple files, where
    the relevant fields are updated and the others unchanged.

    Verify that the return value is an instance of BoxRequeueResult, and
    that the `requeued` list contains only the file IDs of the 2 requeued files,
    while the `skipped` list contains only the file IDs of the 2 'failed_interrogation'
    files whose inbox object is missing.
    """
    (
        box_id,
        present_ids,
        deleted_ids,
        never_reached_inbox_ids,
        pre_snapshots,
    ) = await _setup_box_for_requeue_box_success(rig)
    file_upload_dao = rig.file_upload_dao
    bucket_id, object_storage = rig.object_storages.for_alias("test")

    await sleep(MIN_SLEEP)
    result = await rig.controller.requeue_all_box_uploads(box_id=box_id)

    assert isinstance(result, BoxRequeueResult)
    assert set(result.requeued) == set(present_ids)
    assert set(result.skipped) == set(deleted_ids)

    # Verify that the single-file requeue criteria hold for each requeued file
    excluded = {"state", "failure_reason", "state_updated"}
    for file_id in present_ids:
        requeued_upload = await file_upload_dao.get_by_id(file_id)
        before = pre_snapshots[file_id]
        assert requeued_upload.state == "inbox"
        assert requeued_upload.failure_reason == ""
        assert requeued_upload.state_updated > before.state_updated
        assert requeued_upload.model_dump(exclude=excluded) == before.model_dump(
            exclude=excluded
        )
        assert await object_storage.does_object_exist(
            bucket_id=bucket_id, object_id=str(requeued_upload.object_id)
        )

    # The skipped files should be untouched, and still 'failed_interrogation'
    for file_id in deleted_ids:
        skipped_upload = await file_upload_dao.get_by_id(file_id)
        assert skipped_upload.state == "failed_interrogation"

    # The other files (init, interrogated, never-reached-inbox) are untouched
    for file_id in never_reached_inbox_ids:
        untouched = await file_upload_dao.get_by_id(file_id)
        assert untouched.state == "failed"
        assert untouched.id not in result.requeued
        assert untouched.id not in result.skipped


async def test_requeue_box_only_touches_the_requested_box(rig: JointRig):
    """Test that `requeue_all_box_uploads()` only requeues files belonging to the
    box it was called for, and leaves failed files in other boxes alone.
    """
    target_box_id, target_file_id, _ = await _upload_and_fail(
        rig, "target_file", "Checksum mismatch reported by FIS"
    )
    other_box_id, other_file_id, other_before = await _upload_and_fail(
        rig, "other_file", "Checksum mismatch reported by FIS"
    )
    assert target_box_id != other_box_id

    await sleep(MIN_SLEEP)
    result = await rig.controller.requeue_all_box_uploads(box_id=target_box_id)

    assert result.requeued == [target_file_id]
    assert result.skipped == []

    # The failed file in the other box must be untouched
    other_after = await rig.file_upload_dao.get_by_id(other_file_id)
    assert other_after.state == "failed_interrogation"
    assert other_after.model_dump() == other_before.model_dump()


async def test_requeue_box_empty(rig: JointRig):
    """Test that when a box is empty, a BoxRequeueResult is still
    returned with both `requeued` and `skipped` empty.
    """
    box_id = await rig.create_default_box()

    result = await rig.controller.requeue_all_box_uploads(box_id=box_id)

    assert isinstance(result, BoxRequeueResult)
    assert result.requeued == []
    assert result.skipped == []


async def test_requeue_box_if_box_not_found(rig: JointRig):
    """Test that `requeue_all_box_uploads()` raises a BoxNotFoundError if
    the box doesn't exist.
    """
    with pytest.raises(UploadControllerPort.BoxNotFoundError):
        await rig.controller.requeue_all_box_uploads(box_id=uuid4())


async def test_requeue_box_when_archived(rig: JointRig):
    """Test that `requeue_all_box_uploads()` raises a BoxStateError if
    the box is already set to 'archived'.
    """
    box_id = await rig.create_default_box()
    box = await rig.file_upload_box_dao.get_by_id(box_id)
    box.state = "archived"
    await rig.file_upload_box_dao.update(box)

    with pytest.raises(UploadControllerPort.BoxStateError):
        await rig.controller.requeue_all_box_uploads(box_id=box_id)


def _requeue_between_check_and_write(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch, file_id: UUID4, s3_operation: str
) -> None:
    """Test that the `precondition` check protects against a race condition
    from a competing requeue request.
    """
    original = getattr(rig.s3_client, s3_operation)

    async def requeue_first(**kwargs):
        stored = await rig.file_upload_dao.get_by_id(file_id)
        stored.state = "inbox"
        stored.state_updated = now_utc_ms_prec()
        stored.failure_reason = ""
        await rig.file_upload_dao.update(stored)
        return await original(**kwargs)

    monkeypatch.setattr(rig.s3_client, s3_operation, requeue_first)


async def test_requeue_file_loses_race_to_another_requeue(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a requeue whose file left 'failed_interrogation' after the state check
    raises a FileUploadStateError instead of overwriting the competing write.
    """
    box_id, file_id, _ = await _upload_and_fail(rig, "test_file", "Checksum mismatch")
    await sleep(MIN_SLEEP)
    _requeue_between_check_and_write(
        rig, monkeypatch, file_id, s3_operation="get_object_metadata"
    )

    with pytest.raises(UploadControllerPort.FileUploadStateError):
        await rig.controller.requeue_single_file_upload(box_id=box_id, file_id=file_id)

    # The competing requeue's write is the one that stands
    after = await rig.file_upload_dao.get_by_id(file_id)
    assert after.state == "inbox"
    assert (
        after.state_updated == rig.file_upload_dao.resources[file_id]["state_updated"]
    )


async def test_requeue_box_skips_file_that_loses_the_race(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a box-wide requeue reports a file that left 'failed_interrogation'
    mid-run as skipped rather than failing the whole run.
    """
    box_id, file_id, _ = await _upload_and_fail(rig, "test_file", "Checksum mismatch")
    await sleep(MIN_SLEEP)
    _requeue_between_check_and_write(
        rig, monkeypatch, file_id, s3_operation="get_object_metadata"
    )

    result = await rig.controller.requeue_all_box_uploads(box_id=box_id)

    assert result.requeued == []
    assert result.skipped == [file_id]


async def test_interrogation_success_loses_race_to_requeue(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that an interrogation report whose file was requeued after the staleness
    check is dropped instead of overwriting the requeue.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    in_inbox = await rig.file_upload_dao.get_by_id(file_id)
    await sleep(MIN_SLEEP)
    _requeue_between_check_and_write(
        rig, monkeypatch, file_id, s3_operation="delete_inbox_file"
    )

    await rig.controller.process_interrogation_success(
        report=InterrogationSuccess(
            file_id=file_id,
            secret_id="test-secret-789",
            storage_alias="test",
            bucket_id="interrogation",
            object_id=uuid4(),
            interrogated_at=now_utc_ms_prec(),
            encrypted_parts_md5=["aaa111"],
            encrypted_parts_sha256=["bbb222"],
            encrypted_size=in_inbox.encrypted_size,
        )
    )

    # The file stays where the competing write left it, with none of the report applied
    after = await rig.file_upload_dao.get_by_id(file_id)
    assert after.state == "inbox"
    assert after.secret_id != "test-secret-789"
    assert after.state_updated > in_inbox.state_updated


async def test_interrogation_failure_loses_race_to_requeue(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a failure report whose file was requeued after the staleness check is
    dropped instead of overwriting the requeue.
    """
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    in_inbox = await rig.file_upload_dao.get_by_id(file_id)
    await sleep(MIN_SLEEP)

    # This path makes no S3 call between reading the file and writing it, so the
    # competing write is wrapped around the guarded update itself.
    original_update = rig.file_upload_dao.update
    already_raced = False

    async def requeue_first(dto, **kwargs):
        nonlocal already_raced
        if not already_raced:
            already_raced = True
            stored = await rig.file_upload_dao.get_by_id(file_id)
            stored.state = "inbox"
            stored.state_updated = now_utc_ms_prec()
            await original_update(stored)
        await original_update(dto, **kwargs)

    monkeypatch.setattr(rig.file_upload_dao, "update", requeue_first)

    await rig.controller.process_interrogation_failure(
        report=InterrogationFailure(
            file_id=file_id,
            storage_alias="test",
            interrogated_at=now_utc_ms_prec(),
            reason="Checksum mismatch",
        )
    )

    # The file stays where the competing write left it, with no failure recorded
    after = await rig.file_upload_dao.get_by_id(file_id)
    assert after.state == "inbox"
    assert not after.failure_reason
    assert after.state_updated > in_inbox.state_updated


async def test_size_check_counts_files_before_the_stats_refresh(rig: JointRig):
    """The size checks count the files, so stale box stats can't let a box overfill."""
    controller = rig.controller
    box_id = await controller.create_file_upload_box(
        storage_alias="test", max_size=DECRYPTED_SIZE * 2
    )
    _, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="file1",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)
    # No refresh yet: the stored size still says the box is empty
    assert rig.file_upload_box_dao.latest.size == 0

    _, _ = await controller.initiate_file_upload(
        box_id=box_id,
        alias="file2",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    with pytest.raises(UploadControllerPort.BoxMaxSizeExceededError):
        await controller.initiate_file_upload(
            box_id=box_id,
            alias="file3",
            decrypted_size=DECRYPTED_SIZE,
            encrypted_size=ENCRYPTED_SIZE,
            part_size=PART_SIZE,
        )
    with pytest.raises(UploadControllerPort.BoxMaxSizeTooLowError):
        await controller.update_box_max_size(
            box_id=box_id, version=0, max_size=DECRYPTED_SIZE - 1
        )


async def test_failed_mark_reports_unavailable_stats(rig: JointRig):
    """A failed mark raises the stats error, and repeating the request marks the box."""
    box_id = await rig.create_default_box()
    file_id, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )

    with (
        patch.object(rig.box_stats_queue, "queue", side_effect=RuntimeError),
        pytest.raises(UploadControllerPort.BoxStatsError),
    ):
        await rig.controller.remove_file_upload(
            box_id=box_id, file_id=file_id, require_unlocked=True
        )
    assert not rig.box_stats_queue.entries

    await rig.controller.remove_file_upload(
        box_id=box_id, file_id=file_id, require_unlocked=True
    )
    assert box_id in rig.box_stats_queue.entries


async def test_failed_refresh_is_tried_again_later(rig: JointRig):
    """A refresh that fails keeps its box queued, and a later run refreshes it."""
    box_id = await rig.create_default_box()
    _, _ = await rig.controller.initiate_file_upload(
        box_id=box_id,
        alias="test_file",
        decrypted_size=DECRYPTED_SIZE,
        encrypted_size=ENCRYPTED_SIZE,
        part_size=PART_SIZE,
    )
    await _complete_file_upload(file_upload=rig.file_upload_dao.latest, rig=rig)

    async def fail(*, box_id: UUID4) -> tuple[int, int]:
        raise RuntimeError("MongoDB is down")

    with patch.object(rig.controller._box_stats_aggregator, "compute_box_stats", fail):
        await rig.refresh_box_stats()
    assert rig.file_upload_box_dao.latest.file_count == 0
    entry = rig.box_stats_queue.entries[box_id]
    assert time.monotonic() < entry.claimable_at < math.inf  # postponed, not held

    entry.claimable_at = 0  # the retry delay has passed
    await rig.refresh_box_stats()
    assert rig.file_upload_box_dao.latest.file_count == 1
    assert not rig.box_stats_queue.entries
