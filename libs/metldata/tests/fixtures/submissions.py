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
#

"""Studies and submissions shared by the submission registry tests."""

import copy
import json
from typing import Any

from ghga_service_commons.utils.utc_dates import now_as_utc
from metldata.custom_types import SubmissionContent
from metldata.event_handling.models import SubmissionAnnotation, SubmissionEventPayload
from metldata.metadata_utils import normalize_alias
from metldata.submission_registry import models
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.submission_store import SubmissionStore
from tests.fixtures.event_handling import Event, FileSystemEventFixture
from tests.fixtures.metadata import VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES

LEGACY_STUDY = "GHGAS00000000000001"
UNKNOWN_STUDY = "GHGA.24.ZZZ.1"


def file_accession(study_pid: str, alias: str) -> str:
    """Return the accession the file with the alias gets in the given study."""
    return f"{study_pid}.{normalize_alias(alias)}"


def reusing_files_of(study_pid: str) -> SubmissionContent:
    """Return the first example metadata, each of its files reusing the file with
    the same alias in the given study.
    """
    content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    for file in content["files"]:
        file["reused_accession"] = file_accession(study_pid, file["alias"])
    return content


def submit_completed(
    submission_registry: SubmissionRegistry,
    content: SubmissionContent = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0],
) -> str:
    """Submit and complete a study, by default the first example metadata, and
    return its study PID.
    """
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="predecessor")
    )
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=content
    )
    submission_registry.complete_submission(id_=submission_id)
    return submission_registry.get_submission(id_=submission_id).accession_map[
        "studies"
    ]["test_study"]


def init_successor(submission_registry: SubmissionRegistry) -> str:
    """Create a submission without content and return its ID."""
    return submission_registry.init_submission(
        header=models.SubmissionHeader(title="successor")
    )


def submit_stopped(
    submission_registry: SubmissionRegistry,
    content: SubmissionContent = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
    **upsert_arguments: Any,
) -> models.Submission:
    """Submit a study, by default the second example metadata, whose run stopped
    before completing, and return its submission. The upsert arguments are passed
    on, such as the studies it supersedes.
    """
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="stopped")
    )
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=content, **upsert_arguments
    )
    return submission_registry.get_submission(id_=submission_id)


def store_legacy_study(submission_store: SubmissionStore) -> str:
    """Store a completed submission of a study with a legacy accession, which
    `submit` cannot make, and return that accession.
    """
    created = now_as_utc()
    submission_store.insert_new(
        submission=models.Submission(
            id="legacy-submission",
            title="legacy",
            accession_map={"studies": {"test_study": LEGACY_STUDY}},
            status_history=(
                models.StatusChange(
                    timestamp=created, new_status=models.SubmissionStatus.PENDING
                ),
                models.StatusChange(
                    timestamp=created, new_status=models.SubmissionStatus.COMPLETED
                ),
            ),
        )
    )
    return LEGACY_STUDY


def check_source_events(
    *,
    expected_submissions: list[models.Submission],
    source_event_topic: str,
    source_event_type: str,
    file_system_event_fixture: FileSystemEventFixture,
) -> None:
    """Check the content of a source event.

    Raises:
        AssertionError: if it does not match the expectations.
        EventNotPublishedError: if the event was not yet published.
    """
    expected_events = [
        Event(
            topic=source_event_topic,
            type_=source_event_type,
            key=expected_submission.id,
            payload=json.loads(
                SubmissionEventPayload(
                    submission_id=expected_submission.id,
                    content=expected_submission.content,
                    annotation=SubmissionAnnotation(
                        accession_map=expected_submission.accession_map
                    ),
                ).model_dump_json()
            ),
        )
        for expected_submission in expected_submissions
    ]

    file_system_event_fixture.expect_events(expected_events=expected_events)
