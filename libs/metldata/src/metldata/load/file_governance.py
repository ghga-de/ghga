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

"""Resolve the governance of every loaded file and store it by file accession."""

from typing import TypeAlias

from hexkit.protocols.dao import Dao, DaoFactoryProtocol
from metldata.artifacts_rest.models import ArtifactInfo
from metldata.document_index import DocumentIndex
from metldata.governance import GovernanceResolutionError, resolve_files_governance
from metldata.load.models import ArtifactResourceDict, FileGovernanceRecord
from metldata.load.validate import ArtifactResourcesInvalid
from metldata.metadata_utils import SelfIdLookUpError, lookup_self_id
from metldata.model_utils.anchors import AnchorPointNotFoundError
from metldata.model_utils.essentials import GOVERNANCE_CLASSES, is_file_class

FILE_GOVERNANCE_COLLECTION_NAME = "file_governance"

FileGovernanceDao: TypeAlias = Dao[FileGovernanceRecord]


async def get_file_governance_dao(
    *, dao_factory: DaoFactoryProtocol
) -> FileGovernanceDao:
    """Get the DAO for the file governance collection."""
    return await dao_factory.get_dao(
        name=FILE_GOVERNANCE_COLLECTION_NAME,
        dto_model=FileGovernanceRecord,
        id_field="file_accession",
    )


def resolve_governance_records(
    *,
    artifact_resources: ArtifactResourceDict,
    artifact_info_dict: dict[str, ArtifactInfo],
    governance_artifact_name: str,
) -> list[FileGovernanceRecord]:
    """Resolve the governance of every file in the governance artifacts.

    Each artifact is resolved on its own, querying its own file accessions. If no
    governance artifact is present, there are no files to govern. Call this after
    `validate_artifacts`, which ensures that each file accession resolves to exactly
    one governance and occurs in one study only.

    Raises:
        ArtifactResourcesInvalid: If the artifact info does not anchor a class on the
            governance chain, a resource on the chain has no identifier, or a
            reference on it is dangling.
    """
    artifacts = artifact_resources.get(governance_artifact_name, [])
    anchor_points_by_target = {
        class_name: resource_class.anchor_point
        for class_name, resource_class in artifact_info_dict[
            governance_artifact_name
        ].resource_classes.items()
    }
    records: list[FileGovernanceRecord] = []

    for artifact in artifacts:
        content = artifact["content"]
        try:
            file_accessions = [
                lookup_self_id(
                    resource=file, identifier_slot=anchor_point.identifier_slot
                )
                for class_name, anchor_point in anchor_points_by_target.items()
                if is_file_class(class_name)
                for file in content.get(anchor_point.root_slot, [])
            ]
            governance_by_file_accession = resolve_files_governance(
                file_accessions=file_accessions,
                indexed_documents=DocumentIndex.from_artifacts(
                    contents=[content],
                    anchor_points_by_target=anchor_points_by_target,
                    class_names=GOVERNANCE_CLASSES,
                ),
            )
        except (
            AnchorPointNotFoundError,
            GovernanceResolutionError,
            SelfIdLookUpError,
        ) as error:
            raise ArtifactResourcesInvalid(
                f"Artifact '{governance_artifact_name}' of study"
                + f" '{artifact['study_accession']}': {error}"
            ) from error

        records.extend(
            FileGovernanceRecord(
                file_accession=file_accession, **governance[0].model_dump()
            )
            for file_accession, governance in governance_by_file_accession.items()
        )

    return records


async def upsert_governance_records(
    *, records: list[FileGovernanceRecord], dao: FileGovernanceDao
) -> None:
    """Upsert the given governance records, skipping those stored unchanged.

    Records of files that are no longer loaded stay in place, so that a load that
    fails after this call leaves extra records, never missing ones. Remove them with
    `delete_stale_governance_records` once the artifacts are written.
    """
    existing_records = {
        record.file_accession: record async for record in dao.find_all(filter_={})
    }

    for record in records:
        if existing_records.get(record.file_accession) != record:
            await dao.upsert(record)


async def delete_stale_governance_records(
    *, records: list[FileGovernanceRecord], dao: FileGovernanceDao
) -> None:
    """Delete the stored records of files that are not among the given records,
    which hold the full state of a load.
    """
    loaded_file_accessions = {record.file_accession for record in records}
    stale_file_accessions = [
        record.file_accession
        async for record in dao.find_all(filter_={})
        if record.file_accession not in loaded_file_accessions
    ]

    for file_accession in stale_file_accessions:
        await dao.delete(file_accession)
