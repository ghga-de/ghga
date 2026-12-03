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

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from pydantic import Field, PositiveInt, field_validator

from fis.adapters.inbound.event_sub import OutboxSubConfig
from fis.adapters.outbound.event_pub import EventPubConfig
from fis.adapters.outbound.http import HttpClientConfig
from fis.adapters.outbound.secrets import SecretsClientConfig
from fis.constants import SERVICE_NAME
from ghga_service_commons.api import ApiConfigBase
from hexkit.config import config_from_yaml
from hexkit.log import LoggingConfig
from hexkit.opentelemetry import OpenTelemetryConfig
from hexkit.providers.mongodb.migrations import MigrationConfig
from hexkit.providers.mongokafka import MongoKafkaConfig


@config_from_yaml(prefix=SERVICE_NAME)
class Config(
    MongoKafkaConfig,
    MigrationConfig,
    ApiConfigBase,
    EventPubConfig,
    LoggingConfig,
    OpenTelemetryConfig,
    OutboxSubConfig,
    SecretsClientConfig,
    HttpClientConfig,
):
    """Config parameters and their defaults."""

    service_name: str = SERVICE_NAME

    data_hub_auth_keys: dict[str, str] = Field(
        default=...,
        description=(
            "Mapping of storage (data hub) aliases to their public token signature"
            + " validation keys"
        ),
        examples=[
            {
                "HD": '{"crv": "P-256", "kty": "EC", "x": "...", "y": "..."}',
                "TU": '{"crv": "P-256", "kty": "EC", "x": "...", "y": "..."}',
            }
        ],
    )

    dhfs_version_constraint: str = Field(
        default=...,
        description=(
            "A PEP 440 version specifier controlling which DHFS client versions are"
            + " accepted. Requests where the reported version does not satisfy this"
            + " specifier will be rejected with a 426 error."
        ),
        examples=[">=1.0.0,<2.0.0", "~=2.0"],
    )

    lease_duration_seconds: PositiveInt = Field(
        default=1320,
        description=(
            "How long a claim or a renewal leases a file, in seconds. Keep it several"
            + " DHFS renewal intervals (4 minutes) long, so a lease survives a few"
            + " failed renewals. Defaults to 22 minutes. Must be at least as long as"
            + " one renewal interval (defined in DHFS as a constant of 4 minutes)."
        ),
        ge=240,
    )

    max_lease_hold_seconds: PositiveInt = Field(
        default=259200,
        description=(
            "Upper bound on how long one claim can be kept alive through renewals."
            + " Defaults to three days."
        ),
    )

    claim_backoff_base_seconds: PositiveInt = Field(
        default=60,
        description=(
            "The first backoff after a release, in seconds. It doubles with each"
            + " further claim of the same file, up to claim_backoff_cap_seconds."
        ),
    )

    claim_backoff_cap_seconds: PositiveInt = Field(
        default=3600,
        description="Upper bound on the backoff after a release, in seconds.",
    )

    times_claimed_warning_threshold: PositiveInt = Field(
        default=5,
        description=(
            "Once a file has been claimed this many times, FIS logs a warning at that"
            + " claim and at every later one."
        ),
    )

    @field_validator("dhfs_version_constraint")
    @classmethod
    def validate_dhfs_version_constraint(cls, value: str) -> str:
        """Ensure dhfs_version_constraint is a valid PEP 440 version specifier."""
        try:
            SpecifierSet(value)
        except InvalidSpecifier as err:
            raise ValueError(
                f"Invalid version specifier for dhfs_version_constraint: {err}"
            ) from err
        return value
