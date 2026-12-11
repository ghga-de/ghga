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

"""Logic for checking transformation-specific model assumptions."""

from metldata.builtin_transformations.split_references.config import (
    ReferenceSplitInstruction,
    ReferenceSplittingConfig,
)
from metldata.model_utils.assumptions import (
    MetadataModelAssumptionError,
    check_anchor_points,
    check_class_slot_exists,
)
from metldata.model_utils.essentials import MetadataModel


def check_source_slot(
    model: MetadataModel, instruction: ReferenceSplitInstruction
) -> str:
    """Check that the source slot is a multivalued, non-inlined reference to a class
    of the model. Returns the name of the referenced class.

    Raises:
        MetadataModelAssumptionError: if validation fails.
    """
    check_class_slot_exists(
        model=model,
        class_name=instruction.class_name,
        slot_name=instruction.source_slot,
    )
    slot = model.schema_view.induced_slot(
        slot_name=instruction.source_slot, class_name=instruction.class_name
    )
    location = (
        f"Source slot '{instruction.source_slot}' of class '{instruction.class_name}'"
    )

    if not slot.multivalued:
        raise MetadataModelAssumptionError(f"{location} is not multivalued.")

    if slot.inlined or slot.inlined_as_list:
        raise MetadataModelAssumptionError(
            f"{location} is inlined, but must reference its targets by identifier."
        )

    if not slot.range or model.schema_view.get_class(class_name=slot.range) is None:
        raise MetadataModelAssumptionError(
            f"{location} does not have a class of the model as its range."
        )

    return str(slot.range)


def check_target_slot_not_exists(
    model: MetadataModel, instruction: ReferenceSplitInstruction
) -> None:
    """Check that the target slot does not exist in the class.

    Raises:
        MetadataModelAssumptionError: if validation fails.
    """
    try:
        check_class_slot_exists(
            model=model,
            class_name=instruction.class_name,
            slot_name=instruction.target_slot,
        )
    except MetadataModelAssumptionError:
        # this is expected
        return

    raise MetadataModelAssumptionError(
        f"Target slot '{instruction.target_slot}' of class"
        + f" '{instruction.class_name}' already exists in the model."
    )


def check_model_assumptions(
    model: MetadataModel, config: ReferenceSplittingConfig
) -> None:
    """Check that the model fits the split instructions.

    Raises:
        MetadataModelAssumptionError: if validation fails.
    """
    check_anchor_points(
        model=model,
        classes=[instruction.class_name for instruction in config.split_instructions],
    )

    for instruction in config.split_instructions:
        referenced_class = check_source_slot(model=model, instruction=instruction)
        check_target_slot_not_exists(model=model, instruction=instruction)
        check_anchor_points(model=model, classes=[referenced_class])

        for condition_slot in instruction.condition:
            check_class_slot_exists(
                model=model, class_name=referenced_class, slot_name=condition_slot
            )
