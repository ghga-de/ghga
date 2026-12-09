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

from typing import Self

from pydantic import Field, PositiveInt, model_validator

from ghga_service_commons.api import ApiConfigBase
from hexkit.log import LoggingConfig
from hexkit.providers.akafka import KafkaConfig
from hexkit.providers.mongodb import MongoDbConfig
from metldata.artifacts_rest.config import ArtifactsRestConfig
from metldata.event_handling.event_handling import FileSystemEventConfig
from metldata.load.collect import ArtifactCollectorConfig
from metldata.load.event_publisher import EventPubTranslatorConfig


class ArtifactLoaderAPIConfig(
    ArtifactsRestConfig,
    ApiConfigBase,
    EventPubTranslatorConfig,
    KafkaConfig,
    MongoDbConfig,
    LoggingConfig,
):
    """Config settings for the loader API."""

    loader_token_hashes: list[str] = Field(
        ..., description="Hashes of tokens used to authenticate for loading artifact."
    )

    # This config value is also defined in ArtifactCollectorConfig
    publishable_artifacts: list[str] = Field(
        default_factory=list,
        description="List of artifacts to be published in their entirety when loaded"
        " into the Loader API.",
        examples=[[], ["added_accessions"]],
    )

    governance_artifact_name: str = Field(
        default="added_accessions",
        description="Name of the artifact from which the governance of each file is"
        " resolved at load. Its resources must reference each other by accession."
        " The loader does not start if no artifact info has this name.",
        examples=["added_accessions"],
    )

    @model_validator(mode="after")
    def validate_governance_artifact_name(self) -> Self:
        """Make sure `governance_artifact_name` names a configured artifact.

        Without that artifact info, `validate_artifacts` would raise `KeyError` at
        every load, which the endpoint returns as 500.
        """
        if self.governance_artifact_name not in {
            artifact_info.name for artifact_info in self.artifact_infos
        }:
            raise ValueError(
                f"governance_artifact_name '{self.governance_artifact_name}' names"
                + " none of the configured artifact_infos."
            )
        return self


class ArtifactLoaderClientConfig(ArtifactCollectorConfig, FileSystemEventConfig):
    """Config settings for the loader client."""

    loader_api_root: str = Field(default=..., description="Root URL of the loader API.")
    request_timeout: PositiveInt = Field(
        default=60, description="Timeout for the request to the loader API in seconds."
    )
