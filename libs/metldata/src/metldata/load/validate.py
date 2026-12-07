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

"""Validate the artifacts of a load before the loader writes anything."""

from collections import defaultdict

from metldata.artifacts_rest.models import ArtifactInfo
from metldata.custom_types import Json
from metldata.load.models import ArtifactResourceDict
from metldata.load.study import InvalidStudyError, get_single_study_accession
from metldata.metadata_utils import SelfIdLookUpError, lookup_self_id
from metldata.model_utils.anchors import AnchorPoint
from metldata.model_utils.essentials import (
    FILE_DATASET_SLOT,
    REUSED_ACCESSION_SLOT,
    is_file_class,
)


class ArtifactResourcesInvalid(RuntimeError):
    """Raised when artifact resources are invalid."""


def validate_artifacts(
    *,
    artifact_resources: ArtifactResourceDict,
    artifact_infos: dict[str, ArtifactInfo],
    publishable_artifacts: list[str],
    governance_artifact_name: str,
) -> None:
    """Validate the artifacts of a load, so that an invalid load is rejected before
    anything is written.

    Expects `artifact_infos` to hold `governance_artifact_name`, which the loader
    checks at startup.

    Raises:
        ArtifactResourcesInvalid: If any of the checks fails.
    """
    check_artifact_resources(
        artifact_resources=artifact_resources,
        artifact_infos=artifact_infos,
        publishable_artifacts=publishable_artifacts,
    )
    check_governance_file_accessions(
        artifact_resources=artifact_resources,
        artifact_info=artifact_infos[governance_artifact_name],
        governance_artifact_name=governance_artifact_name,
    )


def check_artifact_resources(
    artifact_resources: ArtifactResourceDict,
    artifact_infos: dict[str, ArtifactInfo],
    publishable_artifacts: list[str],
) -> None:
    """Check the provided artifact resources against the given artifact info.

    Each publishable artifact must hold exactly one study, matching the study
    accession it was sent with.

    Raises:
        ArtifactResourcesInvalid: If the artifact resources are invalid.
    """
    for artifact_name, artifacts in artifact_resources.items():
        if artifact_name not in artifact_infos:
            raise ArtifactResourcesInvalid(f"Artifact '{artifact_name}' is unknown.")

        if artifact_name not in publishable_artifacts:
            continue

        for artifact in artifacts:
            try:
                study_accession = get_single_study_accession(artifact["content"])
            except InvalidStudyError as err:
                raise ArtifactResourcesInvalid(
                    f"Publishable artifact '{artifact_name}': {err}"
                ) from err

            if artifact["study_accession"] != study_accession:
                raise ArtifactResourcesInvalid(
                    f"Artifact '{artifact_name}' was sent with study accession"
                    + f" '{artifact['study_accession']}', but holds the study"
                    + f" '{study_accession}'."
                )


def check_governance_file_accessions(
    *,
    artifact_resources: ArtifactResourceDict,
    artifact_info: ArtifactInfo,
    governance_artifact_name: str,
) -> None:
    """Check that each file accession of the governance artifacts leads to exactly
    one governance, since the loader stores one governance record per file
    accession.

    The governance lookup matches a file by its own accession and by its reused
    accession, so within one study an accession must not occur on files of more
    than one dataset, in either slot. Across studies, an own accession must not
    occur twice. A file may reuse a file of another study, since each study is
    resolved on its own.

    Raises:
        ArtifactResourcesInvalid: If a file has no accession, an accession occurs in
            more than one dataset of a study, or a file's own accession occurs in
            more than one study.
    """
    file_anchor_points = [
        resource_class.anchor_point
        for class_name, resource_class in artifact_info.resource_classes.items()
        if is_file_class(class_name)
    ]
    study_by_own_accession: dict[str, str] = {}

    for artifact in artifact_resources.get(governance_artifact_name, []):
        study_accession = artifact["study_accession"]
        try:
            own_accessions, datasets_by_accession = _index_file_accessions(
                content=artifact["content"], file_anchor_points=file_anchor_points
            )
        except SelfIdLookUpError as error:
            raise ArtifactResourcesInvalid(
                f"Artifact '{governance_artifact_name}' of study"
                + f" '{study_accession}': {error}"
            ) from error

        # The lookup would give an accession in two datasets two governances:
        for accession, datasets in sorted(datasets_by_accession.items()):
            if len(datasets) > 1:
                raise ArtifactResourcesInvalid(
                    f"File accession '{accession}' of study '{study_accession}'"
                    + f" occurs in {len(datasets)} datasets: "
                    + ", ".join(f"'{dataset}'" for dataset in sorted(datasets))
                    + "."
                )

        # Two studies would store their records under the same accession:
        for own_accession in sorted(own_accessions):
            if own_accession in study_by_own_accession:
                raise ArtifactResourcesInvalid(
                    f"File accession '{own_accession}' occurs in more than one"
                    + f" study: '{study_by_own_accession[own_accession]}' and"
                    + f" '{study_accession}'."
                )
            study_by_own_accession[own_accession] = study_accession


def _index_file_accessions(
    *, content: Json, file_anchor_points: list[AnchorPoint]
) -> tuple[set[str], dict[str, set[str]]]:
    """Return the own accessions of the files in an artifact's content, and the
    datasets of the files that carry each accession as own or reused accession.

    Raises:
        SelfIdLookUpError: If a file has no own accession.
    """
    own_accessions: set[str] = set()
    datasets_by_accession: dict[str, set[str]] = defaultdict(set)
    for anchor_point in file_anchor_points:
        for file in content.get(anchor_point.root_slot, []):
            own_accession = lookup_self_id(
                resource=file, identifier_slot=anchor_point.identifier_slot
            )
            if not own_accession:
                raise SelfIdLookUpError(
                    f"The slot '{anchor_point.identifier_slot}' of a file in root"
                    + f" slot '{anchor_point.root_slot}' is empty."
                )
            own_accessions.add(own_accession)
            for accession in (own_accession, file.get(REUSED_ACCESSION_SLOT)):
                if accession:
                    datasets_by_accession[accession].add(
                        str(file.get(FILE_DATASET_SLOT))
                    )
    return own_accessions, datasets_by_accession
