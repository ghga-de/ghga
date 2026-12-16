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

"""Integration tests for the Interrogator class"""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from typing import cast
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx2
import pytest
from pydantic import UUID4, SecretBytes

from dhfs.adapters.outbound.http import ConnectionFailedError
from dhfs.adapters.outbound.s3 import S3Client
from dhfs.core.interrogator import Interrogator
from dhfs.core.models import FileUpload
from dhfs.ports.outbound.central import CentralClientPort
from dhfs.ports.outbound.interrogator import InterrogatorPort
from dhfs.ports.outbound.s3 import S3ClientPort
from ghga_service_commons.http.mock_api import (
    ResponseHandler,
    fail_to_connect,
    respond,
)
from tests.fixtures.central_api import CentralApiMock
from tests.fixtures.joint import JointFixture
from tests.fixtures.utils import (
    EncryptedObject,
    get_encrypted_object,
    make_file_upload,
    upload_encrypted_object,
)

PART_SIZE = 6 * (1024**2)  # 6291456 bytes
INBOX = "inbox1"
RENEWAL_INTERVAL = 0.05  # seconds, in place of the 4 minutes DHFS waits
REFUSAL_REASON = "The caller no longer holds the lease."
TEST_TIMEOUT_SECONDS = 30  # fails a test fast where a broken renewal would hang it


pytestmark = pytest.mark.asyncio


async def test_interrogate_new_files(joint_fixture: JointFixture, caplog):
    """Test the interrogation process for two files: the first claimed with an issued
    object ID, the second without one, as from a FIS that predates issuing IDs
    """
    # Create the inbox bucket
    config = joint_fixture.config
    await joint_fixture.s3.storage.create_bucket(INBOX)

    # Add files to the inbox, only the first with an issued object ID
    object_ids = sorted([str(uuid4()) for _ in range(2)])
    issued_object_id = uuid4()
    file_uploads: list[FileUpload] = []
    for object_id, reencrypted_object_id in zip(
        object_ids, [issued_object_id, None], strict=True
    ):
        encrypted_object = get_encrypted_object(
            part_size=PART_SIZE, file_size=int(PART_SIZE * 2.5)
        )
        await upload_encrypted_object(
            bucket_id=INBOX,
            object_id=object_id,
            storage=joint_fixture.s3.storage,
            encrypted_object=encrypted_object,
        )
        file_uploads.append(
            FileUpload(
                id=uuid4(),
                decrypted_sha256=encrypted_object.checksums.unencrypted_sha256.hexdigest(),
                storage_alias=config.storage_alias,
                bucket_id=INBOX,
                object_id=UUID(object_id),
                decrypted_size=encrypted_object.unencrypted_size,
                encrypted_size=encrypted_object.encrypted_size,
                part_size=PART_SIZE,
                reencrypted_object_id=reencrypted_object_id,
            )
        )

    # Create the interrogation bucket so the re-encrypted files have a place to go
    interrogation = joint_fixture.config.interrogation_bucket_id
    await joint_fixture.s3.storage.create_bucket(interrogation)

    # Serve the files one per claim
    joint_fixture.central_api.serve_claims(file_uploads)

    # Process all files, one per round, until no file is left to claim
    with caplog.at_level("INFO"):
        assert await joint_fixture.interrogator.interrogate_new_files()
        assert await joint_fixture.interrogator.interrogate_new_files()
        assert not await joint_fixture.interrogator.interrogate_new_files()

    # Check the interrogation bucket
    s3_client: S3Client = joint_fixture.interrogator._s3_client  # type: ignore
    interrogation_files = set(await s3_client.list_files_in_interrogation_bucket())

    assert interrogation_files.isdisjoint(object_ids)
    assert interrogation_files.isdisjoint(f.id for f in file_uploads)

    # Verify that we received reports for all files
    received_reports = joint_fixture.central_api.submitted_reports
    assert len(received_reports) == 2, (
        f"Expected 2 reports, got {len(received_reports)}"
    )

    # Files are processed one per round, so the reports arrive in claim order.
    assert [report["file_id"] for report in received_reports] == [
        str(f.id) for f in file_uploads
    ]
    reports_by_file_id = {report["file_id"]: report for report in received_reports}

    # The first object and its report carry the issued ID, the second a generated one
    issued_report, generated_report = received_reports
    assert issued_report["object_id"] == str(issued_object_id)
    assert generated_report["object_id"] != str(issued_object_id)
    assert interrogation_files == {
        issued_report["object_id"],
        generated_report["object_id"],
    }

    # Only the claim without an issued object ID logs a warning
    missing_id_warnings = [
        record
        for record in caplog.records
        if record.levelname == "WARNING"
        and "carries no re-encrypted object ID" in record.message
    ]
    assert [record.file_id for record in missing_id_warnings] == [file_uploads[1].id]

    # Verify each report has the correct structure for successful interrogation
    for file_upload in file_uploads:
        report = reports_by_file_id[str(file_upload.id)]
        assert report["storage_alias"] == file_upload.storage_alias
        assert report["bucket_id"] == config.interrogation_bucket_id
        assert report["passed"] is True
        assert report["reason"] is None
        assert report["interrogated_at"] is not None
        assert report["secret"] is not None
        assert isinstance(report["encrypted_parts_md5"], list)
        assert len(report["encrypted_parts_md5"]) > 0
        assert isinstance(report["encrypted_parts_sha256"], list)
        assert len(report["encrypted_parts_sha256"]) > 0
        assert report["wall_time_seconds"] >= 0
        assert set(report["stage_seconds"]) == {
            "download",
            "decrypt",
            "reencrypt",
            "verify",
            "digest",
            "fold",
            "upload",
        }
        assert all(seconds >= 0 for seconds in report["stage_seconds"].values())

    # Verify the per-file phase-timing log was emitted for each file
    phase_timing_logs = [
        record
        for record in caplog.records
        if "Re-encryption process complete" in record.message
    ]
    assert len(phase_timing_logs) == len(file_uploads), (
        "Expected one phase-timing log per file"
    )
    expected_float_fields = (
        "download_s",
        "decrypt_s",
        "reencrypt_s",
        "verify_s",
        "upload_s",
        "total_s",
    )
    for log_record in phase_timing_logs:
        for field in expected_float_fields:
            assert hasattr(log_record, field), f"Missing structured field: {field}"
            assert isinstance(getattr(log_record, field), float)
    expected_int_fields = (
        "download_mib_per_s",
        "decrypt_mib_per_s",
        "reencrypt_mib_per_s",
        "verify_mib_per_s",
        "upload_mib_per_s",
        "total_mib_per_s",
    )
    for log_record in phase_timing_logs:
        for field in expected_int_fields:
            assert hasattr(log_record, field), f"Missing structured field: {field}"
            assert isinstance(getattr(log_record, field), int)


async def test_report_failure(joint_fixture: JointFixture):
    """Test the content sent by .report_failure()"""
    config = joint_fixture.config

    # Generate a test file ID and failure reason
    file_id = uuid4()
    failure_reason = "Test failure: File decryption failed"

    # Call report_failure
    assert await joint_fixture.interrogator.report_failure(
        file_id=file_id, reason=failure_reason
    )

    # Verify the one report was submitted
    [payload] = joint_fixture.central_api.submitted_reports

    # Verify the payload structure and content
    assert payload["file_id"] == str(file_id)
    assert payload["storage_alias"] == config.storage_alias
    assert payload["passed"] is False
    assert payload["reason"] == failure_reason
    assert payload["interrogated_at"] is not None
    assert payload["secret"] is None
    assert payload["encrypted_parts_md5"] is None
    assert payload["encrypted_parts_sha256"] is None


async def test_api_down_during_report_submission(joint_fixture: JointFixture):
    """Test that a failed report submission does not raise and leaves the
    re-encrypted file in the interrogation bucket so it is not re-processed
    with a different secret on the next invocation.
    """
    # Create the inbox bucket
    config = joint_fixture.config
    await joint_fixture.s3.storage.create_bucket(INBOX)

    # Add a file to the inbox
    object_id = str(uuid4())
    encrypted_object = get_encrypted_object(
        part_size=PART_SIZE, file_size=int(PART_SIZE * 2.5)
    )
    await upload_encrypted_object(
        bucket_id=INBOX,
        object_id=object_id,
        storage=joint_fixture.s3.storage,
        encrypted_object=encrypted_object,
    )

    # Claim the file with an issued object ID, so we can check for it later
    interrogation_object_id = uuid4()
    file_upload = FileUpload(
        id=uuid4(),
        decrypted_sha256=encrypted_object.checksums.unencrypted_sha256.hexdigest(),
        storage_alias=config.storage_alias,
        bucket_id=INBOX,
        object_id=UUID(object_id),
        decrypted_size=encrypted_object.unencrypted_size,
        encrypted_size=encrypted_object.encrypted_size,
        part_size=PART_SIZE,
        reencrypted_object_id=interrogation_object_id,
    )

    # Create the interrogation bucket
    interrogation = config.interrogation_bucket_id
    await joint_fixture.s3.storage.create_bucket(interrogation)

    # Serve the file to the claim
    joint_fixture.central_api.serve_claims([file_upload])

    # Mock the report submission endpoint to fail (simulating API down)
    joint_fixture.central_api.on_submit_report = respond(503)

    # Processing should complete without raising despite the failed submission, and
    #  the round still counts, because the file stays leased to this instance
    assert await joint_fixture.interrogator.interrogate_new_files()

    # Verify the re-encrypted file is still in the interrogation bucket
    s3_client: S3Client = joint_fixture.interrogator._s3_client  # type: ignore
    interrogation_files = await s3_client.list_files_in_interrogation_bucket()

    assert interrogation_files == [str(interrogation_object_id)], (
        "Re-encrypted file should remain in the interrogation bucket after a"
        " failed report submission"
    )


async def test_file_not_in_inbox(joint_fixture: JointFixture, caplog):
    """Make sure we abort the interrogation without reporting failure if an
    expected file isn't found in the inbox.
    """
    # Create the inbox bucket
    config = joint_fixture.config
    await joint_fixture.s3.storage.create_bucket(INBOX)

    file_upload = FileUpload(
        id=uuid4(),
        decrypted_sha256="abc123",
        storage_alias=config.storage_alias,
        bucket_id=INBOX,
        object_id=uuid4(),
        decrypted_size=1024,
        encrypted_size=1228,
        part_size=PART_SIZE,
    )

    # Serve the file to the claim
    joint_fixture.central_api.serve_claims([file_upload])

    # Try to interrogate - will get a log about it but no error (so dhfs can continue)
    err_msg = (
        f"File {file_upload.id}: Unable to conclusively process file - will retry"
        + f" later. Reason: The file {file_upload.id}, under object ID"
        + f" {file_upload.object_id} was not found in the inbox"
    )
    with caplog.at_level("WARNING"):
        caplog.clear()
        claimed_a_file = await joint_fixture.interrogator.interrogate_new_files()
    assert err_msg in caplog.text
    # The round still counts, because the file was claimed
    assert claimed_a_file

    # The file was released, so it can be claimed again after a backoff
    assert joint_fixture.central_api.released_file_ids == [str(file_upload.id)]


async def test_file_decryption_error(joint_fixture: JointFixture):
    """Make sure that after a decryption problem we stop interrogation, abort the
    active upload, and report failure to the central API.
    """
    # Create the inbox bucket
    config = joint_fixture.config
    await joint_fixture.s3.storage.create_bucket(INBOX)

    # Create an encrypted object but corrupt its content to cause decryption failure
    object_id = str(uuid4())
    encrypted_object = get_encrypted_object(
        part_size=PART_SIZE, file_size=int(PART_SIZE * 2.5)
    )

    # Corrupt the encrypted content (but keep the envelope intact)
    corrupted_data = bytearray(encrypted_object.data)
    # Corrupt some bytes in the encrypted content after the envelope
    corruption_start = encrypted_object.offset + 100
    for i in range(corruption_start, corruption_start + 50):
        corrupted_data[i] = (corrupted_data[i] + 1) % 256

    # Create a corrupted EncryptedObject with the same metadata but corrupted data
    corrupted_object = EncryptedObject(
        checksums=encrypted_object.checksums,
        unencrypted_size=encrypted_object.unencrypted_size,
        encrypted_size=encrypted_object.encrypted_size,
        part_size=encrypted_object.part_size,
        offset=encrypted_object.offset,
        data=bytes(corrupted_data),
    )

    # Upload the object
    await upload_encrypted_object(
        bucket_id=INBOX,
        object_id=object_id,
        storage=joint_fixture.s3.storage,
        encrypted_object=corrupted_object,
    )

    file_upload = FileUpload(
        id=uuid4(),
        decrypted_sha256=encrypted_object.checksums.unencrypted_sha256.hexdigest(),
        storage_alias=config.storage_alias,
        bucket_id=INBOX,
        object_id=UUID(object_id),
        decrypted_size=encrypted_object.unencrypted_size,
        encrypted_size=encrypted_object.encrypted_size,
        part_size=PART_SIZE,
    )

    # Create the interrogation bucket
    interrogation = config.interrogation_bucket_id
    await joint_fixture.s3.storage.create_bucket(interrogation)

    # Serve the file to the claim
    joint_fixture.central_api.serve_claims([file_upload])

    # Process files - should handle the decryption error gracefully
    assert await joint_fixture.interrogator.interrogate_new_files()

    # Verify that a failure report was submitted
    [report] = joint_fixture.central_api.submitted_reports
    assert report["passed"] is False, "Report should indicate failure"
    assert report["file_id"] == str(file_upload.id)

    # The important thing is that passed=False and a report was submitted
    assert report["reason"] is not None, "Reason field should exist"
    assert report["wall_time_seconds"] is None
    assert report["stage_seconds"] is None

    # Verify that the interrogation bucket is empty (upload was aborted/cleaned up)
    s3_client: S3Client = joint_fixture.interrogator._s3_client  # type: ignore
    interrogation_files = await s3_client.list_files_in_interrogation_bucket()
    assert interrogation_files == [], (
        "Interrogation bucket should be empty after decryption failure"
    )


async def test_etag_doesnt_match_local_md5(
    joint_fixture: JointFixture, monkeypatch, caplog
):
    """Make sure that an ETag mismatch is treated as an inconclusive error.

    A mismatch here most likely indicates a problem on our end (the file passed
    checks in the Upload Controller Service), so we do NOT report failure to the
    Central API. Instead we log a warning, clean up the re-encrypted object, and
    let the file be retried on the next invocation.
    """
    # Create the inbox bucket
    config = joint_fixture.config
    await joint_fixture.s3.storage.create_bucket(INBOX)

    # Add a file to the inbox
    object_id = str(uuid4())
    encrypted_object = get_encrypted_object(
        part_size=PART_SIZE, file_size=int(PART_SIZE * 2.5)
    )
    await upload_encrypted_object(
        bucket_id=INBOX,
        object_id=object_id,
        storage=joint_fixture.s3.storage,
        encrypted_object=encrypted_object,
    )
    file_upload = FileUpload(
        id=uuid4(),
        decrypted_sha256=encrypted_object.checksums.unencrypted_sha256.hexdigest(),
        storage_alias=config.storage_alias,
        bucket_id=INBOX,
        object_id=UUID(object_id),
        decrypted_size=encrypted_object.unencrypted_size,
        encrypted_size=encrypted_object.encrypted_size,
        part_size=PART_SIZE,
    )

    # Create the interrogation bucket
    interrogation = config.interrogation_bucket_id
    await joint_fixture.s3.storage.create_bucket(interrogation)

    # Serve the file to the claim
    joint_fixture.central_api.serve_claims([file_upload])

    # Patch complete_upload to return a wrong ETag, simulating an S3 integrity mismatch
    s3_client: S3Client = joint_fixture.interrogator._s3_client  # type: ignore
    original_complete = s3_client.complete_upload

    async def complete_with_wrong_etag(
        upload_id: str, object_id: str, part_count: int
    ) -> str:
        await original_complete(
            upload_id=upload_id, object_id=object_id, part_count=part_count
        )
        return "wrong-etag-12345-99"

    monkeypatch.setattr(s3_client, "complete_upload", complete_with_wrong_etag)

    with caplog.at_level("INFO"):
        await joint_fixture.interrogator.interrogate_new_files()

    # Verify the ETag mismatch warning was logged
    assert (
        "The S3 ETag (MD5 checksum) doesn't match the locally calculated value."
        in caplog.text
    )

    # Verify the file was cleaned up from the interrogation bucket
    assert "Removed object from the" in caplog.text
    assert "bucket - cleanup complete." in caplog.text

    # Verify the inconclusive-retry warning was logged, and no report was sent
    assert "Unable to conclusively process file - will retry later." in caplog.text
    assert not joint_fixture.central_api.submitted_reports
    assert "Encrypted content checksum did not match the expected value." in caplog.text

    # Verify the file was released instead of waiting out its lease
    assert joint_fixture.central_api.released_file_ids == [str(file_upload.id)]

    # Verify the interrogation bucket is empty after cleanup
    interrogation_files = await s3_client.list_files_in_interrogation_bucket()
    assert interrogation_files == [], (
        "Interrogation bucket should be empty after ETag mismatch cleanup"
    )


@pytest.mark.parametrize("status_code", [400, 404, 409, 500])
async def test_central_api_error_on_claim(
    joint_fixture: JointFixture,
    status_code: int,
    caplog,
):
    """Test that an error response to a claim is logged explicitly, and the round
    claims nothing.
    """
    joint_fixture.central_api.on_claim_file = respond(status_code)

    with caplog.at_level("ERROR"):
        assert not await joint_fixture.interrogator.interrogate_new_files()

    assert "The GHGA Central API returned an error response" in caplog.text


async def test_no_waiting_file_claims_nothing(joint_fixture: JointFixture):
    """A round in which the Central API has no file to claim claims nothing."""
    joint_fixture.central_api.on_claim_file = respond(204)
    assert not await joint_fixture.interrogator.interrogate_new_files()


async def test_central_api_bad_format_on_claim(
    joint_fixture: JointFixture,
    caplog,
):
    """Test that an unparseable response to a claim is logged explicitly, and the
    round claims nothing.
    """
    joint_fixture.central_api.on_claim_file = respond(
        200, json={"not": "a file upload"}
    )

    with caplog.at_level("ERROR"):
        assert not await joint_fixture.interrogator.interrogate_new_files()

    assert (
        "The GHGA Central API returned an unrecognized response format" in caplog.text
    )


@pytest.mark.parametrize("status_code", [400, 404, 409, 500])
async def test_central_api_error_on_report_success(
    joint_fixture: JointFixture,
    status_code: int,
    caplog,
):
    """Test that a non-201 response from submit_interrogation_report in
    report_success() is logged explicitly without raising.
    """
    config = joint_fixture.config
    joint_fixture.central_api.on_submit_report = respond(status_code)

    with caplog.at_level("ERROR"):
        assert not await joint_fixture.interrogator.report_success(
            file_id=uuid4(),
            bucket_id=config.interrogation_bucket_id,
            object_id=uuid4(),
            secret=SecretBytes(b"\x00" * 32),
            encrypted_parts_md5=[],
            encrypted_parts_sha256=[],
            encrypted_size=0,
        )

    assert (
        "The GHGA Central API returned an error response while submitting the file processing report"
        in caplog.text
    )


@pytest.mark.parametrize("status_code", [400, 404, 409, 500])
async def test_central_api_error_on_report_failure(
    joint_fixture: JointFixture,
    status_code: int,
    caplog,
):
    """Test that a non-201 response from submit_interrogation_report in
    report_failure is logged explicitly without raising.
    """
    joint_fixture.central_api.on_submit_report = respond(status_code)

    with caplog.at_level("ERROR"):
        assert not await joint_fixture.interrogator.report_failure(
            file_id=uuid4(), reason="test failure"
        )

    assert (
        "The GHGA Central API returned an error response while submitting the file processing report"
        in caplog.text
    )


async def test_connection_failed_on_report_failure(
    joint_fixture: JointFixture,
    caplog,
):
    """Test that a connection failure during report_failure is logged explicitly
    without raising.
    """
    joint_fixture.central_api.on_submit_report = fail_to_connect()

    with caplog.at_level("ERROR"):
        assert not await joint_fixture.interrogator.report_failure(
            file_id=uuid4(), reason="test failure"
        )

    assert (
        "Unable to reach the GHGA Central API while submitting the file processing report"
        in caplog.text
    )


async def _stage_files(
    joint_fixture: JointFixture, count: int, file_size: int = int(PART_SIZE * 3.5)
) -> list[FileUpload]:
    """Put `count` multipart files in the inbox and serve them one per claim."""
    config = joint_fixture.config
    await joint_fixture.s3.storage.create_bucket(INBOX)
    await joint_fixture.s3.storage.create_bucket(config.interrogation_bucket_id)

    file_uploads: list[FileUpload] = []
    for _ in range(count):
        object_id = str(uuid4())
        encrypted_object = get_encrypted_object(
            part_size=PART_SIZE, file_size=file_size
        )
        await upload_encrypted_object(
            bucket_id=INBOX,
            object_id=object_id,
            storage=joint_fixture.s3.storage,
            encrypted_object=encrypted_object,
        )
        file_uploads.append(
            FileUpload(
                id=uuid4(),
                decrypted_sha256=encrypted_object.checksums.unencrypted_sha256.hexdigest(),
                storage_alias=config.storage_alias,
                bucket_id=INBOX,
                object_id=UUID(object_id),
                decrypted_size=encrypted_object.unencrypted_size,
                encrypted_size=encrypted_object.encrypted_size,
                part_size=PART_SIZE,
            )
        )

    joint_fixture.central_api.serve_claims(file_uploads)
    joint_fixture.central_api.on_submit_report = respond(201, json={})
    return file_uploads


@pytest.mark.parametrize("report_status", [201, 409], ids=["accepted", "rejected"])
@pytest.mark.parametrize("report", ["success", "failure"])
async def test_round_with_a_report_counts_as_claimed(
    joint_fixture: JointFixture,
    monkeypatch: pytest.MonkeyPatch,
    report_status: int,
    report: str,
):
    """A round that claimed a file counts whatever became of its report, because
    the file stays leased and the next claim gets a different one.
    """
    await _stage_files(joint_fixture, count=1)
    joint_fixture.central_api.on_submit_report = respond(report_status)
    if report == "failure":
        monkeypatch.setattr(
            joint_fixture.interrogator,
            "interrogate_file",
            AsyncMock(side_effect=InterrogatorPort.DecryptionError()),
        )

    assert await joint_fixture.interrogator.interrogate_new_files()
    assert len(joint_fixture.central_api.submitted_reports) == 1


async def test_a_round_claims_one_file(joint_fixture: JointFixture):
    """A round claims and processes one file, even when more are waiting.

    Only parts run concurrently, so peak memory tracks `max_concurrent_parts` alone.
    """
    await _stage_files(joint_fixture, count=2)

    assert await joint_fixture.interrogator.interrogate_new_files()

    claims = [
        request
        for request in joint_fixture.central_api.requests
        if request.url.path.endswith("/uploads/claim")
    ]
    assert len(claims) == 1
    assert len(joint_fixture.central_api.submitted_reports) == 1


async def test_part_concurrency_is_bounded(joint_fixture: JointFixture):
    """`max_concurrent_parts` caps how many parts of a file are in flight at once."""
    await _stage_files(joint_fixture, count=1)

    budget = 2
    interrogator = cast(Interrogator, joint_fixture.interrogator)
    interrogator._max_concurrent_parts = budget

    in_flight = 0
    peak = 0
    original_prepare = interrogator._prepare_part

    async def counting_prepare(ctx, **kwargs):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            return await original_prepare(ctx, **kwargs)
        finally:
            in_flight -= 1

    with patch.object(interrogator, "_prepare_part", counting_prepare):
        await interrogator.interrogate_new_files()

    # The file has several parts, so the budget has to actually bind
    assert peak > 1, "test did not exercise any concurrency"
    assert peak <= budget, (
        f"{peak} parts were in flight at once, above the budget of {budget}"
    )


async def test_parts_completing_out_of_order(joint_fixture: JointFixture):
    """Both integrity checks that conclude interrogation are order-sensitive: the
    whole-file SHA-256 over the decrypted content, and the ETag derived from the
    concatenated per-part MD5s. Completing them with the part order deliberately
    inverted is what proves the reordering logic holds.
    """
    # Enough parts that concurrency and the hand-off between them matter
    [file_upload] = await _stage_files(
        joint_fixture, count=1, file_size=int(PART_SIZE * 5.5)
    )
    expected_part_count = len(list(file_upload.calc_encrypted_part_ranges()))
    assert expected_part_count > 1, "test needs a multipart file to be meaningful"

    # Delay earlier parts the most, so downloads finish in reverse order
    interrogator = cast(Interrogator, joint_fixture.interrogator)
    original_download = interrogator._download_part

    async def staggered_download(ctx):
        await asyncio.sleep(0.05 * (expected_part_count - ctx.part_no))
        return await original_download(ctx)

    with patch.object(interrogator, "_download_part", staggered_download):
        await interrogator.interrogate_file(file_upload)

    [report] = joint_fixture.central_api.submitted_reports
    assert report["passed"] is True
    assert len(report["encrypted_parts_md5"]) == expected_part_count
    assert len(report["encrypted_parts_sha256"]) == expected_part_count


async def test_inbox_check_s3_errors_are_translated(joint_fixture: JointFixture):
    """A critical S3 failure on the inbox check must arrive as a CriticalError.

    Untranslated it escapes `interrogate_new_files` as a raw S3 error, past the
    `CriticalError` handler main.py uses to exit the run loop cleanly.
    """
    await _stage_files(joint_fixture, count=1)
    interrogator = cast(Interrogator, joint_fixture.interrogator)

    async def raise_critical(*, file):
        raise S3ClientPort.BucketNotFoundError(bucket_id=file.bucket_id)

    with patch.object(interrogator._s3_client, "get_is_file_in_inbox", raise_critical):
        with pytest.raises(InterrogatorPort.CriticalError):
            await interrogator.interrogate_new_files()


async def test_inbox_check_retryable_s3_errors_do_not_stop_dhfs(
    joint_fixture: JointFixture,
):
    """A non-critical S3 failure becomes InconclusiveError, so DHFS releases the
    file and moves on to the next one.
    """
    file_uploads = await _stage_files(joint_fixture, count=2)
    interrogator = cast(Interrogator, joint_fixture.interrogator)
    seen = 0

    async def raise_operation_error(*, file):
        nonlocal seen
        seen += 1
        raise S3ClientPort.S3OperationError(f"transient failure for {file.id}")

    with patch.object(
        interrogator._s3_client, "get_is_file_in_inbox", raise_operation_error
    ):
        assert await interrogator.interrogate_new_files()
        assert await interrogator.interrogate_new_files()

    # Both files were attempted: the first failure did not stop DHFS
    assert seen == 2

    # Both files were released, in the order they were claimed
    assert joint_fixture.central_api.released_file_ids == [
        str(file_upload.id) for file_upload in file_uploads
    ]


async def test_live_part_tasks_stay_within_the_budget(joint_fixture: JointFixture):
    """A file must not allocate a task per part before any of them runs.

    `adjusted_part_size` allows up to 9,995 parts - ~15 MiB of parked coroutines.
    """
    budget = 2
    [file_upload] = await _stage_files(
        joint_fixture, count=1, file_size=int(PART_SIZE * 5.5)
    )
    part_count = len(list(file_upload.calc_encrypted_part_ranges()))
    assert part_count > budget, "test needs more parts than slots to be meaningful"

    interrogator = cast(Interrogator, joint_fixture.interrogator)
    interrogator._max_concurrent_parts = budget

    peak = 0
    original_download = interrogator._download_part

    def _live_part_tasks() -> int:
        """Count tasks spawned by _process_file_parts, whatever they are named."""
        return sum(
            1
            for task in asyncio.all_tasks()
            if "_process_file_parts.<locals>"
            in getattr(task.get_coro(), "__qualname__", "")
        )

    async def counting_download(ctx):
        nonlocal peak
        peak = max(peak, _live_part_tasks())
        return await original_download(ctx)

    with patch.object(interrogator, "_download_part", counting_download):
        await interrogator.interrogate_new_files()

    assert peak <= budget, (
        f"{peak} part tasks were alive at once for a {part_count}-part file,"
        f" above the budget of {budget}"
    )


async def test_cancellation_aborts_the_multipart_upload(joint_fixture: JointFixture):
    """Shutting down mid-file must not leave a multipart upload open forever.

    The new object ID is a fresh uuid4 that is never persisted, so an upload left
    open here could never be found again by a later run. `CancelledError` is a
    BaseException, so the old `except Exception` guard stepped straight over the abort.

    The task is cancelled from outside, which is what `asyncio.run` does on shutdown -
    raising `CancelledError` inside a part would instead be ignored by the TaskGroup,
    which is a different situation entirely.
    """
    [file_upload] = await _stage_files(joint_fixture, count=1)
    interrogator = cast(Interrogator, joint_fixture.interrogator)

    aborted: list[str] = []
    original_abort = interrogator._s3_client.abort_upload

    async def recording_abort(*, upload_id: str, object_id: str) -> None:
        aborted.append(object_id)
        await original_abort(upload_id=upload_id, object_id=object_id)

    # Fires once the pipeline is past init_interrogation_bucket_upload
    in_pipeline = asyncio.Event()
    original_download = interrogator._download_part

    async def signal_then_download(ctx):
        in_pipeline.set()
        return await original_download(ctx)

    with (
        patch.object(interrogator._s3_client, "abort_upload", recording_abort),
        patch.object(interrogator, "_download_part", signal_then_download),
    ):
        task = asyncio.create_task(interrogator.interrogate_file(file_upload))
        await in_pipeline.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert len(aborted) == 1, "the multipart upload was not aborted on cancellation"

    # The abandoned object never materialises in the interrogation bucket
    remaining = await joint_fixture.s3.storage.list_all_object_ids(
        joint_fixture.config.interrogation_bucket_id
    )
    assert aborted[0] not in remaining


async def test_uncategorized_error_is_retried_not_reported(
    joint_fixture: JointFixture, caplog
):
    """An error the pipeline does not model fails just that file, and says nothing.

    It becomes an InconclusiveError, so the file is logged as needing a retry and
    DHFS moves on to the next file. No report is sent for it: DHFS cannot tell Central
    the file is bad when all it knows is that its own attempt did not conclude.
    """
    file_uploads = await _stage_files(joint_fixture, count=2)

    interrogator = cast(Interrogator, joint_fixture.interrogator)
    boom = TypeError("something the pipeline does not model")
    doomed_file_id = file_uploads[0].id
    original_prepare = interrogator._prepare_part

    async def failing_prepare(ctx, **kwargs):
        if ctx.file_id == doomed_file_id:
            raise boom
        return await original_prepare(ctx, **kwargs)

    with caplog.at_level("WARNING"):
        caplog.clear()
        with patch.object(interrogator, "_prepare_part", failing_prepare):
            # No exception escapes from either round
            assert await interrogator.interrogate_new_files()
            assert await interrogator.interrogate_new_files()

    # The file was logged as retryable, carrying the original error as the reason
    assert f"File {doomed_file_id}: Unable to conclusively process file" in caplog.text
    assert str(boom) in caplog.text

    # The second file was processed normally and reported as a success
    received_reports = joint_fixture.central_api.submitted_reports
    assert [report["file_id"] for report in received_reports] == [
        str(file_uploads[1].id)
    ]
    assert received_reports[0]["passed"] is True

    # Only the failed file was released, and the reported one was not
    assert joint_fixture.central_api.released_file_ids == [str(doomed_file_id)]

    # Nothing was said about the failed file, and it left no object behind
    s3_client: S3Client = interrogator._s3_client  # type: ignore
    interrogation_files = await s3_client.list_files_in_interrogation_bucket()
    assert len(interrogation_files) == 1


@pytest.fixture
def short_renewal_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    """Renew the lease every RENEWAL_INTERVAL seconds instead of every 4 minutes."""
    monkeypatch.setattr(
        "dhfs.core.interrogator.LEASE_RENEWAL_INTERVAL_SECONDS", RENEWAL_INTERVAL
    )


def _central_api_calls(central_api: CentralApiMock) -> list[str]:
    """The last path segment of each Central API call so far, in order."""
    return [request.url.path.rsplit("/", 1)[-1] for request in central_api.requests]


@contextmanager
def _recording_aborts(interrogator: Interrogator) -> Generator[list[str]]:
    """Record the object ID of every multipart upload the interrogator aborts."""
    aborted: list[str] = []
    original_abort = interrogator._s3_client.abort_upload

    async def recording_abort(*, upload_id: str, object_id: str) -> None:
        aborted.append(object_id)
        await original_abort(upload_id=upload_id, object_id=object_id)

    with patch.object(interrogator._s3_client, "abort_upload", recording_abort):
        yield aborted


@contextmanager
def _refusing_renewals_once_downloading(
    joint_fixture: JointFixture, *, status_code: int, json: dict | None = None
) -> Generator[None]:
    """Accept renewals until a part download begins, then refuse them.

    The multipart upload exists by then, so there is something to abort, and the
    download never finishes, so only the refusal can end the work.
    """
    downloading = asyncio.Event()

    async def download_forever(ctx) -> bytes:
        downloading.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    def renew(_: httpx2.Request) -> httpx2.Response:
        if downloading.is_set():
            return httpx2.Response(status_code, json=json)
        return httpx2.Response(204)

    joint_fixture.central_api.on_renew_lease = renew
    with patch.object(joint_fixture.interrogator, "_download_part", download_forever):
        yield


async def test_lease_is_renewed_until_the_report(
    joint_fixture: JointFixture, short_renewal_interval: None
):
    """The lease is renewed while the file is in work, and renewing stops before
    the report, which a later renewal would contradict.
    """
    await _stage_files(joint_fixture, count=1)
    interrogator = cast(Interrogator, joint_fixture.interrogator)
    central_api = joint_fixture.central_api

    # Renewals are counted, and the second one lets the downloads go ahead
    renewal_count = 0
    renewed_twice = asyncio.Event()

    def count_renewal(_: httpx2.Request) -> httpx2.Response:
        nonlocal renewal_count
        renewal_count += 1
        if renewal_count == 2:
            renewed_twice.set()
        return httpx2.Response(204)

    central_api.on_renew_lease = count_renewal
    original_download = interrogator._download_part

    async def download_after_two_renewals(ctx):
        await renewed_twice.wait()
        return await original_download(ctx)

    # The report waits a few intervals, during which a live renewal task would renew
    renewals_at_report: list[int] = []
    original_report = interrogator.report_success

    async def report_after_a_pause(**kwargs):
        renewals_at_report.append(renewal_count)
        await asyncio.sleep(3 * RENEWAL_INTERVAL)
        return await original_report(**kwargs)

    with (
        patch.object(interrogator, "_download_part", download_after_two_renewals),
        patch.object(interrogator, "report_success", report_after_a_pause),
    ):
        async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
            assert await interrogator.interrogate_new_files()

    # The file was renewed while in work, and not once the report began
    [renewals_before_report] = renewals_at_report
    assert renewals_before_report >= 2
    assert renewal_count == renewals_before_report
    assert _central_api_calls(central_api) == [
        "claim",
        *["renew"] * renewal_count,
        "interrogation-reports",
    ]
    assert central_api.submitted_reports[0]["passed"] is True


async def test_refused_renewal_stops_the_interrogation(
    joint_fixture: JointFixture, short_renewal_interval: None, caplog
):
    """A 409 on renewal cancels the work on the file, which aborts the multipart
    upload, and the file is then handled like an inconclusive one: it is released.
    """
    [file_upload] = await _stage_files(joint_fixture, count=1)
    interrogator = cast(Interrogator, joint_fixture.interrogator)

    # FIS refuses the first renewal after a part download began
    with (
        _recording_aborts(interrogator) as aborted,
        _refusing_renewals_once_downloading(
            joint_fixture, status_code=409, json={"detail": REFUSAL_REASON}
        ),
        caplog.at_level("WARNING"),
    ):
        async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
            assert await interrogator.interrogate_new_files()

    # The upload was aborted, no report was sent, and the reason was logged
    assert len(aborted) == 1
    assert not joint_fixture.central_api.submitted_reports
    assert f"File {file_upload.id}: Unable to conclusively process file" in caplog.text
    assert REFUSAL_REASON in caplog.text

    # The file was released, as after any inconclusive attempt
    assert joint_fixture.central_api.released_file_ids == [str(file_upload.id)]


@pytest.mark.parametrize(
    "renewal_error",
    [
        ConnectionFailedError(url="central/renew", reason="unreachable"),
        CentralClientPort.CentralAPIError(url="central/renew", status_code=500),
    ],
    ids=["unreachable", "server_error"],
)
async def test_failed_renewal_keeps_the_interrogation_running(
    joint_fixture: JointFixture,
    short_renewal_interval: None,
    renewal_error: Exception,
    caplog,
):
    """A renewal that fails for any reason but a refusal is only logged, because
    the lease outlasts several failed renewals, and the file is still reported.
    """
    [file_upload] = await _stage_files(joint_fixture, count=1)
    interrogator = cast(Interrogator, joint_fixture.interrogator)

    # Every renewal fails, and the second failure lets the downloads go ahead
    renewal_attempts = 0
    tried_twice = asyncio.Event()

    async def failing_renewal(*, file_id: UUID4) -> None:
        nonlocal renewal_attempts
        renewal_attempts += 1
        if renewal_attempts == 2:
            tried_twice.set()
        raise renewal_error

    original_download = interrogator._download_part

    async def download_after_two_attempts(ctx):
        await tried_twice.wait()
        return await original_download(ctx)

    with (
        patch.object(interrogator._central_client, "renew_lease", failing_renewal),
        patch.object(interrogator, "_download_part", download_after_two_attempts),
        caplog.at_level("WARNING"),
    ):
        async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
            assert await interrogator.interrogate_new_files()

    # Both failures were logged, and the file was still reported as a success
    assert caplog.text.count(f"File {file_upload.id}: Unable to renew the lease") >= 2
    assert str(renewal_error) in caplog.text
    [report] = joint_fixture.central_api.submitted_reports
    assert report["passed"] is True


async def test_outdated_dhfs_stops_on_renewal(
    joint_fixture: JointFixture, short_renewal_interval: None
):
    """A 426 on renewal stops DHFS, as it does on a claim or a report, and the
    multipart upload is aborted on the way out.
    """
    await _stage_files(joint_fixture, count=1)
    interrogator = cast(Interrogator, joint_fixture.interrogator)

    # FIS rejects this version of DHFS on the first renewal after a part download began
    with (
        _recording_aborts(interrogator) as aborted,
        _refusing_renewals_once_downloading(joint_fixture, status_code=426),
    ):
        async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
            with pytest.raises(InterrogatorPort.CriticalError):
                await interrogator.interrogate_new_files()

    # The upload was aborted, and no report was sent
    assert len(aborted) == 1
    assert not joint_fixture.central_api.submitted_reports


def _serve_one_file(
    joint_fixture: JointFixture, monkeypatch: pytest.MonkeyPatch, *, error: Exception
) -> FileUpload:
    """Serve one file to the claim, whose interrogation ends with `error`."""
    file_upload = make_file_upload(decrypted_size=1024, encrypted_size=1228)
    joint_fixture.central_api.serve_claims([file_upload])
    interrogator = joint_fixture.interrogator
    monkeypatch.setattr(interrogator, "_check_file_is_in_inbox", AsyncMock())
    monkeypatch.setattr(interrogator, "interrogate_file", AsyncMock(side_effect=error))
    return file_upload


@pytest.mark.parametrize(
    "error, report_status, released",
    [
        (InterrogatorPort.InconclusiveError("transient"), None, True),
        (InterrogatorPort.DecryptionError(), 201, False),
        (InterrogatorPort.DecryptionError(), 500, True),
    ],
    ids=["inconclusive", "conclusive_reported", "conclusive_not_reported"],
)
async def test_release_after_an_unreported_end(
    joint_fixture: JointFixture,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    report_status: int | None,
    released: bool,
):
    """A file whose interrogation ends without a report reaching FIS is released, so
    it can be claimed again after a backoff instead of waiting out its lease.

    A report that reached FIS frees the file itself, so that file is not released.
    """
    # The interrogation ends with the error, and FIS answers any report as given
    file_upload = _serve_one_file(joint_fixture, monkeypatch, error=error)
    if report_status is not None:
        joint_fixture.central_api.on_submit_report = respond(report_status)

    assert await joint_fixture.interrogator.interrogate_new_files()

    # Only a file without a report that reached FIS was released
    expected_releases = [str(file_upload.id)] if released else []
    assert joint_fixture.central_api.released_file_ids == expected_releases


@pytest.mark.parametrize(
    "release_handler",
    [respond(500), respond(426), fail_to_connect()],
    ids=["server_error", "outdated_dhfs", "unreachable"],
)
@pytest.mark.parametrize(
    "error, expected_log",
    [
        (
            InterrogatorPort.InconclusiveError("transient"),
            "Unable to conclusively process file - will retry later. Reason: transient",
        ),
        (
            InterrogatorPort.DecryptionError(),
            "The GHGA Central API returned an error response while submitting",
        ),
    ],
    ids=["inconclusive", "conclusive"],
)
async def test_failing_release_is_only_logged(
    joint_fixture: JointFixture,
    monkeypatch: pytest.MonkeyPatch,
    release_handler: ResponseHandler,
    error: Exception,
    expected_log: str,
    caplog,
):
    """A release that fails neither replaces the error that ended the work on the
    file nor stops DHFS: the file waits out its lease instead.
    """
    # The interrogation ends with the error, and FIS takes no report or release
    file_upload = _serve_one_file(joint_fixture, monkeypatch, error=error)
    joint_fixture.central_api.on_submit_report = respond(500)
    joint_fixture.central_api.on_release_file = release_handler

    # Nothing escapes the round
    with caplog.at_level("WARNING"):
        assert await joint_fixture.interrogator.interrogate_new_files()

    # Both the original error and the failed release were logged
    assert f"File {file_upload.id}: {expected_log}" in caplog.text
    assert f"File {file_upload.id}: Unable to release the file" in caplog.text
