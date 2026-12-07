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

"""Config parameters and their defaults."""

from typing import Any, Self

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ReferenceSplitInstruction(BaseModel):
    """A model to describe a reference splitting instruction."""

    class_name: str = Field(..., description="The class to which the slots belong.")
    source_slot: str = Field(
        ...,
        description=(
            "The multivalued, non-inlined reference slot from which references"
            + " are moved."
        ),
    )
    target_slot: str = Field(
        ...,
        description=(
            "The new slot into which the references are moved. It is only written"
            + " to a resource when at least one reference moves."
        ),
    )
    condition: dict[str, Any] = Field(
        ...,
        min_length=1,
        description=(
            "Slot values of the referenced resource that mark a reference for moving."
            + " A reference moves when every listed slot of its target equals the"
            + " given value; a target that lacks the slot stays in the source slot."
        ),
    )
    target_description: str | None = Field(
        None,
        description="A description of the target slot.",
    )

    @model_validator(mode="after")
    def validate_slots_differ(self) -> Self:
        """Validate that source and target slot differ."""
        if self.source_slot == self.target_slot:
            raise ValueError("Source and target slot must differ.")

        return self


class ReferenceSplittingConfig(BaseSettings):
    """Config containing instructions for moving references between slots."""

    model_config = SettingsConfigDict(extra="forbid")

    split_instructions: list[ReferenceSplitInstruction] = Field(
        ...,
        description=(
            "A list of reference splitting instructions. Each instruction names a"
            + " class, a source slot holding references and a target slot into which"
            + " the references to resources matching the condition are moved."
            + " The referenced resources are not changed."
            + " The target slot of one instruction cannot be the source or target"
            + " slot of another instruction for the same class."
        ),
        examples=[
            [
                {
                    "class_name": "Dataset",
                    "source_slot": "research_data_files",
                    "target_slot": "research_data_files_excluded",
                    "condition": {"included_in_submission": False},
                },
            ]
        ],
    )

    @field_validator("split_instructions")
    def validate_split_instructions(
        cls,  # noqa: N805
        split_instructions: list[ReferenceSplitInstruction],
    ) -> list[ReferenceSplitInstruction]:
        """Validate that, per class, target slots are unique and no target slot is
        the source slot of another instruction.
        """
        for class_name in {split.class_name for split in split_instructions}:
            of_class = [
                split for split in split_instructions if split.class_name == class_name
            ]
            source_slots = {split.source_slot for split in of_class}
            target_slots = [split.target_slot for split in of_class]

            if len(target_slots) != len(set(target_slots)):
                raise ValueError(
                    f"Multiple split instructions for class '{class_name}'"
                    + " have the same target slot."
                )

            if source_slots.intersection(target_slots):
                raise ValueError(
                    f"Source and target slots for class '{class_name}' overlap."
                )

        return split_instructions
