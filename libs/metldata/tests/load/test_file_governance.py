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

"""Test the governance the loader resolves for every loaded file."""

from collections.abc import Callable
from copy import deepcopy

import pytest

from hexkit.providers.testing import new_mock_dao_class
from metldata.document_index import DocumentIndex
from metldata.governance import FileGovernance, resolve_files_governance
from metldata.load.file_governance import (
    delete_stale_governance_records,
    resolve_governance_records,
    upsert_governance_records,
)
from metldata.load.models import (
    ArtifactJson,
    ArtifactResourceDict,
    FileGovernanceRecord,
)
from metldata.load.validate import ArtifactResourcesInvalid
from metldata.model_utils.essentials import (
    ALIAS_SLOT,
    DATA_ACCESS_COMMITTEE_CLASS,
    GOVERNANCE_CLASSES,
)
from metldata.submission_registry.models import Submission
from tests.fixtures.load.governance import (
    ARTIFACT_INFO,
    GOVERNANCE_ARTIFACT_NAME,
    load_artifact,
)
from tests.fixtures.load.utils import copy_as_other_study
from tests.fixtures.utils import BASE_DIR

# The submission from which the GHGA archive workflow produces the added_accessions
# artifact the loader tests send:
SUBMISSION_PATH = BASE_DIR / "governance" / "submission.json"
STUDY_CLASS_NAME = "Study"

# The submission model anchors the same classes under the same root slots, but
# identifies them by alias instead of by accession.
SUBMISSION_ANCHOR_POINTS = {
    class_name: resource_class.anchor_point.model_copy(
        update={"identifier_slot": ALIAS_SLOT}
    )
    for class_name, resource_class in ARTIFACT_INFO.resource_classes.items()
}


def resolve_at_load(artifacts: list[ArtifactJson]):
    """Resolve the governance records as the loader does."""
    return resolve_governance_records(
        artifact_resources={GOVERNANCE_ARTIFACT_NAME: artifacts},
        artifact_info_dict={GOVERNANCE_ARTIFACT_NAME: ARTIFACT_INFO},
        governance_artifact_name=GOVERNANCE_ARTIFACT_NAME,
    )


def test_same_governance_offline_and_at_load():
    """Test that the loader stores, for every file of an artifact, the governance
    that the offline traversal resolves from the submission the artifact was
    produced from.
    """
    submission = Submission.model_validate_json(SUBMISSION_PATH.read_text())
    submitted_file_accessions = {
        accession
        for root_slot, accessions_by_alias in submission.accession_map.items()
        if root_slot.endswith("_files")
        for accession in accessions_by_alias.values()
    }

    records = resolve_at_load([load_artifact()])
    offline_governance = resolve_files_governance(
        file_accessions=submitted_file_accessions,
        indexed_documents=DocumentIndex.from_submissions(
            submissions=[submission],
            anchor_points_by_target=SUBMISSION_ANCHOR_POINTS,
            study_class_name=STUDY_CLASS_NAME,
            class_names=GOVERNANCE_CLASSES,
        ),
    )

    assert {record.file_accession for record in records} == submitted_file_accessions
    for record in records:
        assert offline_governance[record.file_accession] == [
            FileGovernance(**record.model_dump(exclude={"file_accession"}))
        ]


def test_records_of_several_studies():
    """Test that each study's files resolve to that study's governance."""
    first_study = load_artifact()
    second_study = copy_as_other_study(first_study, prefix="SECOND_")

    records = resolve_at_load([first_study, second_study])

    first_records = resolve_at_load([first_study])
    second_records = resolve_at_load([second_study])
    assert records == first_records + second_records
    for record in second_records:
        assert record.file_accession.startswith("SECOND_")
        assert record.dataset_accession
        assert record.dataset_accession.startswith("SECOND_")


def test_no_governance_artifact():
    """Test that a load without the governance artifact resolves no records."""
    artifact_resources: ArtifactResourceDict = {"stats_public": []}

    assert (
        resolve_governance_records(
            artifact_resources=artifact_resources,
            artifact_info_dict={GOVERNANCE_ARTIFACT_NAME: ARTIFACT_INFO},
            governance_artifact_name=GOVERNANCE_ARTIFACT_NAME,
        )
        == []
    )


def test_unanchored_governance_class_rejected():
    """Test that a load is rejected, not failed with a server error, if the artifact
    info does not anchor a class on the governance chain.
    """
    # Drop the data access committee from the artifact info:
    artifact_info = ARTIFACT_INFO.model_copy(
        update={
            "resource_classes": {
                class_name: resource_class
                for class_name, resource_class in ARTIFACT_INFO.resource_classes.items()
                if class_name != DATA_ACCESS_COMMITTEE_CLASS
            }
        }
    )

    with pytest.raises(ArtifactResourcesInvalid, match=DATA_ACCESS_COMMITTEE_CLASS):
        resolve_governance_records(
            artifact_resources={GOVERNANCE_ARTIFACT_NAME: [load_artifact()]},
            artifact_info_dict={GOVERNANCE_ARTIFACT_NAME: artifact_info},
            governance_artifact_name=GOVERNANCE_ARTIFACT_NAME,
        )


def _dangle_data_access_policies(artifacts: list[ArtifactJson]) -> None:
    """Point every dataset to a data access policy that does not exist."""
    for dataset in artifacts[0]["content"]["datasets"]:
        dataset["data_access_policy"] = "DANGLING"


def _drop_file_accession(artifacts: list[ArtifactJson]) -> None:
    """Remove the accession of the first research data file."""
    del artifacts[0]["content"]["research_data_files"][0]["accession"]


@pytest.mark.parametrize(
    "break_artifacts, expected_message",
    [
        (_dangle_data_access_policies, "DANGLING"),
        (_drop_file_accession, "'accession' is not present"),
    ],
)
def test_invalid_governance_rejected(
    break_artifacts: Callable[[list[ArtifactJson]], None], expected_message: str
):
    """Test that artifacts whose governance cannot be resolved are rejected."""
    artifacts = [deepcopy(load_artifact())]
    break_artifacts(artifacts)

    with pytest.raises(ArtifactResourcesInvalid, match=expected_message):
        resolve_at_load(artifacts)


def _by_file_accession(
    records: list[FileGovernanceRecord],
) -> dict[str, FileGovernanceRecord]:
    """Key the given records by file accession, to compare them in any order."""
    return {record.file_accession: record for record in records}


@pytest.mark.asyncio
async def test_upsert_keeps_records_until_stale_delete():
    """Test that upserting the records of a load keeps the records of the files it
    drops, and that the stale delete then removes only those.
    """
    # Store the records of a first study:
    first_study = load_artifact()
    dao = new_mock_dao_class(
        dto_model=FileGovernanceRecord, id_field="file_accession"
    )()
    first_records = resolve_at_load([first_study])
    await upsert_governance_records(records=first_records, dao=dao)

    # Upsert the records of a load of only a second study:
    second_study = copy_as_other_study(first_study, prefix="SECOND_")
    second_records = resolve_at_load([second_study])
    await upsert_governance_records(records=second_records, dao=dao)

    # The records of both studies are stored:
    stored_records = [record async for record in dao.find_all(filter_={})]
    assert _by_file_accession(stored_records) == _by_file_accession(
        first_records + second_records
    )

    # Delete the records of the files the second load dropped:
    await delete_stale_governance_records(records=second_records, dao=dao)

    # Only the records of the second study are left:
    stored_records = [record async for record in dao.find_all(filter_={})]
    assert _by_file_accession(stored_records) == _by_file_accession(second_records)
