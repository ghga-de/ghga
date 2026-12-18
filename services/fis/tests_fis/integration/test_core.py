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

"""Integration tests for the core"""

import asyncio
import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from fis.constants import CLAIM_CANDIDATE_COUNT, FILES_COLLECTION
from fis.core import models
from fis.ports.inbound.interrogation import InterrogationHandlerPort
from fis.ports.outbound.dao import ResourceNotFoundError
from hexkit.providers.mongodb import ConfiguredMongoClient
from hexkit.utils import now_utc_ms_prec
from tests_fis.fixtures.ekss_api import DEPOSITED_SECRET_ID
from tests_fis.fixtures.joint import JointFixture
from tests_fis.fixtures.utils import create_file_under_interrogation

pytestmark = pytest.mark.asyncio

HUB1 = "HUB1"


async def test_typical_journey(joint_fixture: JointFixture):
    """Test the typical path of receiving a FileUpload event through archival."""
    # Create a FileUnderInterrogation and publish it to the file uploads topic
    file = create_file_under_interrogation("HUB1")
    file.state = "inbox"
    topic = joint_fixture.config.file_upload_topic
    await joint_fixture.kafka.publish_event(
        payload=file.model_dump(),
        type_="upserted",
        topic=topic,
        key=str(file.id),
    )

    # Consume the file upload event
    await joint_fixture.outbox_consumer.run(forever=False)

    # Verify that the file was stored in the database
    _ = await joint_fixture.file_dao.get_by_id(file.id)

    # Get a list of files for hub1 that need to be interrogated
    files_to_interrogate = (
        await joint_fixture.interrogation_handler.get_files_not_yet_interrogated(
            storage_alias="HUB1"
        )
    )
    assert len(files_to_interrogate) == 1
    assert files_to_interrogate[0].id == file.id

    # Verify that unknown object IDs aren't considered removable
    reencrypted_object_id = uuid4()
    assert (
        await joint_fixture.interrogation_handler.get_removable_object_ids(
            storage_alias=HUB1, object_ids=[reencrypted_object_id]
        )
        == []
    )

    # Submit a successful interrogation report and check for the published event
    # (the EKSS call is served by the mock router mounted in the joint fixture)
    interrogation_topic = joint_fixture.config.file_interrogations_topic
    async with joint_fixture.kafka.record_events(
        in_topic=interrogation_topic
    ) as recorder:
        success_report = models.InterrogationReportWithSecret(
            file_id=file.id,
            storage_alias=file.storage_alias,
            bucket_id="interrogation1",
            object_id=reencrypted_object_id,
            interrogated_at=now_utc_ms_prec(),
            passed=True,
            secret=b"secret_data_here",
            encrypted_parts_md5=["abc123", "def456"],
            encrypted_parts_sha256=["sha256_1", "sha256_2"],
            encrypted_size=1234,
        )
        await joint_fixture.interrogation_handler.handle_interrogation_report(
            storage_alias=HUB1, report=success_report
        )

    # Verify the interrogation success event was published
    assert len(recorder.recorded_events) == 1
    event = recorder.recorded_events[0]
    assert event.type_ == "interrogation_success"
    assert event.payload["file_id"] == str(file.id)
    assert event.payload["secret_id"] == DEPOSITED_SECRET_ID

    # Verify that the file in the database now says "interrogated"
    file_in_db = await joint_fixture.file_dao.get_by_id(file.id)
    assert file_in_db.interrogated
    assert file_in_db.state == "interrogated"

    # Verify that calling the 'new uploads' endpoint returns an empty list
    assert (
        await joint_fixture.interrogation_handler.get_files_not_yet_interrogated(
            storage_alias="HUB1"
        )
    ) == []

    # The recorded object stays unremovable until the file is archived
    assert (
        await joint_fixture.interrogation_handler.get_removable_object_ids(
            storage_alias=HUB1, object_ids=[reencrypted_object_id]
        )
        == []
    )

    # Publish a File Upload event that indicates the file was archived, carrying the
    #  re-encrypted object ID as UCS does
    archived_file = file.model_copy(update={"object_id": reencrypted_object_id})
    archived_file.state = "archived"
    archived_file.state_updated = now_utc_ms_prec()
    await joint_fixture.kafka.publish_event(
        payload=archived_file.model_dump(),
        type_="upserted",
        topic=topic,
        key=str(file.id),
    )

    # Consume the archived event
    await joint_fixture.outbox_consumer.run(forever=False)

    # Verify that the file in the database now says "archived" and can_remove = True
    file_in_db = await joint_fixture.file_dao.get_by_id(file.id)
    assert file_in_db.can_remove
    assert file_in_db.interrogated  # triple check that this wasn't overwritten to False
    assert file_in_db.state == "archived"

    # The re-encrypted object is now removable
    assert await joint_fixture.interrogation_handler.get_removable_object_ids(
        storage_alias=HUB1, object_ids=[reencrypted_object_id]
    ) == [reencrypted_object_id]


@pytest.mark.parametrize(
    "state,expected_log_level,expected_msg_fragment",
    [
        ("cancelled", logging.INFO, "before the upload was finished"),
        ("failed", logging.INFO, "before the upload was finished"),
        ("interrogated", logging.WARNING, "This is unexpected"),
        ("awaiting_archival", logging.WARNING, "This is unexpected"),
        ("archived", logging.WARNING, "This is unexpected"),
    ],
)
async def test_failure_before_inbox(
    joint_fixture: JointFixture,
    caplog,
    state,
    expected_log_level,
    expected_msg_fragment,
):
    """Ensure FIS properly handles FileUpload events whose state skipped 'inbox'.

    For 'cancelled' and 'failed', this is an expected edge case (the upload failed
    before it was ever staged). For 'interrogated', 'awaiting_archival', and
    'archived', it is unexpected but should still be handled gracefully (log +
    ignore rather than raise).

    The test publishes an 'init' event (which FIS ignores and does not store) and
    then a second event with the target state. It verifies that:
    - no record was ever written to the DB for the file
    - the appropriate log message was emitted at the correct level
    """
    file = create_file_under_interrogation("HUB1")
    file.state = "init"
    topic = joint_fixture.config.file_upload_topic
    await joint_fixture.kafka.publish_event(
        payload=file.model_dump(),
        type_="upserted",
        topic=topic,
        key=str(file.id),
    )

    # Consume the init file upload event — FIS should ignore it
    await joint_fixture.outbox_consumer.run(forever=False)

    file.state = state
    await joint_fixture.kafka.publish_event(
        payload=file.model_dump(),
        type_="upserted",
        topic=topic,
        key=str(file.id),
    )

    with caplog.at_level(expected_log_level, logger="fis.core.interrogation"):
        await joint_fixture.outbox_consumer.run(forever=False)

    # The file should never have been written to the DB
    with pytest.raises(ResourceNotFoundError):
        await joint_fixture.file_dao.get_by_id(file.id)

    # Verify the expected log message was emitted at the right level
    assert any(
        record.levelno == expected_log_level and expected_msg_fragment in record.message
        for record in caplog.records
    )


async def test_concurrent_claims(joint_fixture: JointFixture):
    """Twice as many concurrent claims as waiting files lease each file exactly once,
    and the other claims get nothing.

    Only MongoDB can prove that the precondition stops two claims from leasing the
    same file.
    """
    files = [
        create_file_under_interrogation(HUB1) for _ in range(CLAIM_CANDIDATE_COUNT)
    ]
    for file in files:
        await joint_fixture.file_dao.insert(file)
    handler = joint_fixture.interrogation_handler
    claimant_ids = [uuid4() for _ in range(2 * len(files))]

    claimed_files = await asyncio.gather(
        *(
            handler.claim_file(storage_alias=HUB1, claimant_id=claimant_id)
            for claimant_id in claimant_ids
        )
    )

    holders = {
        claimed_file.id: claimant_id
        for claimant_id, claimed_file in zip(claimant_ids, claimed_files, strict=True)
        if claimed_file
    }
    assert claimed_files.count(None) == len(files)
    assert sorted(holders) == sorted(file.id for file in files)
    # A second lease of a file would have overwritten `leased_by`
    for file_id, claimant_id in holders.items():
        stored_file = await joint_fixture.file_dao.get_by_id(file_id)
        assert stored_file.leased_by == claimant_id
        assert stored_file.times_claimed == 1

    for claimed_file in filter(None, claimed_files):
        object_id = claimed_file.reencrypted_object_id
        record = await joint_fixture.object_ledger_dao.get_by_id(object_id)
        assert record.file_id == claimed_file.id


async def test_renewal_racing_a_claim(
    joint_fixture: JointFixture,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """A late renewal and a claim race for the same file: exactly one wins, and the
    file ends up leased to the winner.

    Only MongoDB can prove that the precondition stops both from succeeding. A `Barrier`
    holds each side's first write until both have read the file, because otherwise
    the renewal finishes before the claim reads it and the writes never race.
    """
    # Lease a file to the holder and let the lease run out, so a claim can take it
    holder_id = uuid4()
    file = create_file_under_interrogation(HUB1)
    file.claimed_at = now_utc_ms_prec() - timedelta(
        seconds=joint_fixture.config.lease_duration_seconds + 60
    )
    file.leased_until = now_utc_ms_prec() - timedelta(seconds=60)
    file.leased_by = holder_id
    file.times_claimed = 1
    await joint_fixture.file_dao.insert(file)

    # Left alone, the renewal finishes before the claim reads the file. Holding each
    #  side's first write until both have read it makes the two writes race.
    both_have_read = asyncio.Barrier(2)
    # Keep the real update to write with
    update = joint_fixture.file_dao.update
    held_writes = 0

    async def update_after_both_reads(
        dto: models.FileUnderInterrogation,
        *,
        precondition: Mapping[str, Any] | None = None,
    ) -> None:
        """Wait for the other side's read before the first write, then write"""
        nonlocal held_writes
        # Only the first write of each side waits, so the loser's retry goes through
        if held_writes < 2:
            held_writes += 1
            await both_have_read.wait()
        await update(dto, precondition=precondition)

    # Route the handler's writes through the barrier
    monkeypatch.setattr(joint_fixture.file_dao, "update", update_after_both_reads)

    # The holder renews while a rival claims
    handler = joint_fixture.interrogation_handler
    rival_id = uuid4()
    with caplog.at_level(logging.DEBUG, logger="fis.core.interrogation"):
        renewal, claimed_file = await asyncio.gather(
            handler.renew_lease(
                storage_alias=HUB1, file_id=file.id, claimant_id=holder_id
            ),
            handler.claim_file(storage_alias=HUB1, claimant_id=rival_id),
            return_exceptions=True,
        )

    # The writes did race: the loser's write failed its precondition once
    races = [
        record
        for record in caplog.records
        if record.getMessage().startswith("Detected race condition")
    ]
    assert len(races) == 1

    # Exactly one won, and the loser got a refusal or nothing, not an error
    renewal_won = renewal is None
    claim_won = isinstance(claimed_file, models.BaseFileInformation)
    assert renewal_won != claim_won
    if claim_won:
        assert isinstance(renewal, InterrogationHandlerPort.RenewalRefusedError)
    else:
        assert claimed_file is None

    # The file is leased to the winner, and only a won claim counts as a claim
    stored_file = await joint_fixture.file_dao.get_by_id(file.id)
    assert stored_file.leased_by == (rival_id if claim_won else holder_id)
    assert stored_file.times_claimed == (2 if claim_won else 1)


async def test_claim_file_without_lease_fields(joint_fixture: JointFixture):
    """A file stored before FIS kept leases, with no lease fields at all, can be
    claimed, so the lease fields need no migration.
    """
    file = create_file_under_interrogation(HUB1)
    await joint_fixture.file_dao.insert(file)
    with ConfiguredMongoClient(config=joint_fixture.config) as client:
        client[joint_fixture.config.db_name][FILES_COLLECTION].update_one(
            {"_id": file.id},
            {
                "$unset": dict.fromkeys(
                    ["leased_until", "leased_by", "claimed_at", "times_claimed"], ""
                )
            },
        )

    claimant_id = uuid4()
    claimed_file = await joint_fixture.interrogation_handler.claim_file(
        storage_alias=HUB1, claimant_id=claimant_id
    )

    assert claimed_file
    assert claimed_file.id == file.id
    stored_file = await joint_fixture.file_dao.get_by_id(file.id)
    assert stored_file.leased_by == claimant_id
    assert stored_file.times_claimed == 1


async def test_fill_box_id_without_lease_fields(joint_fixture: JointFixture):
    """A file stored before FIS kept the box ID or leases, with none of those fields,
    gets its box ID filled in, despite the precondition on that write.
    """
    file = create_file_under_interrogation(HUB1)
    await joint_fixture.file_dao.insert(file)
    with ConfiguredMongoClient(config=joint_fixture.config) as client:
        client[joint_fixture.config.db_name][FILES_COLLECTION].update_one(
            {"_id": file.id},
            {
                "$unset": dict.fromkeys(
                    [
                        "box_id",
                        "leased_until",
                        "leased_by",
                        "claimed_at",
                        "times_claimed",
                    ],
                    "",
                )
            },
        )

    # Outdated, so the box ID write is the only write
    republished_file = file.model_copy(
        update={
            "state": "archived",
            "state_updated": file.state_updated - timedelta(hours=1),
        }
    )
    await joint_fixture.interrogation_handler.process_file_upload(file=republished_file)

    stored_file = await joint_fixture.file_dao.get_by_id(file.id)
    assert stored_file.box_id == file.box_id
