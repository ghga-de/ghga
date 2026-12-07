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

"""Logic for transforming metadata models."""

from linkml_runtime.linkml_model.meta import SlotDefinition

from metldata.builtin_transformations.split_references.config import (
    ReferenceSplitInstruction,
)
from metldata.model_utils.essentials import ExportableSchemaView, MetadataModel
from metldata.model_utils.manipulate import (
    ModelManipulationError,
    add_slot_if_not_exists,
    upsert_class_slot,
)
from metldata.transform.base import MetadataModelTransformationError


def get_target_slot(
    *, schema_view: ExportableSchemaView, instruction: ReferenceSplitInstruction
) -> SlotDefinition:
    """Get a definition of the target slot, which references the same class as the
    source slot.
    """
    source_slot = schema_view.induced_slot(
        slot_name=instruction.source_slot, class_name=instruction.class_name
    )

    return SlotDefinition(
        name=instruction.target_slot,
        range=source_slot.range,
        multivalued=True,
        inlined=False,
        # only written to resources from which a reference moves
        required=False,
        description=instruction.target_description,
    )


def split_references_in_model(
    *, model: MetadataModel, split_instructions: list[ReferenceSplitInstruction]
) -> MetadataModel:
    """Add the target slots of the provided instructions to the model.

    Raises:
        MetadataModelTransformationError:
            if the transformation of the metadata model fails.
    """
    # Exporting rebuilds the whole model, so do it once rather than per instruction
    schema_view = model.schema_view

    for instruction in split_instructions:
        new_slot = get_target_slot(schema_view=schema_view, instruction=instruction)
        try:
            schema_view = add_slot_if_not_exists(
                schema_view=schema_view, new_slot=new_slot
            )
            schema_view = upsert_class_slot(
                schema_view=schema_view,
                class_name=instruction.class_name,
                new_slot=new_slot,
            )
        except ModelManipulationError as error:
            raise MetadataModelTransformationError(
                f"Failed to add the slot '{instruction.target_slot}' to the class"
                + f" '{instruction.class_name}': {error}"
            ) from error

    return schema_view.export_model()
