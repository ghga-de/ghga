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

"""Test the checks the loader runs on the artifacts of a load before writing."""

from collections.abc import Callable
from copy import deepcopy

import pytest

from metldata.custom_types import Json
from metldata.load.models import ArtifactJson
from metldata.load.validate import ArtifactResourcesInvalid, validate_artifacts
from tests.fixtures.load.governance import (
    ARTIFACT_INFO,
    GOVERNANCE_ARTIFACT_NAME,
    load_artifact,
)
from tests.fixtures.load.utils import copy_as_other_study


def validate(artifacts: list[ArtifactJson]) -> None:
    """Validate a load that holds only the given governance artifacts."""
    validate_artifacts(
        artifact_resources={GOVERNANCE_ARTIFACT_NAME: artifacts},
        artifact_infos={GOVERNANCE_ARTIFACT_NAME: ARTIFACT_INFO},
        publishable_artifacts=[GOVERNANCE_ARTIFACT_NAME],
        governance_artifact_name=GOVERNANCE_ARTIFACT_NAME,
    )


def _first_file_and_file_of_other_dataset(content: Json) -> tuple[Json, Json]:
    """Return the first research data file and a file of another dataset."""
    first_file = content["research_data_files"][0]
    file_of_other_dataset = next(
        file
        for root_slot, resources in content.items()
        if root_slot.endswith("_files")
        for file in resources
        if file["dataset"] != first_file["dataset"]
    )
    return first_file, file_of_other_dataset


def _repeat_accession_in_other_dataset(artifacts: list[ArtifactJson]) -> None:
    """Give a file of another dataset the first file's own accession."""
    first_file, file_of_other_dataset = _first_file_and_file_of_other_dataset(
        artifacts[0]["content"]
    )
    file_of_other_dataset["accession"] = first_file["accession"]


def _reuse_file_of_other_dataset(artifacts: list[ArtifactJson]) -> None:
    """Let a file of another dataset in the same study reuse the first file."""
    first_file, file_of_other_dataset = _first_file_and_file_of_other_dataset(
        artifacts[0]["content"]
    )
    file_of_other_dataset["reused_accession"] = first_file["accession"]


def _share_accession_across_studies(artifacts: list[ArtifactJson]) -> None:
    """Add a second study whose first file has the own accession of the first
    study's first file.
    """
    first_study = artifacts[0]
    second_study = copy_as_other_study(first_study, prefix="SECOND_")
    second_study["content"]["research_data_files"][0]["accession"] = first_study[
        "content"
    ]["research_data_files"][0]["accession"]
    artifacts.append(second_study)


def _drop_file_accession(artifacts: list[ArtifactJson]) -> None:
    """Remove the accession of the first research data file."""
    del artifacts[0]["content"]["research_data_files"][0]["accession"]


def _empty_file_accession(artifacts: list[ArtifactJson]) -> None:
    """Set the accession of the first research data file to an empty string."""
    artifacts[0]["content"]["research_data_files"][0]["accession"] = ""


@pytest.mark.parametrize(
    "break_artifacts, expected_message",
    [
        (_repeat_accession_in_other_dataset, "occurs in 2 datasets"),
        (_reuse_file_of_other_dataset, "occurs in 2 datasets"),
        (_share_accession_across_studies, "occurs in more than one study"),
        (_drop_file_accession, "'accession' is not present"),
        (_empty_file_accession, "'accession' of a file in root slot .* is empty"),
    ],
)
def test_ambiguous_file_accession_rejected(
    break_artifacts: Callable[[list[ArtifactJson]], None], expected_message: str
):
    """Test that a load is rejected if a file accession would lead to more than one
    governance record, or a file has no accession.
    """
    # Break a copy of the fixture artifact:
    artifacts = [deepcopy(load_artifact())]
    break_artifacts(artifacts)

    # Validation rejects the load:
    with pytest.raises(ArtifactResourcesInvalid, match=expected_message):
        validate(artifacts)


def _keep_as_is(_artifacts: list[ArtifactJson]) -> None:
    """Leave the fixture artifact unchanged."""


def _reuse_file_of_same_dataset(artifacts: list[ArtifactJson]) -> None:
    """Let a file reuse the first file of its own dataset."""
    content = artifacts[0]["content"]
    first_file = content["research_data_files"][0]
    file_of_same_dataset = next(
        file
        for file in content["research_data_files"][1:]
        if file["dataset"] == first_file["dataset"]
    )
    file_of_same_dataset["reused_accession"] = first_file["accession"]


def _reuse_file_of_other_study(artifacts: list[ArtifactJson]) -> None:
    """Add a second study whose first file reuses the first study's first file."""
    first_study = artifacts[0]
    second_study = copy_as_other_study(first_study, prefix="SECOND_")
    second_study["content"]["research_data_files"][0]["reused_accession"] = first_study[
        "content"
    ]["research_data_files"][0]["accession"]
    artifacts.append(second_study)


@pytest.mark.parametrize(
    "change_artifacts",
    [_keep_as_is, _reuse_file_of_same_dataset, _reuse_file_of_other_study],
)
def test_unambiguous_file_accessions_accepted(
    change_artifacts: Callable[[list[ArtifactJson]], None],
):
    """Test that a load passes if each file accession leads to one governance,
    including when a file reuses one of its own dataset or of another study.
    """
    # Change a copy of the fixture artifact:
    artifacts = [deepcopy(load_artifact())]
    change_artifacts(artifacts)

    # Validation raises nothing:
    validate(artifacts)
