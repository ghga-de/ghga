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

"""Test recording with the submission registry that a completed study supersedes
another, as `replace-study` does.
"""

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from metldata.config import SubmissionConfig
from metldata.submission_registry import models
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.submission_store import SubmissionStore
from metldata.submission_registry.supersede import (
    PredecessorAlreadySupersededError,
    PredecessorNotCompletedError,
)
from tests.fixtures.event_handling import FileSystemEventFixture
from tests.fixtures.metadata import VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES
from tests.fixtures.submissions import (
    UNKNOWN_STUDY,
    store_legacy_study,
    submit_completed,
    submit_stopped,
)


def read_files(directory: Path) -> dict[Path, bytes]:
    """Return the bytes of every file below the directory, by path."""
    return {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}


def submission_path_of(
    submission_store: SubmissionStore, submission_store_dir: Path, study_pid: str
) -> Path:
    """Return the path of the stored submission holding the study PID."""
    (submission_id,) = (
        submission_id
        for submission_id in submission_store.get_all_submission_ids()
        if study_pid
        in submission_store.get_summary_by_id(submission_id=submission_id)
        .accession_map.get("studies", {})
        .values()
    )
    return submission_store_dir / f"{submission_id}.json"


# Each case stores studies and returns the predecessor and the successor of a
# relation that is refused.
RefusedCase = Callable[[SubmissionRegistry], tuple[str, str]]


def _unknown_predecessor(registry: SubmissionRegistry) -> tuple[str, str]:
    """An old study no submission holds, and a completed new one."""
    return UNKNOWN_STUDY, submit_completed(registry)


def _unknown_successor(registry: SubmissionRegistry) -> tuple[str, str]:
    """A completed old study, and a new one no submission holds."""
    return submit_completed(registry), UNKNOWN_STUDY


def _pending_predecessor(registry: SubmissionRegistry) -> tuple[str, str]:
    """An old study whose run stopped before completing, and a completed new one."""
    return (
        submit_stopped(registry).accession_map["studies"]["test_study"],
        submit_completed(registry),
    )


def _reserved_predecessor(registry: SubmissionRegistry) -> tuple[str, str]:
    """An old study PID that is only reserved, and a completed new study."""
    header = models.SubmissionHeader(title="reserved")
    _, reserved_pid = registry.reserve_study_pid(header=header)
    return reserved_pid, submit_completed(registry)


def _pending_successor(registry: SubmissionRegistry) -> tuple[str, str]:
    """A completed old study, and a new one whose run stopped before completing."""
    return (
        submit_completed(registry),
        submit_stopped(registry).accession_map["studies"]["test_study"],
    )


def _reserved_successor(registry: SubmissionRegistry) -> tuple[str, str]:
    """A completed old study, and a new study PID that is only reserved."""
    predecessor = submit_completed(registry)
    header = models.SubmissionHeader(title="reserved")
    _, reserved_pid = registry.reserve_study_pid(header=header)
    return predecessor, reserved_pid


def _superseded_already(registry: SubmissionRegistry) -> tuple[str, str]:
    """An old study another study supersedes already, and a completed new one."""
    predecessor = submit_completed(registry)
    registry.add_predecessor(
        predecessor=predecessor, successor=submit_completed(registry)
    )
    return predecessor, submit_completed(registry)


def _closing_a_cycle(registry: SubmissionRegistry) -> tuple[str, str]:
    """Two studies, the first superseded by the second, in the reverse order."""
    first = submit_completed(registry)
    second = submit_completed(registry)
    registry.add_predecessor(predecessor=first, successor=second)
    return second, first


def _add_unknown_field(stored: dict) -> dict:
    """Return the stored JSON with a key the model does not know."""
    return {**stored, "unknown_field": 1}


def _drop_description(stored: dict) -> dict:
    """Return the stored JSON without the description, which has a default."""
    return {k: v for k, v in stored.items() if k != "description"}


def _add_unknown_field_to_status_changes(stored: dict) -> dict:
    """Return the stored JSON with a key the model does not know in every status
    change, so that the timestamps compared as times hide no other change.
    """
    return {
        **stored,
        "status_history": [
            {**change, "unknown_field": 1} for change in stored["status_history"]
        ],
    }


def test_add_predecessor_records_the_relation_only(
    config_sub_fixture: SubmissionConfig,
    file_system_event_fixture: FileSystemEventFixture,
    submission_store: SubmissionStore,
    submission_registry: SubmissionRegistry,
):
    """Recording that a completed study supersedes another adds the predecessor to
    the successor's `supersedes` and changes nothing else: the predecessor, the
    other fields of the successor, the source events and the accession store stay as
    they were.
    """
    predecessor = submit_completed(submission_registry)
    successor = submit_completed(
        submission_registry, content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1]
    )
    store_dir = config_sub_fixture.submission_store_dir
    predecessor_path = submission_path_of(submission_store, store_dir, predecessor)
    successor_path = submission_path_of(submission_store, store_dir, successor)
    predecessor_before = predecessor_path.read_bytes()
    successor_before = json.loads(successor_path.read_text(encoding="utf-8"))
    events_before = read_files(file_system_event_fixture.config.event_store_path)
    accession_store_before = config_sub_fixture.accession_store_path.read_bytes()

    assert submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )

    successor_after = json.loads(successor_path.read_text(encoding="utf-8"))
    assert successor_after == {**successor_before, "supersedes": [predecessor]}
    assert predecessor_path.read_bytes() == predecessor_before
    assert (
        read_files(file_system_event_fixture.config.event_store_path) == events_before
    )
    assert config_sub_fixture.accession_store_path.read_bytes() == (
        accession_store_before
    )


@pytest.mark.parametrize("legacy_is_successor", [False, True], ids=["as_old", "as_new"])
def test_add_predecessor_with_legacy_accession(
    config_sub_fixture: SubmissionConfig,
    submission_store: SubmissionStore,
    submission_registry: SubmissionRegistry,
    legacy_is_successor: bool,
):
    """A study with a legacy accession can supersede and be superseded."""
    legacy_study = store_legacy_study(submission_store)
    study_pid = submit_completed(submission_registry)
    predecessor, successor = (
        (study_pid, legacy_study) if legacy_is_successor else (legacy_study, study_pid)
    )

    assert submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )

    successor_path = submission_path_of(
        submission_store, config_sub_fixture.submission_store_dir, successor
    )
    stored = json.loads(successor_path.read_text(encoding="utf-8"))
    assert stored["supersedes"] == [predecessor]


def test_add_predecessor_repeated_writes_nothing(
    config_sub_fixture: SubmissionConfig,
    submission_store: SubmissionStore,
    submission_registry: SubmissionRegistry,
):
    """Recording a relation that is recorded already returns False and leaves the
    successor's file as it was.
    """
    predecessor = submit_completed(submission_registry)
    successor = submit_completed(submission_registry)
    submission_registry.add_predecessor(predecessor=predecessor, successor=successor)
    successor_path = submission_path_of(
        submission_store, config_sub_fixture.submission_store_dir, successor
    )
    successor_before = successor_path.read_bytes()

    assert not submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )

    assert successor_path.read_bytes() == successor_before


@pytest.mark.parametrize(
    "case, expected_error",
    [
        pytest.param(
            _unknown_predecessor,
            SubmissionRegistry.PredecessorNotFoundError,
            id="old_missing",
        ),
        pytest.param(
            _unknown_successor,
            SubmissionRegistry.SuccessorNotFoundError,
            id="new_missing",
        ),
        pytest.param(
            _pending_predecessor, PredecessorNotCompletedError, id="old_pending"
        ),
        pytest.param(
            _reserved_predecessor, PredecessorNotCompletedError, id="old_reserved"
        ),
        pytest.param(
            _pending_successor,
            SubmissionRegistry.SuccessorNotCompletedError,
            id="new_pending",
        ),
        pytest.param(
            _reserved_successor,
            SubmissionRegistry.SuccessorNotCompletedError,
            id="new_reserved",
        ),
        pytest.param(
            _superseded_already,
            PredecessorAlreadySupersededError,
            id="old_superseded_already",
        ),
        pytest.param(
            _closing_a_cycle, SubmissionRegistry.SupersedeCycleError, id="cycle"
        ),
    ],
)
def test_add_predecessor_refused_writes_nothing(
    config_sub_fixture: SubmissionConfig,
    submission_registry: SubmissionRegistry,
    case: RefusedCase,
    expected_error: type[Exception],
):
    """A relation that cannot be declared is refused with the matching error, and no
    stored submission changes.
    """
    predecessor, successor = case(submission_registry)
    submissions_before = read_files(config_sub_fixture.submission_store_dir)

    with pytest.raises(SubmissionRegistry.PredecessorError) as error_info:
        submission_registry.add_predecessor(
            predecessor=predecessor, successor=successor
        )

    assert type(error_info.value) is expected_error
    assert read_files(config_sub_fixture.submission_store_dir) == submissions_before


@pytest.mark.parametrize(
    "change_stored_json, changed_field",
    [
        pytest.param(_add_unknown_field, "unknown_field", id="key_the_model_drops"),
        pytest.param(_drop_description, "description", id="default_the_model_adds"),
        pytest.param(
            _add_unknown_field_to_status_changes,
            "status_history",
            id="status_key_the_model_drops",
        ),
    ],
)
def test_add_predecessor_refuses_other_changes(
    config_sub_fixture: SubmissionConfig,
    submission_store: SubmissionStore,
    submission_registry: SubmissionRegistry,
    change_stored_json: Callable[[dict], dict],
    changed_field: str,
):
    """A relation whose write would change the successor's stored JSON beyond
    `supersedes`, such as by dropping a key the model does not know or adding a
    default for a missing one, is refused, and the file is not written.
    """
    predecessor = submit_completed(submission_registry)
    successor = submit_completed(submission_registry)
    successor_path = submission_path_of(
        submission_store, config_sub_fixture.submission_store_dir, successor
    )
    stored = json.loads(successor_path.read_text(encoding="utf-8"))
    successor_path.write_text(json.dumps(change_stored_json(stored)), encoding="utf-8")
    successor_before = successor_path.read_bytes()

    with pytest.raises(SubmissionRegistry.UnexpectedChangeError, match=changed_field):
        submission_registry.add_predecessor(
            predecessor=predecessor, successor=successor
        )

    assert successor_path.read_bytes() == successor_before


@pytest.mark.parametrize(
    "utc_offset",
    [
        pytest.param(timedelta(0), id="plus_zero_hours"),
        pytest.param(timedelta(hours=2), id="plus_two_hours"),
    ],
)
def test_add_predecessor_accepts_timestamps_in_another_format(
    config_sub_fixture: SubmissionConfig,
    submission_store: SubmissionStore,
    submission_registry: SubmissionRegistry,
    utc_offset: timedelta,
):
    """A successor whose stored timestamps write the same moments with an offset,
    as versions before Pydantic 2 wrote `+00:00` instead of `Z`, is not refused as
    changed, and the relation is written.
    """
    predecessor = submit_completed(submission_registry)
    successor = submit_completed(submission_registry)
    successor_path = submission_path_of(
        submission_store, config_sub_fixture.submission_store_dir, successor
    )
    stored = json.loads(successor_path.read_text(encoding="utf-8"))
    stored["status_history"] = [
        {
            **change,
            "timestamp": datetime.fromisoformat(change["timestamp"])
            .astimezone(timezone(utc_offset))
            .isoformat(),
        }
        for change in stored["status_history"]
    ]
    successor_path.write_text(json.dumps(stored), encoding="utf-8")

    assert submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )

    stored_after = json.loads(successor_path.read_text(encoding="utf-8"))
    assert stored_after["supersedes"] == [predecessor]
