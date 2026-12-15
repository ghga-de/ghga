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

"""Test the split_references transformation beyond the fixture-driven cases."""

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from metldata.builtin_transformations.split_references.assumptions import (
    check_model_assumptions,
)
from metldata.builtin_transformations.split_references.config import (
    ReferenceSplitInstruction,
    ReferenceSplittingConfig,
)
from metldata.builtin_transformations.split_references.metadata_transform import (
    is_marked,
    split_references_in_metadata,
)
from metldata.model_utils.anchors import get_anchors_points_by_target
from metldata.model_utils.assumptions import MetadataModelAssumptionError
from metldata.model_utils.essentials import MetadataModel
from metldata.transform.base import MetadataTransformationError
from tests.fixtures.utils import BASE_DIR, read_yaml

CASE_DIR = BASE_DIR / "transformations" / "split_references" / "by_target_value"
CONFIG = ReferenceSplittingConfig(**read_yaml(CASE_DIR / "config.yaml"))
INSTRUCTION = read_yaml(CASE_DIR / "config.yaml")["split_instructions"][0]


def load_model(tmp_path: Path, model_dict: dict[str, Any]) -> MetadataModel:
    """Load a metadata model from its dictionary representation."""
    model_path = tmp_path / "model.yaml"
    model_path.write_text(yaml.safe_dump(model_dict))
    return MetadataModel.init_from_path(model_path)


@pytest.fixture
def model_dict() -> dict[str, Any]:
    """The model of the `by_target_value` case as a dictionary."""
    return read_yaml(CASE_DIR / "original_model.yaml")


def test_fixture_model_meets_assumptions(tmp_path: Path, model_dict: dict[str, Any]):
    """The unchanged model passes, so the rejections below are due to the changes."""
    check_model_assumptions(load_model(tmp_path, model_dict), CONFIG)


@pytest.mark.parametrize(
    "slot_usage",
    [{"multivalued": False}, {"inlined": True}, {"inlined_as_list": True}],
    ids=["single_valued", "inlined", "inlined_as_list"],
)
def test_unfit_source_slot_is_rejected(
    slot_usage: dict[str, bool], tmp_path: Path, model_dict: dict[str, Any]
):
    """A source slot that is single-valued or inlined is rejected with the model."""
    usage = model_dict["classes"]["Dataset"]["slot_usage"]["research_data_files"]
    usage.update(slot_usage)

    with pytest.raises(MetadataModelAssumptionError, match="research_data_files"):
        check_model_assumptions(load_model(tmp_path, model_dict), CONFIG)


def test_source_slot_without_class_range_is_rejected(
    tmp_path: Path, model_dict: dict[str, Any]
):
    """A source slot that holds plain values references nothing to test."""
    model_dict["slots"]["research_data_files"]["range"] = "string"

    with pytest.raises(MetadataModelAssumptionError, match="range"):
        check_model_assumptions(load_model(tmp_path, model_dict), CONFIG)


def test_existing_target_slot_is_rejected(tmp_path: Path, model_dict: dict[str, Any]):
    """A target slot the class already has is rejected with the model."""
    model_dict["slots"]["research_data_files_excluded"] = {"range": "File"}
    model_dict["classes"]["Dataset"]["slots"].append("research_data_files_excluded")

    with pytest.raises(MetadataModelAssumptionError, match="already exists"):
        check_model_assumptions(load_model(tmp_path, model_dict), CONFIG)


def test_missing_condition_slot_is_rejected(tmp_path: Path, model_dict: dict[str, Any]):
    """A condition on a slot the referenced class lacks is rejected with the model."""
    model_dict["classes"]["File"]["slots"].remove("included_in_submission")

    with pytest.raises(MetadataModelAssumptionError, match="included_in_submission"):
        check_model_assumptions(load_model(tmp_path, model_dict), CONFIG)


def test_missing_target_raises(tmp_path: Path, model_dict: dict[str, Any]):
    """A reference to a resource that does not exist is not passed over."""
    model = load_model(tmp_path, model_dict)
    metadata = read_yaml(CASE_DIR / "original_metadata.yaml")
    metadata["datasets"][0]["research_data_files"] = ["F1", "F9"]

    with pytest.raises(MetadataTransformationError, match="'F9'"):
        split_references_in_metadata(
            metadata=metadata,
            split_instructions=CONFIG.split_instructions,
            anchor_points_by_target=get_anchors_points_by_target(model=model),
            schema_view=model.schema_view,
        )


def test_existing_target_slot_in_resource_raises(
    tmp_path: Path, model_dict: dict[str, Any]
):
    """A resource that already carries the target slot is not overwritten."""
    model = load_model(tmp_path, model_dict)
    metadata = read_yaml(CASE_DIR / "original_metadata.yaml")
    metadata["datasets"][0]["research_data_files_excluded"] = ["F1"]

    with pytest.raises(MetadataTransformationError, match="already exists"):
        split_references_in_metadata(
            metadata=metadata,
            split_instructions=CONFIG.split_instructions,
            anchor_points_by_target=get_anchors_points_by_target(model=model),
            schema_view=model.schema_view,
        )


def test_source_slot_without_identifier_list_raises(
    tmp_path: Path, model_dict: dict[str, Any]
):
    """A source slot holding anything but a list of identifiers is not split."""
    model = load_model(tmp_path, model_dict)
    metadata = read_yaml(CASE_DIR / "original_metadata.yaml")
    metadata["datasets"][0]["research_data_files"] = "F1"

    with pytest.raises(MetadataTransformationError, match="list of identifiers"):
        split_references_in_metadata(
            metadata=metadata,
            split_instructions=CONFIG.split_instructions,
            anchor_points_by_target=get_anchors_points_by_target(model=model),
            schema_view=model.schema_view,
        )


@pytest.mark.parametrize(
    "condition_value, slot_value, expected",
    [(False, False, True), (False, 0, False), (0, False, False), (0, 0, True)],
    ids=["false_false", "false_zero", "zero_false", "zero_zero"],
)
def test_condition_compares_the_type_too(
    condition_value: Any, slot_value: Any, expected: bool
):
    """A value that only compares equal, as `0` does to `false`, is no match."""
    instruction = ReferenceSplitInstruction(
        **{**INSTRUCTION, "condition": {"included_in_submission": condition_value}}
    )
    target = {"alias": "F1", "included_in_submission": slot_value}

    assert is_marked(target=target, instruction=instruction) is expected


def test_empty_instructions_are_allowed():
    """A workflow can wire the step without giving it anything to do."""
    assert ReferenceSplittingConfig(split_instructions=[]).split_instructions == []


@pytest.mark.parametrize(
    "changes, second",
    [
        ({"target_slot": "research_data_files"}, None),
        ({"condition": {}}, None),
        ({}, {"source_slot": "other_files"}),
        ({}, {"source_slot": "research_data_files_excluded", "target_slot": "rest"}),
    ],
    ids=[
        "target_equals_source",
        "empty_condition",
        "target_slot_used_twice",
        "target_is_source_of_another",
    ],
)
def test_invalid_instructions_are_rejected(
    changes: dict[str, Any], second: dict[str, Any] | None
):
    """Instructions that contradict themselves or each other fail validation."""
    instructions = [{**deepcopy(INSTRUCTION), **changes}]
    if second is not None:
        instructions.append({**deepcopy(INSTRUCTION), **second})

    with pytest.raises(ValidationError):
        ReferenceSplittingConfig(split_instructions=instructions)
