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

"""Metadata related tests"""

import io
import json
import os
import re
import shutil
import sys
from collections.abc import Callable, Generator
from functools import partial
from pathlib import Path
from typing import NamedTuple

import pytest
import typer
import yaml

from ghga_datasteward_kit import study_pid_reservation
from ghga_datasteward_kit.amendment import amendment, legacy_accessioning
from ghga_datasteward_kit.amendment.amendment import AccessionChanges
from ghga_datasteward_kit.amendment.exceptions import (
    AccessionNotLegacyError,
    AmendmentStatusError,
    StudyAccessionInUseError,
    StudyAccessionMissingError,
    StudyAccessionNotLegacyError,
)
from ghga_datasteward_kit.cli.metadata import amend, list_pending, submit, transform
from ghga_datasteward_kit.cli.metadata import (
    replace_study as replace_study_command,
)
from ghga_datasteward_kit.cli.metadata import (
    reserve_study_pid as reserve_study_pid_command,
)
from ghga_datasteward_kit.cli.metadata import submit_legacy as submit_legacy_command
from ghga_datasteward_kit.cli.metadata import submit_pending as submit_pending_command
from ghga_service_commons.utils.accessions import STUDY_PID_PATTERN
from metldata.metadata_utils import normalize_alias
from metldata.model_utils.anchors import AnchorPoint
from metldata.model_utils.metadata_validator import MetadataValidationError
from metldata.submission_registry.models import Submission
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.submission_store import SubmissionStore
from metldata.submission_registry.supersede import PredecessorAlreadySupersededError
from tests.fixtures.metadata import (
    AMENDED_METADATA_PATH,
    ARCHIVE_METADATA_CONFIG_PATH,
    ARCHIVE_ORIGINAL_METADATA_PATH,
    ARCHIVE_ORIGINAL_MODEL_PATH,
    DROPPED_METADATA_PATH,
    LEGACY_SUBMISSION_ID,
    LEGACY_SUBMISSION_PATH,
    METADATA_CONFIG_PATH,
    ORIGINAL_METADATA_PATH,
    ORIGINAL_MODEL_PATH,
)


def workdir_factory(original_model_path: Path):
    """Prepare a work directory for the provided model."""

    @pytest.fixture
    def workdir(tmp_path: Path) -> Generator[Path]:
        """Prepare a work directory for"""
        tmp_path.joinpath("event_store").mkdir()
        tmp_path.joinpath("submission_store").mkdir()
        tmp_path.joinpath("accession_store").touch()
        tmp_path.joinpath("artifact_model").touch()
        shutil.copyfile(original_model_path, tmp_path / "original_model.yaml")
        cwd = os.getcwd()
        os.chdir(tmp_path)
        yield tmp_path
        os.chdir(cwd)

    return workdir


example_workdir = workdir_factory(ORIGINAL_MODEL_PATH)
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


def submit_original() -> tuple[str, dict[str, dict[str, str]]]:
    """Submit the original metadata and return the submission ID and accession map.

    Must be called from within a work directory fixture, since the test config uses
    paths relative to the current working directory.
    """
    submit(
        submission_title="Test Title",
        submission_description="Test Description",
        metadata_path=ORIGINAL_METADATA_PATH,
        config_path=METADATA_CONFIG_PATH,
    )

    submission_paths = list(Path("submission_store").glob("*.json"))
    assert len(submission_paths) == 1

    submission = json.loads(submission_paths[0].read_text(encoding="utf-8"))
    return submission["id"], submission["accession_map"]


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


def read_submission(*, submission_id: str) -> dict:
    """Read a stored submission."""
    path = Path("submission_store") / f"{submission_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def read_accession_map(*, submission_id: str) -> dict[str, dict[str, str]]:
    """Read the accession map of a stored submission."""
    return read_submission(submission_id=submission_id)["accession_map"]


def submit_legacy() -> tuple[str, dict[str, dict[str, str]]]:
    """Store a completed submission accessioned before study PIDs, as only such a
    submission can be amended, and return its ID and accession map.

    Copied from a fixture rather than submitted, since `submit` mints study PIDs
    only. Must be called from within a work directory fixture, like
    `submit_original`.
    """
    shutil.copyfile(
        LEGACY_SUBMISSION_PATH,
        Path("submission_store") / f"{LEGACY_SUBMISSION_ID}.json",
    )
    return LEGACY_SUBMISSION_ID, read_accession_map(submission_id=LEGACY_SUBMISSION_ID)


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


@pytest.mark.usefixtures("legacy_amendment")
def test_amend_preserves_accessions(example_workdir: Path):
    """Test that amending a submission with an added file keeps every accession that
    was already assigned, and mints one only for the added alias.
    """
    submission_id, accessions_before = submit_legacy()

    amend(
        submission_id=submission_id,
        metadata_path=AMENDED_METADATA_PATH,
        config_path=METADATA_CONFIG_PATH,
    )

    accessions_after = read_accession_map(submission_id=submission_id)

    for anchor, accessions in accessions_before.items():
        for alias, accession in accessions.items():
            assert accessions_after[anchor][alias] == accession

    minted = {
        (anchor, alias)
        for anchor, accessions in accessions_after.items()
        for alias in accessions
        if alias not in accessions_before.get(anchor, {})
    }
    assert minted == {("sample_files", "test_sample_03_R1")}, (
        "amend minted accessions for aliases other than the added one; if the"
        + " fixtures changed, legacy_submission.json may no longer hold the content"
        + " of original_metadata.yaml"
    )

    # the submission and its source event are replaced, not duplicated:
    assert len(list(Path("submission_store").glob("*.json"))) == 1
    assert len(list(Path("event_store/source_events").glob("*.json"))) == 1

    transform(config_path=METADATA_CONFIG_PATH)


@pytest.mark.usefixtures("legacy_amendment")
def test_amend_dropped_alias_needs_confirmation(
    example_workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Test that an amendment dropping an alias is refused unless confirmed, and that
    refusing it leaves the submission untouched and reports no success.
    """
    submission_id, _ = submit_legacy()
    submission_path = Path("submission_store") / f"{submission_id}.json"
    content_before = submission_path.read_bytes()

    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: False)

    with pytest.raises(typer.Abort):
        amend(
            submission_id=submission_id,
            metadata_path=DROPPED_METADATA_PATH,
            config_path=METADATA_CONFIG_PATH,
        )

    assert submission_path.read_bytes() == content_before
    assert "amended." not in capsys.readouterr().out


@pytest.mark.usefixtures("legacy_amendment")
def test_amend_dropped_alias_confirmed(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Test that a confirmed amendment drops the accession of a removed alias and
    keeps all others.
    """
    submission_id, accessions_before = submit_legacy()

    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: True)

    amend(
        submission_id=submission_id,
        metadata_path=DROPPED_METADATA_PATH,
        config_path=METADATA_CONFIG_PATH,
    )

    accessions_after = read_accession_map(submission_id=submission_id)
    assert "test_sample_01_R2" not in accessions_after["sample_files"]
    assert (
        accessions_after["sample_files"]["test_sample_01_R1"]
        == accessions_before["sample_files"]["test_sample_01_R1"]
    )


@pytest.mark.parametrize("keep_anchor", [False, True], ids=["no_anchor", "empty"])
def test_amend_without_study_accession(example_workdir: Path, keep_anchor: bool):
    """Test that a stored accession map without a study accession is refused with an
    error naming the submission, whether the study's anchor is missing or empty.
    """
    submission_id, _ = submit_original()
    path = Path("submission_store") / f"{submission_id}.json"
    submission = json.loads(path.read_text(encoding="utf-8"))
    accession_map = submission["accession_map"]
    study_anchor = next(
        anchor
        for anchor, accessions in accession_map.items()
        if any(
            re.fullmatch(STUDY_PID_PATTERN, accession)
            for accession in accessions.values()
        )
    )
    if keep_anchor:
        accession_map[study_anchor] = {}
    else:
        del accession_map[study_anchor]
    path.write_text(json.dumps(submission), encoding="utf-8")

    with pytest.raises(StudyAccessionMissingError, match=submission_id):
        amend(
            submission_id=submission_id,
            metadata_path=AMENDED_METADATA_PATH,
            config_path=METADATA_CONFIG_PATH,
        )


def test_amend_refuses_study_pid_submission(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """Test that a submission whose study has a study PID is refused, naming the
    submission, and that nothing is written or minted and no success is reported.
    """
    submission_id, _ = submit_original()
    submission_path = Path("submission_store") / f"{submission_id}.json"
    content_before = submission_path.read_bytes()
    accession_store_before = Path("accession_store").read_text(encoding="utf-8")

    with pytest.raises(AccessionNotLegacyError, match=submission_id):
        amend(
            submission_id=submission_id,
            metadata_path=AMENDED_METADATA_PATH,
            config_path=METADATA_CONFIG_PATH,
        )

    assert submission_path.read_bytes() == content_before
    assert Path("accession_store").read_text(encoding="utf-8") == accession_store_before
    assert "amended." not in capsys.readouterr().out


def test_amend_unknown_submission(example_workdir: Path):
    """Test that amending a submission that does not exist is an error."""
    submit_original()

    with pytest.raises(SubmissionStore.SubmissionDoesNotExistError):
        amend(
            submission_id="does-not-exist",
            metadata_path=AMENDED_METADATA_PATH,
            config_path=METADATA_CONFIG_PATH,
        )


@pytest.mark.usefixtures("legacy_amendment")
def test_amend_mints_nothing_when_aborted(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Test that planning an amendment does not consume accessions, so declining one
    leaves the accession store untouched.
    """
    submission_id, _ = submit_legacy()
    accession_store_before = Path("accession_store").read_text(encoding="utf-8")

    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: False)

    with pytest.raises(typer.Abort):
        amend(
            submission_id=submission_id,
            metadata_path=DROPPED_METADATA_PATH,
            config_path=METADATA_CONFIG_PATH,
        )

    assert Path("accession_store").read_text(encoding="utf-8") == accession_store_before


def test_needs_confirmation():
    """Test which amendments are considered risky enough to confirm."""
    pure_addition = AccessionChanges(
        preserved={"files": {"a": "GHGAF1"}}, new_aliases={"files": ["b"]}
    )
    assert not amendment.needs_confirmation(changes=pure_addition)

    with_drop = AccessionChanges(
        preserved={"files": {"a": "GHGAF1"}}, dropped={"files": {"b": "GHGAF2"}}
    )
    assert amendment.needs_confirmation(changes=with_drop)

    nothing_preserved = AccessionChanges(new_aliases={"files": ["a"]})
    assert amendment.needs_confirmation(changes=nothing_preserved)


ANCHOR_POINTS = {
    "Class1": AnchorPoint(
        root_slot="class1_anchor", target_class="Class1", identifier_slot="alias"
    ),
    "Class2": AnchorPoint(
        root_slot="class2_anchor", target_class="Class2", identifier_slot="alias"
    ),
}


def test_plan_accession_changes():
    """Test planning the accession changes an amendment would cause.

    Covers an alias that keeps its accession, an alias that needs a new one, an alias
    that loses its accession, and a whole anchor that disappears from the content.
    """
    changes = amendment.find_accession_changes(
        content={
            "class1_anchor": [{"alias": "kept"}, {"alias": "added"}],
        },
        existing_accession_map={
            "class1_anchor": {"kept": "ACC1", "gone": "ACC2"},
            "class2_anchor": {"orphan": "ACC3"},
        },
        anchor_points_by_target=ANCHOR_POINTS,
        class_names=ANCHOR_POINTS.keys(),
    )

    assert changes.preserved == {"class1_anchor": {"kept": "ACC1"}}
    assert changes.new_aliases == {"class1_anchor": ["added"]}
    assert changes.dropped == {
        "class1_anchor": {"gone": "ACC2"},
        "class2_anchor": {"orphan": "ACC3"},
    }
    assert changes.preserved_count == 1
    assert changes.new_alias_count == 1
    assert changes.dropped_count == 2
    assert not changes.is_lossless


def test_plan_accession_changes_pure_addition():
    """Test that adding a resource preserves every existing accession and drops none,
    which is the case the amend command exists for.
    """
    changes = amendment.find_accession_changes(
        content={"class1_anchor": [{"alias": "old"}, {"alias": "new"}]},
        existing_accession_map={"class1_anchor": {"old": "ACC1"}},
        anchor_points_by_target=ANCHOR_POINTS,
        class_names=ANCHOR_POINTS.keys(),
    )

    assert changes.preserved == {"class1_anchor": {"old": "ACC1"}}
    assert changes.new_aliases == {"class1_anchor": ["new"]}
    assert changes.is_lossless


def test_amend_requires_completed_submission(example_workdir: Path):
    """Test that a submission still pending cannot be amended.

    `submit` always completes a submission, so this only happens if a previous run was
    interrupted between providing content and completing it.
    """
    submission_id, _ = submit_original()

    # drop the completion, leaving the submission pending
    submission_path = Path("submission_store") / f"{submission_id}.json"
    submission = json.loads(submission_path.read_text(encoding="utf-8"))
    submission["status_history"] = submission["status_history"][:1]
    assert submission["status_history"][0]["new_status"] == "pending"
    submission_path.write_text(json.dumps(submission), encoding="utf-8")

    with pytest.raises(AmendmentStatusError):
        amend(
            submission_id=submission_id,
            metadata_path=AMENDED_METADATA_PATH,
            config_path=METADATA_CONFIG_PATH,
        )


@pytest.mark.usefixtures("legacy_amendment")
def test_amend_refuses_risky_amendment_without_a_terminal(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Test that a risky amendment is refused when stdin is not a terminal.

    `typer.confirm` reads with `input()` and never checks for a terminal, so a piped
    `y` would otherwise answer for someone who never saw the report. The prompt is the
    only safeguard against dropping accessions, so it must not be answerable that way.
    """
    submission_id, _ = submit_legacy()
    submission_path = Path("submission_store") / f"{submission_id}.json"
    content_before = submission_path.read_bytes()
    accession_store_before = Path("accession_store").read_text(encoding="utf-8")

    # a terminal is never pretended here, and answering must not even be attempted
    def fail_if_asked(*args, **kwargs):
        raise AssertionError("confirmation must not be read from a non-terminal stdin")

    monkeypatch.setattr(typer, "confirm", fail_if_asked)

    with pytest.raises(typer.Abort):
        amend(
            submission_id=submission_id,
            metadata_path=DROPPED_METADATA_PATH,
            config_path=METADATA_CONFIG_PATH,
        )

    assert submission_path.read_bytes() == content_before
    assert Path("accession_store").read_text(encoding="utf-8") == accession_store_before


# the file classes of the test model, in place of the GHGA model's
TEST_FILE_CLASS_NAMES = ("SampleFile", "ExperimentFile")


@pytest.fixture
def legacy_amendment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let an amendment run on the test model: mint legacy accessions with prefixes for
    its classes, and compare its file classes.
    """
    monkeypatch.setattr(legacy_accessioning, "LEGACY_PREFIXES", TEST_LEGACY_PREFIXES)
    monkeypatch.setattr(
        amendment,
        "find_accession_changes",
        partial(amendment.find_accession_changes, class_names=TEST_FILE_CLASS_NAMES),
    )


@pytest.mark.usefixtures("legacy_amendment")
def test_amend_mints_legacy_accession(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """Test that an amendment mints a legacy accession for a new alias, 'GHGAF' and 14
    digits for a file, registers it as legacy in the accession store, and reports
    its success last.
    """
    submission_id, _ = submit_legacy()

    amend(
        submission_id=submission_id,
        metadata_path=AMENDED_METADATA_PATH,
        config_path=METADATA_CONFIG_PATH,
    )

    output_lines = capsys.readouterr().out.splitlines()
    assert output_lines[-1] == f"Submission {submission_id} amended."

    accessions_after = read_accession_map(submission_id=submission_id)
    minted = accessions_after["sample_files"]["test_sample_03_R1"]
    assert re.fullmatch(r"GHGAF\d{14}", minted)

    accession_store = json.loads(Path("accession_store").read_text(encoding="utf-8"))
    assert accession_store["legacy"] == [minted]


@pytest.mark.usefixtures("legacy_amendment")
def test_amend_class_without_legacy_prefix(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Test that a new resource of a class without a legacy prefix is refused with an
    error naming the class, and that the accession map stays unchanged.
    """
    submission_id, accessions_before = submit_legacy()
    prefixes = {
        class_name: prefix
        for class_name, prefix in TEST_LEGACY_PREFIXES.items()
        if class_name != "SampleFile"
    }
    monkeypatch.setattr(legacy_accessioning, "LEGACY_PREFIXES", prefixes)

    with pytest.raises(
        legacy_accessioning.LegacyAccessionRegistry.AccessionGenerationError,
        match="'SampleFile'",
    ):
        amend(
            submission_id=submission_id,
            metadata_path=AMENDED_METADATA_PATH,
            config_path=METADATA_CONFIG_PATH,
        )

    assert read_accession_map(submission_id=submission_id) == accessions_before


@pytest.mark.usefixtures("legacy_amendment")
def test_amend_renamed_study_keeps_its_accession(example_workdir: Path):
    """Test that a study whose alias changed keeps its accession under the new alias,
    since a new alias does not make it a new study.
    """
    submission_id, accessions_before = submit_legacy()
    renamed_metadata_path = Path("renamed_metadata.yaml")
    renamed_metadata_path.write_text(
        ORIGINAL_METADATA_PATH.read_text(encoding="utf-8").replace(
            "alias: test_study", "alias: renamed_study"
        ),
        encoding="utf-8",
    )

    amendment.amend_metadata_from_path(
        submission_id=submission_id,
        metadata_path=renamed_metadata_path,
        config_path=METADATA_CONFIG_PATH,
    )

    accessions_after = read_accession_map(submission_id=submission_id)
    assert accessions_after["studies"] == {
        "renamed_study": accessions_before["studies"]["test_study"]
    }


LEGACY_ANCHORS = {
    "C": AnchorPoint(root_slot="files", target_class="C", identifier_slot="alias"),
    "D": AnchorPoint(root_slot="others", target_class="D", identifier_slot="alias"),
}


def test_check_alias_uniqueness_per_class():
    """Test that an alias repeated within a class is rejected, and one shared across
    classes is not, since legacy accessions hold no alias.
    """
    legacy_accessioning.check_alias_uniqueness_per_class(
        content={"files": [{"alias": "a"}], "others": [{"alias": "a"}]},
        anchor_points_by_target=LEGACY_ANCHORS,
    )

    with pytest.raises(
        MetadataValidationError, match=r"value 'a': .* 2 entities of the class 'C'"
    ):
        legacy_accessioning.check_alias_uniqueness_per_class(
            content={"files": [{"alias": "a"}, {"alias": "a"}, {"alias": "b"}]},
            anchor_points_by_target=LEGACY_ANCHORS,
        )


# a legacy study accession handed out before the study's metadata arrived
PROMISED_STUDY_ACCESSION = "GHGAS00000000000001"

# the legacy prefix per anchor of the test model, the study aside
TEST_LEGACY_PREFIXES_BY_ANCHOR = {
    "sample_files": "GHGAF",
    "experiment_files": "GHGAF",
    "datasets": "GHGAD",
    "samples": "GHGAN",
    "experiments": "GHGAX",
}


def submit_promised(
    *,
    metadata_path: Path = ORIGINAL_METADATA_PATH,
    study_accession: str = PROMISED_STUDY_ACCESSION,
) -> None:
    """Run `submit-legacy` on the given metadata with the given study accession.

    Must be called from within a work directory fixture, like `submit_original`.
    """
    submit_legacy_command(
        submission_title="Test Title",
        submission_description="Test Description",
        study_accession=study_accession,
        metadata_path=metadata_path,
        config_path=METADATA_CONFIG_PATH,
    )


def read_single_submission() -> dict:
    """Read the one submission in the submission store."""
    submission_paths = list(Path("submission_store").glob("*.json"))
    assert len(submission_paths) == 1
    return json.loads(submission_paths[0].read_text(encoding="utf-8"))


def write_changed_metadata(*, old: str, new: str) -> Path:
    """Write the original metadata with one text replaced, and return its path."""
    original = ORIGINAL_METADATA_PATH.read_text(encoding="utf-8")
    assert old in original
    path = Path("changed_metadata.yaml")
    path.write_text(original.replace(old, new), encoding="utf-8")
    return path


def failing_insert_new(self: SubmissionStore, *, submission: Submission) -> None:
    """Stand in for a submission store that cannot write."""
    raise OSError("cannot write the submission")


def assert_nothing_submitted() -> None:
    """Check that no submission and no source event were written."""
    assert not list(Path("submission_store").glob("*.json"))
    assert not list(Path("event_store").rglob("*.json"))


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_legacy_mints_legacy_accessions(
    example_workdir: Path, capsys: pytest.CaptureFixture[str]
):
    """Test that `submit-legacy` gives the study the promised accession and every
    other resource a legacy one, registers all of them in the accession store, stores
    the submission as completed and reports its ID last.
    """
    submit_promised()

    submission = read_single_submission()
    accession_map = submission["accession_map"]

    output_lines = capsys.readouterr().out.splitlines()
    assert output_lines[-1] == f"Submission {submission['id']} submitted."

    assert accession_map["studies"] == {"test_study": PROMISED_STUDY_ACCESSION}

    # a map of legacy accessions holds every class, and one for each of its aliases
    assert set(accession_map) == set(submission["content"])
    for anchor, prefix in TEST_LEGACY_PREFIXES_BY_ANCHOR.items():
        aliases = {resource["alias"] for resource in submission["content"][anchor]}
        assert set(accession_map[anchor]) == aliases
        for accession in accession_map[anchor].values():
            assert re.fullmatch(rf"{prefix}\d{{14}}", accession)

    all_accessions = [
        accession
        for accessions in accession_map.values()
        for accession in accessions.values()
    ]
    accession_store = json.loads(Path("accession_store").read_text(encoding="utf-8"))
    assert sorted(accession_store["legacy"]) == sorted(all_accessions)
    assert accession_store["years"] == {}

    assert submission["status_history"][-1]["new_status"] == "completed"
    assert len(list(Path("event_store/source_events").glob("*.json"))) == 1

    transform(config_path=METADATA_CONFIG_PATH)


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_legacy_can_be_amended(example_workdir: Path):
    """Test that a submission from `submit-legacy` is amended like one from before
    study PIDs: an added file gets an accession and all others are kept.
    """
    submit_promised()
    submission = read_single_submission()

    amend(
        submission_id=submission["id"],
        metadata_path=AMENDED_METADATA_PATH,
        config_path=METADATA_CONFIG_PATH,
    )

    accessions_after = read_accession_map(submission_id=submission["id"])
    for anchor, accessions in submission["accession_map"].items():
        for alias, accession in accessions.items():
            assert accessions_after[anchor][alias] == accession
    assert re.fullmatch(
        r"GHGAF\d{14}", accessions_after["sample_files"]["test_sample_03_R1"]
    )


@pytest.mark.usefixtures("legacy_amendment")
@pytest.mark.parametrize(
    "study_accession",
    [
        "GHGA.26.ABC.1",
        "GHGAS123",
        "ghgas00000000000001",
        "GHGAS000000000000012",
        "GHGAF00000000000001",
    ],
    ids=["study_pid", "too_short", "lower_case", "too_long", "other_class"],
)
def test_submit_legacy_refuses_non_legacy_accession(
    example_workdir: Path, study_accession: str
):
    """Test that a study accession that is not a legacy one is refused by name, before
    anything is minted or written.
    """
    with pytest.raises(StudyAccessionNotLegacyError, match=re.escape(study_accession)):
        submit_promised(study_accession=study_accession)

    assert_nothing_submitted()
    assert Path("accession_store").read_text(encoding="utf-8") == ""


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_legacy_refuses_accession_of_stored_submission(example_workdir: Path):
    """Test that a study accession a stored submission already has is refused, even
    when it is missing from the accession store, so a second run adds no second
    submission and mints nothing.
    """
    submit_promised()
    submission_id = read_single_submission()["id"]

    # as if registering the study accession had failed after the submission was written
    accession_store = json.loads(Path("accession_store").read_text(encoding="utf-8"))
    accession_store["legacy"].remove(PROMISED_STUDY_ACCESSION)
    Path("accession_store").write_text(json.dumps(accession_store), encoding="utf-8")
    accession_store_before = Path("accession_store").read_text(encoding="utf-8")

    with pytest.raises(StudyAccessionInUseError, match=submission_id):
        submit_promised()

    read_single_submission()
    assert Path("accession_store").read_text(encoding="utf-8") == accession_store_before


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_legacy_accepts_accession_entered_by_hand(example_workdir: Path):
    """Test that a study accession already in the accession store, but not used by
    any submission, is accepted and stays registered once.
    """
    Path("accession_store").write_text(
        json.dumps({"legacy": [PROMISED_STUDY_ACCESSION], "years": {}}),
        encoding="utf-8",
    )

    submit_promised()

    assert read_single_submission()["accession_map"]["studies"] == {
        "test_study": PROMISED_STUDY_ACCESSION
    }
    accession_store = json.loads(Path("accession_store").read_text(encoding="utf-8"))
    assert accession_store["legacy"].count(PROMISED_STUDY_ACCESSION) == 1


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_legacy_alias_repeated_in_class(example_workdir: Path):
    """Test that an alias used twice within one class is refused before anything is
    minted, and that the study accession is still free for the corrected metadata.
    """
    metadata_path = write_changed_metadata(
        old="  - alias: test_sample_02\n", new="  - alias: test_sample_01\n"
    )

    with pytest.raises(MetadataValidationError, match="test_sample_01"):
        submit_promised(metadata_path=metadata_path)

    assert_nothing_submitted()
    assert Path("accession_store").read_text(encoding="utf-8") == ""

    submit_promised()
    assert read_single_submission()["accession_map"]["studies"] == {
        "test_study": PROMISED_STUDY_ACCESSION
    }


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_legacy_failed_write_keeps_accession_free(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Test that a run that cannot write the submission does not register the study
    accession, and that the next run with the same accession goes through.
    """
    with monkeypatch.context() as patch:
        patch.setattr(SubmissionStore, "insert_new", failing_insert_new)
        with pytest.raises(OSError, match="cannot write the submission"):
            submit_promised()

    accession_store = json.loads(Path("accession_store").read_text(encoding="utf-8"))
    assert PROMISED_STUDY_ACCESSION not in accession_store["legacy"]

    submit_promised()
    assert read_single_submission()["accession_map"]["studies"] == {
        "test_study": PROMISED_STUDY_ACCESSION
    }


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_legacy_alias_shared_across_classes(example_workdir: Path):
    """Test that the same alias in two classes is accepted and gets two accessions,
    since a legacy accession does not contain the alias.
    """
    metadata_path = write_changed_metadata(
        old="test_experiment_01", new="test_sample_01"
    )

    submit_promised(metadata_path=metadata_path)

    accession_map = read_single_submission()["accession_map"]
    assert (
        accession_map["samples"]["test_sample_01"]
        != accession_map["experiments"]["test_sample_01"]
    )


@pytest.mark.usefixtures("legacy_amendment")
def test_submit_legacy_class_without_legacy_prefix(
    example_workdir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Test that a class without a legacy prefix is refused by name before anything is
    minted, with nothing submitted and the accession store untouched.
    """
    prefixes = {
        class_name: prefix
        for class_name, prefix in TEST_LEGACY_PREFIXES.items()
        if class_name != "Experiment"
    }
    monkeypatch.setattr(legacy_accessioning, "LEGACY_PREFIXES", prefixes)

    with pytest.raises(
        legacy_accessioning.LegacyAccessionRegistry.AccessionGenerationError,
        match="'Experiment'",
    ):
        submit_promised()

    assert_nothing_submitted()
    assert Path("accession_store").read_text(encoding="utf-8") == ""


INTERNAL_NAME = "Internal Name"


def reserve() -> tuple[str, str]:
    """Reserve a study PID and return the submission ID and the PID.

    Must be called from within a work directory fixture, like `submit_original`.
    """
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


@pytest.fixture
def confirm_submit_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the question of `submit-pending` with yes, from a pretended terminal."""
    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: True)


@pytest.fixture
def confirm_replace_study(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the question of `replace-study` with yes, from a pretended terminal."""
    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: True)


def failing_complete_submission(self: SubmissionRegistry, *, id_: str) -> None:
    """Stand in for a run that stops before the submission is completed."""
    raise OSError("stopped before completing")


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
    (stopped_id,) = {
        path.stem for path in Path("submission_store").glob("*.json")
    } - reserved_ids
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


def _decline(*args, **kwargs) -> bool:
    return False


def _fail_if_asked(*args, **kwargs) -> bool:
    raise AssertionError("confirmation must not be read from a non-terminal stdin")


@pytest.mark.parametrize(
    "terminal, confirm",
    [(True, _decline), (False, _fail_if_asked)],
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
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: True)
    submit_reserved(submission_id=submission_id, study_pid=study_pid)
    submission_before = read_submission(submission_id=submission_id)
    monkeypatch.setattr(typer, "confirm", _fail_if_asked)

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


def submission_paths() -> set[Path]:
    """Return the paths of the stored submissions."""
    return set(Path("submission_store").glob("*.json"))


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


def study_pid_of(submission: dict) -> str:
    """Return the study PID of a stored submission."""
    return next(iter(submission["accession_map"]["studies"].values()))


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
        submit_study(replaces=["GHGA.24.ZZZ.1"])

    assert capsys.readouterr().out.splitlines()[-1] == str(
        SubmissionRegistry.PredecessorNotFoundError(study_pid="GHGA.24.ZZZ.1")
    )
    assert not submission_paths()


def replace_study(*, old_pid: str, new_pid: str) -> None:
    """Run `replace-study` with the test config."""
    replace_study_command(
        old_pid=old_pid, new_pid=new_pid, config_path=METADATA_CONFIG_PATH
    )


def read_files_by_path() -> dict[Path, bytes]:
    """Return the bytes of every stored submission, by path."""
    return {path: path.read_bytes() for path in submission_paths()}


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
        "GHGA.24.ZZZ.1",
        study_pid_of(submit_study()),
        SubmissionRegistry.PredecessorNotFoundError(study_pid="GHGA.24.ZZZ.1"),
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
    monkeypatch.setattr(typer, "prompt", _fail_if_asked)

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


def failing_upsert(self: SubmissionRegistry, **kwargs) -> None:
    """Stand in for a lineage whose datasets hold the same files under different
    dataset blocks.
    """
    raise SubmissionRegistry.DatasetBlockConflictError(blocks={"K7P", "M3Q"})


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


def file_accession(study_pid: str, alias: str) -> str:
    """Return the accession of the file with the given alias in the given study."""
    return f"{study_pid}.{normalize_alias(alias)}"


def write_metadata_reusing(
    *,
    reused_accessions: tuple[str, str],
    in_two_datasets: bool = False,
    path: Path = Path("reusing_metadata.yaml"),
) -> Path:
    """Write the original metadata with its two sample files reusing the given
    accessions, and return its path. With `in_two_datasets`, the second sample file
    and the second experiment file move to a second dataset.
    """
    metadata = yaml.safe_load(ORIGINAL_METADATA_PATH.read_text(encoding="utf-8"))
    first_file, second_file = metadata["sample_files"]
    first_file["reused_accession"], second_file["reused_accession"] = reused_accessions

    if in_two_datasets:
        (first_dataset,) = metadata["datasets"]
        first_dataset["sample_files"].remove("test_sample_01_R2")
        first_dataset["experiment_files"].remove("test_sample_02_R2")
        metadata["datasets"].append(
            {
                "alias": "test_dataset_02",
                "data_access_policy": "test_dap_01",
                "sample_files": ["test_sample_01_R2"],
                "experiment_files": ["test_sample_02_R2"],
            }
        )
        second_file["dataset"] = "test_dataset_02"
        metadata["experiment_files"][1]["dataset"] = "test_dataset_02"

    path.write_text(yaml.safe_dump(metadata), encoding="utf-8")
    return path


def submit_reusing_study(*, predecessor: str) -> str:
    """Submit a study whose sample files reuse those of the predecessor, without
    superseding it, and return its study PID.
    """
    paths_before = submission_paths()
    submit(
        submission_title="Reusing",
        submission_description="Reuses the predecessor's files",
        metadata_path=write_metadata_reusing(
            reused_accessions=(
                file_accession(predecessor, "test_sample_01_R1"),
                file_accession(predecessor, "test_sample_01_R2"),
            ),
            path=Path("reusing_study.yaml"),
        ),
        config_path=METADATA_CONFIG_PATH,
    )
    (path,) = submission_paths() - paths_before
    return study_pid_of(json.loads(path.read_text(encoding="utf-8")))


class DskitStudies(NamedTuple):
    """The completed studies a flow may supersede: a study with a study PID, a
    second one whose files reuse the first one's, and one with a legacy accession.
    """

    predecessor: str
    reusing_study: str
    legacy_study: str


def _replaces_legacy(studies: DskitStudies) -> list[str]:
    return [studies.legacy_study]


def _merges(studies: DskitStudies) -> list[str]:
    return [studies.predecessor, studies.reusing_study]


def _continues(studies: DskitStudies) -> list[str]:
    return [studies.predecessor]


# The `--replaces` values of each way of running `submit`. A merge prompt is
# answered with a new lineage by `run_submit`.
SUBMIT_FLOWS: dict[str, Callable[[DskitStudies], list[str]]] = {
    "fresh_root": lambda _: [],
    "replaces_legacy": _replaces_legacy,
    "merge_new_root": _merges,
    "replaces_continued": _continues,
}


def run_submit(
    *, replaces: list[str], metadata_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run `submit`, answering a merge prompt with a new lineage."""
    pretend_terminal(monkeypatch)
    # the last option of the merge prompt starts a new lineage
    monkeypatch.setattr(typer, "prompt", lambda *args, **kwargs: len(replaces) + 1)
    submit(
        submission_title="Test Title",
        submission_description="Test Description",
        metadata_path=metadata_path,
        config_path=METADATA_CONFIG_PATH,
        replaces=replaces,
    )


@pytest.fixture
def stored_studies(example_workdir: Path) -> DskitStudies:
    """Store a study with a study PID, a study reusing its files, and a study with a
    legacy accession.
    """
    predecessor = study_pid_of(submit_study())
    reusing_study = submit_reusing_study(predecessor=predecessor)
    _, legacy_map = submit_legacy()
    legacy_study = next(iter(legacy_map["studies"].values()))
    return DskitStudies(
        predecessor=predecessor,
        reusing_study=reusing_study,
        legacy_study=legacy_study,
    )


def metadata_holding_one_file_twice(
    studies: DskitStudies, *, through_chain: bool, in_two_datasets: bool
) -> Path:
    """Write metadata whose two sample files reuse the predecessor's first file, by
    the same accession or through the reusing study's file, in one dataset or two.
    """
    second = studies.reusing_study if through_chain else studies.predecessor
    return write_metadata_reusing(
        reused_accessions=(
            file_accession(studies.predecessor, "test_sample_01_R1"),
            file_accession(second, "test_sample_01_R1"),
        ),
        in_two_datasets=in_two_datasets,
    )


ONE_FILE_TWICE = pytest.mark.parametrize(
    "through_chain, in_two_datasets",
    [(False, True), (True, True), (False, False), (True, False)],
    ids=[
        "literal_two_datasets",
        "chain_two_datasets",
        "literal_one_dataset",
        "chain_one_dataset",
    ],
)


@ONE_FILE_TWICE
@pytest.mark.parametrize("flow", SUBMIT_FLOWS.values(), ids=SUBMIT_FLOWS.keys())
def test_submit_refuses_one_file_twice(
    flow: Callable[[DskitStudies], list[str]],
    through_chain: bool,
    in_two_datasets: bool,
    stored_studies: DskitStudies,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """`submit` refuses metadata holding one file in two datasets or twice in one
    dataset, on every way of running it. It mints nothing, and the message names the
    files and the pending submission it leaves without a study PID.
    """
    accession_store_before = Path("accession_store").read_bytes()
    paths_before = submission_paths()
    capsys.readouterr()

    with pytest.raises(typer.Abort):
        run_submit(
            replaces=flow(stored_studies),
            metadata_path=metadata_holding_one_file_twice(
                stored_studies,
                through_chain=through_chain,
                in_two_datasets=in_two_datasets,
            ),
            monkeypatch=monkeypatch,
        )

    (path,) = submission_paths() - paths_before
    pending = json.loads(path.read_text(encoding="utf-8"))
    assert pending["accession_map"] == {}
    output = capsys.readouterr().out
    assert f"Submission {pending['id']} was created but not completed" in output
    assert "test_sample_01_R1, test_sample_01_R2" in output
    assert Path("accession_store").read_bytes() == accession_store_before


def _stop_submit(replaces: list[str], monkeypatch: pytest.MonkeyPatch) -> str:
    """Run `submit` with the original metadata, stopping before completion, and
    return the ID of the pending submission it leaves.
    """
    paths_before = submission_paths()
    with monkeypatch.context() as patch:
        patch.setattr(
            SubmissionRegistry, "complete_submission", failing_complete_submission
        )
        with pytest.raises(typer.Abort):
            run_submit(
                replaces=replaces,
                metadata_path=ORIGINAL_METADATA_PATH,
                monkeypatch=patch,
            )
    (path,) = submission_paths() - paths_before
    return path.stem


# How each way of reaching `submit-pending` leaves its pending submission: a
# reserved study PID, or a `submit` run that stopped before completing.
PENDING_FLOWS: dict[str, Callable[[DskitStudies, pytest.MonkeyPatch], str]] = {
    "reserved": lambda _, __: reserve()[0],
    "stopped_fresh_root": lambda _, monkeypatch: _stop_submit([], monkeypatch),
    "stopped_replaces_legacy": lambda studies, monkeypatch: _stop_submit(
        _replaces_legacy(studies), monkeypatch
    ),
    "stopped_merge_new_root": lambda studies, monkeypatch: _stop_submit(
        _merges(studies), monkeypatch
    ),
    "stopped_replaces_continued": lambda studies, monkeypatch: _stop_submit(
        _continues(studies), monkeypatch
    ),
}


@ONE_FILE_TWICE
@pytest.mark.parametrize("flow", PENDING_FLOWS.values(), ids=PENDING_FLOWS.keys())
def test_submit_pending_refuses_one_file_twice(
    flow: Callable[[DskitStudies, pytest.MonkeyPatch], str],
    through_chain: bool,
    in_two_datasets: bool,
    stored_studies: DskitStudies,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """`submit-pending` refuses metadata holding one file in two datasets or twice
    in one dataset, on every kind of pending submission. It aborts with the
    validation message, and leaves the pending submission and the accession store
    as they were.
    """
    submission_id = flow(stored_studies, monkeypatch)
    submission_before = read_submission(submission_id=submission_id)
    study_pid = study_pid_of(submission_before)
    accession_store_before = Path("accession_store").read_bytes()
    pretend_terminal(monkeypatch)
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: True)
    capsys.readouterr()

    with pytest.raises(typer.Abort):
        submit_reserved(
            submission_id=submission_id,
            study_pid=study_pid,
            metadata_path=metadata_holding_one_file_twice(
                stored_studies,
                through_chain=through_chain,
                in_two_datasets=in_two_datasets,
            ),
        )

    message = capsys.readouterr().out.splitlines()[-1]
    assert message.startswith("Validation failed due to following issues:")
    assert "test_sample_01_R1, test_sample_01_R2" in message
    assert read_submission(submission_id=submission_id) == submission_before
    assert Path("accession_store").read_bytes() == accession_store_before
