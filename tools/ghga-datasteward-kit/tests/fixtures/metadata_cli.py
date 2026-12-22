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

"""Helpers shared by the tests of the metadata commands.

They work on the stores of the work directory, so they must be called from within
a work directory fixture, since the test config uses paths relative to the current
working directory.
"""

import io
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from ghga_datasteward_kit import study_pid_reservation
from ghga_datasteward_kit.cli.metadata import submit
from ghga_datasteward_kit.cli.metadata import submit_legacy as submit_legacy_command
from ghga_datasteward_kit.cli.metadata import submit_pending as submit_pending_command
from metldata.submission_registry.submission_registry import SubmissionRegistry
from tests.fixtures.metadata import (
    LEGACY_SUBMISSION_ID,
    LEGACY_SUBMISSION_PATH,
    METADATA_CONFIG_PATH,
    ORIGINAL_METADATA_PATH,
)

# the legacy prefixes for the classes of the test model
TEST_LEGACY_PREFIXES = {
    "Study": "GHGAS",
    "SampleFile": "GHGAF",
    "ExperimentFile": "GHGAF",
    "Dataset": "GHGAD",
    "DataAccessPolicy": "GHGAP",
    "DataAccessCommittee": "GHGAC",
    "Sample": "GHGAN",
    "Experiment": "GHGAX",
}

# a legacy study accession handed out before the study's metadata arrived
PROMISED_STUDY_ACCESSION = "GHGAS00000000000001"

INTERNAL_NAME = "Internal Name"


def submission_paths() -> set[Path]:
    """Return the paths of the stored submissions."""
    return set(Path("submission_store").glob("*.json"))


def read_submission(*, submission_id: str) -> dict:
    """Read a stored submission."""
    path = Path("submission_store") / f"{submission_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def read_accession_map(*, submission_id: str) -> dict[str, dict[str, str]]:
    """Read the accession map of a stored submission."""
    return read_submission(submission_id=submission_id)["accession_map"]


def read_single_submission() -> dict:
    """Read the one submission in the submission store."""
    paths = list(submission_paths())
    assert len(paths) == 1
    return json.loads(paths[0].read_text(encoding="utf-8"))


def study_pid_of(submission: dict) -> str:
    """Return the study PID of a stored submission."""
    return next(iter(submission["accession_map"]["studies"].values()))


def submit_legacy() -> tuple[str, dict[str, dict[str, str]]]:
    """Store a completed submission accessioned before study PIDs, as only such a
    submission can be amended, and return its ID and accession map.

    Copied from a fixture rather than submitted, since `submit` mints study PIDs
    only.
    """
    shutil.copyfile(
        LEGACY_SUBMISSION_PATH,
        Path("submission_store") / f"{LEGACY_SUBMISSION_ID}.json",
    )
    return LEGACY_SUBMISSION_ID, read_accession_map(submission_id=LEGACY_SUBMISSION_ID)


def submit_promised(
    *,
    metadata_path: Path = ORIGINAL_METADATA_PATH,
    study_accession: str = PROMISED_STUDY_ACCESSION,
) -> None:
    """Run `submit-legacy` on the given metadata with the given study accession."""
    submit_legacy_command(
        submission_title="Test Title",
        submission_description="Test Description",
        study_accession=study_accession,
        metadata_path=metadata_path,
        config_path=METADATA_CONFIG_PATH,
    )


def submit_study(*, replaces: list[str] | None = None) -> dict:
    """Run `submit` with the original metadata and return the new submission."""
    paths_before = submission_paths()
    submit(
        submission_title="Test Title",
        submission_description="Test Description",
        metadata_path=ORIGINAL_METADATA_PATH,
        config_path=METADATA_CONFIG_PATH,
        replaces=replaces,
    )
    (path,) = submission_paths() - paths_before
    return json.loads(path.read_text(encoding="utf-8"))


def reserve() -> tuple[str, str]:
    """Reserve a study PID and return the submission ID and the PID."""
    return study_pid_reservation.reserve_study_pid_from_path(
        submission_title=INTERNAL_NAME,
        submission_description=None,
        config_path=METADATA_CONFIG_PATH,
    )


def submit_reserved(
    *,
    submission_id: str,
    study_pid: str,
    metadata_path: Path = ORIGINAL_METADATA_PATH,
) -> None:
    """Run `submit-pending` on the given submission with the given study PID."""
    submit_pending_command(
        submission_id=submission_id,
        study_pid=study_pid,
        submission_title="Test Title",
        submission_description="Test Description",
        metadata_path=metadata_path,
        config_path=METADATA_CONFIG_PATH,
    )


def write_changed_metadata(*, old: str, new: str) -> Path:
    """Write the original metadata with one text replaced, and return its path."""
    original = ORIGINAL_METADATA_PATH.read_text(encoding="utf-8")
    assert old in original
    path = Path("changed_metadata.yaml")
    path.write_text(original.replace(old, new), encoding="utf-8")
    return path


class _TerminalStdin(io.StringIO):
    """A stdin that claims to be a terminal, so confirmation is reachable."""

    def isatty(self) -> bool:
        return True


def pretend_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the amend command believe it is running interactively.

    Under pytest stdin is not a terminal, and a risky amendment is refused outright
    without one, so a test that exercises the prompt has to say it has one.
    """
    monkeypatch.setattr(sys, "stdin", _TerminalStdin())


def answer_yes(*args: Any, **kwargs: Any) -> bool:
    """Stand in for a user who confirms the question."""
    return True


def answer_no(*args: Any, **kwargs: Any) -> bool:
    """Stand in for a user who declines the question."""
    return False


def fail_if_asked(*args: Any, **kwargs: Any) -> bool:
    """Stand in for a question that must not be asked, failing the test if it is."""
    raise AssertionError("confirmation must not be read from a non-terminal stdin")


def failing_complete_submission(self: SubmissionRegistry, *, id_: str) -> None:
    """Stand in for a run that stops before the submission is completed."""
    raise OSError("stopped before completing")


def failing_upsert(self: SubmissionRegistry, **kwargs) -> None:
    """Stand in for a lineage whose datasets hold the same files under different
    dataset blocks.
    """
    raise SubmissionRegistry.DatasetBlockConflictError(blocks={"K7P", "M3Q"})
