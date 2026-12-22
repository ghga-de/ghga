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

"""Tests that `metadata submit` and `metadata submit-pending` refuse metadata
holding one physical file twice through reused files
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest
import typer
import yaml

from ghga_datasteward_kit.cli.metadata import submit
from metldata.metadata_utils import normalize_alias
from metldata.submission_registry.submission_registry import SubmissionRegistry
from tests.fixtures.metadata import METADATA_CONFIG_PATH, ORIGINAL_METADATA_PATH
from tests.fixtures.metadata_cli import (
    answer_yes,
    failing_complete_submission,
    pretend_terminal,
    read_submission,
    reserve,
    study_pid_of,
    submission_paths,
    submit_legacy,
    submit_reserved,
    submit_study,
)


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


def _fresh_root(studies: DskitStudies) -> list[str]:
    """Supersede no study."""
    return []


def _replaces_legacy(studies: DskitStudies) -> list[str]:
    return [studies.legacy_study]


def _merges(studies: DskitStudies) -> list[str]:
    return [studies.predecessor, studies.reusing_study]


def _continues(studies: DskitStudies) -> list[str]:
    return [studies.predecessor]


# The `--replaces` values of each way of running `submit`. A merge prompt is
# answered with a new lineage by `run_submit`.
SUBMIT_FLOWS: dict[str, Callable[[DskitStudies], list[str]]] = {
    "fresh_root": _fresh_root,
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


def _reserved(studies: DskitStudies, monkeypatch: pytest.MonkeyPatch) -> str:
    """Reserve a study PID."""
    submission_id, _ = reserve()
    return submission_id


def _stopped_fresh_root(studies: DskitStudies, monkeypatch: pytest.MonkeyPatch) -> str:
    """Stop a `submit` that supersedes no study."""
    return _stop_submit(_fresh_root(studies), monkeypatch)


def _stopped_replaces_legacy(
    studies: DskitStudies, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Stop a `submit` superseding the study with a legacy accession."""
    return _stop_submit(_replaces_legacy(studies), monkeypatch)


def _stopped_merge_new_root(
    studies: DskitStudies, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Stop a `submit` merging two studies into a new lineage."""
    return _stop_submit(_merges(studies), monkeypatch)


def _stopped_replaces_continued(
    studies: DskitStudies, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Stop a `submit` continuing the predecessor."""
    return _stop_submit(_continues(studies), monkeypatch)


# How each way of reaching `submit-pending` leaves its pending submission: a
# reserved study PID, or a `submit` run that stopped before completing.
PENDING_FLOWS: dict[str, Callable[[DskitStudies, pytest.MonkeyPatch], str]] = {
    "reserved": _reserved,
    "stopped_fresh_root": _stopped_fresh_root,
    "stopped_replaces_legacy": _stopped_replaces_legacy,
    "stopped_merge_new_root": _stopped_merge_new_root,
    "stopped_replaces_continued": _stopped_replaces_continued,
}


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
    monkeypatch.setattr(typer, "confirm", answer_yes)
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
