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

"""Resolve the data access policy and committee that govern a file.

The traversal goes file -> dataset -> data access policy -> data access committee,
along the classes and slots named in `metldata.model_utils.essentials`. It works on
a `DocumentIndex` of submissions from the submission store or of artifact contents,
built with `GOVERNANCE_CLASSES`.
"""

from collections.abc import Iterable

from pydantic import BaseModel, Field

from metldata.custom_types import Json
from metldata.document_index import (
    DocumentIndex,
    ReferenceResolutionError,
    strip_slots,
)
from metldata.model_utils.essentials import (
    DATA_ACCESS_COMMITTEE_CLASS,
    DATA_ACCESS_POLICY_CLASS,
    DATA_ACCESS_POLICY_DATA_ACCESS_COMMITTEE_SLOT,
    DATASET_CLASS,
    DATASET_DATA_ACCESS_POLICY_SLOT,
    FILE_DATASET_SLOT,
)


class GovernanceResolutionError(RuntimeError):
    """Raised when a reference on the governance chain of a file cannot be
    resolved.
    """

    def __init__(self, *, file_accession: str, reason: str):
        super().__init__(
            f"Could not resolve the governance of file '{file_accession}': {reason}"
        )


class DataAccessCommittee(BaseModel):
    """The data access committee of a data access policy.

    The accession is None if the committee has no accession yet.
    """

    accession: str | None = Field(
        ..., description="Accession of the data access committee."
    )
    alias: str | None = Field(..., description="Alias of the data access committee.")
    content: Json = Field(
        ..., description="Content of the data access committee, without identity slots."
    )


class DataAccessPolicy(BaseModel):
    """The data access policy of a dataset, with its data access committee.

    The accession is None if the policy has no accession yet.
    """

    accession: str | None = Field(
        ..., description="Accession of the data access policy."
    )
    content: Json = Field(
        ...,
        description=(
            "Content of the data access policy, without identity slots and without"
            + " the reference to its data access committee."
        ),
    )
    data_access_committee: DataAccessCommittee = Field(
        ..., description="The data access committee of the policy."
    )


class FileGovernance(BaseModel):
    """The governance of a file through one of its datasets.

    Accessions are None for resources that have no accession yet.
    """

    dataset_accession: str | None = Field(
        ..., description="Accession of the dataset the file belongs to."
    )
    data_access_policy: DataAccessPolicy = Field(
        ..., description="The data access policy of the dataset."
    )


def resolve_file_governance(
    *,
    file_accession: str,
    indexed_documents: DocumentIndex,
    follow_reuse_chain: bool = False,
) -> list[FileGovernance]:
    """Resolve the governance of a file accession, one entry per dataset.

    Files match by their own accession and by their reused accession. With
    `follow_reuse_chain`, every file in the reuse chain of the accession matches.

    The result covers every document in `indexed_documents`, and its entries do not
    name the file they came from, so callers choose the documents:
    - Loader: one `DocumentIndex` per loaded artifact, built from that artifact
      alone, querying each of the artifact's own file accessions.
    - Submit-path governance check (not written yet): two calls per reused
      accession, both querying it. The first uses a `DocumentIndex` built from
      the new submission alone and returns the governance the file would get. The
      second uses one built from the prior submissions, with
      `follow_reuse_chain=True`, and returns the governance that applied before.
      The caller compares the two results by content and reports the data access
      committees found only in the first, because those would gain authority over
      the file. A single call over all submissions would merge both into one list
      that cannot be split again.

    Returns an empty list if no file matches. Raises a GovernanceResolutionError if
    a reference is dangling.
    """
    governance_by_dataset: dict[str | tuple[int, str], FileGovernance] = {}

    for document_index, file in indexed_documents.find_files(
        file_accession=file_accession, follow_reuse_chain=follow_reuse_chain
    ):
        # The walk follows one direct reference per step, which is specific to the
        # relations of the GHGA metadata schema version 2: each file has exactly one
        # dataset, each dataset exactly one data access policy and each policy
        # exactly one data access committee, so a link is never empty. If these
        # relations change, the walk needs reference inference, which belongs to
        # the transformation step.
        try:
            dataset = indexed_documents.resolve(
                document_index=document_index,
                resource=file,
                slot_name=FILE_DATASET_SLOT,
                class_name=DATASET_CLASS,
            )
            # Two artifact types of one study hold the same dataset. Datasets
            # without an accession are distinct per document.
            dataset_key = dataset.accession or (document_index, dataset.identifier)
            if dataset_key in governance_by_dataset:
                continue

            data_access_policy = indexed_documents.resolve(
                document_index=document_index,
                resource=dataset,
                slot_name=DATASET_DATA_ACCESS_POLICY_SLOT,
                class_name=DATA_ACCESS_POLICY_CLASS,
            )
            data_access_committee = indexed_documents.resolve(
                document_index=document_index,
                resource=data_access_policy,
                slot_name=DATA_ACCESS_POLICY_DATA_ACCESS_COMMITTEE_SLOT,
                class_name=DATA_ACCESS_COMMITTEE_CLASS,
            )
        except ReferenceResolutionError as error:
            raise GovernanceResolutionError(
                file_accession=file_accession, reason=str(error)
            ) from error

        governance_by_dataset[dataset_key] = FileGovernance(
            dataset_accession=dataset.accession,
            data_access_policy=DataAccessPolicy(
                accession=data_access_policy.accession,
                content=strip_slots(
                    resource=data_access_policy.content,
                    slot_names={DATA_ACCESS_POLICY_DATA_ACCESS_COMMITTEE_SLOT},
                ),
                data_access_committee=DataAccessCommittee(
                    accession=data_access_committee.accession,
                    alias=data_access_committee.alias,
                    content=data_access_committee.content,
                ),
            ),
        )

    return list(governance_by_dataset.values())


def resolve_files_governance(
    *,
    file_accessions: Iterable[str],
    indexed_documents: DocumentIndex,
    follow_reuse_chain: bool = False,
) -> dict[str, list[FileGovernance]]:
    """Resolve the governance of several files, keyed by file accession."""
    return {
        file_accession: resolve_file_governance(
            file_accession=file_accession,
            indexed_documents=indexed_documents,
            follow_reuse_chain=follow_reuse_chain,
        )
        for file_accession in file_accessions
    }
