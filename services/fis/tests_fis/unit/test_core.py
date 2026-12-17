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

"""Unit tests for the core logic"""

import logging
from asyncio import sleep
from collections.abc import Mapping
from datetime import timedelta
from typing import Any, get_args
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from fis.constants import MAX_FILES_PER_REQUEST
from fis.core import models
from fis.ports.inbound.interrogation import InterrogationHandlerPort
from fis.ports.outbound.dao import ResourceNotFoundError
from fis.ports.outbound.secrets import SecretsClientPort
from ghga_event_schemas import pydantic_ as event_schemas
from hexkit.protocols.dao import PreconditionFailedError
from hexkit.utils import now_utc_ms_prec
from tests_fis.fixtures.config import LEASE_DURATION
from tests_fis.fixtures.joint import JointRig
from tests_fis.fixtures.utils import (
    create_file_under_interrogation,
    make_upload_box_priority,
)

pytestmark = pytest.mark.asyncio()

HUB1 = "HUB1"
HUB2 = "HUB2"
CLEARED_LEASE = {
    "leased_until": None,
    "leased_by": None,
    "claimed_at": None,
    "times_claimed": 0,
}


def give_lease(file: models.FileUnderInterrogation) -> None:
    """Set the lease fields as a claim of the file would"""
    file.leased_until = now_utc_ms_prec() + LEASE_DURATION
    file.leased_by = uuid4()
    file.claimed_at = now_utc_ms_prec()
    file.times_claimed = 3


def get_lease(file: models.FileUnderInterrogation) -> dict:
    """Return the lease fields of the file"""
    return file.model_dump(include=set(CLEARED_LEASE))


async def get_ledger(rig: JointRig) -> list[models.ObjectLedgerRecord]:
    """Return every record in the object ledger"""
    return [record async for record in rig.object_ledger_dao.find_all(filter_={})]


async def store_object(
    rig: JointRig, *, file_id: UUID, storage_alias: str = HUB1, deleted: bool = False
) -> UUID:
    """Record an object of the file in the ledger and return its ID"""
    record = models.ObjectLedgerRecord(
        object_id=uuid4(),
        file_id=file_id,
        storage_alias=storage_alias,
        file_upload_deleted=deleted,
    )
    await rig.object_ledger_dao.insert(record)
    return record.object_id


def record_find_all_calls(
    monkeypatch: pytest.MonkeyPatch, dao: Any
) -> list[Mapping[str, Any]]:
    """Record the filter of each `find_all` call on the DAO"""
    filters: list[Mapping[str, Any]] = []
    original_find_all = dao.find_all

    def find_all(*, filter_: Mapping[str, Any], **kwargs):
        filters.append(filter_)
        return original_find_all(filter_=filter_, **kwargs)

    monkeypatch.setattr(dao, "find_all", find_all)
    return filters


@pytest.mark.parametrize("state", get_args(event_schemas.FileUploadState))
async def test_get_removable_object_ids_by_state(rig: JointRig, state: str):
    """Test that a recorded object is removable only once its file is cancelled or
    archived.
    """
    # Store a file in the given state with one recorded object
    file = create_file_under_interrogation(HUB1)
    file.state = state
    await rig.file_dao.insert(file)
    object_id = await store_object(rig, file_id=file.id)

    # Ask about the object
    removable_object_ids = await rig.interrogation_handler.get_removable_object_ids(
        storage_alias=HUB1, object_ids=[object_id]
    )

    # Only a cancelled or archived file lets go of its object
    expected = [object_id] if state in ("cancelled", "archived") else []
    assert removable_object_ids == expected


async def test_get_removable_object_ids_kept_objects(
    rig: JointRig, caplog: pytest.LogCaptureFixture
):
    """Test that `.get_removable_object_ids()` returns objects of deleted files, and
    keeps objects without a record, recorded for another storage alias, or whose file
    is missing without being marked deleted. Each kind of kept object gets one
    warning.
    """
    # Store an interrogated file with one object recorded for each storage alias
    file = create_file_under_interrogation(HUB1)
    file.state = "interrogated"
    await rig.file_dao.insert(file)
    object_of_hub1 = await store_object(rig, file_id=file.id)
    object_of_hub2 = await store_object(rig, file_id=file.id, storage_alias=HUB2)

    # Record objects of files that are gone, one marked deleted and one not
    deleted_object = await store_object(rig, file_id=uuid4(), deleted=True)
    objects_without_file = [await store_object(rig, file_id=uuid4())]
    unknown_object_ids = [uuid4(), uuid4()]

    # Ask about all of them for the first storage alias
    caplog.clear()
    caplog.set_level("WARNING")
    removable_object_ids = await rig.interrogation_handler.get_removable_object_ids(
        storage_alias=HUB1,
        object_ids=[
            object_of_hub1,
            object_of_hub2,
            deleted_object,
            *objects_without_file,
            *unknown_object_ids,
        ],
    )

    # Only the object of the deleted file comes back
    assert removable_object_ids == [deleted_object]

    # Objects without a file are named in one warning, unknown ones in another
    warnings = [
        record for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert len(warnings) == 2
    assert "Found 1 object(s)" in warnings[0].getMessage()
    assert warnings[0].__dict__["object_ids_without_file"] == objects_without_file
    assert "Did not find a record of 3 object(s)" in warnings[1].getMessage()
    assert warnings[1].__dict__["unknown_object_ids"] == [
        object_of_hub2,
        *unknown_object_ids,
    ]


@pytest.mark.parametrize("object_count, batch_count", [(1, 1), (2, 1), (3, 2), (5, 3)])
async def test_get_removable_object_ids_query_count(
    rig: JointRig,
    monkeypatch: pytest.MonkeyPatch,
    object_count: int,
    batch_count: int,
):
    """Test that `.get_removable_object_ids()` reads the ledger and the files once
    each per batch of object IDs, and keeps the order of the IDs across batches.
    """
    # Use batches of two object IDs
    monkeypatch.setattr("fis.core.interrogation.REMOVABILITY_BATCH_SIZE", 2)

    # Store a file per object, alternating between cancelled and interrogated files
    object_ids: list[UUID] = []
    for index in range(object_count):
        file = create_file_under_interrogation(HUB1)
        file.state = "cancelled" if index % 2 == 0 else "interrogated"
        await rig.file_dao.insert(file)
        object_ids.append(await store_object(rig, file_id=file.id))

    # Record the queries on both collections
    ledger_queries = record_find_all_calls(monkeypatch, rig.object_ledger_dao)
    file_queries = record_find_all_calls(monkeypatch, rig.file_dao)

    # Ask about all objects
    removable_object_ids = await rig.interrogation_handler.get_removable_object_ids(
        storage_alias=HUB1, object_ids=object_ids
    )

    # The objects of the cancelled files come back, after one query per collection
    #  and batch
    assert removable_object_ids == object_ids[::2]
    assert len(ledger_queries) == batch_count
    assert len(file_queries) == batch_count


@pytest.mark.parametrize("ending", ["cancelled", "archived", "deleted"])
async def test_object_superseded_during_success_report(rig: JointRig, ending: str):
    """Test that a claim made while a success report is being handled doesn't make
    the reported object removable, though the claim supersedes it, and that the end
    of the file makes every recorded object removable.
    """
    handler = rig.interrogation_handler

    # Store a waiting file and claim it, which issues the object to be reported
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)
    claimed_file = await handler.claim_file(storage_alias=HUB1, claimant_id=uuid4())
    assert claimed_file
    reported_object_id = claimed_file.reencrypted_object_id

    # Let the lease run out, so the file can be claimed again
    stored_file = await rig.file_dao.get_by_id(file.id)
    stored_file.leased_until = now_utc_ms_prec() - timedelta(seconds=1)
    await rig.file_dao.update(stored_file)

    # Make the secret deposit claim the file again and ask which objects are
    #  removable, as a request served while the report is being handled would
    during_report: dict[str, Any] = {}

    async def deposit_secret(*, secret: object) -> str:
        reclaimed_file = await handler.claim_file(
            storage_alias=HUB1, claimant_id=uuid4()
        )
        during_report["claimed_file"] = reclaimed_file
        if reclaimed_file:
            during_report["removable"] = await handler.get_removable_object_ids(
                storage_alias=HUB1,
                object_ids=[reported_object_id, reclaimed_file.reencrypted_object_id],
            )
        return "secret-id"

    rig.secrets_client.deposit_secret.side_effect = deposit_secret

    # Submit the success report for the first object
    report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=HUB1,
        bucket_id="interrogation1",
        object_id=reported_object_id,
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"secret",
        encrypted_parts_md5=["abc"],
        encrypted_parts_sha256=["sha"],
        encrypted_size=1234,
    )
    await handler.handle_interrogation_report(storage_alias=HUB1, report=report)

    # The claim during the report superseded the reported object, yet neither
    #  object was removable then
    reclaimed_file = during_report["claimed_file"]
    assert reclaimed_file
    superseding_object_id = reclaimed_file.reencrypted_object_id
    assert superseding_object_id != reported_object_id
    assert during_report["removable"] == []

    # The report was accepted, and still neither object is removable
    stored_file = await rig.file_dao.get_by_id(file.id)
    assert stored_file.state == "interrogated"
    assert stored_file.object_id == reported_object_id
    object_ids = [reported_object_id, superseding_object_id]
    assert (
        await handler.get_removable_object_ids(
            storage_alias=HUB1, object_ids=object_ids
        )
        == []
    )

    # End the file as UCS would, with the reported object ID in the event
    if ending == "deleted":
        await handler.delete_file(file_id=file.id)
    else:
        ended_file = stored_file.model_copy(
            update={"state": ending, "state_updated": now_utc_ms_prec()}
        )
        await handler.process_file_upload(file=ended_file)

    # Both objects are removable now
    assert (
        await handler.get_removable_object_ids(
            storage_alias=HUB1, object_ids=object_ids
        )
        == object_ids
    )


async def test_object_kept_after_failure_report(rig: JointRig):
    """Test that a failure report doesn't make the file's objects removable, though
    it sets `can_remove`, since a requeue can bring the file back.
    """
    handler = rig.interrogation_handler

    # Store a waiting file and claim it, which issues an object
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)
    claimed_file = await handler.claim_file(storage_alias=HUB1, claimant_id=uuid4())
    assert claimed_file
    object_ids = [claimed_file.reencrypted_object_id]

    # Submit a failure report for the file
    report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=HUB1,
        interrogated_at=now_utc_ms_prec(),
        passed=False,
        reason="Checksum mismatch",
    )
    await handler.handle_interrogation_report(storage_alias=HUB1, report=report)

    # The file failed and has `can_remove` set, yet its object isn't removable
    stored_file = await rig.file_dao.get_by_id(file.id)
    assert stored_file.state == "failed_interrogation"
    assert stored_file.can_remove
    assert (
        await handler.get_removable_object_ids(
            storage_alias=HUB1, object_ids=object_ids
        )
        == []
    )

    # Cancel the file as UCS would
    cancelled_file = stored_file.model_copy(
        update={"state": "cancelled", "state_updated": now_utc_ms_prec()}
    )
    await handler.process_file_upload(file=cancelled_file)

    # The object is removable now
    assert (
        await handler.get_removable_object_ids(
            storage_alias=HUB1, object_ids=object_ids
        )
        == object_ids
    )


async def test_cross_hub_get_removable_object_ids(rig: JointRig):
    """Test that a Data Hub learns nothing about another Data Hub's objects."""
    # Store a cancelled file of the second Data Hub with one recorded object
    file = create_file_under_interrogation(HUB2)
    file.state = "cancelled"
    await rig.file_dao.insert(file)
    object_id = await store_object(rig, file_id=file.id, storage_alias=HUB2)

    # Only the second Data Hub may remove the object
    for storage_alias, expected in [(HUB1, []), (HUB2, [object_id])]:
        removable = await rig.interrogation_handler.get_removable_object_ids(
            storage_alias=storage_alias, object_ids=[object_id]
        )
        assert removable == expected

    # Verify that a file of another Data Hub with the same object ID changes nothing
    same_object_file = create_file_under_interrogation(HUB1)
    same_object_file.object_id = object_id
    same_object_file.state = "cancelled"
    await rig.file_dao.insert(same_object_file)
    for storage_alias, expected in [(HUB1, []), (HUB2, [object_id])]:
        removable = await rig.interrogation_handler.get_removable_object_ids(
            storage_alias=storage_alias, object_ids=[object_id]
        )
        assert removable == expected


async def test_report_handling_successful(rig: JointRig):
    """Test the `.handle_interrogation_report()` method happy path"""
    file = create_file_under_interrogation(HUB1)
    success_report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        bucket_id="interrogation1",
        object_id=uuid4(),
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"secret_data_here",
        encrypted_parts_md5=["abc123", "def456"],
        encrypted_parts_sha256=["sha256_1", "sha256_2"],
        encrypted_size=1234,
    )

    # Verify that a report for a file we don't have triggers a FileNotFoundError
    with pytest.raises(InterrogationHandlerPort.FileNotFoundError):
        await rig.interrogation_handler.handle_interrogation_report(
            storage_alias=HUB1, report=success_report
        )

    # Insert the test file
    assert not file.can_remove
    assert file.state not in ["interrogated", "failed_interrogation"]
    await rig.file_dao.insert(file)

    secret_id = "test-secret-id-12345"
    rig.secrets_client.deposit_secret.return_value = secret_id

    # Submit the report again now that we've inserted the file
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=success_report
    )

    # Verify deposit_secret was called with the report's secret
    rig.secrets_client.deposit_secret.assert_called_once_with(
        secret=success_report.secret
    )

    # Verify file was updated
    updated_file = await rig.file_dao.get_by_id(file.id)
    assert updated_file.interrogated is True
    assert updated_file.state == "interrogated"
    assert updated_file.can_remove is False

    # Verify the report was persisted
    stored_report = await rig.interrogation_report_dao.get_by_id(file.id)
    assert stored_report.file_id == file.id
    assert stored_report.passed is True

    # Verify event was published
    event = rig.event_store.get(rig.config.file_interrogations_topic)
    assert event.payload["file_id"] == str(file.id)
    assert event.payload["secret_id"] == secret_id
    assert event.payload["storage_alias"] == file.storage_alias
    assert event.payload["object_id"] == str(success_report.object_id)
    assert event.payload["encrypted_size"] == success_report.encrypted_size


async def test_report_handling_failure(rig: JointRig):
    """Test the `.handle_interrogation_report()` method for a failed interrogation"""
    # Create a file for failed interrogation
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    # Test failed interrogation report
    failure_report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        interrogated_at=now_utc_ms_prec(),
        passed=False,
        reason="Checksum mismatch detected",
    )
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=failure_report
    )

    # Verify file was updated and marked for removal
    updated_file2 = await rig.file_dao.get_by_id(file.id)
    assert updated_file2.interrogated is True
    assert updated_file2.state == "failed_interrogation"
    assert updated_file2.can_remove is True

    # Verify the report was persisted
    stored_report = await rig.interrogation_report_dao.get_by_id(file.id)
    assert stored_report.file_id == file.id
    assert stored_report.passed is False

    # Verify failure event was published
    failure_event = rig.event_store.get(rig.config.file_interrogations_topic)
    assert failure_event.payload["file_id"] == str(file.id)
    assert failure_event.payload["reason"] == "Checksum mismatch detected"


@pytest.mark.parametrize("passed", [True, False], ids=["passing", "failing"])
@pytest.mark.parametrize(
    "file_alias, report_alias",
    [(HUB2, HUB2), (HUB2, HUB1), (HUB1, HUB2)],
    ids=["foreign_file_and_report", "foreign_file", "foreign_report"],
)
async def test_cross_hub_report_handling(
    rig: JointRig,
    caplog: pytest.LogCaptureFixture,
    file_alias: str,
    report_alias: str,
    passed: bool,
):
    """Test that a report is refused unless both the file and the report belong to the
    calling Data Hub, and that a refused report changes nothing.
    """
    file = create_file_under_interrogation(file_alias)
    await rig.file_dao.insert(file)
    report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=report_alias,
        bucket_id="interrogation1" if passed else None,
        object_id=uuid4() if passed else None,
        interrogated_at=now_utc_ms_prec(),
        passed=passed,
        secret=b"secret" if passed else None,
        encrypted_parts_md5=["abc"] if passed else None,
        encrypted_parts_sha256=["sha"] if passed else None,
        encrypted_size=100 if passed else None,
        reason=None if passed else "Checksum mismatch",
    )

    with pytest.raises(InterrogationHandlerPort.FileNotFoundError):
        await rig.interrogation_handler.handle_interrogation_report(
            storage_alias=HUB1, report=report
        )

    # Verify that one error names all the aliases involved
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert errors[0].__dict__["storage_alias"] == HUB1
    assert errors[0].__dict__["file_storage_alias"] == file_alias
    assert errors[0].__dict__["report_storage_alias"] == report_alias

    # Verify that the file is unchanged and that no report or secret was stored
    assert await rig.file_dao.get_by_id(file.id) == file
    with pytest.raises(ResourceNotFoundError):
        await rig.interrogation_report_dao.get_by_id(file.id)
    rig.secrets_client.deposit_secret.assert_not_called()

    # Verify that no event was published
    assert not rig.event_store.topics.get(rig.config.file_interrogations_topic)


@pytest.mark.parametrize(
    "issued", [True, False], ids=["issued_by_fis", "drawn_by_dhfs"]
)
async def test_report_handling_records_object(rig: JointRig, issued: bool):
    """Test that an accepted success report leaves one record of its object ID in the
    object ledger, whether FIS issued the ID with a claim or DHFS drew it itself.
    """
    # Store a waiting file, and claim it when FIS issues the object ID
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)
    if issued:
        claimed_file = await rig.interrogation_handler.claim_file(
            storage_alias=HUB1, claimant_id=uuid4()
        )
        assert claimed_file
        object_id = claimed_file.reencrypted_object_id
    else:
        object_id = uuid4()

    # Submit a success report for the object
    report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        bucket_id="interrogation1",
        object_id=object_id,
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"secret",
        encrypted_parts_md5=["abc"],
        encrypted_parts_sha256=["sha"],
        encrypted_size=1234,
    )
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=report
    )

    # The ledger holds exactly one record of the object, naming the file
    assert await get_ledger(rig) == [
        models.ObjectLedgerRecord(
            object_id=object_id, file_id=file.id, storage_alias=HUB1
        )
    ]


async def test_report_handling_ekss_error(rig: JointRig):
    """Test that a SecretsApiError from deposit_secret is wrapped in SecretDepositionError."""
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    rig.secrets_client.deposit_secret.side_effect = SecretsClientPort.SecretsApiError()

    error_report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        bucket_id="interrogation1",
        object_id=uuid4(),
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"secret",
        encrypted_parts_md5=["abc"],
        encrypted_parts_sha256=["sha"],
        encrypted_size=1234,
    )

    with pytest.raises(rig.interrogation_handler.SecretDepositionError) as exc_info:
        await rig.interrogation_handler.handle_interrogation_report(
            storage_alias=HUB1, report=error_report
        )

    assert str(file.id) in str(exc_info.value)

    # Verify the report was rolled back (not left in the DAO)
    with pytest.raises(ResourceNotFoundError):
        await rig.interrogation_report_dao.get_by_id(file.id)


async def test_report_handling_secret_rejected(rig: JointRig):
    """Test that a SecretRejectedError becomes SecretRejected"""
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    rig.secrets_client.deposit_secret.side_effect = (
        SecretsClientPort.SecretRejectedError(exception_id="decryptionError")
    )

    report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        bucket_id="interrogation1",
        object_id=uuid4(),
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"secret",
        encrypted_parts_md5=["abc"],
        encrypted_parts_sha256=["sha"],
        encrypted_size=1234,
    )

    with pytest.raises(rig.interrogation_handler.SecretRejected) as exc_info:
        await rig.interrogation_handler.handle_interrogation_report(
            storage_alias=HUB1, report=report
        )

    assert exc_info.value.cause == "decryptionError"
    assert str(file.id) in str(exc_info.value)

    with pytest.raises(ResourceNotFoundError):
        await rig.interrogation_report_dao.get_by_id(file.id)


async def test_process_file_upload_insertion(rig: JointRig):
    """Test the `.process_file_upload()` method to check the file insertion functionality"""
    file = create_file_under_interrogation(HUB1)
    file.state = "init"

    # This should get ignored because the state is 'init' (which is too soon)
    await rig.interrogation_handler.process_file_upload(file=file)

    # Prove that this file is not in the database
    with pytest.raises(ResourceNotFoundError):
        await rig.file_dao.get_by_id(file.id)

    # Run it again with the state set to 'inbox' and verify the file gets to the DB
    file.state = "inbox"
    await rig.interrogation_handler.process_file_upload(file=file)
    assert rig.file_dao.latest.model_dump() == file.model_dump()

    # Verify that running the method again doesn't raise an error
    await rig.interrogation_handler.process_file_upload(file=file)


async def test_process_file_upload_outdated(
    rig: JointRig, caplog: pytest.LogCaptureFixture
):
    """Test logic in `.process_file_upload()` that detects outdated events"""
    local_file = create_file_under_interrogation(HUB1)
    await rig.interrogation_handler.process_file_upload(file=local_file)

    outdated_file = local_file.model_copy()
    outdated_file.state = "archived"
    outdated_file.state_updated -= timedelta(hours=1)
    caplog.clear()
    caplog.set_level("INFO")
    await rig.interrogation_handler.process_file_upload(file=outdated_file)
    assert caplog.records[0].getMessage() == (
        f"Encountered old data for file {local_file.id}, ignoring."
    )

    # Make sure the local copy wasn't modified
    db_file = await rig.file_dao.get_by_id(local_file.id)
    assert db_file.state != outdated_file.state
    assert db_file.state == local_file.state
    assert db_file.state_updated != outdated_file.state_updated
    assert db_file.state_updated == local_file.state_updated


async def test_process_file_upload_fills_box_id(rig: JointRig):
    """Test that an outdated event fills in a missing box ID and changes nothing
    else, as when UCS republishes its events for files stored before FIS kept it.
    """
    local_file = create_file_under_interrogation(HUB1)
    local_file.box_id = None
    await rig.file_dao.insert(local_file)

    republished_file = create_file_under_interrogation(HUB1).model_copy(
        update={
            "id": local_file.id,
            "state": "archived",
            "state_updated": local_file.state_updated - timedelta(hours=1),
        }
    )
    await rig.interrogation_handler.process_file_upload(file=republished_file)

    db_file = await rig.file_dao.get_by_id(local_file.id)
    assert db_file == local_file.model_copy(update={"box_id": republished_file.box_id})


async def test_process_file_upload_fills_box_id_after_losing_a_race(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a claim landing between the read and the box ID write is kept: the
    write fails its precondition, and the retry reads the file again, lease included.
    """
    monkeypatch.setattr("hexkit.protocols.dao.sleep", AsyncMock())
    local_file = create_file_under_interrogation(HUB1)
    local_file.box_id = None
    await rig.file_dao.insert(local_file)

    claimed_files: list[models.FileUnderInterrogation] = []
    update = rig.file_dao.update

    async def update_after_claim(
        dto: models.FileUnderInterrogation,
        *,
        precondition: Mapping[str, Any] | None = None,
    ) -> None:
        """Lease the file just before the box ID write, once"""
        monkeypatch.setattr(rig.file_dao, "update", update)
        claimed_file = await rig.file_dao.get_by_id(dto.id)
        give_lease(claimed_file)
        await update(claimed_file)
        claimed_files.append(claimed_file)
        await update(dto, precondition=precondition)

    monkeypatch.setattr(rig.file_dao, "update", update_after_claim)
    republished_file = create_file_under_interrogation(HUB1).model_copy(
        update={
            "id": local_file.id,
            "state": "archived",
            "state_updated": local_file.state_updated - timedelta(hours=1),
        }
    )
    await rig.interrogation_handler.process_file_upload(file=republished_file)

    db_file = await rig.file_dao.get_by_id(local_file.id)
    assert db_file.box_id == republished_file.box_id
    assert get_lease(db_file) == get_lease(claimed_files[0])


async def test_process_file_upload_after_deletion_before_box_id_write(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a file deleted between the read and the box ID write ends the event
    handling quietly: the retry reads the file again and finds it gone.
    """
    monkeypatch.setattr("hexkit.protocols.dao.sleep", AsyncMock())
    local_file = create_file_under_interrogation(HUB1)
    local_file.box_id = None
    await rig.file_dao.insert(local_file)

    update = rig.file_dao.update

    async def update_after_deletion(
        dto: models.FileUnderInterrogation,
        *,
        precondition: Mapping[str, Any] | None = None,
    ) -> None:
        """Delete the file just before the box ID write, once"""
        monkeypatch.setattr(rig.file_dao, "update", update)
        await rig.file_dao.delete(dto.id)
        await update(dto, precondition=precondition)

    monkeypatch.setattr(rig.file_dao, "update", update_after_deletion)
    republished_file = create_file_under_interrogation(HUB1).model_copy(
        update={
            "id": local_file.id,
            "state": "archived",
            "state_updated": local_file.state_updated - timedelta(hours=1),
        }
    )
    await rig.interrogation_handler.process_file_upload(file=republished_file)

    with pytest.raises(ResourceNotFoundError):
        await rig.file_dao.get_by_id(local_file.id)


async def test_process_file_upload_updates(
    rig: JointRig, caplog: pytest.LogCaptureFixture
):
    """Test logic in `.process_file_upload()` that updates the local copy
    when the received FileUnderInterrogation (FileUpload) is newer.
    """
    local_file = create_file_under_interrogation(HUB1)
    local_file.interrogated = True  # Set interrogation status
    await rig.interrogation_handler.process_file_upload(file=local_file)

    # Verify file is in the database
    db_file = await rig.file_dao.get_by_id(local_file.id)
    assert db_file.state == local_file.state
    assert db_file.interrogated is True
    assert not db_file.can_remove

    # Create an updated version with a newer timestamp and "archived" state
    updated_file = db_file.model_copy()
    updated_file.state = "archived"
    updated_file.state_updated = now_utc_ms_prec() + timedelta(hours=1)
    updated_file.can_remove = False  # Start with False to verify it gets set to True

    caplog.clear()
    caplog.set_level("INFO")
    await rig.interrogation_handler.process_file_upload(file=updated_file)

    # Verify the file was updated in the database
    db_file_after = await rig.file_dao.get_by_id(local_file.id)
    assert db_file_after.state == "archived"
    assert db_file_after.can_remove is True
    assert db_file_after.interrogated is True  # Should be preserved
    assert db_file_after.state_updated == updated_file.state_updated

    # Check the log message
    assert any(
        f"File {local_file.id} arrived with state archived" in record.getMessage()
        for record in caplog.records
    )

    # Test with "failed" state as well
    failed_file = db_file_after.model_copy()
    failed_file.state = "failed"
    failed_file.state_updated = now_utc_ms_prec() + timedelta(hours=2)
    failed_file.can_remove = False

    caplog.clear()
    await rig.interrogation_handler.process_file_upload(file=failed_file)

    db_file_final = await rig.file_dao.get_by_id(local_file.id)
    assert db_file_final.state == "failed"
    assert db_file_final.can_remove is True
    assert db_file_final.interrogated is True

    # Verify log message for failed state
    assert any(
        f"File {local_file.id} arrived with state failed" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize("local_state", ["failed_interrogation", "failed"])
async def test_process_file_upload_requeue(rig: JointRig, local_state: str):
    """Verify that a requeued file is reset for another round of interrogation.

    A local copy made before the 'failed_interrogation' state existed says 'failed'.
    """
    file = create_file_under_interrogation(HUB1)
    await rig.interrogation_handler.process_file_upload(file=file)

    # Fail the interrogation so the local copy ends up in the requeue-eligible state
    failure_report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        interrogated_at=now_utc_ms_prec(),
        passed=False,
        reason="Checksum mismatch",
    )
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=failure_report
    )

    failed_file = await rig.file_dao.get_by_id(file.id)
    assert failed_file.state == "failed_interrogation"
    if local_state == "failed":
        failed_file.state = "failed"
    give_lease(failed_file)  # as left behind by the last claim
    await rig.file_dao.update(failed_file)
    assert failed_file.interrogated is True
    assert failed_file.can_remove is True
    assert await rig.interrogation_report_dao.get_by_id(file.id)
    assert not await rig.interrogation_handler.get_files_not_yet_interrogated(
        storage_alias=HUB1
    )

    # The requeue reaches FIS as an ordinary FileUpload event with the 'inbox' state
    await sleep(0.01)
    event_timestamp = now_utc_ms_prec()
    requeued_file = failed_file.model_copy()
    requeued_file.state = "inbox"
    requeued_file.state_updated = event_timestamp

    await sleep(0.01)
    await rig.interrogation_handler.process_file_upload(file=requeued_file)
    db_file = await rig.file_dao.get_by_id(file.id)
    assert db_file.state == "inbox"
    assert db_file.interrogated is False
    assert db_file.can_remove is False
    assert get_lease(db_file) == CLEARED_LEASE

    # Make sure the timestamp is updated
    assert failed_file.state_updated < event_timestamp < db_file.state_updated

    # Make sure the old report is dropped
    with pytest.raises(ResourceNotFoundError):
        await rig.interrogation_report_dao.get_by_id(file.id)

    # And check that the file is served again when get_files_not_yet_interrogated is called
    not_interrogated = await rig.interrogation_handler.get_files_not_yet_interrogated(
        storage_alias=HUB1
    )
    assert [f.id for f in not_interrogated] == [file.id]


async def test_get_files_not_yet_interrogated(rig: JointRig):
    """Test that `.get_files_not_yet_interrogated()` serves at most
    `MAX_FILES_PER_REQUEST` waiting files of the storage alias.

    The integration tests cover which files wait and in which order.
    """
    # Assert that when there are no files, we still get an empty list
    assert (
        await rig.interrogation_handler.get_files_not_yet_interrogated(
            storage_alias=HUB1
        )
        == []
    )

    hub1_files = [
        create_file_under_interrogation(HUB1) for _ in range(MAX_FILES_PER_REQUEST + 1)
    ]
    for file in [*hub1_files, create_file_under_interrogation(HUB2)]:
        await rig.file_dao.insert(file)

    served_files = await rig.interrogation_handler.get_files_not_yet_interrogated(
        storage_alias=HUB1
    )
    assert [file.id for file in served_files] == sorted(file.id for file in hub1_files)[
        :MAX_FILES_PER_REQUEST
    ]


@pytest.mark.parametrize("report_is_present", [True, False])
async def test_delete_file(rig: JointRig, report_is_present: bool):
    """Test that `.delete_file()` marks the file's ledger records before deleting the
    file and its report, and that a redelivered deletion does the same again.
    """
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    # Record two objects of the file and one of another file
    records_of_file = [
        models.ObjectLedgerRecord(
            object_id=uuid4(), file_id=file.id, storage_alias=HUB1
        )
        for _ in range(2)
    ]
    record_of_other_file = models.ObjectLedgerRecord(
        object_id=uuid4(), file_id=uuid4(), storage_alias=HUB1
    )
    for record in [*records_of_file, record_of_other_file]:
        await rig.object_ledger_dao.insert(record)

    if report_is_present:
        report = models.InterrogationReport(
            file_id=file.id,
            storage_alias=file.storage_alias,
            interrogated_at=now_utc_ms_prec(),
            passed=False,
            reason="Checksum mismatch",
        )
        await rig.interrogation_report_dao.insert(report)
    await rig.interrogation_handler.delete_file(file_id=file.id)

    # Verify both the file and its report (if present) are gone
    with pytest.raises(ResourceNotFoundError):
        await rig.file_dao.get_by_id(file.id)

    if report_is_present:
        with pytest.raises(ResourceNotFoundError):
            await rig.interrogation_report_dao.get_by_id(file.id)

    # Verify only the records of the deleted file are marked
    expected_ledger = {
        record.object_id: record.model_copy(update={"file_upload_deleted": True})
        for record in records_of_file
    }
    expected_ledger[record_of_other_file.object_id] = record_of_other_file
    ledger = {record.object_id: record for record in await get_ledger(rig)}
    assert ledger == expected_ledger

    # Redeliver the deletion, which must not raise or change the ledger
    await rig.interrogation_handler.delete_file(file_id=file.id)
    ledger = {record.object_id: record for record in await get_ledger(rig)}
    assert ledger == expected_ledger


async def test_report_handling_duplicate(rig: JointRig):
    """Test that submitting the same InterrogationReport twice is idempotent.

    The second submission should be silently ignored: no second event published,
    no second DB insert, and no error raised.
    """
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        bucket_id="interrogation1",
        object_id=uuid4(),
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"secret",
        encrypted_parts_md5=["abc"],
        encrypted_parts_sha256=["sha"],
        encrypted_size=100,
    )

    # First submission - processed normally
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=report
    )
    stored = await rig.interrogation_report_dao.get_by_id(file.id)
    assert stored.passed is True

    # Second submission of the same report
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=report
    )

    # deposit_secret should only have been called once (for the first submission)
    rig.secrets_client.deposit_secret.assert_called_once()

    # The stored report should be unchanged and there should still only be that one report
    stored_again = await rig.interrogation_report_dao.get_by_id(file.id)
    assert stored_again.passed is True

    # The file state should be the same
    db_file = await rig.file_dao.get_by_id(file.id)
    assert db_file.interrogated is True
    assert db_file.state == "interrogated"


async def test_report_handling_duplicate_with_new_timing(rig: JointRig):
    """Test that a resent report differing only in its timing is a duplicate.

    DHFS measures the timing afresh on every submission, so a resend must not
    conflict, and the stored report keeps the timing of the first submission.
    """
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        interrogated_at=now_utc_ms_prec(),
        passed=False,
        reason="Checksum mismatch",
        wall_time_seconds=12.5,
        stage_seconds={"reencrypt": 3.0},
    )
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=report
    )

    resent = report.model_copy(
        update={
            "interrogated_at": now_utc_ms_prec(),
            "wall_time_seconds": 99.0,
            "stage_seconds": {"reencrypt": 1.0},
        }
    )
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=resent
    )

    stored = await rig.interrogation_report_dao.get_by_id(file.id)
    assert stored.wall_time_seconds == report.wall_time_seconds
    assert stored.stage_seconds == report.stage_seconds


async def test_report_handling_conflict(rig: JointRig):
    """Test that a second, contradicting InterrogationReport raises InterrogationReportConflict.

    If a report with different content is submitted for an already-interrogated file,
    the core should raise InterrogationReportConflict.
    """
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    first_report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        bucket_id="interrogation1",
        object_id=uuid4(),
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"secret",
        encrypted_parts_md5=["abc"],
        encrypted_parts_sha256=["sha"],
        encrypted_size=100,
    )

    # First submission succeeds
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=first_report
    )

    # Second report for the same file but with different content
    conflicting_report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        bucket_id=first_report.bucket_id,
        object_id=uuid4(),  # new object ID like what we'd see in a new interrogation
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"new-secret",  # in this scenario you'd also see a different secret
        encrypted_parts_md5=["abc"],
        encrypted_parts_sha256=["sha"],
        encrypted_size=100,
    )

    with pytest.raises(InterrogationHandlerPort.InterrogationReportConflict):
        await rig.interrogation_handler.handle_interrogation_report(
            storage_alias=HUB1, report=conflicting_report
        )


@pytest.mark.parametrize("ending", ["cancelled", "archived"])
async def test_report_refused_for_removable_file(rig: JointRig, ending: str):
    """Test that a report for a file that was cancelled or archived while a DHFS
    worked on it is refused, so the file keeps its state and the reported object
    stays removable.
    """
    handler = rig.interrogation_handler

    # Store a waiting file and claim it, which issues the object to be reported
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)
    claimed_file = await handler.claim_file(storage_alias=HUB1, claimant_id=uuid4())
    assert claimed_file
    reported_object_id = claimed_file.reencrypted_object_id

    # End the file as UCS would while the DHFS is still re-encrypting it
    stored_file = await rig.file_dao.get_by_id(file.id)
    ended_file = stored_file.model_copy(
        update={"state": ending, "state_updated": now_utc_ms_prec()}
    )
    await handler.process_file_upload(file=ended_file)

    # Submit the late success report, which is refused
    report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=HUB1,
        bucket_id="interrogation1",
        object_id=reported_object_id,
        interrogated_at=now_utc_ms_prec(),
        passed=True,
        secret=b"secret",
        encrypted_parts_md5=["abc"],
        encrypted_parts_sha256=["sha"],
        encrypted_size=1234,
    )
    with pytest.raises(
        InterrogationHandlerPort.InterrogationReportConflict, match=f"is {ending}"
    ):
        await handler.handle_interrogation_report(storage_alias=HUB1, report=report)

    # The file keeps its state, and neither the secret nor the report was stored
    assert (await rig.file_dao.get_by_id(file.id)).state == ending
    rig.secrets_client.deposit_secret.assert_not_called()
    with pytest.raises(ResourceNotFoundError):
        await rig.interrogation_report_dao.get_by_id(file.id)

    # The reported object is still removable
    assert await handler.get_removable_object_ids(
        storage_alias=HUB1, object_ids=[reported_object_id]
    ) == [reported_object_id]


@pytest.mark.parametrize("passed", [True, False], ids=["passing", "failing"])
async def test_report_handling_after_requeue(rig: JointRig, passed: bool):
    """Verify that a report submitted after a requeue is not treated any differently than other reports."""
    file = create_file_under_interrogation(HUB1)
    await rig.interrogation_handler.process_file_upload(file=file)

    first_report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        interrogated_at=now_utc_ms_prec(),
        passed=False,
        reason="Wrong data hub key",
    )
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=first_report
    )

    # Requeue the file, which discards the first report
    requeued_file = (await rig.file_dao.get_by_id(file.id)).model_copy()
    requeued_file.state = "inbox"
    requeued_file.state_updated = now_utc_ms_prec() + timedelta(hours=1)
    await rig.interrogation_handler.process_file_upload(file=requeued_file)

    # Discard the failure event from the first interrogation
    rig.event_store.get(rig.config.file_interrogations_topic)

    # The second interrogation yields a report with entirely different content
    second_report = models.InterrogationReportWithSecret(
        file_id=file.id,
        storage_alias=file.storage_alias,
        bucket_id="interrogation1" if passed else None,
        object_id=uuid4() if passed else None,
        interrogated_at=now_utc_ms_prec() + timedelta(hours=2),
        passed=passed,
        secret=b"secret" if passed else None,
        encrypted_parts_md5=["abc"] if passed else None,
        encrypted_parts_sha256=["sha"] if passed else None,
        encrypted_size=100 if passed else None,
        reason=None if passed else "Checksum mismatch",
    )
    rig.secrets_client.deposit_secret.return_value = "test-secret-id-12345"

    # Make sure the report causes neither a conflict nor a duplicate insert error
    await rig.interrogation_handler.handle_interrogation_report(
        storage_alias=HUB1, report=second_report
    )

    # Verify the new report took the place of the discarded one
    stored_report = await rig.interrogation_report_dao.get_by_id(file.id)
    assert stored_report.passed is passed
    assert stored_report.interrogated_at == second_report.interrogated_at

    # Verify the file reflects the outcome of the second interrogation
    db_file = await rig.file_dao.get_by_id(file.id)
    assert db_file.interrogated is True
    assert db_file.state == ("interrogated" if passed else "failed_interrogation")
    assert db_file.can_remove is (not passed)

    # Verify the event for the second interrogation was published
    event = rig.event_store.get(rig.config.file_interrogations_topic)
    assert event.payload["file_id"] == str(file.id)


async def test_store_upload_box_priority_newer(rig: JointRig):
    """Test that a newer upload box priority list replaces the stored one"""
    handler = rig.interrogation_handler
    await handler.store_upload_box_priority(
        priority=make_upload_box_priority(version=1)
    )

    newer_priority = make_upload_box_priority(version=2)
    await handler.store_upload_box_priority(priority=newer_priority)

    stored_priority = await rig.upload_box_priority_dao.get_by_id("global")
    assert stored_priority == newer_priority


@pytest.mark.parametrize("version", [3, 2], ids=["same_version", "lower_version"])
async def test_store_upload_box_priority_outdated(rig: JointRig, version: int):
    """Test that an upload box priority list with the same or a lower version is
    ignored.
    """
    handler = rig.interrogation_handler
    priority = make_upload_box_priority(version=3)
    await handler.store_upload_box_priority(priority=priority)

    outdated_priority = make_upload_box_priority(version=version)
    await handler.store_upload_box_priority(priority=outdated_priority)

    stored_priority = await rig.upload_box_priority_dao.get_by_id("global")
    assert stored_priority == priority


async def test_clear_upload_box_priority(rig: JointRig):
    """Test that a deleted upload box priority list leaves an empty list with the
    stored version, and that clearing a list that isn't stored does nothing.
    """
    handler = rig.interrogation_handler
    await handler.clear_upload_box_priority(priority_id="global")
    with pytest.raises(ResourceNotFoundError):
        await rig.upload_box_priority_dao.get_by_id("global")

    await handler.store_upload_box_priority(
        priority=make_upload_box_priority(version=4)
    )
    await handler.clear_upload_box_priority(priority_id="global")

    stored_priority = await rig.upload_box_priority_dao.get_by_id("global")
    assert stored_priority.entries == []
    assert stored_priority.version == 4


async def test_claim_file(rig: JointRig):
    """Test that a claim leases a waiting file, that no claim gets the file while the
    lease holds, and that a claim after the lease ran out gets it again.

    The first claim runs over a file with `leased_until=None`, which the in-memory
    DAO's `$lt` can't compare (GSI-2689).
    """
    handler = rig.interrogation_handler
    claimant_id = uuid4()

    # A claim with no waiting file gets nothing and records no object
    assert await handler.claim_file(storage_alias=HUB1, claimant_id=claimant_id) is None
    assert not await get_ledger(rig)

    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    before_claim = now_utc_ms_prec()
    claimed_file = await handler.claim_file(storage_alias=HUB1, claimant_id=claimant_id)
    after_claim = now_utc_ms_prec()

    # The claim serves the file with a new object ID, which the ledger records
    assert claimed_file
    object_id = claimed_file.reencrypted_object_id
    assert claimed_file == models.ClaimedFile(
        **file.model_dump(), reencrypted_object_id=object_id
    )
    assert await rig.object_ledger_dao.get_by_id(object_id) == (
        models.ObjectLedgerRecord(
            object_id=object_id, file_id=file.id, storage_alias=HUB1
        )
    )

    stored_file = await rig.file_dao.get_by_id(file.id)
    assert stored_file.claimed_at
    assert before_claim <= stored_file.claimed_at <= after_claim
    assert stored_file.leased_until == stored_file.claimed_at + timedelta(
        seconds=rig.config.lease_duration_seconds
    )
    assert stored_file.leased_by == claimant_id
    assert stored_file.times_claimed == 1
    # The claim changes nothing but the lease fields, `state_updated` included
    assert stored_file.model_dump(exclude=set(CLEARED_LEASE)) == file.model_dump(
        exclude=set(CLEARED_LEASE)
    )

    assert await handler.claim_file(storage_alias=HUB1, claimant_id=uuid4()) is None

    # Let the lease run out (actually just make it look like it did)
    stored_file.leased_until = now_utc_ms_prec() - timedelta(seconds=1)
    await rig.file_dao.update(stored_file)

    # Now verify that a request from some other instance can grab the file
    other_claimant_id = uuid4()
    reclaimed_file = await handler.claim_file(
        storage_alias=HUB1, claimant_id=other_claimant_id
    )

    # Check that it is the same file under a new object ID, and that times_claimed
    #  went up
    assert reclaimed_file
    new_object_id = reclaimed_file.reencrypted_object_id
    assert new_object_id != object_id
    assert reclaimed_file == claimed_file.model_copy(
        update={"reencrypted_object_id": new_object_id}
    )
    stored_file = await rig.file_dao.get_by_id(file.id)
    assert stored_file.leased_by == other_claimant_id
    assert stored_file.times_claimed == 2

    # The ledger keeps the records of both claims
    records = await get_ledger(rig)
    assert {record.object_id for record in records} == {object_id, new_object_id}
    assert {record.file_id for record in records} == {file.id}


async def test_claim_file_skips_unclaimable_files(rig: JointRig):
    """Test that a claim doesn't serve a file that holds a lease, has been
    interrogated, has left the inbox, or belongs to another storage alias.
    """
    leased_file = create_file_under_interrogation(HUB1)
    give_lease(leased_file)
    interrogated_file = create_file_under_interrogation(HUB1)
    interrogated_file.state = "interrogated"
    interrogated_file.interrogated = True
    cancelled_file = create_file_under_interrogation(HUB1)
    cancelled_file.state = "cancelled"
    other_hub_file = create_file_under_interrogation(HUB2)
    for file in [leased_file, interrogated_file, cancelled_file, other_hub_file]:
        await rig.file_dao.insert(file)

    assert (
        await rig.interrogation_handler.claim_file(
            storage_alias=HUB1, claimant_id=uuid4()
        )
        is None
    )


async def test_claim_file_after_losing_a_race(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a claim whose chosen file is leased by another claim first runs the
    query again and leases a different file.
    """
    monkeypatch.setattr("hexkit.protocols.dao.sleep", AsyncMock())
    files = [create_file_under_interrogation(HUB1) for _ in range(2)]
    for file in files:
        await rig.file_dao.insert(file)

    rival_claimant_id = uuid4()
    update = rig.file_dao.update

    async def update_after_rival(
        dto: models.FileUnderInterrogation,
        *,
        precondition: Mapping[str, Any] | None = None,
    ) -> None:
        """Lease the chosen file to a rival just before the write, once"""
        monkeypatch.setattr(rig.file_dao, "update", update)
        rival_file = await rig.file_dao.get_by_id(dto.id)
        give_lease(rival_file)
        rival_file.leased_by = rival_claimant_id
        await update(rival_file)
        await update(dto, precondition=precondition)

    monkeypatch.setattr(rig.file_dao, "update", update_after_rival)
    claimant_id = uuid4()
    claimed_file = await rig.interrogation_handler.claim_file(
        storage_alias=HUB1, claimant_id=claimant_id
    )

    assert claimed_file
    holders = {
        file.id: (await rig.file_dao.get_by_id(file.id)).leased_by for file in files
    }
    assert holders[claimed_file.id] == claimant_id
    assert set(holders.values()) == {claimant_id, rival_claimant_id}

    # Each try recorded an object ID, and the claim serves the one of the winning try
    records = await get_ledger(rig)
    assert len(records) == 2
    claimed_record = (claimed_file.reencrypted_object_id, claimed_file.id)
    assert claimed_record in {(record.object_id, record.file_id) for record in records}


async def test_claim_file_after_its_file_is_deleted(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a claim whose chosen file is deleted before the write runs the query
    again and leases the file that is left.
    """
    monkeypatch.setattr("hexkit.protocols.dao.sleep", AsyncMock())
    files = [create_file_under_interrogation(HUB1) for _ in range(2)]
    for file in files:
        await rig.file_dao.insert(file)

    deleted_ids: list[UUID] = []
    update = rig.file_dao.update

    async def update_after_deletion(
        dto: models.FileUnderInterrogation,
        *,
        precondition: Mapping[str, Any] | None = None,
    ) -> None:
        """Delete the chosen file just before the write, once"""
        monkeypatch.setattr(rig.file_dao, "update", update)
        await rig.file_dao.delete(dto.id)
        deleted_ids.append(dto.id)
        await update(dto, precondition=precondition)

    monkeypatch.setattr(rig.file_dao, "update", update_after_deletion)
    claimant_id = uuid4()
    claimed_file = await rig.interrogation_handler.claim_file(
        storage_alias=HUB1, claimant_id=claimant_id
    )

    assert claimed_file
    assert claimed_file.id not in deleted_ids
    assert (await rig.file_dao.get_by_id(claimed_file.id)).leased_by == claimant_id


async def test_claim_file_gives_up(rig: JointRig, monkeypatch: pytest.MonkeyPatch):
    """Test that a claim raises `FileClaimError` when every try loses the race."""
    monkeypatch.setattr("hexkit.protocols.dao.sleep", AsyncMock())
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)
    update = AsyncMock(
        side_effect=PreconditionFailedError(id_=file.id, precondition={})
    )
    monkeypatch.setattr(rig.file_dao, "update", update)

    with pytest.raises(InterrogationHandlerPort.FileClaimError):
        await rig.interrogation_handler.claim_file(
            storage_alias=HUB1, claimant_id=uuid4()
        )
    # race_condition_retries tries 3 times by default
    assert update.await_count == 3


@pytest.mark.parametrize(
    "claims_past_threshold, warns",
    [(-1, False), (0, True), (3, True)],
    ids=["below", "at", "above"],
)
async def test_claim_file_warning(
    rig: JointRig,
    caplog: pytest.LogCaptureFixture,
    claims_past_threshold: int,
    warns: bool,
):
    """Test that a claim logs a warning once it brings the file's `times_claimed` to
    `times_claimed_warning_threshold`, and at every later claim.
    """
    times_claimed = rig.config.times_claimed_warning_threshold + claims_past_threshold
    file = create_file_under_interrogation(HUB1)
    file.times_claimed = times_claimed - 1
    await rig.file_dao.insert(file)

    with caplog.at_level(logging.INFO, logger="fis.core.interrogation"):
        await rig.interrogation_handler.claim_file(
            storage_alias=HUB1, claimant_id=uuid4()
        )

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ]
    expected = f"File {file.id} has been claimed {times_claimed} times"
    assert [expected in warning for warning in warnings] == ([True] if warns else [])


@pytest.mark.parametrize("lease_ran_out", [False, True], ids=["in_time", "late"])
async def test_renew_lease(rig: JointRig, lease_ran_out: bool):
    """Test that the holder's renewal sets `leased_until` to `lease_duration_seconds`
    from now and changes nothing else. A late renewal works too as long as no one has
    claimed the file in the meantime (obviously).
    """
    # Lease a file to the caller
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB1)
    give_lease(file)
    file.leased_by = claimant_id
    if lease_ran_out:
        # Make the lease look like it ran out a second ago
        file.leased_until = now_utc_ms_prec() - timedelta(seconds=1)
    await rig.file_dao.insert(file)

    # Timestamps on both sides of the renewal bound the new expiry
    before_renewal = now_utc_ms_prec()
    await rig.interrogation_handler.renew_lease(
        storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
    )
    after_renewal = now_utc_ms_prec()

    # The lease now runs from the renewal
    stored_file = await rig.file_dao.get_by_id(file.id)
    lease = timedelta(seconds=rig.config.lease_duration_seconds)
    assert stored_file.leased_until
    assert before_renewal + lease <= stored_file.leased_until <= after_renewal + lease

    # Nothing else changed, `times_claimed`, `claimed_at` and `state_updated` included
    assert stored_file.model_dump(exclude={"leased_until"}) == file.model_dump(
        exclude={"leased_until"}
    )


@pytest.mark.parametrize(
    "case, reason",
    [
        ("other_claimant", "no longer holds the lease"),
        ("interrogated", "no longer waiting"),
        ("cancelled", "no longer waiting"),
        ("hold_cap", "reached the hold cap"),
    ],
)
async def test_renew_lease_refused(rig: JointRig, case: str, reason: str):
    """Test that a renewal is refused with the reason, and changes nothing, when the
    caller no longer holds the lease, the file is no longer waiting, or the claim has
    reached the hold cap.
    """
    # Lease a file to the caller, then break one condition of the renewal
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB1)
    give_lease(file)
    file.leased_by = claimant_id
    if case == "other_claimant":
        # Another instance claimed the file after the caller's lease ran out
        file.leased_by = uuid4()
    elif case == "interrogated":
        # The interrogation was already reported
        file.state = "interrogated"
        file.interrogated = True
    elif case == "cancelled":
        # The upload was cancelled while the file was leased
        file.state = "cancelled"
    else:
        # The file was claimed a whole hold cap ago
        file.claimed_at = now_utc_ms_prec() - timedelta(
            seconds=rig.config.max_lease_hold_seconds
        )
    await rig.file_dao.insert(file)

    with pytest.raises(InterrogationHandlerPort.RenewalRefusedError, match=reason):
        await rig.interrogation_handler.renew_lease(
            storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
        )

    # The refused renewal left the file untouched
    assert await rig.file_dao.get_by_id(file.id) == file


@pytest.mark.parametrize(
    "file_is_stored", [False, True], ids=["unknown_file", "other_storage_alias"]
)
async def test_renew_lease_file_not_found(rig: JointRig, file_is_stored: bool):
    """Test that a renewal of an unknown file, or of a file of another storage alias,
    raises `FileNotFoundError` and changes nothing.
    """
    # The file belongs to HUB2, but HUB1 asks to renew it below
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB2)
    give_lease(file)
    file.leased_by = claimant_id
    if file_is_stored:
        await rig.file_dao.insert(file)

    with pytest.raises(InterrogationHandlerPort.FileNotFoundError):
        await rig.interrogation_handler.renew_lease(
            storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
        )

    # HUB2's file was left untouched
    if file_is_stored:
        assert await rig.file_dao.get_by_id(file.id) == file


async def test_renew_lease_after_losing_a_race(
    rig: JointRig, monkeypatch: pytest.MonkeyPatch
):
    """Test that a late renewal that loses the race to a claim reads the file again
    and is refused, leaving the file to the new holder.
    """
    # Skip the wait between retries
    monkeypatch.setattr("hexkit.protocols.dao.sleep", AsyncMock())

    # Lease a file to the caller and let the lease run out, so a rival can claim it
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB1)
    give_lease(file)
    file.leased_by = claimant_id
    file.leased_until = now_utc_ms_prec() - timedelta(seconds=1)
    await rig.file_dao.insert(file)

    # Keep the real update, to restore it and to write with it
    rival_claimant_id = uuid4()
    update = rig.file_dao.update

    async def update_after_claim(
        dto: models.FileUnderInterrogation,
        *,
        precondition: Mapping[str, Any] | None = None,
    ) -> None:
        """Let a rival claim the file just before the write, once"""
        # Restore the real update first, so the rival's claim and the retry use it
        monkeypatch.setattr(rig.file_dao, "update", update)
        # The rival claims the file between the renewal's read and write
        await rig.interrogation_handler.claim_file(
            storage_alias=HUB1, claimant_id=rival_claimant_id
        )
        # The file changed since the read, so this write fails its precondition
        await update(dto, precondition=precondition)

    # Make the renewal's first write lose the race
    monkeypatch.setattr(rig.file_dao, "update", update_after_claim)

    # The retry reads the file again, sees the rival's lease and refuses
    with pytest.raises(
        InterrogationHandlerPort.RenewalRefusedError, match="no longer holds the lease"
    ):
        await rig.interrogation_handler.renew_lease(
            storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
        )

    # The rival keeps the lease
    assert (await rig.file_dao.get_by_id(file.id)).leased_by == rival_claimant_id


@pytest.mark.parametrize(
    "times_claimed, base_multiple",
    [(1, 1), (2, 2), (3, 4), (30, None)],
    ids=["first_claim", "second_claim", "third_claim", "capped"],
)
async def test_release_file(
    rig: JointRig, times_claimed: int, base_multiple: int | None
):
    """Test that a release by the holder backs the file off and clears `leased_by`
    and `claimed_at`. The backoff doubles with each claim, up to the cap.
    """
    # Lease a file to the caller, claimed the given number of times
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB1)
    give_lease(file)
    file.leased_by = claimant_id
    file.times_claimed = times_claimed
    await rig.file_dao.insert(file)

    # Timestamps on both sides of the release bound the end of the backoff
    before_release = now_utc_ms_prec()
    await rig.interrogation_handler.release_file(
        storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
    )
    after_release = now_utc_ms_prec()

    # The backoff runs from the release: a multiple of the base, or the cap
    config = rig.config
    backoff = timedelta(
        seconds=config.claim_backoff_cap_seconds
        if base_multiple is None
        else config.claim_backoff_base_seconds * base_multiple
    )
    stored_file = await rig.file_dao.get_by_id(file.id)
    assert stored_file.leased_until
    assert before_release + backoff <= stored_file.leased_until
    assert stored_file.leased_until <= after_release + backoff

    # The holder and claim time are cleared, and nothing else changed
    assert stored_file.leased_by is None
    assert stored_file.claimed_at is None
    lease_fields = {"leased_until", "leased_by", "claimed_at"}
    assert stored_file.model_dump(exclude=lease_fields) == file.model_dump(
        exclude=lease_fields
    )


async def test_release_file_repeated(rig: JointRig, caplog: pytest.LogCaptureFixture):
    """Test that releasing a file again changes nothing and logs no warning, as a
    retried release would.
    """
    # Lease a file to the caller and release it once
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB1)
    give_lease(file)
    file.leased_by = claimant_id
    await rig.file_dao.insert(file)
    await rig.interrogation_handler.release_file(
        storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
    )
    released_file = await rig.file_dao.get_by_id(file.id)

    # Release it again, as a retry of the same release would
    with caplog.at_level(logging.DEBUG, logger="fis.core.interrogation"):
        await rig.interrogation_handler.release_file(
            storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
        )

    # The backoff of the first release holds, and nothing was worth a warning
    assert await rig.file_dao.get_by_id(file.id) == released_file
    assert not [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ]


async def test_release_file_by_non_holder(
    rig: JointRig, caplog: pytest.LogCaptureFixture
):
    """Test that a release by a caller that no longer holds the lease changes nothing
    and logs a warning that names the holder.
    """
    # Lease a file to another claimant, as a claim after the caller's lease ran out
    #  would
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB1)
    give_lease(file)
    await rig.file_dao.insert(file)

    with caplog.at_level(logging.INFO, logger="fis.core.interrogation"):
        await rig.interrogation_handler.release_file(
            storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
        )

    # The holder keeps the lease untouched
    assert await rig.file_dao.get_by_id(file.id) == file

    # One warning names both claimants
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert f"Claimant {claimant_id} released file {file.id}" in warnings[0]
    assert f"claimant {file.leased_by} holds the lease" in warnings[0]


@pytest.mark.parametrize(
    "file_is_stored", [False, True], ids=["unknown_file", "other_storage_alias"]
)
async def test_release_file_not_found(rig: JointRig, file_is_stored: bool):
    """Test that a release of an unknown file, or of a file of another storage alias,
    raises `FileNotFoundError` and changes nothing.
    """
    # The file belongs to HUB2, but HUB1 asks to release it below
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB2)
    give_lease(file)
    file.leased_by = claimant_id
    if file_is_stored:
        await rig.file_dao.insert(file)

    with pytest.raises(InterrogationHandlerPort.FileNotFoundError):
        await rig.interrogation_handler.release_file(
            storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
        )

    # HUB2's file was left untouched
    if file_is_stored:
        assert await rig.file_dao.get_by_id(file.id) == file


async def test_renew_lease_after_release(rig: JointRig):
    """Test that a renewal after the caller's own release is refused, so it can't
    turn the backoff back into a lease.
    """
    # Lease a file to the caller and release it
    claimant_id = uuid4()
    file = create_file_under_interrogation(HUB1)
    give_lease(file)
    file.leased_by = claimant_id
    await rig.file_dao.insert(file)
    await rig.interrogation_handler.release_file(
        storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
    )
    released_file = await rig.file_dao.get_by_id(file.id)

    # A late renewal from the same caller is refused
    with pytest.raises(
        InterrogationHandlerPort.RenewalRefusedError, match="no longer holds the lease"
    ):
        await rig.interrogation_handler.renew_lease(
            storage_alias=HUB1, file_id=file.id, claimant_id=claimant_id
        )

    # The backoff holds
    assert await rig.file_dao.get_by_id(file.id) == released_file
