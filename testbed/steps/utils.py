# Copyright 2021 - 2024 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
# for the German Human Genome-Phenome Archive (GHGA)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Utilities used in step functions"""

import json
import os
import pty
import re
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from email import message_from_string, policy
from email.utils import getaddresses
from pathlib import Path
from typing import Any

from fixtures import Config, JointFixture, MongoFixture, Response
from fixtures.config import S3StorageConfig
from fixtures.state import StateStorage
from fixtures.utils import write_data_to_yaml
from ghga_datasteward_kit.loading import LoadConfig
from ghga_service_commons.utils.accessions import (
    DATASET_PID_PATTERN,
    FILE_ACCESSION_PATTERN,
    STUDY_PID_PATTERN,
)
from hexkit.providers.s3.testutils import FileObject
from pydantic import BaseModel, EmailStr
from pytest_bdd import parsers

parse: type[parsers.StepParser] = parsers.parse  # pylint: disable=invalid-name


def is_study_pid(accession: str) -> bool:
    """Tell whether the accession is a study PID."""
    return re.fullmatch(STUDY_PID_PATTERN, accession) is not None


def is_dataset_pid(accession: str) -> bool:
    """Tell whether the accession is a dataset PID."""
    return re.fullmatch(DATASET_PID_PATTERN, accession) is not None


def is_alias_accession(accession: str) -> bool:
    """Tell whether the accession is that of an entity other than a study or a
    dataset.
    """
    # every entity but the study and its datasets gets '{study_pid}.{alias}', the
    # shape of a file accession
    return re.fullmatch(FILE_ACCESSION_PATTERN, accession) is not None


def is_legacy_accession(accession: str) -> bool:
    """Tell whether the accession is a flat one from before study PIDs."""
    # pins the 14 digits dskit mints; service-commons' LEGACY_* patterns are looser
    return re.fullmatch(r"GHGA[A-Z][0-9]{14}", accession) is not None


def run_dskit(
    *args: str | Path, timeout: int = 600, answer: str | None = None
) -> subprocess.CompletedProcess:
    """Run a 'ghga-datasteward-kit' command with the given arguments, print what
    it reported, and return the finished process.

    With an answer, stdin is a terminal that holds the answer for a question of the
    kit.
    """
    # the kit asks on a terminal only; the answer waits in the terminal's input queue
    terminal = pty.openpty() if answer is not None else ()
    try:
        if terminal:
            # Ctrl-D after the answer ends input, so a further question fails at once
            os.write(terminal[0], f"{answer}\n\x04".encode())
        completed = subprocess.run(  # nosec B607, B603
            ["ghga-datasteward-kit", *args],
            stdin=terminal[1] if terminal else None,
            capture_output=True,
            check=False,
            encoding="utf-8",
            text=True,
            timeout=timeout,
        )
    finally:
        for file_descriptor in terminal:
            os.close(file_descriptor)

    if completed.stdout:
        print(completed.stdout)
    if "ERROR" in completed.stderr or completed.returncode:
        print(completed.stderr)

    return completed


def read_submission(fixtures: JointFixture, submission_id: str) -> dict:
    """Read a submission JSON from the local submission store."""
    submission_path = fixtures.dsk.config.submission_store / f"{submission_id}.json"
    with open(submission_path, encoding="utf-8") as submission_file:
        return json.load(submission_file)


DATASET_OVERVIEW_KEYS = {"accession", "title", "description"}
DATASET_SEARCH_RESULT_KEYS = {"accession", "title", "ega_accession", "alias"}
FILE_OVERVIEW_KEYS = {
    "accession",
    "checksum",
    "checksum_type",
    "format",
    "name",
    "size",
}
EXPECTED_NOTIFICATIONS = {
    "access_request_created": "New Data Access Request by John Doe",
    "access_request_to_dac": "New Data Access Request for",
    "access_request_allowed": "Access Request for John Doe has been approved",
    "access_request_registered": "Your data download access request has been registered",
    "access_request_accepted": "Your data download access request has been accepted",
    "access_request_denied": "Your data download access request has been rejected",
    "account_details_changed": "Account Details Changed",
    "second_factor_recreated": "2FA Setup Recreated",
    "iva_code_requested": "IVA Request Received",
    "iva_verification_requested": "Contact Address Verification Request Received",
    "iva_code_transmitted": "Contact Address Verification Code Transmitted",
    "contact_email_code": "GHGA contact email verification code",
}

# The phone numbers of the SMS addresses the suite creates, by the word the features
# use for them: feature 110 verifies the main one and keeps it, and feature 501 asks
# for consent before an SMS to the other one, from the US block reserved for fiction,
# and deletes it again. Feature 400 sends the DAC verification SMS to a third number,
# kept apart so that each feature's lookup by phone finds only its own SMS
USER_PHONE_NUMBERS = {
    "main": "+491710000001",
    "other": "+12025550123",
}
DAC_PHONE_NUMBER = "+491710000002"

IVA_TYPE_NAMES = {
    "Phone": "SMS",
    "InPerson": "In Person",
    "PostalAddress": "PostalAddress",
}

ADMIN_PAGES = {
    "Access Request Manager": ["access-request-manager", "Access Request Management"],
    "Access Grant Manager": ["access-grant-manager", ""],
    "IVA Manager": ["iva-manager", ""],
    "User Manager": ["user-manager", ""],
    "Upload Box Manager": ["upload-box-manager", "Upload Box Manager"],
}

# The states a file upload passes through on its way to the archive, in order.
UPLOAD_PROGRESS = ("init", "inbox", "interrogated", "awaiting_archival", "archived")


def has_reached(state: str | None, expected_state: str) -> bool:
    """Tell whether a file upload is in the expected state or has moved past it.

    DHFS picks up new files on its own schedule, so a file expected in the inbox may
    already be interrogated by the time a check reads it.
    """
    assert expected_state in UPLOAD_PROGRESS, f"Unknown state {expected_state!r}"
    return state in UPLOAD_PROGRESS and UPLOAD_PROGRESS.index(
        state
    ) >= UPLOAD_PROGRESS.index(expected_state)


# How long a check in the Data Portal waits for the page to show what it expects. Only
# a failing check waits this long, so one generous value serves every feature.
UI_TIMEOUT = 5_000  # milliseconds


class Notification(BaseModel):
    """A container for email notification data."""

    id: str
    sender: EmailStr
    receiver: EmailStr
    created_time: datetime
    subject: str
    body_text: str
    cc: list[str] = []
    reply_to: str | None = None
    # Every address the email was delivered to, including blind copies
    recipients: list[str] = []

    def is_recent(self, seconds: int = 30) -> bool:
        """Check if the notification is recent"""
        return abs((datetime.now(UTC) - self.created_time).seconds) <= seconds


def load_config_as_file(config: LoadConfig):
    """Create upload config file for data steward kit files load"""
    load_config = {
        "event_store_path": str(config.event_store_path),
        "artifact_topic_prefix": config.artifact_topic_prefix,
        "artifact_types": config.artifact_types,
        "loader_api_root": config.loader_api_root,
        "publishable_artifacts": config.publishable_artifacts,
    }

    return write_data_to_yaml(data=load_config)


def verify_named_file(
    target_dir: Path,
    name: str,
    extension: str,
    encrypted=False,
    alias: str | None = None,
) -> None:
    """Verify a file with given parameters"""
    file_path = target_dir
    name += extension
    if encrypted:
        name += ".c4gh"

    matching = [path for path in file_path.iterdir() if path.name == name]
    assert len(matching) == 1, f"File {name} was not found"

    if not encrypted:
        file_path = matching[0]

        if alias:
            # Note: We do not store or verify checksums for original files.
            # However, we still need to test that the correct files are downloaded.
            with open(file_path) as file:
                first_line = next(file).rstrip()
            # The first line containing file alias might be truncated by test file size.
            # Therefore, we check if it is a prefix of the alias.
            assert alias.startswith(first_line)


def search_dataset(
    fixtures: JointFixture,
    query: str | None = None,
    filters: Mapping[str, str | int | list[str | int]] | None = None,
    sort: str | None = None,
    limit: int | None = None,
    skip: int | None = None,
    class_name: str = "EmbeddedDataset",
) -> Response:
    """Send a search request to the metadata artifact search service."""
    params: dict[str, str | int | list[str | int]] = {"class_name": class_name}
    if query:
        params["query"] = query
    if limit:
        params["limit"] = limit
    if skip is not None:
        params["skip"] = skip
    if filters:
        filter_by: Any = []
        value: Any = []
        for filter_key, filter_values in filters.items():
            if not isinstance(filter_values, list):
                filter_values = [filter_values]
            for filter_value in filter_values:
                filter_by.append(filter_key)
                value.append(filter_value)
        if len(value) == 1:
            filter_by = filter_by[0]
            value = value[0]
        params["filter_by"] = filter_by
        params["value"] = value
    if sort:
        params["sort"] = sort
    url = f"{fixtures.config.mass_url}/search"
    return fixtures.http.get(url, params=params)


def get_dataset_overview(content: dict) -> dict:
    """Condense a dataset content dict to a dataset overview dict."""
    simplified = {}
    files = {}
    for key, value in content.items():
        if key in DATASET_OVERVIEW_KEYS:
            simplified[key] = value
        elif key.endswith("_files"):
            for file_ in value:
                alias = file_.pop("alias")
                files[alias] = {
                    key: value
                    for key, value in file_.items()
                    if key in FILE_OVERVIEW_KEYS
                }
    simplified["files"] = files
    return simplified


def get_dataset_search_summary(content: dict) -> dict:
    """Condense a dataset content dict to a dataset search summary dict."""
    return {
        key: value
        for key, value in content.items()
        if key in DATASET_SEARCH_RESULT_KEYS
    }


def plain_text_body(raw_message: str) -> str:
    """Get the decoded plain text part of a raw email message."""
    message = message_from_string(raw_message, policy=policy.default)
    body = message.get_body(preferencelist=("plain",))
    # SMTP sends CRLF line endings, which the parser keeps
    return body.get_content().replace("\r\n", "\n").strip() if body else ""


def parse_notifications(raw_data: dict) -> list[Notification]:
    """Parse Email data from Mailhog into a sorted list of Notification instances."""
    return [
        Notification(
            id=item["ID"],
            sender=item["Raw"]["From"],
            receiver=item["Raw"]["To"][0],
            created_time=datetime.fromisoformat(item["Created"]),
            subject=item["Content"]["Headers"]["Subject"][0],
            body_text=plain_text_body(item["Raw"]["Data"]),
            cc=[
                address
                for _, address in getaddresses(item["Content"]["Headers"].get("Cc", []))
            ],
            reply_to=item["Content"]["Headers"].get("Reply-To", [None])[0],
            recipients=item["Raw"]["To"],
        )
        for item in sorted(raw_data["items"], key=lambda x: x["Created"], reverse=True)
    ]


def reset_user_token_counter(
    sub: str, fixtures: JointFixture, *, keep_failed_attempts: bool = False
) -> None:
    """Forget the previous TOTP logins for the user with the given sub.

    This allows logging in again with the same TOTP counter.
    Keep the failed attempts to reset only what limits the logins per time step.
    """
    config, mongo = fixtures.config, fixtures.mongo

    user = mongo.find_document(
        config.ums_db_name,
        config.ums_users_collection,
        query={"ext_id": sub},
    )
    if not user:
        return  # user did not registered so far

    user_id = user["_id"]
    assert user_id

    user_token_document = mongo.find_document(
        config.ums_db_name,
        config.ums_user_tokens_collection,
        query={"_id": user_id},
    )
    if not user_token_document:
        return  # user did not create a TOTP token so far

    totp_token = user_token_document["totp_token"]
    assert {"last_counter", "counter_attempts", "total_attempts"}.issubset(totp_token)
    totp_token.update({"last_counter": -1, "counter_attempts": -1})
    if not keep_failed_attempts:
        totp_token["total_attempts"] = 0

    # Update the TOTP token counter directly in the database
    mongo.upsert_document(
        config.ums_db_name, config.ums_user_tokens_collection, user_token_document
    )

    # Wait until the update really has been written to the database
    document = mongo.wait_for_document(
        config.ums_db_name,
        config.ums_user_tokens_collection,
        query={"_id": user_id, "totp_token": totp_token},
        timeout=1,
    )
    assert document

    # the auth service accepts a code of the same time step again now
    token = fixtures.state.get_state(f"totp-token-{sub}")
    if token:
        fixtures.auth.forget_used_totp(token)


def get_alias_from_ega_accession(state: StateStorage, ega_accession):
    dataset_accessions = state.get_state("dataset_accessions")
    ega_acc_to_alias = {
        d["ega_accession"]: alias for alias, d in dataset_accessions.items()
    }
    return ega_acc_to_alias[ega_accession]
