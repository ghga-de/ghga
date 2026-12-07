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

"""A transformation for moving references to resources matching a condition from one
slot of a class into a new one.
"""

from metldata.builtin_transformations.split_references.assumptions import (
    check_model_assumptions,
)
from metldata.builtin_transformations.split_references.config import (
    ReferenceSplittingConfig,
)
from metldata.builtin_transformations.split_references.metadata_transform import (
    split_references_in_metadata,
)
from metldata.builtin_transformations.split_references.model_transform import (
    split_references_in_model,
)
from metldata.event_handling.models import SubmissionAnnotation
from metldata.model_utils.anchors import get_anchors_points_by_target
from metldata.model_utils.essentials import MetadataModel
from metldata.transform.base import Json, MetadataTransformer, TransformationDefinition


def transform_model(
    model: MetadataModel, config: ReferenceSplittingConfig
) -> MetadataModel:
    """Add the target slots to the classes in the model."""
    return split_references_in_model(
        model=model, split_instructions=config.split_instructions
    )


class ReferenceSplittingMetadataTransformer(
    MetadataTransformer[ReferenceSplittingConfig]
):
    """Transformer for moving references between slots of a class."""

    def __init__(
        self,
        config: ReferenceSplittingConfig,
        original_model: MetadataModel,
        transformed_model: MetadataModel,
    ):
        """Initialize the transformer."""
        super().__init__(
            config=config,
            original_model=original_model,
            transformed_model=transformed_model,
        )

        self._anchor_points_by_target = get_anchors_points_by_target(
            model=self._original_model
        )

    def transform(self, *, metadata: Json, annotation: SubmissionAnnotation) -> Json:
        """Transforms metadata.

        Args:
            metadata: The metadata to be transformed.
            annotation: The annotation on the metadata.

        Raises:
            MetadataTransformationError:
                if the transformation fails.
        """
        return split_references_in_metadata(
            metadata=metadata,
            split_instructions=self._config.split_instructions,
            anchor_points_by_target=self._anchor_points_by_target,
            schema_view=self._original_model.schema_view,
        )


REFERENCE_SPLITTING_TRANSFORMATION = TransformationDefinition[ReferenceSplittingConfig](
    config_cls=ReferenceSplittingConfig,
    check_model_assumptions=check_model_assumptions,
    transform_model=transform_model,
    metadata_transformer_factory=ReferenceSplittingMetadataTransformer,
)
