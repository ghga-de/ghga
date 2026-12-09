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

"""Outbound HTTP calls"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import httpx2
from pydantic import UUID4, Field, ValidationError
from pydantic_settings import BaseSettings

from ars.core.models import BaseAccessGrant, GrantValidity, IvaBasicData
from ars.ports.outbound.access_grants import AccessGrantsPort
from ghga_service_commons.utils.utc_dates import UTCDatetime

__all__ = ["AccessGrantsAdapter", "AccessGrantsConfig"]

TIMEOUT = 60
# the auth service's answer for an IVA the user does not have; a 404 with another
# detail comes from a missing route, such as during a rollout, and is a server error
IVA_NOT_FOUND_DETAIL = "The IVA was not found."
# a requester waits for this lookup when sending a request
IVA_TIMEOUT = 10


def _detail(response: httpx2.Response) -> object:
    """Get the detail of an error response, or None if it has none."""
    try:
        return response.json().get("detail")
    except ValueError, AttributeError:
        return None


class AccessGrantsConfig(BaseSettings):
    """Config parameters for checking dataset access."""

    download_access_url: str = Field(
        ...,
        examples=["http://127.0.0.1/download-access"],
        description="URL pointing to the internal download access API.",
    )


class AccessGrantsAdapter(AccessGrantsPort):
    """An adapter for checking and granting access permissions for datasets.

    This adapter proxies requests to the claims repository service
    which can be accessed only internally for security reasons.
    """

    def __init__(self, *, config: AccessGrantsConfig, client: httpx2.AsyncClient):
        """Configure the access grant adapter."""
        self._url = config.download_access_url
        self._client = client

    @classmethod
    @asynccontextmanager
    async def construct(
        cls,
        *,
        config: AccessGrantsConfig,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> AsyncGenerator[AccessGrantsAdapter]:
        """Setup AccessGrantsAdapter with the given config.

        A custom transport can be passed in to intercept the outgoing requests,
        which is used to mock the download access API in tests.
        """
        async with httpx2.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
            yield cls(config=config, client=client)

    async def grant_download_access(
        self,
        user_id: UUID4,
        iva_id: UUID4,
        dataset_id: str,
        valid_from: UTCDatetime,
        valid_until: UTCDatetime,
    ) -> UUID4:
        """Grant download access to a given user with an IVA for a given dataset.

        Returns the ID of the created access grant.

        May raise an `AccessGrantsInvalidPeriodError` or a general `AccessGrantsError`.
        """
        url = f"{self._url}/users/{user_id}/ivas/{iva_id}/datasets/{dataset_id}"
        try:
            validity = GrantValidity(valid_from=valid_from, valid_until=valid_until)
        except ValidationError as error:
            raise self.AccessGrantsInvalidPeriodError(
                "Invalid validity period"
            ) from error
        try:
            response = await self._client.post(
                url,
                content=validity.model_dump_json(),
                headers={"Content-Type": "application/json"},
            )
        except httpx2.RequestError as error:
            raise self.AccessGrantsError(f"HTTP request error: {error}") from error
        if response.status_code != httpx2.codes.CREATED:
            raise self.AccessGrantsError(
                f"Unexpected response status code {response.status_code}"
            )
        try:
            grant_id = UUID(response.json()["id"])
        except (ValueError, KeyError) as error:
            raise self.AccessGrantsError(
                f"Unexpected response data format: {error}"
            ) from error
        return grant_id

    async def get_iva(self, user_id: UUID4, iva_id: UUID4) -> IvaBasicData:
        """Get the type and value of an IVA that belongs to the given user.

        May raise an `IvaNotFoundError` if the user has no such IVA,
        or a general `AccessGrantsError`.
        """
        url = f"{self._url}/users/{user_id}/ivas/{iva_id}"
        try:
            response = await self._client.get(url, timeout=IVA_TIMEOUT)
        except httpx2.RequestError as error:
            raise self.AccessGrantsError(f"HTTP request error: {error}") from error
        if response.status_code == httpx2.codes.NOT_FOUND and _detail(response) == (
            IVA_NOT_FOUND_DETAIL
        ):
            raise self.IvaNotFoundError("The user has no IVA with this ID")
        if response.status_code != httpx2.codes.OK:
            raise self.AccessGrantsError(
                f"Unexpected response status code {response.status_code}"
            )
        try:
            return IvaBasicData.model_validate_json(response.content)
        except ValidationError:
            # the validation error would quote the IVA value, which is personal data
            raise self.AccessGrantsError("Unexpected response data format") from None

    async def get_download_access_grants(
        self,
        user_id: UUID4 | None = None,
        iva_id: UUID4 | None = None,
        dataset_id: str | None = None,
        valid: bool | None = None,
    ) -> list[BaseAccessGrant]:
        """Get download access grants.

        You can filter the grants by user ID, IVA ID, dataset ID and whether the grant
        is currently valid or not.

        May raise an `AccessGrantsError`.
        """
        url = f"{self._url}/grants"
        params: dict[str, Any] = {}
        if user_id is not None:
            params["user_id"] = user_id
        if iva_id is not None:
            params["iva_id"] = iva_id
        if dataset_id is not None:
            params["dataset_id"] = dataset_id
        if valid is not None:
            params["valid"] = str(valid).lower()
        try:
            response = await self._client.get(url, params=params)
        except httpx2.RequestError as error:
            raise self.AccessGrantsError(f"HTTP request error: {error}") from error
        if response.status_code != httpx2.codes.OK:
            raise self.AccessGrantsError(
                f"Unexpected response status code {response.status_code}"
            )
        response_data = response.json()
        if not isinstance(response_data, list):
            raise self.AccessGrantsError(
                "Unexpected response data format: expected an array"
            )
        try:
            return [BaseAccessGrant(**grant_data) for grant_data in response_data]
        except ValidationError as error:
            raise self.AccessGrantsError(
                f"Invalid data in response: {error}"
            ) from error

    async def revoke_download_access_grant(self, grant_id: UUID4) -> None:
        """Revoke a download access grant.

        May raise an `AccessGrantNotFoundError` or a general `AccessGrantsError`.
        """
        ...
        url = f"{self._url}/grants/{grant_id}"
        try:
            response = await self._client.delete(url)
        except httpx2.RequestError as error:
            raise self.AccessGrantsError(f"HTTP request error: {error}") from error
        if response.status_code == httpx2.codes.NOT_FOUND:
            raise self.AccessGrantNotFoundError(f"Grant with ID {grant_id} not found")
        if response.status_code != httpx2.codes.NO_CONTENT:
            raise self.AccessGrantsError(
                f"Unexpected response status code {response.status_code}"
            )
