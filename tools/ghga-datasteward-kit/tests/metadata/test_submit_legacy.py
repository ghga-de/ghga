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

"""Tests of `metadata submit-legacy`, which accessions a study with legacy accessions"""

import json
import re
from pathlib import Path

import pytest

from ghga_datasteward_kit.amendment import legacy_accessioning
from ghga_datasteward_kit.amendment.exceptions import (
    StudyAccessionInUseError,
    StudyAccessionNotLegacyError,
)
from ghga_datasteward_kit.cli.metadata import amend, transform
from metldata.model_utils.anchors import AnchorPoint
from metldata.model_utils.metadata_validator import MetadataValidationError
from metldata.submission_registry.models import Submission
from metldata.submission_registry.submission_store import SubmissionStore
from tests.fixtures.metadata import AMENDED_METADATA_PATH, METADATA_CONFIG_PATH
from tests.fixtures.metadata_cli import (
    PROMISED_STUDY_ACCESSION,
    TEST_LEGACY_PREFIXES,
    read_accession_map,
    read_single_submission,
    submission_paths,
    submit_promised,
    write_changed_metadata,
)

LEGACY_ANCHORS = {
    "C": AnchorPoint(root_slot="files", target_class="C", identifier_slot="alias"),
    "D": AnchorPoint(root_slot="others", target_class="D", identifier_slot="alias"),
}


# the legacy prefix per anchor of the test model, the study aside
TEST_LEGACY_PREFIXES_BY_ANCHOR = {
    "sample_files": "GHGAF",
    "experiment_files": "GHGAF",
    "datasets": "GHGAD",
    "samples": "GHGAN",
    "experiments": "GHGAX",
}


def failing_insert_new(self: SubmissionStore, *, submission: Submission) -> None:
    """Stand in for a submission store that cannot write."""
    raise OSError("cannot write the submission")


def assert_nothing_submitted() -> None:
    """Check that no submission and no source event were written."""
    assert not submission_paths()
    assert not list(Path("event_store").rglob("*.json"))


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
