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

"""Unit tests for the HTTP client for the Upload API"""

import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx2
import pytest
import pytest_asyncio
from pydantic import UUID4
from tenacity import RetryError

from ghga_connector import exceptions
from ghga_connector.constants import UPLOAD_LISTING_PAGE_SIZE
from ghga_connector.core.api_calls.utils import exception_id_of
from ghga_connector.core.client import (
    OpenUploadLimitReached,
    OpenUploadLimitTransport,
    async_client,
)
from ghga_connector.core.uploading.api_calls import (
    PART_BODY_CHUNK_SIZE,
    PartBody,
    UploadClient,
)
from ghga_service_commons.http.mock_api import respond
from ghga_service_commons.transports import (
    CompositeTransportFactory,
    TransportConfig,
)
from tests.fixtures import set_runtime_test_config  # noqa: F401
from tests.fixtures.mock_api.apis import (
    UPLOAD_URL,
    MockApis,
    UploadApiMock,
    mock_apis,  # noqa: F401
)
from tests.fixtures.utils import (
    TEST_FILE_ID,
    TEST_FUB_ID,
    TEST_RDUB_ID,
    TEST_STORAGE_ALIAS1,
)

pytestmark = [pytest.mark.asyncio]

# The page ingress-nginx answers with while no pod of the service is ready
INGRESS_503_PAGE = (
    "<html><head><title>503 Service Temporarily Unavailable</title></head><body>"
    "<center><h1>503 Service Temporarily Unavailable</h1></center>"
    "<hr><center>nginx</center></body></html>"
)

FILE_ALIAS = "test-file-1"

# The checksums announced when completing an upload, which are also the request body
CHECKSUMS: dict[str, Any] = {
    "decrypted_sha256": "abc123",
    "encrypted_md5": "xyz456",
    "encrypted_parts_md5": ["part1_md5"],
    "encrypted_parts_sha256": ["part1_sha256"],
}


@pytest.fixture()
def upload_api(
    mock_apis: MockApis,  # noqa: F811
    set_runtime_test_config,  # noqa: F811
) -> UploadApiMock:
    """The Upload API mock, with the connector pointed at it."""
    return mock_apis.upload


@pytest_asyncio.fixture()
async def upload_client(
    upload_api: UploadApiMock,
    monkeypatch,
) -> AsyncGenerator[UploadClient, None]:
    """Create a configured UploadClient.

    The WPAT user input is patched, and the Upload API health
    check is also patched to always return True.
    """
    # Mock the health endpoint
    monkeypatch.setattr(
        "ghga_connector.core.uploading.api_calls.is_service_healthy", lambda s: True
    )

    mock_work_package_client = AsyncMock()
    mock_work_package_client.get_upload_wot.return_value = "wot"
    mock_work_package_client.get_package_box_ids.return_value = (
        TEST_RDUB_ID,
        TEST_FUB_ID,
    )
    async with async_client(purpose="upload") as client:
        yield UploadClient(client=client, work_package_client=mock_work_package_client)


async def test_create_file_upload_success(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
):
    """Test that create_file_upload posts the correct body and returns the file ID."""
    decrypted_size = 20 * 1024**3
    encrypted_size = 20 * 1024**3 + 2000  # larger due to encryption padding & envelope

    file_id, storage_alias = await upload_client.create_file_upload(
        file_alias=FILE_ALIAS,
        decrypted_size=decrypted_size,
        encrypted_size=encrypted_size,
        part_size=100,
    )
    assert file_id == TEST_FILE_ID
    assert storage_alias == TEST_STORAGE_ALIAS1

    [request] = upload_api.requests
    assert request.url.path.endswith(f"/boxes/{TEST_FUB_ID}/uploads")
    assert json.loads(request.read()) == {
        "alias": FILE_ALIAS,
        "decrypted_size": decrypted_size,
        "encrypted_size": encrypted_size,
        "part_size": 100,
        "overwrite": False,
    }

    # Check that we get the right type of WOT
    upload_client._work_package_client.get_upload_wot.assert_called_with(  # type: ignore
        work_type="create",
        research_data_upload_box_id=TEST_RDUB_ID,
        file_id=None,
        alias=FILE_ALIAS,
    )


@pytest.mark.parametrize("overwrite", [True, False])
async def test_create_file_upload_sends_overwrite(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
    overwrite: bool,
):
    """Make sure create_file_upload forwards the overwrite flag in the request body."""
    decrypted_size = 2000
    encrypted_size = 2124

    file_id, _ = await upload_client.create_file_upload(
        file_alias=FILE_ALIAS,
        decrypted_size=decrypted_size,
        encrypted_size=encrypted_size,
        part_size=100,
        overwrite=overwrite,
    )
    assert file_id == TEST_FILE_ID
    [request] = upload_api.requests
    assert json.loads(request.read()) == {
        "alias": FILE_ALIAS,
        "decrypted_size": decrypted_size,
        "encrypted_size": encrypted_size,
        "part_size": 100,
        "overwrite": overwrite,
    }


async def test_get_box_uploads(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
):
    """Test that get_box_uploads requests a view WOT and parses the listing."""
    upload_api.on_get_box_uploads = respond(
        200,
        json={
            "items": [
                {
                    "id": str(TEST_FILE_ID),
                    "alias": FILE_ALIAS,
                    "decrypted_size": 2048,
                    "encrypted_size": 4096,
                    "state": "inbox",
                    # An unexpected extra field should be ignored, not cause a failure
                    "some_unmodeled_field": "ignored",
                }
            ],
            "total_count": 1,
        },
    )

    uploads = await upload_client.get_box_uploads()

    assert len(uploads) == 1
    assert uploads[0].file_id == TEST_FILE_ID
    assert uploads[0].alias == FILE_ALIAS
    assert uploads[0].decrypted_size == 2048
    assert uploads[0].state == "inbox"

    [request] = upload_api.requests
    assert request.url.path.endswith(f"/boxes/{TEST_FUB_ID}/uploads")
    assert request.url.params["skip"] == "0"
    assert request.url.params["limit"] == str(UPLOAD_LISTING_PAGE_SIZE)

    # Check that we request a "view" WOT for the box
    upload_client._work_package_client.get_upload_wot.assert_called_with(  # type: ignore
        work_type="view",
        research_data_upload_box_id=TEST_RDUB_ID,
        file_id=None,
        alias=None,
    )


async def test_get_box_uploads_pagination(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
):
    """Test that get_box_uploads fetches every page of a paginated listing."""
    total_count = UPLOAD_LISTING_PAGE_SIZE + 1

    def _item(index: int) -> dict[str, Any]:
        return {
            "id": str(uuid4()),
            "alias": f"file-{index}",
            "decrypted_size": 2048,
            "encrypted_size": 4096,
            "state": "inbox",
        }

    def paginate(request: httpx2.Request, **path_variables: Any) -> httpx2.Response:
        """Serve a full first page, then a second page with the remaining item."""
        skip = int(request.url.params["skip"])
        items = (
            [_item(index) for index in range(UPLOAD_LISTING_PAGE_SIZE)]
            if skip == 0
            else [_item(UPLOAD_LISTING_PAGE_SIZE)]
        )
        return httpx2.Response(200, json={"items": items, "total_count": total_count})

    upload_api.on_get_box_uploads = paginate

    uploads = await upload_client.get_box_uploads()
    assert len(uploads) == total_count
    assert {upload.alias for upload in uploads} == {
        f"file-{i}" for i in range(total_count)
    }

    # Both pages have to have been requested, with the full page size each time
    assert [request.url.params["skip"] for request in upload_api.requests] == [
        "0",
        str(UPLOAD_LISTING_PAGE_SIZE),
    ]
    assert all(
        request.url.params["limit"] == str(UPLOAD_LISTING_PAGE_SIZE)
        for request in upload_api.requests
    )


async def test_get_part_upload_url(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
):
    """Test that get_part_upload_url returns the presigned URL from the API."""
    upload_url = await upload_client.get_part_upload_url(
        file_id=TEST_FILE_ID, part_no=1
    )
    assert upload_url == UPLOAD_URL
    [request] = upload_api.requests
    assert request.url.path.endswith(
        f"/boxes/{TEST_FUB_ID}/uploads/{TEST_FILE_ID}/parts/1"
    )

    # Check that we get the right type of WOT
    upload_client._work_package_client.get_upload_wot.assert_called_with(  # type: ignore
        work_type="upload",
        research_data_upload_box_id=TEST_RDUB_ID,
        file_id=TEST_FILE_ID,
        alias=None,
    )


async def test_upload_file_part(
    upload_client: UploadClient,
    mock_apis: MockApis,  # noqa: F811
):
    """Test that upload_file_part PUTs the content to the presigned URL, announcing
    its length up front rather than sending it chunked.
    """
    uploaded: list[tuple[bytes, httpx2.Headers]] = []

    def upload_part(request: httpx2.Request) -> httpx2.Response:
        """Accept the part content at the presigned URL."""
        uploaded.append((request.read(), request.headers))
        return httpx2.Response(200)

    mock_apis.storage.on_upload_part = upload_part

    await upload_client.upload_file_part(
        file_id=TEST_FILE_ID, content=bytearray(b"abc123"), part_no=1, url=UPLOAD_URL
    )
    [(body, headers)] = uploaded
    assert body == b"abc123"
    assert headers["Content-Length"] == "6"
    assert "Transfer-Encoding" not in headers


S3_NO_SUCH_UPLOAD = (
    '<?xml version="1.0" encoding="UTF-8"?><Error><Code>NoSuchUpload</Code>'
    "<Message>The specified multipart upload does not exist.</Message></Error>"
)
S3_ACCESS_DENIED = (
    '<?xml version="1.0" encoding="UTF-8"?><Error><Code>AccessDenied</Code>'
    "<Message>Request has expired</Message></Error>"
)


@pytest.mark.parametrize(
    "status_code, body, error, text",
    [
        (
            404,
            S3_NO_SUCH_UPLOAD,
            exceptions.S3UploadMissingError,
            "The expected multipart upload wasn't found in S3",
        ),
        (
            403,
            S3_ACCESS_DENIED,
            exceptions.S3PartUploadError,
            "AccessDenied: Request has expired",
        ),
        (502, "Bad Gateway", exceptions.S3PartUploadError, "status code 502"),
    ],
)
async def test_upload_file_part_reads_s3_errors(
    upload_client: UploadClient,
    mock_apis: MockApis,  # noqa: F811
    status_code: int,
    body: str,
    error: type[Exception],
    text: str,
):
    """Test that a failed part upload reports S3's own error, read from its XML body,
    instead of reading it as an answer of the Upload API.
    """
    mock_apis.storage.on_upload_part = lambda request: httpx2.Response(
        status_code, text=body, headers={"Content-Type": "application/xml"}
    )

    with pytest.raises(error, match=text):
        await upload_client.upload_file_part(
            file_id=TEST_FILE_ID,
            content=bytearray(b"abc123"),
            part_no=1,
            url=UPLOAD_URL,
        )


async def test_part_body_chunks():
    """Test that a part body yields chunks of at most the chunk size, every time."""
    data = bytearray(range(256)) * 10
    body = PartBody(data, chunk_size=1000)

    for _ in range(2):
        chunks = [chunk async for chunk in body]
        assert [len(chunk) for chunk in chunks] == [1000, 1000, 560]
        assert b"".join(chunks) == data
    assert len(body) == len(data)


class _DropFirstAttempt(httpx2.AsyncBaseTransport):
    """Reads each request body chunk by chunk, losing the connection after the first
    chunk of the first attempt.
    """

    def __init__(self) -> None:
        self.received: list[bytes] = []
        self.content_lengths: list[str] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Fail the first attempt in the middle of its body, accept the others."""
        self.content_lengths.append(request.headers["Content-Length"])
        chunks = []
        async for chunk in request.stream:  # type: ignore[union-attr]
            chunks.append(chunk)
            if not self.received:
                self.received.append(b"".join(chunks))
                raise httpx2.WriteError("connection lost")
        self.received.append(b"".join(chunks))
        return httpx2.Response(200)


def _retrying_client(
    base: httpx2.AsyncBaseTransport, *, retries: int
) -> httpx2.AsyncClient:
    """A client that sends through the retry transport to `base`, without backoff."""
    config = TransportConfig(
        client_num_retries=retries, client_exponential_backoff_max=0
    )
    transport = CompositeTransportFactory.create_ratelimiting_retry_transport(
        config, make_base_transport=lambda proxy: base
    )
    return httpx2.AsyncClient(transport=transport)


async def test_retried_part_put_sends_whole_part():
    """Test that the retry transport sends the whole part again after a failure
    in the middle of the body.
    """
    data = bytes(range(256)) * 9000  # a little over 2 MiB, so three chunks
    base = _DropFirstAttempt()
    async with _retrying_client(base, retries=2) as client:
        response = await client.put(
            "https://s3.invalid/part",
            content=PartBody(data),
            headers={"Content-Length": str(len(data))},
        )

    assert response.status_code == 200
    assert len(base.received[0]) == PART_BODY_CHUNK_SIZE
    assert base.received[1] == data
    assert base.content_lengths == [str(len(data))] * 2


_OPEN_UPLOAD_LIMIT_ANSWER = {
    "exception_id": "tooManyOpenUploads",
    "description": "",
    "data": {},
}


def _count_answers(posts: list[httpx2.Request], answer: dict) -> httpx2.MockTransport:
    """A mock Upload API that answers every request with this 429 and counts them."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        posts.append(request)
        return httpx2.Response(429, json=answer)

    return httpx2.MockTransport(handler)


async def test_open_upload_limit_is_not_retried():
    """The Upload API's tooManyOpenUploads answer reaches the caller after one request,
    since only an upload that ends frees room.
    """
    posts: list[httpx2.Request] = []
    base = OpenUploadLimitTransport(_count_answers(posts, _OPEN_UPLOAD_LIMIT_ANSWER))
    async with _retrying_client(base, retries=3) as client:
        with pytest.raises(OpenUploadLimitReached):
            await client.post(f"{UPLOAD_URL}/boxes/{TEST_FUB_ID}/uploads", json={})

    assert len(posts) == 1


async def test_other_429_answers_are_retried_and_readable():
    """A 429 from a rate limit is still retried, and its body stays readable."""
    posts: list[httpx2.Request] = []
    retries = 3
    base = OpenUploadLimitTransport(_count_answers(posts, {"detail": "slow down"}))
    async with _retrying_client(base, retries=retries) as client:
        with pytest.raises(RetryError) as exc_info:
            await client.post(f"{UPLOAD_URL}/boxes/{TEST_FUB_ID}/uploads", json={})

    assert len(posts) == retries
    assert exc_info.value.last_attempt.result().json() == {"detail": "slow down"}


@pytest.mark.parametrize(
    "body", [{"text": "<html>Too Many Requests</html>"}, {"json": ["slow down"]}]
)
async def test_429_without_an_error_object_is_retried(body: dict[str, Any]):
    """A 429 whose body is no JSON object, such as a proxy's error page, is retried
    like any other 429 and stays readable.
    """
    posts: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        posts.append(request)
        return httpx2.Response(429, **body)

    retries = 3
    base = OpenUploadLimitTransport(httpx2.MockTransport(handler))
    async with _retrying_client(base, retries=retries) as client:
        with pytest.raises(RetryError) as exc_info:
            await client.post(f"{UPLOAD_URL}/boxes/{TEST_FUB_ID}/uploads", json={})

    assert len(posts) == retries
    last = exc_info.value.last_attempt.result()
    assert last.content == httpx2.Response(429, **body).content


async def test_upload_client_stops_the_open_upload_limit(monkeypatch):
    """The upload client sends a create refused for the open-upload limit only once."""
    posts: list[httpx2.Request] = []
    monkeypatch.setattr(
        "ghga_connector.core.client.default_base_transport_factory",
        lambda limits: lambda proxy: _count_answers(posts, _OPEN_UPLOAD_LIMIT_ANSWER),
    )
    async with async_client(purpose="upload") as client:
        with pytest.raises(OpenUploadLimitReached):
            await client.post(f"{UPLOAD_URL}/boxes/{TEST_FUB_ID}/uploads", json={})

    assert len(posts) == 1


async def test_create_file_upload_reports_the_open_upload_limit(
    upload_client: UploadClient, monkeypatch
):
    """A create refused for the open-upload limit raises TooManyOpenUploadsError."""
    monkeypatch.setattr(
        upload_client._client, "post", AsyncMock(side_effect=OpenUploadLimitReached())
    )
    with pytest.raises(exceptions.TooManyOpenUploadsError):
        await upload_client.create_file_upload(
            file_alias=FILE_ALIAS, decrypted_size=1, encrypted_size=153, part_size=8
        )


async def test_complete_file_upload(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
):
    """Test that complete_file_upload sends the correct checksums in the PATCH request."""
    await upload_client.complete_file_upload(
        file_id=TEST_FILE_ID, file_alias=FILE_ALIAS, **CHECKSUMS
    )

    [request] = upload_api.requests
    assert request.url.path.endswith(f"/boxes/{TEST_FUB_ID}/uploads/{TEST_FILE_ID}")
    assert json.loads(request.read()) == CHECKSUMS

    # Check that we get the right type of WOT
    upload_client._work_package_client.get_upload_wot.assert_called_with(  # type: ignore
        work_type="close",
        research_data_upload_box_id=TEST_RDUB_ID,
        file_id=TEST_FILE_ID,
        alias=None,
    )


async def test_delete_file(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
):
    """Test that delete_file sends a DELETE request and uses the correct work order token."""
    await upload_client.delete_file(file_id=TEST_FILE_ID, file_alias=FILE_ALIAS)

    [request] = upload_api.requests
    assert request.method == "DELETE"
    assert request.url.path.endswith(f"/boxes/{TEST_FUB_ID}/uploads/{TEST_FILE_ID}")

    # Check that we get the right type of WOT
    upload_client._work_package_client.get_upload_wot.assert_called_with(  # type: ignore
        work_type="delete",
        research_data_upload_box_id=TEST_RDUB_ID,
        file_id=TEST_FILE_ID,
        alias=None,
    )


async def test_delete_file_not_in_box(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
):
    """Test that a "fileUploadNotFound" 404 means the file is no longer in the box."""
    upload_api.on_delete_file = respond(
        404, json={"exception_id": "fileUploadNotFound"}
    )

    with pytest.raises(exceptions.FileNotInBoxError):
        await upload_client.delete_file(file_id=TEST_FILE_ID, file_alias=FILE_ALIAS)


@pytest.mark.parametrize(
    "endpoint, call",
    [
        (
            "on_create_file_upload",
            lambda client: client.create_file_upload(
                file_alias=FILE_ALIAS,
                decrypted_size=2000,
                encrypted_size=2124,
                part_size=100,
            ),
        ),
        ("on_get_box_uploads", lambda client: client.get_box_uploads()),
        (
            "on_get_part_upload_url",
            lambda client: client.get_part_upload_url(file_id=TEST_FILE_ID, part_no=1),
        ),
        (
            "on_complete_file_upload",
            lambda client: client.complete_file_upload(
                file_id=TEST_FILE_ID, file_alias=FILE_ALIAS, **CHECKSUMS
            ),
        ),
        (
            "on_delete_file",
            lambda client: client.delete_file(
                file_id=TEST_FILE_ID, file_alias=FILE_ALIAS
            ),
        ),
    ],
    ids=[
        "create_file_upload",
        "get_box_uploads",
        "get_part_upload_url",
        "complete_file_upload",
        "delete_file",
    ],
)
async def test_error_status_triggers_error_translation(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
    endpoint: str,
    call: Callable[[UploadClient], Awaitable[Any]],
):
    """Test that an unsuccessful status code triggers the error translation.

    Every Upload API endpoint funnels unsuccessful status codes through the same
    translation, so each of them is checked in turn.
    """
    setattr(upload_api, endpoint, respond(500))

    with pytest.raises(exceptions.UnexpectedError):
        await call(upload_client)


@pytest.mark.parametrize(
    "status_code, response_json, file_upload_box_id, file_alias, file_id, expected_error",
    [
        # 400 status code - noSuchStorage
        (
            400,
            {"exception_id": "noSuchStorage"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.S3StorageError,
        ),
        # 400 status code - checksumMismatch
        (
            400,
            {"exception_id": "checksumMismatch"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.ChecksumMismatchError,
        ),
        # 400 status code - invalidPartSize
        (
            400,
            {"exception_id": "invalidPartSize"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.InvalidPartSize,
        ),
        # 400 status code - uploadSizeMismatch
        (
            400,
            {"exception_id": "uploadSizeMismatch"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UploadSizeMismatchError,
        ),
        # 400 status code - no matching exception id
        (
            400,
            {"exception_id": "nosuchexceptionid"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UnexpectedError,
        ),
        # 401 status code
        (
            401,
            {"exception_id": "authorizationError"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.AuthorizationError,
        ),
        # 403 status code
        (
            403,
            {"exception_id": "authorizationError"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.AuthorizationError,
        ),
        # 404 status codes - boxNotFound
        (
            404,
            {"exception_id": "boxNotFound"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.InvalidBoxError,
        ),
        # 404 status codes - fileUploadNotFound, alias known -> alias-based error
        (
            404,
            {"exception_id": "fileUploadNotFound"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.FileNotInBoxError,
        ),
        # 404 status codes - s3UploadNotFound
        (
            404,
            {"exception_id": "s3UploadNotFound"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.S3UploadMissingError,
        ),
        # 404 status codes - no matching exception id
        (
            404,
            {"exception_id": "nosuchexceptionid"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UnexpectedError,
        ),
        # 409 status codes - boxStateError
        (
            409,
            {"exception_id": "boxStateError"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UploadBoxLockedError,
        ),
        # 409 status codes - fileUploadAlreadyExists
        (
            409,
            {"exception_id": "fileUploadAlreadyExists"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UploadAlreadyExistsError,
        ),
        # 409 status codes - orphanedMultipartUpload
        (
            409,
            {"exception_id": "orphanedMultipartUpload"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.OrphanedUploadError,
        ),
        # 409 status codes - fileUploadStateError
        (
            409,
            {"exception_id": "fileUploadStateError"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.FileUploadStateError,
        ),
        # 507 status code - boxMaxSizeExceeded
        (
            507,
            {"exception_id": "boxMaxSizeExceeded"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UploadBoxSizeExceededError,
        ),
        # 429 status code - any other answer, e.g. a rate limit
        (
            429,
            {"detail": "slow down"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.TooManyRequestsError,
        ),
        # 503 status code - boxStatsUnavailable
        (
            503,
            {"exception_id": "boxStatsUnavailable"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.BoxStatsUnavailableError,
        ),
        # 503 status code - no matching exception id
        (
            503,
            {"exception_id": "nosuchexceptionid"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UnexpectedError,
        ),
        # 507 status code - no matching exception id
        (
            507,
            {"exception_id": "nosuchexceptionid"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UnexpectedError,
        ),
        # 400 status codes - no matching exception id
        (
            400,
            {"exception_id": "nosuchexceptionid"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UnexpectedError,
        ),
        # Unexpected status code
        (
            500,
            {"exception_id": "internalServerError"},
            TEST_FUB_ID,
            FILE_ALIAS,
            TEST_FILE_ID,
            exceptions.UnexpectedError,
        ),
        # Test with None values for optional parameters - 404 boxNotFound
        (
            404,
            {"exception_id": "boxNotFound"},
            None,
            None,
            None,
            exceptions.InvalidBoxError,
        ),
        # Test with None values for optional parameters - 409 boxStateError
        (
            409,
            {"exception_id": "boxStateError"},
            None,
            None,
            None,
            exceptions.UploadBoxLockedError,
        ),
        # Test with partial None values - file_alias None, others present
        (
            404,
            {"exception_id": "fileUploadNotFound"},
            TEST_FUB_ID,
            None,
            TEST_FILE_ID,
            exceptions.InvalidFileUploadError,
        ),
        # Test with partial None values - file_id None, others present
        (
            409,
            {"exception_id": "orphanedMultipartUpload"},
            TEST_FUB_ID,
            FILE_ALIAS,
            None,
            exceptions.OrphanedUploadError,
        ),
    ],
)
async def test_handle_bad_status_codes(
    upload_client: UploadClient,
    status_code: int,
    response_json: dict[str, Any],
    file_upload_box_id: UUID4 | None,
    file_alias: str | None,
    file_id: UUID4 | None,
    expected_error: type[Exception],
):
    """Make sure _handle_bad_status_codes translates HTTP errors to the correct exception types."""
    response = httpx2.Response(status_code=status_code, json=response_json)
    with pytest.raises(expected_error):
        upload_client._handle_bad_status_codes(
            status_code=status_code,
            response=response,
            file_upload_box_id=file_upload_box_id,
            file_alias=file_alias,
            file_id=file_id,
        )


class _UnreadBody(httpx2.AsyncByteStream):
    """A body nobody has read, as the retry transport leaves it when its read fails."""

    async def __aiter__(self):
        yield b"never read"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"json": {"exception_id": "boxLocked"}}, "boxLocked"),
        ({"text": INGRESS_503_PAGE, "headers": {"content-type": "text/html"}}, None),
        ({"json": ["not", "an", "object"]}, None),
        ({"stream": _UnreadBody()}, None),
    ],
    ids=["exception_id", "html_page", "json_list", "unread"],
)
async def test_exception_id_of(body: dict[str, Any], expected: str | None):
    """The exception ID is read from a JSON object, and is None for any other body."""
    assert exception_id_of(httpx2.Response(status_code=409, **body)) == expected


@pytest.mark.parametrize("status_code", [400, 404, 409, 503, 507])
async def test_handle_bad_status_codes_without_an_exception_id(
    upload_client: UploadClient, status_code: int
):
    """A proxy's error page, which has no exception ID, gets the default error."""
    response = httpx2.Response(
        status_code=status_code,
        text=INGRESS_503_PAGE,
        headers={"content-type": "text/html"},
    )
    with pytest.raises(exceptions.UnexpectedError, match=f"status code {status_code}"):
        upload_client._handle_bad_status_codes(
            status_code=status_code, response=response
        )


async def test_handle_bad_status_codes_with_an_unread_body(
    upload_client: UploadClient,
):
    """A body that could not be read still gets the error of its status code."""
    response = httpx2.Response(status_code=429, stream=_UnreadBody())
    with pytest.raises(exceptions.TooManyRequestsError):
        upload_client._handle_bad_status_codes(status_code=429, response=response)


def make_retry_error(exception: Exception) -> RetryError:
    """Wrap an exception inside a tenacity RetryError via a mock last_attempt."""
    mock_attempt = MagicMock()
    mock_attempt.exception.return_value = exception
    return RetryError(last_attempt=mock_attempt)


@pytest.mark.parametrize(
    "request_error, expected_error",
    [
        (httpx2.ConnectError("connection refused"), exceptions.ConnectionFailedError),
        (httpx2.ConnectTimeout("timed out"), exceptions.ConnectionFailedError),
        (httpx2.ReadTimeout("read timeout"), exceptions.RequestFailedError),
        (
            httpx2.RemoteProtocolError(
                "Server disconnected without sending a response."
            ),
            exceptions.RequestFailedError,
        ),
    ],
    ids=["connect_error", "connect_timeout", "read_timeout", "remote_protocol_error"],
)
@pytest.mark.parametrize("wrapped", [True, False], ids=["via_retry_error", "direct"])
async def test_handle_request_error_translates_transport_errors(
    request_error: httpx2.RequestError, expected_error: type[Exception], wrapped: bool
):
    """Transport failures are translated whether or not tenacity wrapped them.

    The retry transport reraises the original exception when the final attempt errored,
    so both the bare error and the RetryError-wrapped form reach the call sites.
    """
    exc = make_retry_error(request_error) if wrapped else request_error
    with pytest.raises(expected_error):
        exceptions.handle_request_error(exc, url="http://example.com")


async def test_handle_request_error_returns_exhausted_response():
    """A RetryError carrying a final response hands that response back to the caller."""
    response = httpx2.Response(status_code=503)
    attempt = MagicMock()
    attempt.exception.return_value = None
    attempt.result.return_value = response

    assert (
        exceptions.handle_request_error(
            RetryError(last_attempt=attempt), url="http://example.com"
        )
        is response
    )


async def test_handle_request_error_reports_the_reason():
    """The underlying transport message survives into the user-facing error."""
    with pytest.raises(exceptions.RequestFailedError, match="Server disconnected"):
        exceptions.handle_request_error(
            httpx2.RemoteProtocolError(
                "Server disconnected without sending a response."
            ),
            url="http://example.com",
        )


async def test_get_part_upload_url_first_403_triggers_cache_bust_and_second_403_raises(
    upload_client: UploadClient,
    upload_api: UploadApiMock,
):
    """Make sure a 403 on the first attempt triggers a bust_cache retry, and a 403 on that retry raises AuthorizationError."""
    # Return 403 on both attempts (first call and the bust_cache retry)
    upload_api.on_get_part_upload_url = respond(
        403, json={"exception_id": "authorizationError"}
    )

    # Replace the AsyncMock auto-attribute with a plain MagicMock so calling
    # cache_invalidate() doesn't create an unawaited coroutine warning.
    cache_invalidate_mock = MagicMock()
    upload_client._work_package_client.get_upload_wot.cache_invalidate = (
        cache_invalidate_mock
    )

    with pytest.raises(exceptions.AuthorizationError):
        await upload_client.get_part_upload_url(file_id=TEST_FILE_ID, part_no=1)

    # Both the first attempt and the bust_cache retry have to have reached the API
    assert len(upload_api.requests) == 2

    # The cache should have been invalidated exactly once (on the bust_cache=True retry)
    cache_invalidate_mock.assert_called_once()
