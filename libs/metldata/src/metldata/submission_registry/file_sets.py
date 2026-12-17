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

"""Check that a new submission holds each physical file in one dataset only, and
find the datasets of a new study version that hold the same physical files as a
dataset of an earlier version in the lineage, so that they keep that dataset's
random block.
"""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple, TypeAlias

from metldata.accession_registry.accession_registry_utils import (
    belongs_to_study,
    dataset_random_block,
)
from metldata.accession_registry.accession_store import DatasetRandomBlock
from metldata.document_index import DocumentIndex
from metldata.model_utils.essentials import FILE_DATASET_SLOT, REUSED_ACCESSION_SLOT
from metldata.model_utils.metadata_validator import raise_on_errors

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


class _FileChain(NamedTuple):
    """A file of a document, with the identifier of its dataset and its reuse chain,
    or None if the chain cannot be found.
    """

    identifier: str
    dataset: str
    chain: frozenset[str] | None


def _iter_file_chains(
    *,
    indexed_documents: DocumentIndex,
    document_index: int,
    dataset_class_name: str,
) -> Iterator[_FileChain]:
    """Yield each file of one document with its dataset and its reuse chain.

    A file belongs to the dataset that its `dataset` slot names. Its reuse chain is
    looked up by its own accession. A file of a new submission may have no
    accession yet. Its reuse chain is then looked up by its `reused_accession`. If
    a file has neither accession, its reuse chain cannot be found.
    """
    for file_class_name in indexed_documents.file_class_names:
        for file in indexed_documents.resources(
            document_index=document_index, class_name=file_class_name
        ):
            dataset = indexed_documents.resolve(
                document_index=document_index,
                resource=file,
                slot_name=FILE_DATASET_SLOT,
                class_name=dataset_class_name,
            )
            # an empty reused accession names no file, so it counts as absent
            accession = (
                file.accession or file.content.get(REUSED_ACCESSION_SLOT) or None
            )
            yield _FileChain(
                identifier=file.identifier,
                dataset=dataset.identifier,
                chain=None
                if accession is None
                else indexed_documents.reuse_chain(accession=accession),
            )


def check_files_in_one_dataset(
    *,
    indexed_documents: DocumentIndex,
    document_index: int,
    dataset_class_name: str,
) -> None:
    """Check that the files of one document holding the same physical file are
    neither in two datasets nor twice in one dataset.

    Files are compared by reuse chain, as in `resolve_file_sets`, so two files
    reusing different accessions of one physical file hold the same file too. Without
    this check, a ReuseChainSet would hold such files once, and so would hide them.
    A file with neither an accession nor a reused accession is a new upload, which
    is the same as no other file.

    Raises:
        MetadataValidationError: naming the files, with one issue per physical file
            in more than one dataset and one per dataset holding it more than once.
    """
    files_by_dataset_by_chain: dict[frozenset[str], dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for file in _iter_file_chains(
        indexed_documents=indexed_documents,
        document_index=document_index,
        dataset_class_name=dataset_class_name,
    ):
        if file.chain is not None:
            files_by_dataset_by_chain[file.chain][file.dataset].append(file.identifier)

    same_file = "the files hold the same file through their reused accessions"
    errors: list[tuple[str, str, Any]] = []
    for files_by_dataset in files_by_dataset_by_chain.values():
        if len(files_by_dataset) > 1:
            datasets = ", ".join(f"'{dataset}'" for dataset in sorted(files_by_dataset))
            all_files = sorted(
                identifier
                for identifiers in files_by_dataset.values()
                for identifier in identifiers
            )
            errors.append(
                (
                    f"{same_file}, but are in the datasets {datasets},"
                    + " while a file may be in one dataset only",
                    REUSED_ACCESSION_SLOT,
                    ", ".join(all_files),
                )
            )
        for dataset, identifiers in files_by_dataset.items():
            if len(identifiers) > 1:
                errors.append(
                    (
                        f"{same_file}, and are all in the dataset '{dataset}',"
                        + " which may hold a file only once",
                        REUSED_ACCESSION_SLOT,
                        ", ".join(sorted(identifiers)),
                    )
                )

    raise_on_errors(sorted(errors))


def check_no_reuse_of_own_study(
    *,
    indexed_documents: DocumentIndex,
    document_index: int,
    study_pid: str,
) -> None:
    """Check that no file of one document reuses a file of its own study, directly
    or through the reuse chain of another study's file.

    The document is indexed before its files have accessions, so the reuse chain of
    a file's reused accession is built from the other submissions alone. An
    accession of the own study in it can only mean that the file leads back to a
    file of its own study, which `check_files_in_one_dataset` cannot see, since that
    file has no accession yet. A file can name its own study only when the study PID
    is known in advance, for a reserved PID or a repeated run.

    Raises:
        MetadataValidationError: naming each file that reuses a file of its own
            study, and the accession of that study it leads to.
    """
    errors = []
    for file_class_name in indexed_documents.file_class_names:
        for file in indexed_documents.resources(
            document_index=document_index, class_name=file_class_name
        ):
            reused_accession = file.content.get(REUSED_ACCESSION_SLOT)
            if not reused_accession:
                continue
            own_accessions = sorted(
                accession
                for accession in indexed_documents.reuse_chain(
                    accession=reused_accession
                )
                if belongs_to_study(accession, study_pid)
            )
            if own_accessions:
                errors.append(
                    (
                        f"the file '{file.identifier}' reuses the file"
                        + f" '{own_accessions[0]}' of its own study '{study_pid}',"
                        + " directly or through another study's file, while a file"
                        + " may only reuse a file of another study",
                        REUSED_ACCESSION_SLOT,
                        reused_accession,
                    )
                )

    raise_on_errors(sorted(errors))


def resolve_file_sets(
    *,
    indexed_documents: DocumentIndex,
    document_index: int,
    dataset_class_name: str,
) -> dict[str, ReuseChainSet | None]:
    """Return the ReuseChainSet of each dataset in one document, keyed by the
    dataset's identifier.

    If a file's reuse chain cannot be found, as `_iter_file_chains` describes, its
    dataset gets None instead of a ReuseChainSet.
    """
    chains_by_dataset: dict[str, set[frozenset[str]] | None] = {
        dataset.identifier: set()
        for dataset in indexed_documents.resources(
            document_index=document_index, class_name=dataset_class_name
        )
    }
    for file in _iter_file_chains(
        indexed_documents=indexed_documents,
        document_index=document_index,
        dataset_class_name=dataset_class_name,
    ):
        chains = chains_by_dataset[file.dataset]
        if chains is None:
            continue
        if file.chain is None:
            chains_by_dataset[file.dataset] = None
            continue
        chains.add(file.chain)

    return {
        identifier: None if chains is None else frozenset(chains)
        for identifier, chains in chains_by_dataset.items()
    }


def match_dataset_blocks(
    *,
    indexed_documents: DocumentIndex,
    new_document_index: int,
    lineage_document_indices: Iterable[int],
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
            dataset_class_name=dataset_class_name,
        )
        for identifier, file_set in file_sets.items():
            dataset_pid = dataset_pids[identifier]
            if not file_set or dataset_pid is None:
                continue
            block = dataset_random_block(dataset_pid)
            known_block = block_by_file_set.setdefault(file_set, block)
            if known_block != block:
                raise DatasetRandomBlockConflictError(blocks={known_block, block})

    new_file_sets = resolve_file_sets(
        indexed_documents=indexed_documents,
        document_index=new_document_index,
        dataset_class_name=dataset_class_name,
    )
    return {
        identifier: block_by_file_set[file_set]
        for identifier, file_set in new_file_sets.items()
        if file_set and file_set in block_by_file_set
    }
