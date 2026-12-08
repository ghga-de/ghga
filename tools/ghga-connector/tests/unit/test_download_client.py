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

"""Unit tests for the Download Client's range requests"""

from unittest.mock import Mock

import httpx2
import pytest

from ghga_connector.core.downloading.api_calls import DownloadClient
from ghga_connector.core.work_package import WorkPackageClient
from ghga_connector.exceptions import RangeIgnoredError
from tests.fixtures import set_runtime_test_config  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("set_runtime_test_config")]

FILE = bytes(range(256)) * 4
URL = "https://storage.example/presigned"


def _storage(status_code: int) -> httpx2.MockTransport:
    """A storage that answers a range request with the range (206) or the file (200)."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if status_code == 200:
            return httpx2.Response(200, content=FILE)
        start, end = map(
            int, request.headers["Range"].removeprefix("bytes=").split("-")
        )
        return httpx2.Response(206, content=FILE[start : end + 1])

    return httpx2.MockTransport(handler)


def _download_client(status_code: int) -> DownloadClient:
    client = httpx2.AsyncClient(transport=_storage(status_code))
    return DownloadClient(
        client=client, work_package_client=Mock(spec=WorkPackageClient)
    )


async def test_range_request_returns_the_range():
    """A 206 answer is returned with the start of the range."""
    download_client = _download_client(206)
    result = await download_client.download_content_range(url=URL, start=100, end=199)
    assert result == (100, FILE[100:200])


async def test_range_request_rejects_the_whole_file():
    """A 200 answer means the storage ignored the range, so it is not returned as a part."""
    download_client = _download_client(200)
    with pytest.raises(RangeIgnoredError):
        await download_client.download_content_range(url=URL, start=100, end=199)
