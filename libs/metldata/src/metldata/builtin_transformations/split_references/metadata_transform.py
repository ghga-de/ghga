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

"""Logic for transforming metadata."""

from copy import deepcopy
from typing import cast

from metldata.builtin_transformations.split_references.config import (
    ReferenceSplitInstruction,
)
from metldata.custom_types import Json
from metldata.metadata_utils import (
    SlotNotFoundError,
    get_resources_of_class,
    index_resources_by_id,
    lookup_slot_in_resource,
    upsert_resources_in_metadata,
)
from metldata.model_utils.anchors import AnchorPoint
from metldata.model_utils.essentials import ExportableSchemaView
from metldata.transform.base import MetadataTransformationError


def is_marked(*, target: Json, instruction: ReferenceSplitInstruction) -> bool:
    """Tell whether every slot named in the condition holds the given value, of the
    same type, in the referenced resource. A resource that lacks one of the slots is
    not marked.
    """
    # The type is compared too, since `0 == False` holds in Python.
    return all(
        slot in target and type(target[slot]) is type(value) and target[slot] == value
        for slot, value in instruction.condition.items()
    )


def apply_split_instruction_to_resource(
    *,
    resource: Json,
    instruction: ReferenceSplitInstruction,
    targets_by_id: dict[str, Json],
    target_class: str,
) -> Json:
    """Move the references to marked resources from the source to the target slot.
    Returns a modified copy of the resource, which has no target slot when no
    reference moves.

    Raises:
        MetadataTransformationError:
            if the target slot already exists in the resource, if the source slot
            does not hold a list of identifiers, or if a referenced resource does
            not exist.
    """
    if instruction.target_slot in resource:
        raise MetadataTransformationError(
            f"Target slot '{instruction.target_slot}' already exists in resource"
            + f" of class '{instruction.class_name}'."
        )

    try:
        references = lookup_slot_in_resource(
            resource=resource, slot_name=instruction.source_slot
        )
    except SlotNotFoundError:
        return resource

    if not isinstance(references, list) or not all(
        isinstance(reference, str) for reference in references
    ):
        raise MetadataTransformationError(
            f"Source slot '{instruction.source_slot}' of a resource of class"
            + f" '{instruction.class_name}' does not hold a list of identifiers."
        )
    identifiers = cast(list[str], references)

    kept: list[str] = []
    moved: list[str] = []
    for identifier in identifiers:
        try:
            target = targets_by_id[identifier]
        except KeyError as error:
            raise MetadataTransformationError(
                f"The slot '{instruction.source_slot}' of a resource of class"
                + f" '{instruction.class_name}' references the resource"
                + f" '{identifier}' of class '{target_class}', which does not exist."
            ) from error

        if is_marked(target=target, instruction=instruction):
            moved.append(identifier)
        else:
            kept.append(identifier)

    if not moved:
        return resource

    modified_resource = deepcopy(resource)
    modified_resource[instruction.source_slot] = kept
    modified_resource[instruction.target_slot] = moved

    return modified_resource


def apply_split_instruction_to_metadata(
    *,
    metadata: Json,
    instruction: ReferenceSplitInstruction,
    anchor_points_by_target: dict[str, AnchorPoint],
    schema_view: ExportableSchemaView,
) -> Json:
    """Split references in the metadata according to the given instruction."""
    target_class = str(
        schema_view.induced_slot(
            slot_name=instruction.source_slot, class_name=instruction.class_name
        ).range
    )
    # an index is read-only and built once, where a lookup per reference would
    # scan and copy the referenced class for every identifier
    targets_by_id = index_resources_by_id(
        class_name=target_class,
        global_metadata=metadata,
        anchor_points_by_target=anchor_points_by_target,
    )

    resources = get_resources_of_class(
        class_name=instruction.class_name,
        global_metadata=metadata,
        anchor_points_by_target=anchor_points_by_target,
    )

    modified_resources = [
        apply_split_instruction_to_resource(
            resource=resource,
            instruction=instruction,
            targets_by_id=targets_by_id,
            target_class=target_class,
        )
        for resource in resources
    ]

    return upsert_resources_in_metadata(
        resources=modified_resources,
        class_name=instruction.class_name,
        global_metadata=metadata,
        anchor_points_by_target=anchor_points_by_target,
    )


def split_references_in_metadata(
    *,
    metadata: Json,
    split_instructions: list[ReferenceSplitInstruction],
    anchor_points_by_target: dict[str, AnchorPoint],
    schema_view: ExportableSchemaView,
) -> Json:
    """Split references in the metadata according to the given instructions. Returns
    a modified copy of the metadata.

    Raises:
        MetadataTransformationError:
            if a target slot already exists in a resource, or if a referenced
            resource does not exist.
    """
    for instruction in split_instructions:
        metadata = apply_split_instruction_to_metadata(
            metadata=metadata,
            instruction=instruction,
            anchor_points_by_target=anchor_points_by_target,
            schema_view=schema_view,
        )

    return metadata
