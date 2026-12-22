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

"""Tests of superseding studies, with `metadata submit --replaces` and
`metadata replace-study`
"""

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest
import typer

from ghga_datasteward_kit.cli.metadata import (
    replace_study as replace_study_command,
)
from ghga_service_commons.utils.accessions import STUDY_PID_PATTERN
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.supersede import PredecessorAlreadySupersededError
from tests.fixtures.metadata import METADATA_CONFIG_PATH
from tests.fixtures.metadata_cli import (
    fail_if_asked,
    failing_complete_submission,
    pretend_terminal,
    read_submission,
    reserve,
    study_pid_of,
    submission_paths,
    submit_legacy,
    submit_promised,
    submit_study,
)

# a study PID no submission holds
UNKNOWN_STUDY = "GHGA.24.ZZZ.1"


def replace_study(*, old_pid: str, new_pid: str) -> None:
    """Run `replace-study` with the test config."""
    replace_study_command(
        old_pid=old_pid, new_pid=new_pid, config_path=METADATA_CONFIG_PATH
    )


def read_files_by_path() -> dict[Path, bytes]:
    """Return the bytes of every stored submission, by path."""
    return {path: path.read_bytes() for path in submission_paths()}


@pytest.fixture
def confirm_replace_study(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the question of `replace-study` with yes, from a pretended terminal."""
    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: True)


def _closing_a_cycle() -> tuple[str, str, Exception]:
    first = study_pid_of(submit_study())
    second = study_pid_of(submit_study())
    replace_study(old_pid=first, new_pid=second)
    return (
        second,
        first,
        SubmissionRegistry.SupersedeCycleError(predecessor=second, successor=first),
    )


def _superseded_already() -> tuple[str, str, Exception]:
    old_pid = study_pid_of(submit_study())
    first_successor = study_pid_of(submit_study(replaces=[old_pid]))
    return (
        old_pid,
        study_pid_of(submit_study()),
        PredecessorAlreadySupersededError(study_pid=old_pid, successor=first_successor),
    )


def _unknown_old_study() -> tuple[str, str, Exception]:
    return (
        UNKNOWN_STUDY,
        study_pid_of(submit_study()),
        SubmissionRegistry.PredecessorNotFoundError(study_pid=UNKNOWN_STUDY),
    )


def _new_study_not_completed() -> tuple[str, str, Exception]:
    submission_id, reserved_pid = reserve()
    return (
        study_pid_of(submit_study()),
        reserved_pid,
        SubmissionRegistry.SuccessorNotCompletedError(
            study_pid=reserved_pid, submission_id=submission_id
        ),
    )


def test_submit_replaces_continues_lineage(example_workdir: Path):
    """A study superseding one with a study PID gets the next version of that PID."""
    predecessor = study_pid_of(submit_study())

    successor = submit_study(replaces=[predecessor])

    assert study_pid_of(successor) == predecessor.removesuffix(".1") + ".2"
    assert successor["supersedes"] == [predecessor]
    assert successor["status_history"][-1]["new_status"] == "completed"


def test_submit_replaces_legacy_accession_starts_new_lineage(example_workdir: Path):
    """A study superseding one with a legacy accession gets a new lineage."""
    _, accession_map = submit_legacy()
    predecessor = next(iter(accession_map["studies"].values()))

    successor = submit_study(replaces=[predecessor])

    assert re.fullmatch(STUDY_PID_PATTERN, study_pid_of(successor))
    assert study_pid_of(successor).endswith(".1")
    assert successor["supersedes"] == [predecessor]


@pytest.mark.parametrize(
    "answers, continues_first",
    [([1], True), ([9, 3], False)],
    ids=["continue_first", "new_lineage_after_invalid_answer"],
)
def test_submit_merge_asks_for_lineage(
    answers: list[int],
    continues_first: bool,
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """A merge asks which lineage to continue, offering the two studies and a new
    lineage, and asks again after a number out of range.
    """
    first = study_pid_of(submit_study())
    second = study_pid_of(submit_study())
    pretend_terminal(monkeypatch)
    replies = iter(answers)
    monkeypatch.setattr(typer, "prompt", lambda *args, **kwargs: next(replies))

    successor = submit_study(replaces=[first, second])

    if continues_first:
        assert study_pid_of(successor) == first.removesuffix(".1") + ".2"
    else:
        assert study_pid_of(successor).endswith(".1")
        assert study_pid_of(successor) not in {first, second}
    assert successor["supersedes"] == [first, second]
    assert next(replies, None) is None


def test_submit_merge_without_terminal_writes_nothing(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """A merge is refused without a terminal, before the submission is created."""
    first = study_pid_of(submit_study())
    second = study_pid_of(submit_study())
    paths_before = submission_paths()

    with pytest.raises(typer.Abort):
        submit_study(replaces=[first, second])

    assert "needs a terminal" in capsys.readouterr().out
    assert submission_paths() == paths_before


def test_submit_replaces_unknown_study_writes_nothing(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """A study no submission holds is refused, before the submission is created."""
    with pytest.raises(typer.Abort):
        submit_study(replaces=[UNKNOWN_STUDY])

    assert capsys.readouterr().out.splitlines()[-1] == str(
        SubmissionRegistry.PredecessorNotFoundError(study_pid=UNKNOWN_STUDY)
    )
    assert not submission_paths()


@pytest.mark.usefixtures("confirm_replace_study")
def test_replace_study_records_relation(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """`replace-study` adds the old study to the new study's `supersedes`, keeping
    the new study's PID, and says so.
    """
    old_pid = study_pid_of(submit_study())
    new_submission = submit_study()
    new_pid = study_pid_of(new_submission)

    replace_study(old_pid=old_pid, new_pid=new_pid)

    stored = read_submission(submission_id=new_submission["id"])
    assert stored == {**new_submission, "supersedes": [old_pid]}
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"Study {new_pid} now supersedes {old_pid}."
    )


@pytest.mark.usefixtures("confirm_replace_study")
def test_replace_study_repeated_warns_and_writes_nothing(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """Repeating `replace-study` for a recorded relation succeeds with a warning and
    writes nothing.
    """
    old_pid = study_pid_of(submit_study())
    new_pid = study_pid_of(submit_study())
    replace_study(old_pid=old_pid, new_pid=new_pid)
    files_before = read_files_by_path()

    replace_study(old_pid=old_pid, new_pid=new_pid)

    assert read_files_by_path() == files_before
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"Warning: Study {new_pid} supersedes {old_pid} already, nothing changed."
    )


@pytest.mark.parametrize(
    "case",
    [
        _closing_a_cycle,
        _superseded_already,
        _unknown_old_study,
        _new_study_not_completed,
    ],
    ids=["cycle", "superseded_already", "unknown_pid", "not_completed"],
)
@pytest.mark.usefixtures("confirm_replace_study")
def test_replace_study_refusal_shown(
    case: Callable[[], tuple[str, str, Exception]],
    example_workdir: Path,
    capsys: pytest.CaptureFixture[str],
):
    """A relation that cannot be declared is refused with metldata's message, and
    nothing is written.
    """
    old_pid, new_pid, expected_error = case()
    files_before = read_files_by_path()
    capsys.readouterr()

    with pytest.raises(typer.Abort):
        replace_study(old_pid=old_pid, new_pid=new_pid)

    assert capsys.readouterr().out.splitlines()[-1] == str(expected_error)
    assert read_files_by_path() == files_before


def test_replace_study_declined_writes_nothing(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """`replace-study` asks which study supersedes which, defaulting to no, and a no
    aborts without writing anything.
    """
    old_pid = study_pid_of(submit_study())
    new_pid = study_pid_of(submit_study())
    files_before = read_files_by_path()
    questions: list[tuple[str, bool]] = []

    def decline(text: str, *, default: bool) -> bool:
        questions.append((text, default))
        return False

    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", decline)

    with pytest.raises(typer.Abort):
        replace_study(old_pid=old_pid, new_pid=new_pid)

    assert questions == [
        (
            f"Study {new_pid} will supersede study {old_pid}. No command reverses this."
            " Continue?",
            False,
        )
    ]
    assert read_files_by_path() == files_before


def test_replace_study_refused_without_terminal(
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Without a terminal, `replace-study` refuses instead of asking, so that a piped
    answer cannot confirm it, and writes nothing.
    """
    old_pid = study_pid_of(submit_study())
    new_pid = study_pid_of(submit_study())
    files_before = read_files_by_path()
    capsys.readouterr()

    def no_question(*args, **kwargs) -> bool:
        raise AssertionError("confirmation must not be read from a non-terminal stdin")

    monkeypatch.setattr(typer, "confirm", no_question)

    with pytest.raises(typer.Abort):
        replace_study(old_pid=old_pid, new_pid=new_pid)

    assert capsys.readouterr().out.splitlines()[-1] == (
        "Replacing a study needs confirmation, but stdin is not a terminal."
        " Re-run it interactively."
    )
    assert read_files_by_path() == files_before


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_merge_of_legacy_accessions_asks_nothing(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """A merge of legacy accessions only gets a new root without asking, since none
    of them can be continued.
    """
    _, legacy_map = submit_legacy()
    first = next(iter(legacy_map["studies"].values()))
    # the legacy fixture holds the default promised accession already
    second = "GHGAS00000000000002"
    submit_promised(study_accession=second)
    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "prompt", fail_if_asked)

    successor = submit_study(replaces=[first, second])

    assert study_pid_of(successor).endswith(".1")
    assert successor["supersedes"] == [first, second]


def test_submit_merge_offers_only_study_pids(
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """A merge of a study PID and a legacy accession offers that study PID and a new
    root, but not the legacy accession, which cannot be continued.
    """
    study_pid = study_pid_of(submit_study())
    _, legacy_map = submit_legacy()
    legacy_accession = next(iter(legacy_map["studies"].values()))
    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "prompt", lambda *args, **kwargs: 1)
    capsys.readouterr()

    successor = submit_study(replaces=[study_pid, legacy_accession])

    options = [
        line for line in capsys.readouterr().out.splitlines() if line.startswith("  ")
    ]
    assert options == [f"  1) {study_pid}", "  2) none, start a new lineage"]
    assert study_pid_of(successor) == study_pid.removesuffix(".1") + ".2"


def test_submit_replaces_continues_a_continued_study(example_workdir: Path):
    """Superseding a study that itself continued another raises the version again on
    the same root: A.1, then A.2, then A.3.
    """
    first = study_pid_of(submit_study())
    root = first.removesuffix(".1")

    second = study_pid_of(submit_study(replaces=[first]))
    third_submission = submit_study(replaces=[second])

    assert second == f"{root}.2"
    assert study_pid_of(third_submission) == f"{root}.3"
    assert third_submission["supersedes"] == [second]


def test_submit_replaces_again_after_a_stopped_run_names_the_pending_submission(
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Running `submit --replaces` again after a run that stopped before completing
    is refused before anything is written, and the message names the pending
    submission and how to finish it.
    """
    predecessor = study_pid_of(submit_study())
    monkeypatch.setattr(
        SubmissionRegistry, "complete_submission", failing_complete_submission
    )
    with pytest.raises(typer.Abort):
        submit_study(replaces=[predecessor])
    monkeypatch.undo()
    pending_paths = submission_paths()
    capsys.readouterr()

    with pytest.raises(typer.Abort):
        submit_study(replaces=[predecessor])

    assert submission_paths() == pending_paths
    output = capsys.readouterr().out
    submissions = [
        json.loads(path.read_text(encoding="utf-8")) for path in pending_paths
    ]
    pending_id = next(
        submission["id"]
        for submission in submissions
        if submission["supersedes"] == [predecessor]
    )
    assert f"held by the pending submission '{pending_id}'" in output
    assert "Finish it with 'dskit metadata submit-pending'." in output
