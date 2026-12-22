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

"""Test that the submission registry refuses metadata that holds one physical file
twice, through reused files, before anything is minted or written.
"""

import copy
from collections.abc import Callable
from typing import Any, NamedTuple

import pytest

from metldata.config import SubmissionConfig
from metldata.custom_types import SubmissionContent
from metldata.submission_registry import models
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.submission_store import SubmissionStore
from tests.fixtures.metadata import VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES
from tests.fixtures.submissions import (
    file_accession,
    init_successor,
    reusing_files_of,
    store_legacy_study,
    submit_completed,
    submit_stopped,
)


class StoredStudies(NamedTuple):
    """The completed studies a flow may supersede: a study with a study PID, a
    second one whose files reuse the first one's, and one with a legacy accession.
    """

    predecessor: str
    reusing_study: str
    legacy_study: str


# Each flow prepares a submission as one way of submitting does, and returns the
# submission's ID and the arguments of the upsert that brings the metadata. As in
# dskit, a single study PID is continued, and a legacy accession or a merge that
# continues none gets a new root. A stopped run is a first upsert of valid
# metadata, after which `submit-pending` upserts again without arguments.
Flow = Callable[[SubmissionRegistry, StoredStudies], tuple[str, dict[str, Any]]]


def _replacing_legacy(studies: StoredStudies) -> dict[str, Any]:
    return {"supersedes": [studies.legacy_study]}


def _merging_into_new_root(studies: StoredStudies) -> dict[str, Any]:
    return {"supersedes": [studies.predecessor, studies.reusing_study]}


def _continuing(studies: StoredStudies) -> dict[str, Any]:
    return {
        "supersedes": [studies.predecessor],
        "predecessor_to_continue": studies.predecessor,
    }


def _submit(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit` of a study that supersedes none."""
    return init_successor(registry), {}


def _submit_replaces_legacy(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit --replaces` of the study with a legacy accession."""
    return init_successor(registry), _replacing_legacy(studies)


def _submit_merge_new_root(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit --replaces` of two studies, continuing neither."""
    return init_successor(registry), _merging_into_new_root(studies)


def _submit_replaces_continued(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit --replaces` of the predecessor, continuing it."""
    return init_successor(registry), _continuing(studies)


def _submit_pending_reserved(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit-pending` of a reserved study PID."""
    header = models.SubmissionHeader(title="reserved")
    submission_id, _ = registry.reserve_study_pid(header=header)
    return submission_id, {}


def _submit_pending_stopped_submit(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit-pending` after a stopped `submit` that superseded none."""
    return submit_stopped(registry).id, {}


def _submit_pending_stopped_replaces_legacy(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit-pending` after a stopped `submit --replaces` of the legacy study."""
    return submit_stopped(registry, **_replacing_legacy(studies)).id, {}


def _submit_pending_stopped_merge_new_root(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit-pending` after a stopped merge that continued neither study."""
    return submit_stopped(registry, **_merging_into_new_root(studies)).id, {}


def _submit_pending_stopped_replaces_continued(
    registry: SubmissionRegistry, studies: StoredStudies
) -> tuple[str, dict[str, Any]]:
    """`submit-pending` after a stopped `submit --replaces` continuing the
    predecessor.
    """
    return submit_stopped(registry, **_continuing(studies)).id, {}


FLOWS: dict[str, Flow] = {
    "submit": _submit,
    "submit_replaces_legacy": _submit_replaces_legacy,
    "submit_merge_new_root": _submit_merge_new_root,
    "submit_replaces_continued": _submit_replaces_continued,
    "submit_pending_reserved": _submit_pending_reserved,
    "submit_pending_stopped_submit": _submit_pending_stopped_submit,
    "submit_pending_stopped_replaces_legacy": _submit_pending_stopped_replaces_legacy,
    "submit_pending_stopped_merge_new_root": _submit_pending_stopped_merge_new_root,
    "submit_pending_stopped_replaces_continued": (
        _submit_pending_stopped_replaces_continued
    ),
}


def holding_one_file_twice(
    *, reused_study: str, second_reused_study: str, in_two_datasets: bool
) -> SubmissionContent:
    """Return the first example metadata with a second dataset, its two files
    reusing the first file of the given studies, both in the first dataset or one
    in each.
    """
    content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    content["datasets"].append(
        {"alias": "test_dataset_2", "data_access_policy": "test_dap"}
    )
    first_file, second_file = content["files"]
    first_file["reused_accession"] = file_accession(reused_study, first_file["alias"])
    second_file["reused_accession"] = file_accession(
        second_reused_study, first_file["alias"]
    )
    if in_two_datasets:
        second_file["dataset"] = "test_dataset_2"
    return content


@pytest.mark.parametrize("in_two_datasets", [True, False], ids=["two_datasets", "one"])
@pytest.mark.parametrize("through_chain", [False, True], ids=["literal", "chain"])
@pytest.mark.parametrize("flow", FLOWS.values(), ids=FLOWS.keys())
def test_one_file_twice_refused_before_minting(
    flow: Flow,
    through_chain: bool,
    in_two_datasets: bool,
    config_sub_fixture: SubmissionConfig,
    submission_store: SubmissionStore,
    submission_registry: SubmissionRegistry,
):
    """Metadata holding one file in two datasets, or twice in one dataset, is
    refused on every way of submitting, before anything is minted or written. The
    two files reuse the same accession, or two accessions of one reuse chain: the
    predecessor's file, and the file of another study that reuses it.
    """
    predecessor = submit_completed(submission_registry)
    reusing_study = submit_completed(
        submission_registry, content=reusing_files_of(predecessor)
    )
    studies = StoredStudies(
        predecessor=predecessor,
        reusing_study=reusing_study,
        legacy_study=store_legacy_study(submission_store),
    )
    submission_id, upsert_arguments = flow(submission_registry, studies)
    submission_before = submission_store.get_by_id(submission_id)
    # the whole file, so that blocks minted under a new root are caught too
    accession_store_before = config_sub_fixture.accession_store_path.read_bytes()
    content = holding_one_file_twice(
        reused_study=predecessor,
        second_reused_study=reusing_study if through_chain else predecessor,
        in_two_datasets=in_two_datasets,
    )

    with pytest.raises(
        SubmissionRegistry.ValidationError,
        match="test_sample_01_R1, test_sample_01_R2",
    ):
        submission_registry.upsert_submission_content(
            submission_id=submission_id, content=content, **upsert_arguments
        )

    assert submission_store.get_by_id(submission_id) == submission_before
    assert (
        config_sub_fixture.accession_store_path.read_bytes() == accession_store_before
    )


@pytest.mark.parametrize("stopped_run", [False, True], ids=["reserved", "stopped"])
def test_reuse_of_own_study_refused_before_minting(
    stopped_run: bool,
    config_sub_fixture: SubmissionConfig,
    submission_store: SubmissionStore,
    submission_registry: SubmissionRegistry,
):
    """A file reusing a file of the study PID its submission holds already, as a
    reservation or a run that stopped, is refused before anything is minted or
    written. Indexed without accessions, the two files would otherwise not count as
    one, so one physical file could sit in two datasets.
    """
    if stopped_run:
        submission_id = submit_stopped(submission_registry).id
    else:
        submission_id, _ = submission_registry.reserve_study_pid(
            header=models.SubmissionHeader(title="reserved")
        )
    submission_before = submission_store.get_by_id(submission_id)
    (own_study_pid,) = submission_before.accession_map["studies"].values()
    accession_store_before = config_sub_fixture.accession_store_path.read_bytes()
    content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    content["datasets"].append(
        {"alias": "test_dataset_2", "data_access_policy": "test_dap"}
    )
    first_file, second_file = content["files"]
    second_file["dataset"] = "test_dataset_2"
    second_file["reused_accession"] = file_accession(own_study_pid, first_file["alias"])

    with pytest.raises(SubmissionRegistry.ValidationError, match="its own study"):
        submission_registry.upsert_submission_content(
            submission_id=submission_id, content=content
        )

    assert submission_store.get_by_id(submission_id) == submission_before
    assert (
        config_sub_fixture.accession_store_path.read_bytes() == accession_store_before
    )


@pytest.mark.parametrize(
    "reusing_file, in_two_datasets",
    [("second", True), ("second", False), ("first", False)],
    ids=["other_file_two_datasets", "other_file_one_dataset", "itself"],
)
def test_rerun_refuses_reuse_of_own_file_through_another_study(
    reusing_file: str,
    in_two_datasets: bool,
    config_sub_fixture: SubmissionConfig,
    submission_store: SubmissionStore,
    submission_registry: SubmissionRegistry,
):
    """A rerun of a stopped submission is refused, before anything is minted or
    written, when a file reuses a file of another study that reuses the rerun's
    first file. The reusing file is then the first file itself, or the same
    physical file in the same or another dataset.
    """
    content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    submission_id = submit_stopped(submission_registry, content=content).id
    submission_before = submission_store.get_by_id(submission_id)
    (own_study_pid,) = submission_before.accession_map["studies"].values()
    # each file of the other study reuses the file with its alias in the stopped run
    reusing_study = submit_completed(
        submission_registry, content=reusing_files_of(own_study_pid)
    )
    accession_store_before = config_sub_fixture.accession_store_path.read_bytes()
    first_file, second_file = content["files"]
    file = first_file if reusing_file == "first" else second_file
    file["reused_accession"] = file_accession(reusing_study, first_file["alias"])
    if in_two_datasets:
        content["datasets"].append(
            {"alias": "test_dataset_2", "data_access_policy": "test_dap"}
        )
        file["dataset"] = "test_dataset_2"

    with pytest.raises(SubmissionRegistry.ValidationError, match="its own study"):
        submission_registry.upsert_submission_content(
            submission_id=submission_id, content=content
        )

    assert submission_store.get_by_id(submission_id) == submission_before
    assert (
        config_sub_fixture.accession_store_path.read_bytes() == accession_store_before
    )
