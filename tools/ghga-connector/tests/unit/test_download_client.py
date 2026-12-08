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

from collections.abc import Callable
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

Answer = Callable[[int, int], httpx2.Response]


def _download_client(answer: Answer) -> DownloadClient:
    """A Download Client whose storage answers bytes start-end with `answer`."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        requested = request.headers["Range"].removeprefix("bytes=")
        start, end = map(int, requested.split("-"))
        return answer(start, end)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return DownloadClient(
        client=client, work_package_client=Mock(spec=WorkPackageClient)
    )


def _range(start: int, end: int) -> httpx2.Response:
    """Answer with the given range, as S3 does."""
    content_range = f"bytes {start}-{end}/{len(FILE)}"
    return httpx2.Response(
        206, content=FILE[start : end + 1], headers={"Content-Range": content_range}
    )


async def test_range_request_returns_the_range():
    """A 206 answer naming the requested range is returned with its start."""
    download_client = _download_client(_range)
    result = await download_client.download_content_range(url=URL, start=100, end=199)
    assert result == (100, FILE[100:200])


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(lambda start, end: httpx2.Response(200, content=FILE), id="200"),
        pytest.param(lambda start, end: _range(0, len(FILE) - 1), id="other range"),
        pytest.param(
            lambda start, end: httpx2.Response(206, content=FILE[start : end + 1]),
            id="no Content-Range",
        ),
    ],
)
async def test_range_request_rejects_other_bytes(answer: Answer):
    """An answer that does not name the requested range is not returned as a part."""
    download_client = _download_client(answer)
    with pytest.raises(RangeIgnoredError):
        await download_client.download_content_range(url=URL, start=100, end=199)
