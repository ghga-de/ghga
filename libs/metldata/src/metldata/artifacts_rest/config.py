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

from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

from ghga_service_commons.auth.ghga import AuthConfig
from metldata.artifacts_rest.models import ArtifactInfo


class RSAuthConfig(AuthConfig):
    """The public key of RS and the claims to check on its work order tokens."""

    auth_key: str = Field(
        ...,
        title="RS work order public key",
        description="The public key of the key that RS signs work order tokens with"
        + " (RS's work_order_signing_key), not the GHGA internal public key.",
        examples=['{"crv": "P-256", "kty": "EC", "x": "...", "y": "..."}'],
    )
    auth_algs: list[str] = Field(
        default=["ES256"],
        description="A list of all algorithms RS may sign work order tokens with.",
    )
    auth_check_claims: dict[str, Any] = Field(
        default=dict.fromkeys(["iat", "exp"]),
        description="A dict of the claims to verify on work order tokens of RS."
        + " Without 'exp' here, expired tokens are accepted.",
    )
    auth_map_claims: dict[str, str] = Field(
        default={},
        description="A mapping of claims of RS's work order tokens to attributes"
        + " of the work order.",
    )


class FileGovernanceQueryConfig(BaseSettings):
    """Config of the file governance query, which only RS may send."""

    rs_auth_config: RSAuthConfig = Field(
        ...,
        description="The public key of RS, which signs the work order tokens of file"
        + " governance queries.",
        examples=[
            {"auth_key": '{"crv": "P-256", "kty": "EC", "x": "...", "y": "..."}'}
        ],
    )


class ArtifactsRestConfig(BaseSettings):
    """Config parameters and their defaults."""

    artifact_infos: list[ArtifactInfo] = Field(
        ...,
        description="Information for artifacts to be queryable via the Artifacts REST API.",
    )

    @field_validator("artifact_infos")
    def validate_artifact_info_names(
        cls,  # noqa: N805
        value: list[ArtifactInfo],
    ) -> list[ArtifactInfo]:
        """Validate that artifact names are unique."""
        artifact_names = [artifact_info.name for artifact_info in value]
        if len(artifact_names) != len(set(artifact_names)):
            raise ValueError("Artifact names must be unique.")

        return value
