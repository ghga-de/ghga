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

"""Test how the submission registry continues the lineage of superseded studies,
and which dataset blocks the datasets of a lineage get.
"""

import copy

import pytest

from metldata.accession_registry.accession_registry_utils import (
    dataset_block,
    split_study_pid,
)
from metldata.accession_registry.accession_store import AccessionStore
from metldata.custom_types import SubmissionContent
from metldata.submission_registry import models
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.submission_store import SubmissionStore
from tests.fixtures.metadata import VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES
from tests.fixtures.submissions import (
    UNKNOWN_STUDY,
    file_accession,
    init_successor,
    reusing_files_of,
    submit_completed,
)


def submit_superseding(
    submission_registry: SubmissionRegistry,
    *,
    content: SubmissionContent,
    supersedes: list[str],
    predecessor_to_continue: str | None = None,
) -> models.Submission:
    """Submit a study superseding the given studies, continuing the given one or
    none, as `submit --replaces` does, and return its submission.
    """
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="successor")
    )
    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=content,
        supersedes=supersedes,
        predecessor_to_continue=predecessor_to_continue,
    )
    return submission_registry.get_submission(id_=submission_id)


def submit_successor(
    submission_registry: SubmissionRegistry,
    *,
    predecessor: str,
    content: SubmissionContent,
) -> models.Submission:
    """Submit a study continuing the given predecessor, as `submit --replaces` does,
    and return its submission.
    """
    return submit_superseding(
        submission_registry,
        content=content,
        supersedes=[predecessor],
        predecessor_to_continue=predecessor,
    )


def lineage_dataset_blocks(accession_store: AccessionStore, study_pid: str) -> set[str]:
    """Return the dataset blocks the accession store holds for the lineage of the
    given study. A reused block is never registered, only a new one is.
    """
    year, root_block = split_study_pid(study_pid)
    return accession_store.get_dataset_blocks(year=year, root_block=root_block)


def submission_dataset_block(submission: models.Submission, alias: str) -> str:
    """Return the dataset block of the PID of the submission's dataset with the alias."""
    return dataset_block(submission.accession_map["datasets"][alias])


def merging_content(first: str, second: str) -> SubmissionContent:
    """Return the first example metadata with its files reusing those of the first
    study, and a second dataset whose files reuse those of the second study.
    """
    content = reusing_files_of(first)
    content["datasets"].append(
        {"alias": "second_dataset", "data_access_policy": "test_dap"}
    )
    for file in VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0]["files"]:
        content["files"].append(
            {
                "alias": f"second_{file['alias']}",
                "filename": f"second_{file['filename']}",
                "dataset": "second_dataset",
                "reused_accession": file_accession(second, file["alias"]),
            }
        )
    return content


def test_supersede_continues_lineage(
    accession_store: AccessionStore, submission_registry: SubmissionRegistry
):
    """A submission superseding a study gets the next version of its PID and saves
    the superseded study. No new random block is registered.
    """
    predecessor = submit_completed(submission_registry)
    year, root_block = split_study_pid(predecessor)

    successor = submit_successor(
        submission_registry,
        predecessor=predecessor,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
    )

    expected_pid = predecessor.removesuffix(".1") + ".2"
    assert successor.accession_map["studies"]["test_study"] == expected_pid
    assert successor.supersedes == (predecessor,)
    assert accession_store.get_random_blocks(year=year) == {root_block}


def test_supersede_draws_dataset_pids_unique_in_lineage(
    accession_store: AccessionStore, submission_registry: SubmissionRegistry
):
    """A submission continuing a lineage gets dataset PIDs whose dataset blocks no
    earlier version holds, and the store holds those of both versions under the
    study's root block.
    """
    predecessor = submit_completed(submission_registry)
    (predecessor_block,) = lineage_dataset_blocks(accession_store, predecessor)

    successor = submit_successor(
        submission_registry,
        predecessor=predecessor,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
    )

    successor_dataset_pid = successor.accession_map["datasets"]["test_dataset"]
    successor_block = submission_dataset_block(successor, "test_dataset")
    assert successor_dataset_pid.startswith(predecessor.removesuffix(".1") + ".2.DS.")
    assert successor_block != predecessor_block
    assert lineage_dataset_blocks(accession_store, predecessor) == {
        predecessor_block,
        successor_block,
    }


def test_submit_pending_reuses_dataset_block_of_lineage(
    submission_store: SubmissionStore,
    accession_store: AccessionStore,
    submission_registry: SubmissionRegistry,
):
    """A continued submission that stopped before completing is upserted again as
    `submit-pending` does, without a predecessor to continue. Its lineage comes from
    the study PID it holds, so a dataset whose files equal those of the
    predecessor's dataset reuses that dataset's dataset block, although the first
    run gave it a new one.
    """
    predecessor = submit_completed(submission_registry)
    (predecessor_block,) = lineage_dataset_blocks(accession_store, predecessor)
    # the first run holds new files, so its dataset gets a new dataset block
    first_run = submit_successor(
        submission_registry,
        predecessor=predecessor,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0],
    )

    submission_registry.upsert_submission_content(
        submission_id=first_run.id, content=reusing_files_of(predecessor)
    )

    successor = submission_store.get_by_id(first_run.id)
    successor_pid = predecessor.removesuffix(".1") + ".2"
    reused_dataset_pid = f"{successor_pid}.DS.{predecessor_block}"
    assert successor.accession_map["studies"]["test_study"] == successor_pid
    assert first_run.accession_map["datasets"]["test_dataset"] != reused_dataset_pid
    assert successor.accession_map["datasets"]["test_dataset"] == reused_dataset_pid


def test_supersede_reuses_dataset_block_with_same_files(
    accession_store: AccessionStore, submission_registry: SubmissionRegistry
):
    """A dataset whose files all reuse the files of a dataset of the predecessor
    keeps that dataset's dataset block, and no new block is registered.
    """
    predecessor = submit_completed(submission_registry)
    (predecessor_block,) = lineage_dataset_blocks(accession_store, predecessor)

    successor = submit_successor(
        submission_registry,
        predecessor=predecessor,
        content=reusing_files_of(predecessor),
    )

    successor_pid = predecessor.removesuffix(".1") + ".2"
    assert (
        successor.accession_map["datasets"]["test_dataset"]
        == f"{successor_pid}.DS.{predecessor_block}"
    )
    assert lineage_dataset_blocks(accession_store, predecessor) == {predecessor_block}


def test_supersede_draws_new_dataset_block_with_added_file(
    accession_store: AccessionStore, submission_registry: SubmissionRegistry
):
    """A dataset that reuses the files of a dataset of the predecessor but adds a new
    file gets a new dataset block, which is registered in the accession store.
    """
    predecessor = submit_completed(submission_registry)
    (predecessor_block,) = lineage_dataset_blocks(accession_store, predecessor)
    content = reusing_files_of(predecessor)
    content["files"].append(
        {
            "alias": "test_sample_02_R1",
            "filename": "test_sample_02_R1.fastq",
            "dataset": "test_dataset",
        }
    )

    successor = submit_successor(
        submission_registry, predecessor=predecessor, content=content
    )

    successor_block = submission_dataset_block(successor, "test_dataset")
    assert successor_block != predecessor_block
    assert lineage_dataset_blocks(accession_store, predecessor) == {
        predecessor_block,
        successor_block,
    }


def test_supersede_refused_writes_nothing(
    submission_store: SubmissionStore, submission_registry: SubmissionRegistry
):
    """A study that cannot be superseded is refused, and the submission stays as it was."""
    submission_id = init_successor(submission_registry)
    submission_before = submission_store.get_by_id(submission_id)

    with pytest.raises(SubmissionRegistry.PredecessorError):
        submission_registry.check_predecessors(supersedes=[UNKNOWN_STUDY])
    with pytest.raises(SubmissionRegistry.PredecessorError):
        submission_registry.upsert_submission_content(
            submission_id=submission_id,
            content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
            supersedes=[UNKNOWN_STUDY],
        )

    assert submission_store.get_by_id(submission_id) == submission_before


def test_supersede_refuses_continuing_a_study_not_superseded(
    submission_store: SubmissionStore, submission_registry: SubmissionRegistry
):
    """Continuing a study that is not in `supersedes` is refused, and the submission
    stays as it was, since that study was never checked for being superseded.
    """
    predecessor = submit_completed(submission_registry)
    other_study = submit_completed(submission_registry)
    submission_id = init_successor(submission_registry)
    submission_before = submission_store.get_by_id(submission_id)

    with pytest.raises(SubmissionRegistry.PredecessorError):
        submission_registry.upsert_submission_content(
            submission_id=submission_id,
            content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
            supersedes=[predecessor],
            predecessor_to_continue=other_study,
        )

    assert submission_store.get_by_id(submission_id) == submission_before


def test_supersede_rerun_keeps_pid_and_supersedes(
    submission_store: SubmissionStore,
    accession_store: AccessionStore,
    submission_registry: SubmissionRegistry,
):
    """A superseding submission that crashed before completing can be filled again,
    with or without the superseded studies. It keeps its study PID, while its
    datasets are accessioned again, since the content may have changed; the earlier
    dataset blocks stay registered in the accession store.
    """
    predecessor = submit_completed(submission_registry)
    submission_id = init_successor(submission_registry)
    content = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1]
    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=content,
        supersedes=[predecessor],
        predecessor_to_continue=predecessor,
    )
    first_run = submission_store.get_by_id(submission_id)

    # as `submit-pending` does, without the superseded studies
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=content
    )
    # with them again: the submission does not count as superseding them already
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=content, supersedes=[predecessor]
    )

    rerun = submission_store.get_by_id(submission_id)
    assert rerun.accession_map["studies"] == first_run.accession_map["studies"]
    first_dataset_pid = first_run.accession_map["datasets"]["test_dataset"]
    rerun_dataset_pid = rerun.accession_map["datasets"]["test_dataset"]
    assert rerun_dataset_pid != first_dataset_pid
    assert {
        submission_dataset_block(first_run, "test_dataset"),
        submission_dataset_block(rerun, "test_dataset"),
    } <= lineage_dataset_blocks(accession_store, predecessor)
    assert rerun.supersedes == (predecessor,)


def test_new_root_reusing_files_passes(submission_registry: SubmissionRegistry):
    """A new root whose files reuse other files, each in one dataset, is accepted,
    although it has no lineage to reuse a dataset block from.
    """
    other_study = submit_completed(submission_registry)

    study_pid = submit_completed(
        submission_registry, content=reusing_files_of(other_study)
    )

    assert study_pid.endswith(".1")
    assert study_pid != other_study


def test_merge_reuses_dataset_blocks_of_continued_lineage_only(
    accession_store: AccessionStore, submission_registry: SubmissionRegistry
):
    """A merge that continues one lineage reuses the block of that lineage's dataset
    with the same files. A dataset with the same files as a dataset of the other
    merged study gets a new block in the continued lineage.
    """
    continued = submit_completed(submission_registry)
    other = submit_completed(submission_registry)
    (continued_block,) = lineage_dataset_blocks(accession_store, continued)

    successor = submit_superseding(
        submission_registry,
        content=merging_content(continued, other),
        supersedes=[continued, other],
        predecessor_to_continue=continued,
    )

    assert successor.accession_map["studies"]["test_study"] == (
        continued.removesuffix(".1") + ".2"
    )
    assert submission_dataset_block(successor, "test_dataset") == continued_block
    assert lineage_dataset_blocks(accession_store, continued) == {
        continued_block,
        submission_dataset_block(successor, "second_dataset"),
    }


def test_new_root_after_merge_keeps_no_dataset_blocks(
    accession_store: AccessionStore, submission_registry: SubmissionRegistry
):
    """A merge that continues no lineage gets a new root, so each of its datasets
    gets a new block, even one with the same files as a dataset of a merged study.
    """
    first = submit_completed(submission_registry)
    second = submit_completed(submission_registry)

    successor = submit_superseding(
        submission_registry,
        content=merging_content(first, second),
        supersedes=[first, second],
    )

    study_pid = successor.accession_map["studies"]["test_study"]
    assert study_pid.endswith(".1")
    assert study_pid not in (first, second)
    assert lineage_dataset_blocks(accession_store, study_pid) == {
        submission_dataset_block(successor, "test_dataset"),
        submission_dataset_block(successor, "second_dataset"),
    }


def test_datasets_without_files_get_different_blocks(
    accession_store: AccessionStore, submission_registry: SubmissionRegistry
):
    """Two datasets without files get different new blocks. Neither reuses a block
    of the predecessor, not even that of its dataset without files.
    """
    empty_datasets = [
        {"alias": alias, "data_access_policy": "test_dap"}
        for alias in ("empty_dataset_1", "empty_dataset_2")
    ]
    predecessor_content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    predecessor_content["datasets"].append(empty_datasets[0])
    predecessor = submit_completed(submission_registry, content=predecessor_content)
    predecessor_blocks = lineage_dataset_blocks(accession_store, predecessor)
    # files that reuse the predecessor's, so the successor's datasets are matched
    content = reusing_files_of(predecessor)
    content["datasets"].extend(empty_datasets)

    successor = submit_successor(
        submission_registry, predecessor=predecessor, content=content
    )

    empty_blocks = {
        submission_dataset_block(successor, dataset["alias"])
        for dataset in empty_datasets
    }
    assert len(empty_blocks) == 2
    assert empty_blocks.isdisjoint(predecessor_blocks)
    assert lineage_dataset_blocks(accession_store, predecessor) == (
        predecessor_blocks | empty_blocks
    )


def test_continuing_refuses_a_study_pid_held_already(
    submission_store: SubmissionStore, submission_registry: SubmissionRegistry
):
    """A study PID another submission holds is never minted again, even when nothing
    declares that submission a successor. Nothing is written.
    """
    predecessor = submit_completed(submission_registry)
    next_version = predecessor.removesuffix(".1") + ".2"
    submission_store.insert_new(
        submission=models.Submission(
            id="holds-the-next-version",
            title="holder",
            accession_map={"studies": {"study": next_version}},
        )
    )
    submission_id = init_successor(submission_registry)
    submission_before = submission_store.get_by_id(submission_id)

    with pytest.raises(SubmissionRegistry.StudyPidInUseError, match=next_version):
        submission_registry.upsert_submission_content(
            submission_id=submission_id,
            content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
            supersedes=[predecessor],
            predecessor_to_continue=predecessor,
        )

    assert submission_store.get_by_id(submission_id) == submission_before
