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

"""Test checking that a new submission holds each file in one dataset only, and
matching the datasets of a new study version against its lineage.
"""

import pytest

from metldata.accession_registry.accession_store import DatasetRandomBlock
from metldata.document_index import DocumentIndex
from metldata.model_utils.anchors import AnchorPoint
from metldata.model_utils.essentials import DATASET_CLASS
from metldata.model_utils.metadata_validator import MetadataValidationError
from metldata.submission_registry.file_sets import (
    DatasetRandomBlockConflictError,
    check_files_in_one_dataset,
    check_no_reuse_of_own_study,
    match_dataset_blocks,
    resolve_file_sets,
)
from metldata.submission_registry.models import AccessionMap, Submission

ANCHOR_POINTS = {
    class_name: AnchorPoint(
        target_class=class_name, identifier_slot="alias", root_slot=root_slot
    )
    for class_name, root_slot in {
        "Study": "studies",
        "Dataset": "datasets",
        "ResearchDataFile": "research_data_files",
    }.items()
}
STUDY_ALIAS = "test_study"


def make_submission(
    *,
    study_pid: str | None,
    dataset_blocks: dict[str, DatasetRandomBlock | None],
    files: dict[str, tuple[str, str | None]],
) -> Submission:
    """Make a submission of one study.

    `dataset_blocks` maps each dataset alias to its random block, None for a dataset
    without a PID yet. `files` maps each file alias to the alias of its dataset and
    its reused accession. Without a study PID, the accession map stays empty, as in
    a new submission before minting.
    """
    accession_map: AccessionMap = {}
    if study_pid is not None:
        accession_map = {
            "studies": {STUDY_ALIAS: study_pid},
            "datasets": {
                alias: f"{study_pid}.DS.{block}"
                for alias, block in dataset_blocks.items()
                if block is not None
            },
        }
    return Submission(
        id=study_pid or "new_submission",
        title="test",
        accession_map=accession_map,
        content={
            "studies": [{"alias": STUDY_ALIAS}],
            "datasets": [{"alias": alias} for alias in dataset_blocks],
            "research_data_files": [
                {"alias": alias, "dataset": dataset}
                | ({"reused_accession": reused} if reused else {})
                for alias, (dataset, reused) in files.items()
            ],
        },
    )


def match(
    *, lineage: list[Submission], new: Submission, others: tuple[Submission, ...] = ()
) -> dict[str, DatasetRandomBlock]:
    """Index the lineage, the other studies and the new submission, and match the
    new submission's datasets against the lineage.
    """
    submissions = [*lineage, *others, new]
    return match_dataset_blocks(
        indexed_documents=DocumentIndex.from_submissions(
            submissions=submissions,
            anchor_points_by_target=ANCHOR_POINTS,
            study_class_name="Study",
            class_names=[DATASET_CLASS],
        ),
        new_document_index=len(submissions) - 1,
        lineage_document_indices=range(len(lineage)),
        dataset_class_name=DATASET_CLASS,
    )


# R.1 holds files a and b in its dataset 'M4X'.
FIRST_VERSION = make_submission(
    study_pid="GHGA.26.K7Q.1",
    dataset_blocks={"ds_1": "M4X"},
    files={"file_a": ("ds_1", None), "file_b": ("ds_1", None)},
)
# R.2 reuses a and b and adds file c, so its dataset got the new block 'P2A'.
SECOND_VERSION = make_submission(
    study_pid="GHGA.26.K7Q.2",
    dataset_blocks={"ds_1": "P2A"},
    files={
        "file_a": ("ds_1", "GHGA.26.K7Q.1.file_a"),
        "file_b": ("ds_1", "GHGA.26.K7Q.1.file_b"),
        "file_c": ("ds_1", None),
    },
)


def test_match_with_an_earlier_version():
    """A dataset holding the files of R.1's dataset reuses its block, although it
    reuses one file from R.1 and the other from R.2, and R.2 changed the dataset.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None},
        files={
            "file_1": ("ds_x", "GHGA.26.K7Q.1.file_a"),
            "file_2": ("ds_x", "GHGA.26.K7Q.2.file_b"),
        },
    )

    assert match(lineage=[FIRST_VERSION, SECOND_VERSION], new=new) == {"ds_x": "M4X"}


def test_match_with_the_predecessor():
    """A dataset holding the files of the predecessor's dataset reuses its block."""
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None},
        files={
            "file_1": ("ds_x", "GHGA.26.K7Q.2.file_a"),
            "file_2": ("ds_x", "GHGA.26.K7Q.2.file_b"),
            "file_3": ("ds_x", "GHGA.26.K7Q.2.file_c"),
        },
    )

    assert match(lineage=[FIRST_VERSION, SECOND_VERSION], new=new) == {"ds_x": "P2A"}


def test_no_match_with_a_new_file():
    """A dataset with a file that reuses nothing matches no dataset of the
    lineage, and its file cannot be compared before it has an accession.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None},
        files={
            "file_1": ("ds_x", "GHGA.26.K7Q.1.file_a"),
            "file_2": ("ds_x", "GHGA.26.K7Q.1.file_b"),
            "file_new": ("ds_x", None),
        },
    )
    indexed_documents = DocumentIndex.from_submissions(
        submissions=[FIRST_VERSION, new],
        anchor_points_by_target=ANCHOR_POINTS,
        study_class_name="Study",
        class_names=[DATASET_CLASS],
    )

    assert match(lineage=[FIRST_VERSION], new=new) == {}
    assert resolve_file_sets(
        indexed_documents=indexed_documents,
        document_index=1,
        dataset_class_name=DATASET_CLASS,
    ) == {"ds_x": None}


def test_no_match_with_a_subset():
    """A dataset holding only some of the files of a lineage dataset does not
    match it.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None},
        files={"file_1": ("ds_x", "GHGA.26.K7Q.1.file_a")},
    )

    assert match(lineage=[FIRST_VERSION], new=new) == {}


def test_no_match_without_files():
    """A dataset without files never matches, not even a lineage dataset without
    files.
    """
    lineage = make_submission(
        study_pid="GHGA.26.K7Q.1",
        dataset_blocks={"ds_empty": "E2E"},
        files={},
    )
    new = make_submission(study_pid=None, dataset_blocks={"ds_x": None}, files={})

    assert match(lineage=[lineage], new=new) == {}


def test_match_through_a_study_outside_the_lineage():
    """A file reused through a study outside the lineage counts as the file it
    reuses there, as long as that study is indexed. Its datasets are not matched.
    """
    other_study = make_submission(
        study_pid="GHGA.26.ZZZ.1",
        dataset_blocks={"ds_other": "Q7R"},
        files={"file_s": ("ds_other", "GHGA.26.K7Q.1.file_a")},
    )
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None, "ds_y": None},
        files={
            "file_1": ("ds_x", "GHGA.26.ZZZ.1.file_s"),
            "file_2": ("ds_x", "GHGA.26.K7Q.1.file_b"),
            "file_3": ("ds_y", "GHGA.26.ZZZ.1.file_s"),
        },
    )

    assert match(lineage=[FIRST_VERSION], new=new) == {}
    assert match(lineage=[FIRST_VERSION], new=new, others=(other_study,)) == {
        "ds_x": "M4X"
    }


def check(*, new: Submission) -> None:
    """Index R.1, R.2 and the new submission, and check the new submission's files."""
    submissions = [FIRST_VERSION, SECOND_VERSION, new]
    check_files_in_one_dataset(
        indexed_documents=DocumentIndex.from_submissions(
            submissions=submissions,
            anchor_points_by_target=ANCHOR_POINTS,
            study_class_name="Study",
            class_names=[DATASET_CLASS],
        ),
        document_index=len(submissions) - 1,
        dataset_class_name=DATASET_CLASS,
    )


# R.1's file_a, named twice
SAME_FILE_LITERAL = ("GHGA.26.K7Q.1.file_a", "GHGA.26.K7Q.1.file_a")
# R.1's file_a and R.2's file_a, which reuses it, so both are one physical file
SAME_FILE_THROUGH_CHAIN = ("GHGA.26.K7Q.1.file_a", "GHGA.26.K7Q.2.file_a")


@pytest.mark.parametrize(
    "reused_accessions",
    [SAME_FILE_LITERAL, SAME_FILE_THROUGH_CHAIN],
    ids=["literal", "chain"],
)
def test_check_refuses_a_file_in_two_datasets(reused_accessions: tuple[str, str]):
    """Two files of two datasets that reuse the same physical file are refused,
    whether they reuse the same accession or two accessions of one reuse chain.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None, "ds_y": None},
        files={
            "file_1": ("ds_x", reused_accessions[0]),
            "file_2": ("ds_y", reused_accessions[1]),
        },
    )

    with pytest.raises(MetadataValidationError) as error:
        check(new=new)

    (issue,) = error.value.issues
    assert issue.value == "file_1, file_2"
    assert "'ds_x', 'ds_y'" in issue.message


@pytest.mark.parametrize(
    "reused_accessions",
    [SAME_FILE_LITERAL, SAME_FILE_THROUGH_CHAIN],
    ids=["literal", "chain"],
)
def test_check_refuses_a_file_twice_in_one_dataset(
    reused_accessions: tuple[str, str],
):
    """Two files of one dataset that reuse the same physical file are refused,
    whether they reuse the same accession or two accessions of one reuse chain.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None},
        files={
            "file_1": ("ds_x", reused_accessions[0]),
            "file_2": ("ds_x", reused_accessions[1]),
        },
    )

    with pytest.raises(MetadataValidationError) as error:
        check(new=new)

    (issue,) = error.value.issues
    assert issue.value == "file_1, file_2"
    assert "'ds_x'" in issue.message


def test_check_reports_both_rules_for_one_file():
    """A physical file twice in one dataset and once in another breaks both rules,
    and each is reported.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None, "ds_y": None},
        files={
            "file_1": ("ds_x", "GHGA.26.K7Q.1.file_a"),
            "file_2": ("ds_x", "GHGA.26.K7Q.2.file_a"),
            "file_3": ("ds_y", "GHGA.26.K7Q.1.file_a"),
        },
    )

    with pytest.raises(MetadataValidationError) as error:
        check(new=new)

    assert sorted(issue.value for issue in error.value.issues) == [
        "file_1, file_2",
        "file_1, file_2, file_3",
    ]


def test_check_passes_different_and_new_files():
    """Files reusing different physical files pass, and so do new files without a
    reused accession, which are the same as no other file.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None, "ds_y": None},
        files={
            "file_1": ("ds_x", "GHGA.26.K7Q.1.file_a"),
            "file_2": ("ds_y", "GHGA.26.K7Q.2.file_b"),
            "file_new_1": ("ds_x", None),
            "file_new_2": ("ds_y", None),
        },
    )

    check(new=new)


def test_check_passes_files_with_an_empty_reused_accession():
    """Files whose reused accession is empty name no file, so they are new files
    and the same as no other file, even next to a file that reuses one.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None, "ds_y": None},
        files={
            "file_1": ("ds_x", "GHGA.26.K7Q.1.file_a"),
            "file_2": ("ds_x", None),
            "file_3": ("ds_y", None),
        },
    )
    assert new.content is not None
    for file in new.content["research_data_files"][1:]:
        file["reused_accession"] = ""

    check(new=new)


def check_own_study(*, new: Submission, study_pid: str) -> None:
    """Index R.1 and the new submission, and check that no file of the new
    submission reuses a file of the given study.
    """
    submissions = [FIRST_VERSION, new]
    check_no_reuse_of_own_study(
        indexed_documents=DocumentIndex.from_submissions(
            submissions=submissions,
            anchor_points_by_target=ANCHOR_POINTS,
            study_class_name="Study",
            class_names=[DATASET_CLASS],
        ),
        document_index=len(submissions) - 1,
        study_pid=study_pid,
    )


def test_check_refuses_reuse_of_own_study():
    """A file reusing a file of the study the submission holds the PID of is
    refused, while files reusing another study pass, also one whose PID only
    starts with the same characters.
    """
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None, "ds_y": None},
        files={
            "file_1": ("ds_x", None),
            "file_2": ("ds_y", "GHGA.26.ABC.1.file_1"),
            "file_3": ("ds_x", "GHGA.26.K7Q.1.file_a"),
            "file_4": ("ds_y", "GHGA.26.ABC.10.file_b"),
        },
    )

    with pytest.raises(MetadataValidationError) as error:
        check_own_study(new=new, study_pid="GHGA.26.ABC.1")

    (issue,) = error.value.issues
    assert issue.value == "GHGA.26.ABC.1.file_1"
    assert "'file_2'" in issue.message


def test_conflicting_blocks_raise():
    """Two lineage datasets with the same files under different blocks raise, since
    it is unclear which block to reuse.
    """
    second_version = make_submission(
        study_pid="GHGA.26.K7Q.2",
        dataset_blocks={"ds_1": "B2B"},
        files={
            "file_a": ("ds_1", "GHGA.26.K7Q.1.file_a"),
            "file_b": ("ds_1", "GHGA.26.K7Q.1.file_b"),
        },
    )
    new = make_submission(
        study_pid=None,
        dataset_blocks={"ds_x": None},
        files={"file_1": ("ds_x", "GHGA.26.K7Q.1.file_a")},
    )

    with pytest.raises(DatasetRandomBlockConflictError):
        match(lineage=[FIRST_VERSION, second_version], new=new)
