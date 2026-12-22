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

"""Global Config Parameters"""

from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

import httpx2
import typer
from pydantic import Field, NonNegativeInt, PositiveInt, field_validator

from ghga_connector import exceptions
from ghga_connector.constants import DEFAULT_PART_SIZE, MAX_WAIT_TIME, WKVS_PUBLIC_KEY
from ghga_service_commons.transports import TransportConfig
from ghga_service_commons.utils.response_signatures import (
    UnknownSigningKeyError,
    UntrustedResponseError,
    decode_public_key,
    verify_body,
)
from hexkit.config import config_from_yaml
from hexkit.utils import set_context_var

__all__ = [
    "Config",
    "get_config",
    "get_crypt4gh_public_key",
    "get_download_api_url",
    "get_upload_api_url",
    "get_work_package_api_url",
    "set_runtime_config",
]

upload_api_url_var: ContextVar[str] = ContextVar("upload_api_url_var", default="")
download_api_url_var: ContextVar[str] = ContextVar("download_api_url_var", default="")
work_package_api_url_var: ContextVar[str] = ContextVar(
    "work_package_api_url_var", default=""
)
crypt4gh_public_keys: ContextVar[dict[str, str] | None] = ContextVar(
    "ghga_pubkeys", default=None
)


def _get_context_var(context_var: ContextVar) -> Any:
    value = context_var.get()
    if not value:
        raise ValueError(f"{context_var.name} is not set")
    return value


def get_upload_api_url() -> str:
    """Get the Upload API URL."""
    return _get_context_var(upload_api_url_var)


def get_download_api_url() -> str:
    """Get the Download API URL."""
    return _get_context_var(download_api_url_var)


def get_work_package_api_url() -> str:
    """Get the Work Package API URL."""
    return _get_context_var(work_package_api_url_var)


def get_crypt4gh_public_key(storage_alias: str) -> str:
    """Get the Crypt4GH public key for a given storage alias.

    Storage alias corresponds to "Data Hub".
    """
    all_keys = _get_context_var(crypt4gh_public_keys)
    hub_key = all_keys.get(storage_alias)
    if not hub_key:
        raise KeyError(f"No Crypt4GH public key is configured for {storage_alias}.")
    return hub_key


@config_from_yaml(prefix="ghga_connector")
class Config(TransportConfig):
    """Global Config Parameters"""

    client_num_retries: NonNegativeInt = Field(
        default=5,
        description="Total number of attempts made per API call, so a value of 1 means"
        + " no retries. Uploads are long-lived and cross the public internet, so the"
        + " Connector allows more attempts than the service default.",
    )
    max_concurrent_downloads: PositiveInt = Field(
        default=5, description="Number of parallel download tasks for file parts."
    )
    max_concurrent_uploads: PositiveInt = Field(
        default=10,
        description="Number of file parts uploaded in parallel, across all files in"
        + " flight. Each holds one part in memory and one connection.",
    )
    max_concurrent_files: PositiveInt = Field(
        default=4,
        description="Number of files uploaded at the same time. Each holds an open"
        + " upload in the upload box, which accepts a limited number of them, 5 by"
        + " default.",
    )
    max_wait_time: PositiveInt = Field(
        default=MAX_WAIT_TIME,
        description="Maximum time in seconds to wait before quitting without a download.",
    )
    part_size: PositiveInt = Field(
        default=DEFAULT_PART_SIZE, description="The part size to use for download."
    )
    wkvs_api_url: str = Field(
        default="https://data.ghga.de/.well-known",
        description="URL to the root of the WKVS API. Should start with `https://`.",
    )
    wkvs_public_key: str = Field(
        default=WKVS_PUBLIC_KEY,
        description="Base64 encoding of the raw Ed25519 public key that verifies the"
        + " WKVS responses. Change it only to use a test deployment: the Connector"
        + " then prints a warning on every run.",
    )

    @field_validator("wkvs_public_key")
    @classmethod
    def check_wkvs_public_key(cls, value: str) -> str:
        """Check that the key decodes to an Ed25519 public key."""
        decode_public_key(value)
        return value


CONFIG = Config()


def get_config() -> Config:
    """Return the configuration."""
    # Accessing config globally via this function lets us patch CONFIG once in tests
    #  instead of patching all locations where it is imported.
    return CONFIG


@asynccontextmanager
async def set_runtime_config(client: httpx2.AsyncClient):
    """Set runtime config as context vars to be accessed within a context manager.

    This sets the following values:
    - crypt4gh_public_keys
    - work_package_api_url
    - download_api_url
    - upload_api_url

    Raises:
        WellKnownValueNotFound: If one of the well-known values is not found in the
            response from the WKVS.
        WellKnownValuesKeyUnknownError: If the values are signed with another key
        WellKnownValuesUntrustedError: If the signature is missing or doesn't verify
        BadResponseCodeError: If the status code returned is not 200
        ConnectionFailedError: If the request fails due to a timeout/connection problem
        RequestFailedError: If the request fails for any other reason
    """
    values = await _get_wkvs_values(client)
    for value_name in [
        "crypt4gh_public_keys",
        "wps_api_url",
        "dcs_api_url",
        "ucs_api_url",
    ]:
        if value_name not in values:
            raise exceptions.WellKnownValueNotFound(value_name=value_name)

    async with (
        set_context_var(crypt4gh_public_keys, values["crypt4gh_public_keys"]),
        set_context_var(work_package_api_url_var, values["wps_api_url"].rstrip("/")),
        set_context_var(download_api_url_var, values["dcs_api_url"].rstrip("/")),
        set_context_var(upload_api_url_var, values["ucs_api_url"].rstrip("/")),
    ):
        yield


async def _get_wkvs_values(client: httpx2.AsyncClient) -> dict[str, Any]:
    """Retrieve the values from the well-known-value-service and verify their signature.

    The signature is checked against the raw body before the body is parsed.

    Raises:
        BadResponseCodeError: If the status code returned is not 200
        ConnectionFailedError: If the request fails due to a timeout/connection problem
        RequestFailedError: If the request fails for any other reason
        WellKnownValuesKeyUnknownError: If the values are signed with another key
        WellKnownValuesUntrustedError: If the signature is missing or doesn't verify
    """
    config = get_config()
    url = f"{config.wkvs_api_url}/values"
    if config.wkvs_public_key != WKVS_PUBLIC_KEY:
        # The core package imports this module, so CLIMessageDisplay can't be used here
        typer.secho(
            "Warning: the well-known values are checked with the key from"
            + " `wkvs_public_key`, not the GHGA key. Only use this with a test"
            + " deployment.",
            fg="yellow",
            err=True,
        )

    try:
        response = await client.get(url)
    except exceptions.REQUEST_FAILURES as exc:
        response = exceptions.handle_request_error(exc, url=url)

    if response.status_code != 200:
        raise exceptions.BadResponseCodeError(
            url=url, response_code=response.status_code
        )

    try:
        verify_body(
            body=response.content,
            headers=response.headers,
            trusted_public_key=decode_public_key(config.wkvs_public_key),
        )
    except UnknownSigningKeyError as error:
        raise exceptions.WellKnownValuesKeyUnknownError(url=url) from error
    except UntrustedResponseError as error:
        raise exceptions.WellKnownValuesUntrustedError(
            url=url, reason=str(error)
        ) from error

    return response.json()
