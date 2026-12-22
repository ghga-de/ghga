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

"""Tests of `metadata submit` and `metadata transform`"""

import re
from pathlib import Path

import pytest
import typer

from ghga_datasteward_kit.cli.metadata import submit, transform
from ghga_service_commons.utils.accessions import STUDY_PID_PATTERN
from metldata.submission_registry.submission_registry import SubmissionRegistry
from tests.fixtures.metadata import (
    ARCHIVE_METADATA_CONFIG_PATH,
    ARCHIVE_ORIGINAL_METADATA_PATH,
    ARCHIVE_ORIGINAL_MODEL_PATH,
    METADATA_CONFIG_PATH,
    ORIGINAL_METADATA_PATH,
)
from tests.fixtures.metadata_cli import (
    failing_complete_submission,
    failing_upsert,
    read_single_submission,
    study_pid_of,
    submit_study,
    write_changed_metadata,
)
from tests.metadata.conftest import workdir_factory

archive_workdir = workdir_factory(ARCHIVE_ORIGINAL_MODEL_PATH)


def test_happy(example_workdir: Path):
    """Test the 'happy' test case that is expected to run through without errors"""
    submit(
        submission_title="Test Title",
        submission_description="Test Description",
        metadata_path=ORIGINAL_METADATA_PATH,
        config_path=METADATA_CONFIG_PATH,
    )

    transform(config_path=METADATA_CONFIG_PATH)


def test_archive_happy(archive_workdir: Path):
    """Test the 'happy' test case that is expected to run through without errors"""
    submit(
        submission_title="Test Title",
        submission_description="Test Description",
        metadata_path=ARCHIVE_ORIGINAL_METADATA_PATH,
        config_path=ARCHIVE_METADATA_CONFIG_PATH,
    )

    transform(config_path=ARCHIVE_METADATA_CONFIG_PATH)


def test_submit_invalid_metadata_reports_the_pending_submission(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """Metadata failing validation leaves a pending submission without a study PID,
    and the message names it and where to find it.
    """
    metadata_path = write_changed_metadata(
        old="  - alias: test_sample_02\n", new="  - alias: test_sample_01\n"
    )

    with pytest.raises(typer.Abort):
        submit(
            submission_title="Test Title",
            submission_description="Test Description",
            metadata_path=metadata_path,
            config_path=METADATA_CONFIG_PATH,
        )

    submission = read_single_submission()
    assert submission["accession_map"] == {}
    output = capsys.readouterr().out
    assert f"Submission {submission['id']} was created but not completed" in output
    assert "test_sample_01" in output
    assert "list-pending" in output


def test_submit_failed_completion_reports_the_pending_submission(
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """A run that stops after the study PID is saved leaves a pending submission with
    that PID, and the message names it and where to find it.
    """
    monkeypatch.setattr(
        SubmissionRegistry, "complete_submission", failing_complete_submission
    )

    with pytest.raises(typer.Abort):
        submit_study()

    submission = read_single_submission()
    assert re.fullmatch(STUDY_PID_PATTERN, study_pid_of(submission))
    assert submission["status_history"][-1]["new_status"] == "pending"
    output = capsys.readouterr().out
    assert f"Submission {submission['id']} was created but not completed" in output
    assert "stopped before completing" in output


def test_submit_reports_a_dataset_block_conflict(
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """A dataset block conflict in the lineage ends `submit` with a message naming
    the blocks and the pending submission it leaves, not with a traceback.
    """
    monkeypatch.setattr(SubmissionRegistry, "upsert_submission_content", failing_upsert)

    with pytest.raises(typer.Abort):
        submit_study()

    submission = read_single_submission()
    output = capsys.readouterr().out
    assert f"Submission {submission['id']} was created but not completed" in output
    assert "['K7P', 'M3Q']" in output
