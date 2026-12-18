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

"""Index the resources of metadata documents and the links between them.

A document is one submission file, offline, or one artifact content, at load. The
index looks up the resources of a class, follows a reference from one resource to
another, and links the file accessions that point to the same physical file into
reuse chains.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial

from metldata.builtin_transformations.add_accessions.metadata_transform import (
    complete_accession_map,
)
from metldata.custom_types import Json
from metldata.metadata_utils import lookup_self_id
from metldata.model_utils.anchors import AnchorPoint, filter_anchor_points
from metldata.model_utils.essentials import (
    ALIAS_SLOT,
    EGA_ACCESSION_SLOT,
    REUSED_ACCESSION_SLOT,
    is_file_class,
)
from metldata.submission_registry.identifiers import lookup_accession
from metldata.submission_registry.models import AccessionMap, Submission


class ReferenceResolutionError(RuntimeError):
    """Raised when a reference between the resources of a document cannot be
    resolved.
    """

    def __init__(self, *, root_slot: str, reference: str):
        super().__init__(
            f"Could not resolve reference '{reference}' in root slot '{root_slot}'."
        )


class MissingAccessionError(RuntimeError):
    """Raised when a submission with accessions holds an indexed resource that has
    none.
    """

    def __init__(self, *, root_slot: str, alias: str):
        super().__init__(
            f"The resource '{alias}' in root slot '{root_slot}' has no accession,"
            + " though its submission has accessions."
        )


@dataclass(frozen=True)
class IndexedResource:
    """A resource of a document, with its identity slots split from its content."""

    identifier: str
    accession: str | None
    alias: str | None
    content: Json


# Looks up the accession of a resource from its anchor point and identifier.
AccessionLookup = Callable[[AnchorPoint, str], str | None]


class DocumentIndex:
    """Metadata documents indexed by class, by identifier and by file accession.

    Each submission or artifact content maps the root slots, such as `datasets`, to
    the resources of that class, and is indexed as one document. A reference holds
    the identifier slot value of the resource it refers to and resolves within its
    own document. The file classes are always indexed, besides the given classes.
    Use `from_submissions` or `from_artifacts` to create an instance.
    """

    def __init__(
        self,
        *,
        documents: Sequence[dict[str, list[IndexedResource]]],
        anchor_points_by_target: dict[str, AnchorPoint],
    ):
        self._documents = documents
        self._anchor_points_by_target = anchor_points_by_target
        self._resources_by_identifier: list[dict[str, dict[str, IndexedResource]]] = [
            {
                class_name: {resource.identifier: resource for resource in resources}
                for class_name, resources in document.items()
            }
            for document in documents
        ]
        self._index_files(documents=documents)

    @property
    def file_class_names(self) -> list[str]:
        """The names of the file classes, which are always indexed."""
        return [
            class_name
            for class_name in self._anchor_points_by_target
            if is_file_class(class_name)
        ]

    @classmethod
    def from_submissions(
        cls,
        *,
        submissions: Sequence[Submission],
        anchor_points_by_target: dict[str, AnchorPoint],
        study_class_name: str,
        class_names: Iterable[str],
    ):
        """Index submissions. Identifier slots hold aliases, and accessions come from
        the accession map. A submission with a study PID stores only the study and
        dataset accessions, so the others are composed from the study PID and the
        aliases, as the `add_accessions` transformation does.

        Raises:
            AnchorPointNotFoundError: if one of the given classes is not anchored.
            MissingAccessionError: if a submission with accessions holds an indexed
                resource that has none.
            MetadataTransformationError: if a submission's accession map lacks an
                indexed class and holds no study PID to compose its accessions from.
        """
        indexed_anchor_points = _filter_indexed_anchor_points(
            anchor_points_by_target=anchor_points_by_target, class_names=class_names
        )
        documents = [
            _index_document(
                content=submission.content or {},
                anchor_points_by_target=indexed_anchor_points,
                lookup_resource_accession=partial(
                    _lookup_submission_accession,
                    accession_map=_complete_submission_accession_map(
                        submission=submission,
                        anchor_points_by_target=anchor_points_by_target,
                        indexed_anchor_points=indexed_anchor_points,
                        study_class_name=study_class_name,
                    ),
                ),
            )
            for submission in submissions
        ]
        return cls(documents=documents, anchor_points_by_target=indexed_anchor_points)

    @classmethod
    def from_artifacts(
        cls,
        *,
        contents: Sequence[Json],
        anchor_points_by_target: dict[str, AnchorPoint],
        class_names: Iterable[str],
    ):
        """Index artifact contents in which identifier slots hold accessions, such as
        `resolved_restricted`. Embedded artifacts are not supported, because they
        nest the referenced resource instead of referencing it.

        Raises:
            AnchorPointNotFoundError: if one of the given classes is not anchored.
        """
        indexed_anchor_points = _filter_indexed_anchor_points(
            anchor_points_by_target=anchor_points_by_target, class_names=class_names
        )
        documents = [
            _index_document(
                content=content,
                anchor_points_by_target=indexed_anchor_points,
                lookup_resource_accession=lambda _anchor_point, accession: accession,
            )
            for content in contents
        ]
        return cls(documents=documents, anchor_points_by_target=indexed_anchor_points)

    def _index_files(self, *, documents: Sequence[dict[str, list[IndexedResource]]]):
        """Index file resources by their own accession and by their reused
        accession, and group accessions linked by reuse into chains.
        """
        self._files_by_accession: dict[str, list[tuple[int, int, IndexedResource]]] = (
            defaultdict(list)
        )
        linked_accessions: dict[str, set[str]] = defaultdict(set)
        position = 0
        for document_index, document in enumerate(documents):
            for class_name, resources in document.items():
                if not is_file_class(class_name):
                    continue
                for file in resources:
                    own_and_reused_accessions: set[str] = {
                        accession
                        for accession in (
                            file.accession,
                            file.content.get(REUSED_ACCESSION_SLOT),
                        )
                        if accession
                    }
                    for accession in own_and_reused_accessions:
                        self._files_by_accession[accession].append(
                            (position, document_index, file)
                        )
                        linked_accessions[accession] |= own_and_reused_accessions
                    position += 1

        self._reuse_chain_by_accession = _group_reuse_chains(
            linked_accessions=linked_accessions
        )

    def resources(
        self, *, document_index: int, class_name: str
    ) -> list[IndexedResource]:
        """Return the resources of the given class in one document, in document
        order, or an empty list if the class is not indexed.
        """
        return list(self._documents[document_index].get(class_name, []))

    def reuse_chain(self, *, accession: str) -> frozenset[str]:
        """Return the reuse chain of the given file accession: the accessions that
        point to the same physical file, linked by reuse in either direction, or the
        accession alone if none does.
        """
        return self._reuse_chain_by_accession.get(accession, frozenset({accession}))

    def find_files(
        self, *, file_accession: str, follow_reuse_chain: bool = False
    ) -> list[tuple[int, IndexedResource]]:
        """Return the file resources whose own or reused accession is the given one,
        each with the index of its document, in document order.

        With `follow_reuse_chain`, match every accession in the reuse chain of the
        given one instead.
        """
        accessions = (
            self.reuse_chain(accession=file_accession)
            if follow_reuse_chain
            else {file_accession}
        )
        files_by_position = {
            position: (document_index, file)
            for accession in accessions
            for position, document_index, file in self._files_by_accession.get(
                accession, []
            )
        }
        return [files_by_position[position] for position in sorted(files_by_position)]

    def resolve(
        self,
        *,
        document_index: int,
        resource: IndexedResource,
        slot_name: str,
        class_name: str,
    ) -> IndexedResource:
        """Follow the reference in a resource's slot to the referenced resource of
        the given class.

        Raises:
            ReferenceResolutionError: if the slot holds no single reference, or the
                reference names no resource of the class in the same document.
        """
        root_slot = self._anchor_points_by_target[class_name].root_slot
        reference = resource.content.get(slot_name)
        if not isinstance(reference, str):
            raise ReferenceResolutionError(
                root_slot=root_slot,
                reference=f"<slot '{slot_name}' of resource '{resource.identifier}'>",
            )
        try:
            return self._resources_by_identifier[document_index][class_name][reference]
        except KeyError as error:
            raise ReferenceResolutionError(
                root_slot=root_slot, reference=reference
            ) from error


def _filter_indexed_anchor_points(
    *, anchor_points_by_target: dict[str, AnchorPoint], class_names: Iterable[str]
) -> dict[str, AnchorPoint]:
    """Keep the anchor points of the file classes and of the given classes.

    Raises:
        AnchorPointNotFoundError: if one of the given classes is not anchored.
    """
    file_classes = {
        class_name
        for class_name in anchor_points_by_target
        if is_file_class(class_name)
    }
    return filter_anchor_points(
        anchor_points_by_target=anchor_points_by_target,
        classes_of_interest=file_classes | set(class_names),
    )


def _index_document(
    *,
    content: Json,
    anchor_points_by_target: dict[str, AnchorPoint],
    lookup_resource_accession: AccessionLookup,
) -> dict[str, list[IndexedResource]]:
    """Map the class names of the anchor points to the resources of that class in
    the content. Identity slots are split from each resource's content.
    """
    document: dict[str, list[IndexedResource]] = {}
    for class_name, anchor_point in anchor_points_by_target.items():
        identity_slots = {anchor_point.identifier_slot, ALIAS_SLOT, EGA_ACCESSION_SLOT}
        resources = []
        for resource in content.get(anchor_point.root_slot, []):
            identifier = lookup_self_id(
                resource=resource, identifier_slot=anchor_point.identifier_slot
            )
            resources.append(
                IndexedResource(
                    identifier=identifier,
                    accession=lookup_resource_accession(anchor_point, identifier),
                    alias=resource.get(ALIAS_SLOT),
                    content=strip_slots(resource=resource, slot_names=identity_slots),
                )
            )
        document[class_name] = resources
    return document


def _complete_submission_accession_map(
    *,
    submission: Submission,
    anchor_points_by_target: dict[str, AnchorPoint],
    indexed_anchor_points: dict[str, AnchorPoint],
    study_class_name: str,
) -> AccessionMap:
    """Add the accessions of the indexed classes that the submission's accession map
    does not store, composed from its study PID. A submission without accessions yet
    keeps its empty map.

    Raises:
        MetadataTransformationError: if the map lacks an indexed class and holds no
            study PID to compose its accessions from.
    """
    if not submission.accession_map:
        return submission.accession_map

    content = submission.content or {}
    # Only the classes present in the content are composed, and the study class
    # is passed so that its PID can be found in the map:
    completed_anchor_points = {
        class_name: anchor_point
        for class_name, anchor_point in indexed_anchor_points.items()
        if anchor_point.root_slot in content
    }
    if study_class_name in anchor_points_by_target:
        completed_anchor_points[study_class_name] = anchor_points_by_target[
            study_class_name
        ]

    return complete_accession_map(
        metadata=content,
        accession_map=submission.accession_map,
        anchor_points_by_target=completed_anchor_points,
        study_class_name=study_class_name,
    )


def _lookup_submission_accession(
    anchor_point: AnchorPoint, alias: str, *, accession_map: AccessionMap
) -> str | None:
    """Look up the accession of a submission's resource in its accession map.

    Raises:
        MissingAccessionError: if the map holds accessions but none for the alias.
    """
    accession = lookup_accession(
        anchor=anchor_point.root_slot, alias=alias, accession_map=accession_map
    )
    if accession is None and accession_map:
        raise MissingAccessionError(root_slot=anchor_point.root_slot, alias=alias)
    return accession


def _group_reuse_chains(
    *, linked_accessions: dict[str, set[str]]
) -> dict[str, frozenset[str]]:
    """Map each accession to its reuse chain. Reuse links count in both directions,
    so a chain is a connected component.
    """
    chain_by_accession: dict[str, frozenset[str]] = {}
    for start_accession in linked_accessions:
        if start_accession in chain_by_accession:
            continue
        chain = {start_accession}
        pending = [start_accession]
        while pending:
            for linked_accession in linked_accessions[pending.pop()]:
                if linked_accession not in chain:
                    chain.add(linked_accession)
                    pending.append(linked_accession)
        frozen_chain = frozenset(chain)
        for accession in chain:
            chain_by_accession[accession] = frozen_chain
    return chain_by_accession


def strip_slots(*, resource: Json, slot_names: Iterable[str]) -> Json:
    """Return the resource without the given slots."""
    excluded_slots = set(slot_names)
    return {key: value for key, value in resource.items() if key not in excluded_slots}
