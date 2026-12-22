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

"""Config Parameter Modeling and Parsing"""

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ghga_service_commons.api import ApiConfigBase
from ghga_service_commons.utils.response_signatures import decode_private_key
from hexkit.config import config_from_yaml
from hexkit.log import LoggingConfig
from hexkit.opentelemetry import OpenTelemetryConfig


class WellKnownConfig(BaseSettings):
    """Contains the configured values for the service"""

    dcs_api_url: str = Field(
        ..., description="URL to the root of the DRS-compatible DCS API."
    )
    ucs_api_url: str = Field(
        ...,
        description="URL to the root of the upload controller API.",
    )
    wps_api_url: str = Field(..., description="URL to the root of the WPS API.")
    storage_aliases: dict[str, HttpUrl] = Field(
        ...,
        description="Mapping of storage alias to endpoint URL for all available S3 object storages",
    )
    storage_labels: dict[str, str] = Field(
        ...,
        description="Mapping of storage alias to its human-readable format",
        examples=[{"HD01": "Heidelberg", "TUE01": "Tübingen"}],
    )
    crypt4gh_public_keys: dict[str, str] = Field(
        ..., description="Mapping of storage alias to Crypt4GH public key"
    )


SERVICE_NAME: str = "wkvs"


@config_from_yaml(prefix=SERVICE_NAME)
class Config(ApiConfigBase, WellKnownConfig, LoggingConfig, OpenTelemetryConfig):
    """Config parameters and their defaults."""

    # Validation errors show the input, which would include the signing key
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    service_name: str = SERVICE_NAME
    signing_private_key: SecretStr = Field(
        ...,
        description="Base64 encoding of the raw 32-byte Ed25519 private key that"
        + " signs the body of every values response. The Connector verifies the"
        + " signature with the matching public key.",
    )

    @field_validator("signing_private_key")
    @classmethod
    def check_signing_private_key(cls, value: SecretStr) -> SecretStr:
        """Check that the signing key decodes to an Ed25519 private key."""
        decode_private_key(value.get_secret_value())
        return value
