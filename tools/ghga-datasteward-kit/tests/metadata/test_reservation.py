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

"""Tests of reserving a study PID and of `metadata submit-pending` and
`metadata list-pending`
"""

import re
from pathlib import Path

import pytest
import typer

from ghga_datasteward_kit.cli.metadata import list_pending, submit, transform
from ghga_datasteward_kit.cli.metadata import (
    reserve_study_pid as reserve_study_pid_command,
)
from ghga_service_commons.utils.accessions import STUDY_PID_PATTERN
from metldata.submission_registry.submission_registry import SubmissionRegistry
from tests.fixtures.metadata import METADATA_CONFIG_PATH
from tests.fixtures.metadata_cli import (
    INTERNAL_NAME,
    answer_no,
    answer_yes,
    fail_if_asked,
    failing_complete_submission,
    failing_upsert,
    pretend_terminal,
    read_single_submission,
    read_submission,
    reserve,
    submission_paths,
    submit_reserved,
    write_changed_metadata,
)


@pytest.fixture
def confirm_submit_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the question of `submit-pending` with yes, from a pretended terminal."""
    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", answer_yes)


def test_list_pending(example_workdir: Path, capsys: pytest.CaptureFixture[str]):
    """Test that `list-pending` says so when nothing is pending, and otherwise prints
    the study PID, the submission ID and the title of each pending submission, with
    a '-' padded to the width of the PIDs for one that holds no PID.
    """
    list_pending(config_path=METADATA_CONFIG_PATH)
    assert capsys.readouterr().out.splitlines() == ["No pending submissions."]

    reservations = [reserve(), reserve()]
    # a `metadata submit` that fails validation leaves a pending submission without
    # a PID behind
    with pytest.raises(typer.Abort):
        submit(
            submission_title="Test Title",
            submission_description="Test Description",
            metadata_path=write_changed_metadata(
                old="  - alias: test_sample_02\n", new="  - alias: test_sample_01\n"
            ),
            config_path=METADATA_CONFIG_PATH,
        )
    reserved_ids = {submission_id for submission_id, _ in reservations}
    (stopped_id,) = {path.stem for path in submission_paths()} - reserved_ids
    width = len(reservations[0][1])
    capsys.readouterr()

    list_pending(config_path=METADATA_CONFIG_PATH)
    assert capsys.readouterr().out.splitlines() == [
        *(
            f"{study_pid}  {submission_id}  {INTERNAL_NAME}"
            for submission_id, study_pid in reservations
        ),
        f"{'-':<{width}}  {stopped_id}  Test Title",
    ]


def test_reserve_study_pid(example_workdir: Path, capsys: pytest.CaptureFixture[str]):
    """Test that `reserve-study-pid` reports the reserved study PID and the ID of the
    submission that holds it.
    """
    reserve_study_pid_command(
        submission_title=INTERNAL_NAME,
        submission_description=None,
        config_path=METADATA_CONFIG_PATH,
    )

    submission = read_single_submission()
    study_pid = next(iter(submission["accession_map"]["studies"].values()))
    assert re.fullmatch(STUDY_PID_PATTERN, study_pid)
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"Study PID {study_pid} reserved in submission {submission['id']}."
    )


@pytest.mark.usefixtures("confirm_submit_pending")
def test_submit_pending_keeps_reserved_pid(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """Test that `submit-pending` files the reserved PID under the real study alias,
    derives the dataset PIDs from it, replaces the internal name with the title,
    completes the submission and reports the internal name.
    """
    submission_id, study_pid = reserve()

    submit_reserved(submission_id=submission_id, study_pid=study_pid)

    submission = read_single_submission()
    assert submission["accession_map"]["studies"] == {"test_study": study_pid}
    dataset_pids = submission["accession_map"]["datasets"].values()
    assert dataset_pids
    assert all(pid.startswith(f"{study_pid}.DS.") for pid in dataset_pids)
    assert submission["title"] == "Test Title"
    assert submission["description"] == "Test Description"
    assert submission["status_history"][-1]["new_status"] == "completed"
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"Submission {submission_id} ('{INTERNAL_NAME}') submitted."
    )

    transform(config_path=METADATA_CONFIG_PATH)


def test_submit_pending_refuses_mismatched_pid(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """Test that the ID of one reservation with the PID of another is refused with a
    plain message before anything is written.
    """
    submission_id, _ = reserve()
    _, other_study_pid = reserve()
    submission_before = read_submission(submission_id=submission_id)

    with pytest.raises(typer.Abort):
        submit_reserved(submission_id=submission_id, study_pid=other_study_pid)

    assert capsys.readouterr().out.splitlines()[-1] == str(
        SubmissionRegistry.StudyPidMismatchError(
            submission_id=submission_id, study_pid=other_study_pid
        )
    )
    assert read_submission(submission_id=submission_id) == submission_before
    assert not list(Path("event_store").rglob("*.json"))


@pytest.mark.parametrize(
    "terminal, confirm",
    [(True, answer_no), (False, fail_if_asked)],
    ids=["declined", "no_terminal"],
)
def test_submit_pending_unconfirmed_writes_nothing(
    terminal: bool,
    confirm,
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Test that metadata is not submitted unless the user confirms it in a terminal,
    and that the submission is then left as it was.
    """
    submission_id, study_pid = reserve()
    submission_before = read_submission(submission_id=submission_id)
    if terminal:
        pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", confirm)

    with pytest.raises(typer.Abort):
        submit_reserved(submission_id=submission_id, study_pid=study_pid)

    output = capsys.readouterr().out
    assert f"is titled '{INTERNAL_NAME}'." in output
    assert output.splitlines()[-1] == "Nothing was submitted."
    assert read_submission(submission_id=submission_id) == submission_before


def test_submit_pending_refuses_completed_submission_before_asking(
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Test that a completed submission is refused before the question is asked,
    and that it is then left as it was.
    """
    submission_id, study_pid = reserve()
    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", answer_yes)
    submit_reserved(submission_id=submission_id, study_pid=study_pid)
    submission_before = read_submission(submission_id=submission_id)
    monkeypatch.setattr(typer, "confirm", fail_if_asked)

    with pytest.raises(typer.Abort):
        submit_reserved(submission_id=submission_id, study_pid=study_pid)

    assert capsys.readouterr().out.splitlines()[-1] == str(
        SubmissionRegistry.StatusError(
            submission_id=submission_id,
            current_status="completed",
            expected_status="pending",
        )
    )
    assert read_submission(submission_id=submission_id) == submission_before


@pytest.mark.usefixtures("confirm_submit_pending")
def test_submit_pending_invalid_metadata_keeps_reservation(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """Test that metadata failing validation is refused with the validation message,
    and leaves the reservation as it was, the internal name included.
    """
    submission_id, study_pid = reserve()
    submission_before = read_submission(submission_id=submission_id)
    metadata_path = write_changed_metadata(
        old="  - alias: test_sample_02\n", new="  - alias: test_sample_01\n"
    )

    with pytest.raises(typer.Abort):
        submit_reserved(
            submission_id=submission_id,
            study_pid=study_pid,
            metadata_path=metadata_path,
        )

    message = capsys.readouterr().out.splitlines()[-1]
    assert message.startswith("Validation failed due to following issues:")
    assert "test_sample_01" in message
    assert read_submission(submission_id=submission_id) == submission_before


@pytest.mark.usefixtures("confirm_submit_pending")
def test_submit_pending_rerun_after_stop_before_completion(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Test that a run that stopped after storing the metadata but before completing
    the submission can be repeated. It keeps the study PID, while the datasets are
    accessioned again, since the metadata may have changed between the runs.
    """
    submission_id, study_pid = reserve()

    with monkeypatch.context() as patch:
        patch.setattr(
            SubmissionRegistry, "complete_submission", failing_complete_submission
        )
        with pytest.raises(OSError, match="stopped before completing"):
            submit_reserved(submission_id=submission_id, study_pid=study_pid)

    stopped = read_submission(submission_id=submission_id)
    assert stopped["status_history"][-1]["new_status"] == "pending"

    submit_reserved(submission_id=submission_id, study_pid=study_pid)

    submission = read_submission(submission_id=submission_id)
    assert submission["accession_map"]["studies"] == stopped["accession_map"]["studies"]
    assert set(submission["accession_map"]["datasets"]) == set(
        stopped["accession_map"]["datasets"]
    )
    for alias, dataset_pid in submission["accession_map"]["datasets"].items():
        assert dataset_pid != stopped["accession_map"]["datasets"][alias]
    assert submission["status_history"][-1]["new_status"] == "completed"


@pytest.mark.usefixtures("confirm_submit_pending")
def test_submit_pending_reports_a_dataset_block_conflict(
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """A dataset block conflict in the lineage ends `submit-pending` with a message
    naming the blocks, not with a traceback, and leaves the submission as it was.
    """
    submission_id, study_pid = reserve()
    submission_before = read_submission(submission_id=submission_id)
    monkeypatch.setattr(SubmissionRegistry, "upsert_submission_content", failing_upsert)

    with pytest.raises(typer.Abort):
        submit_reserved(submission_id=submission_id, study_pid=study_pid)

    assert capsys.readouterr().out.splitlines()[-1] == str(
        SubmissionRegistry.DatasetBlockConflictError(blocks={"K7P", "M3Q"})
    )
    assert read_submission(submission_id=submission_id) == submission_before
