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

"""SecretsClient implementation"""

import logging

import httpx2
import tenacity
from pydantic import Field, HttpUrl, SecretBytes
from pydantic_settings import BaseSettings

from fis.ports.outbound.secrets import SecretsClientPort

log = logging.getLogger(__name__)

# Paths of the Secrets API endpoints, relative to the configured base URL.
DEPOSIT_PATH = "/secrets"
DELETION_PATH = "/secrets/{secret_id}"

# The EKSS causes that mean the secret itself is unusable; any other 4xx points at
# GHGA Central, not the data hub
REJECTION_CAUSES = frozenset({"decryptionError", "decodingError"})


def _rejection_cause(response: httpx2.Response) -> str | None:
    """Return the EKSS `exception_id` if it is one of REJECTION_CAUSES."""
    try:
        exception_id = response.json().get("exception_id")
    except Exception:
        return None
    return (
        exception_id
        if isinstance(exception_id, str) and exception_id in REJECTION_CAUSES
        else None
    )


class SecretsClientConfig(BaseSettings):
    """Configuration required for interfacing with the Secrets API"""

    ekss_api_url: HttpUrl = Field(
        default=...,
        description="The base URL for the EKSS API",
        examples=["http://127.0.0.1/ekss"],
    )


class SecretsClient(SecretsClientPort):
    """A class that interfaces with the Secrets API"""

    def __init__(
        self, *, config: SecretsClientConfig, httpx_client: httpx2.AsyncClient
    ):
        """Initialize the SecretsClient"""
        self._api_base_url = str(config.ekss_api_url).rstrip("/")
        self._httpx_client = httpx_client

    def _url_for(self, path: str, **path_params: str) -> str:
        """Build the full URL for one of the Secrets API path templates above."""
        return self._api_base_url + path.format(**path_params)

    async def deposit_secret(self, *, secret: SecretBytes) -> str:
        """Deposit an encrypted file encryption secret with the Secrets API

        Returns the secret ID.
        """
        try:
            response = await self._httpx_client.post(
                self._url_for(DEPOSIT_PATH),
                content=secret.get_secret_value(),  # still encrypted
            )
        except tenacity.RetryError as err:
            exception = err.last_attempt.exception()
            reason = (
                str(exception.args[0]) if exception and exception.args else "Unknown"
            )
            log.error(
                "Failed to deposit secret because of the following reason: %s", reason
            )
            raise self.SecretsApiError() from err
        except httpx2.HTTPError as err:
            # Catch any httpx2 errors that weren't wrapped in RetryError
            reason = str(err.args[0]) if err.args else str(err)
            log.error(
                "Failed to deposit secret because of the following reason: %s", reason
            )
            raise self.SecretsApiError() from err

        status_code = response.status_code
        if 400 <= status_code < 500 and (cause := _rejection_cause(response)):
            log.error(
                "EKSS rejected the secret with status code %i (%s).",
                status_code,
                cause,
            )
            raise self.SecretRejectedError(exception_id=cause)
        if status_code != 201:
            log.error(
                "Received status code %i while trying to deposit secret.",
                status_code,
            )
            raise self.SecretsApiError()

        try:
            secret_id = response.json().get("secret_id")
        except Exception as err:
            log.error("Failed to retrieve secret_id from response body.")
            raise self.SecretsApiError() from err
        return secret_id

    async def delete_secret(self, *, secret_id: str) -> None:
        """Delete a file encryption secret from the Secrets API"""
        try:
            response = await self._httpx_client.delete(
                self._url_for(DELETION_PATH, secret_id=secret_id),
            )
        except tenacity.RetryError as err:
            exception = err.last_attempt.exception()
            reason = (
                str(exception.args[0]) if exception and exception.args else "Unknown"
            )
            log.error(
                "Failed to delete secret because of the following reason: %s", reason
            )
            raise self.SecretsApiError() from err
        except httpx2.HTTPError as err:
            reason = str(err.args[0]) if err.args else str(err)
            log.error(
                "Failed to delete secret because of the following reason: %s", reason
            )
            raise self.SecretsApiError() from err

        if response.status_code not in (204, 404):
            log.error(
                "Received status code %i while trying to delete secret.",
                response.status_code,
            )
            raise self.SecretsApiError()
