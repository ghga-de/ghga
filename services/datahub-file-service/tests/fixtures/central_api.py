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

"""A mock of the GHGA Central API, built on the service commons `MockApi`."""

__all__ = ["CentralApiMock", "get_mocked_httpx_client"]

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx2

from dhfs.adapters.outbound.central import (
    CLAIM_PATH,
    INTERROGATION_REPORTS_PATH,
    RELEASE_PATH,
    REMOVABLE_FILES_PATH,
    RENEW_PATH,
    VALIDATE_VERSION_PATH,
    CentralClientConfig,
)
from dhfs.adapters.outbound.http import HttpClientConfig, get_configured_httpx_client
from dhfs.core.models import FileUpload
from ghga_service_commons.http.mock_api import MockApi, ResponseHandler, respond


class CentralApiMock(MockApi):
    """A mock of the Central API endpoints the DHFS calls, succeeding by default."""

    def __init__(self, *, config: CentralClientConfig) -> None:
        super().__init__(str(config.central_api_url))
        self.on_get_removable_files: ResponseHandler = respond(200, json=[])
        self.on_submit_report: ResponseHandler = respond(201, json={})
        self.on_validate_version: ResponseHandler = respond(204)
        self.on_claim_file: ResponseHandler = respond(204)
        self.on_renew_lease: ResponseHandler = respond(204)
        self.on_release_file: ResponseHandler = respond(204)
        self.route("POST", REMOVABLE_FILES_PATH, "on_get_removable_files")
        self.route("POST", INTERROGATION_REPORTS_PATH, "on_submit_report")
        self.route("GET", VALIDATE_VERSION_PATH, "on_validate_version")
        self.route("POST", CLAIM_PATH, "on_claim_file")
        self.route("POST", RENEW_PATH, "on_renew_lease")
        self.route("POST", RELEASE_PATH, "on_release_file")

    def serve_claims(self, file_uploads: list[FileUpload]) -> None:
        """Hand out the files one per claim, in order, then answer 204.

        A file without an issued object ID is served without the field, as a FIS
        that predates issuing IDs does.
        """
        waiting = [
            file_upload.model_dump(mode="json", exclude_none=True)
            for file_upload in file_uploads
        ]

        def claim(_: httpx2.Request) -> httpx2.Response:
            if not waiting:
                return httpx2.Response(204)
            return httpx2.Response(200, json=waiting.pop(0))

        self.on_claim_file = claim

    @property
    def submitted_reports(self) -> list[dict]:
        """The JSON bodies of the interrogation reports submitted so far."""
        return [
            json.loads(request.content)
            for request in self.requests
            if request.url.path.endswith("/interrogation-reports")
        ]

    @property
    def released_file_ids(self) -> list[str]:
        """The IDs of the files released so far, in order, including repeats."""
        return [
            request.url.path.split("/")[-2]
            for request in self.requests
            if request.url.path.endswith("/release")
        ]


class _CentralApiRoutingTransport(httpx2.AsyncBaseTransport):
    """Sends Central API calls to the mock and everything else to the network."""

    def __init__(self, *, mock_transport: httpx2.MockTransport, base_url: str) -> None:
        self._mock_transport = mock_transport
        self._base_url = base_url.rstrip("/")
        self._network_transport = httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Dispatch the request by whether it targets the Central API."""
        if str(request.url).startswith(self._base_url):
            return await self._mock_transport.handle_async_request(request)
        return await self._network_transport.handle_async_request(request)

    async def aclose(self) -> None:
        """Close the transport used for the requests that aren't mocked."""
        await self._network_transport.aclose()


@asynccontextmanager
async def get_mocked_httpx_client(
    *, config: HttpClientConfig, central_api: CentralApiMock, passthrough: bool = False
) -> AsyncGenerator[httpx2.AsyncClient]:
    """Like `get_configured_httpx_client`, but Central API calls go to `central_api`.

    Other requests raise, unless `passthrough` lets them reach the S3 testcontainer.
    """

    def make_base_transport(_: str | None) -> httpx2.AsyncBaseTransport:
        # a transport per route, as the client closes each route's transport
        if passthrough:
            return _CentralApiRoutingTransport(
                mock_transport=central_api.as_transport(),
                base_url=str(central_api.base_url),
            )
        return central_api.as_transport()

    async with get_configured_httpx_client(
        config=config, make_base_transport=make_base_transport
    ) as client:
        yield client
