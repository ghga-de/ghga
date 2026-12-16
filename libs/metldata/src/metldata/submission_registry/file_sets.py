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

"""Find the datasets of a new study version that hold the same physical files as a
dataset of an earlier version in the lineage, so that they keep that dataset's
random block.
"""

from collections.abc import Iterable
from typing import TypeAlias

from metldata.accession_registry.accession_store import DatasetRandomBlock
from metldata.document_index import DocumentIndex
from metldata.model_utils.essentials import FILE_DATASET_SLOT, REUSED_ACCESSION_SLOT

# The files of a dataset, as a set of reuse chains, one per file. A reuse chain
# holds all the accessions of one physical file: the accession of the file that
# was uploaded, and the accession of every file that reuses it, directly or through
# other files. Two datasets with the same ReuseChainSet hold the same physical
# files.
ReuseChainSet: TypeAlias = frozenset[frozenset[str]]


class DatasetRandomBlockConflictError(RuntimeError):
    """Raised when two datasets of a lineage hold the same physical files under
    different random blocks, so it is unclear which block to reuse.
    """

    def __init__(self, *, blocks: Iterable[DatasetRandomBlock]):
        super().__init__(
            "Datasets of the lineage hold the same files under the different random"
            + f" blocks {sorted(blocks)}."
        )


def resolve_file_sets(
    *,
    indexed_documents: DocumentIndex,
    document_index: int,
    file_class_names: Iterable[str],
    dataset_class_name: str,
) -> dict[str, ReuseChainSet | None]:
    """Return the ReuseChainSet of each dataset in one document, keyed by the
    dataset's identifier.

    A file belongs to the dataset that its `dataset` slot names. Its reuse chain is
    looked up by its own accession. A file of a new submission may have no
    accession yet. Its reuse chain is then looked up by its `reused_accession`.

    If a file has neither accession, its reuse chain cannot be found. Its dataset
    then gets None instead of a ReuseChainSet.
    """
    chains_by_dataset: dict[str, set[frozenset[str]] | None] = {
        dataset.identifier: set()
        for dataset in indexed_documents.resources(
            document_index=document_index, class_name=dataset_class_name
        )
    }
    for file_class_name in file_class_names:
        for file in indexed_documents.resources(
            document_index=document_index, class_name=file_class_name
        ):
            dataset = indexed_documents.resolve(
                document_index=document_index,
                resource=file,
                slot_name=FILE_DATASET_SLOT,
                class_name=dataset_class_name,
            )
            chains = chains_by_dataset[dataset.identifier]
            if chains is None:
                continue
            accession = file.accession or file.content.get(REUSED_ACCESSION_SLOT)
            if accession is None:
                chains_by_dataset[dataset.identifier] = None
                continue
            chains.add(indexed_documents.reuse_chain(accession=accession))

    return {
        identifier: None if chains is None else frozenset(chains)
        for identifier, chains in chains_by_dataset.items()
    }


def match_dataset_blocks(
    *,
    indexed_documents: DocumentIndex,
    new_document_index: int,
    lineage_document_indices: Iterable[int],
    file_class_names: Iterable[str],
    dataset_class_name: str,
) -> dict[str, DatasetRandomBlock]:
    """Return the random block that each dataset of the new document reuses, keyed
    by the dataset's identifier.

    A dataset reuses the random block of the lineage dataset with the same
    ReuseChainSet. A dataset is left out if no lineage dataset has the same
    ReuseChainSet, if it has no files, or if its ReuseChainSet is None.

    Raises:
        DatasetRandomBlockConflictError: If two datasets of the lineage hold the same
            physical files under different random blocks.
    """
    file_class_names = list(file_class_names)
    block_by_file_set: dict[ReuseChainSet, DatasetRandomBlock] = {}

    for document_index in lineage_document_indices:
        dataset_pids = {
            dataset.identifier: dataset.accession
            for dataset in indexed_documents.resources(
                document_index=document_index, class_name=dataset_class_name
            )
        }
        file_sets = resolve_file_sets(
            indexed_documents=indexed_documents,
            document_index=document_index,
            file_class_names=file_class_names,
            dataset_class_name=dataset_class_name,
        )
        for identifier, file_set in file_sets.items():
            dataset_pid = dataset_pids[identifier]
            if not file_set or dataset_pid is None:
                continue
            # the random block is the last part of '{study_pid}.DS.XXX'
            block = dataset_pid.rsplit(".", 1)[1]
            known_block = block_by_file_set.setdefault(file_set, block)
            if known_block != block:
                raise DatasetRandomBlockConflictError(blocks={known_block, block})

    new_file_sets = resolve_file_sets(
        indexed_documents=indexed_documents,
        document_index=new_document_index,
        file_class_names=file_class_names,
        dataset_class_name=dataset_class_name,
    )
    return {
        identifier: block_by_file_set[file_set]
        for identifier, file_set in new_file_sets.items()
        if file_set and file_set in block_by_file_set
    }
