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

"""Unit tests for the secrets client."""

import logging
from collections.abc import AsyncGenerator

import httpx2
import pytest
import pytest_asyncio
from pydantic import HttpUrl, SecretBytes

from fis.adapters.outbound.http import HttpClientConfig, get_configured_httpx_client
from fis.adapters.outbound.secrets import SecretsClient, SecretsClientConfig
from ghga_service_commons.http.mock_api import ResponseHandler, fail_to_connect, respond
from tests_fis.fixtures.ekss_api import EkssApiMock

pytestmark = pytest.mark.asyncio

BASE_URL = "http://ekss.test"
SECRET_ID = "test-secret-id-12345"
SECRET_BYTES = SecretBytes(b"encrypted-secret-data")
HTTP_CONFIG = HttpClientConfig(client_num_retries=0)
SECRETS_CONFIG = SecretsClientConfig(ekss_api_url=HttpUrl(BASE_URL))


def bad_json(status_code: int) -> ResponseHandler:
    """Make a handler answering with a body that is not valid JSON."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status_code=status_code, content=b"not valid json")

    return handler


@pytest.fixture
def ekss() -> EkssApiMock:
    """Provide the mocked EKSS API the secrets client talks to."""
    return EkssApiMock(config=SECRETS_CONFIG)


@pytest_asyncio.fixture
async def client(ekss: EkssApiMock) -> AsyncGenerator[SecretsClient]:
    """Construct a SecretsClient backed by the configured httpx2 client."""
    async with get_configured_httpx_client(
        config=HTTP_CONFIG, make_base_transport=lambda _: ekss.as_transport()
    ) as httpx_client:
        yield SecretsClient(config=SECRETS_CONFIG, httpx_client=httpx_client)


async def test_happy_deposition(ekss: EkssApiMock, client: SecretsClient):
    """Test that a secret is sent to the right URL and that a str is returned"""
    ekss.on_deposit_secret = respond(201, json={"secret_id": SECRET_ID})

    result = await client.deposit_secret(secret=SECRET_BYTES)

    assert result == SECRET_ID
    assert len(ekss.requests) == 1
    request = ekss.requests[0]
    assert request.method == "POST"
    assert str(request.url) == f"{BASE_URL}/secrets"


async def test_deposition_errors(ekss: EkssApiMock, client: SecretsClient):
    """Test the various error handling when depositing secrets"""
    # Non-201 status code should raise SecretsApiError
    ekss.on_deposit_secret = respond(500)

    with pytest.raises(SecretsClient.SecretsApiError):
        await client.deposit_secret(secret=SECRET_BYTES)

    # Network-level error should also raise SecretsApiError
    ekss.on_deposit_secret = fail_to_connect("Connection refused")

    with pytest.raises(SecretsClient.SecretsApiError):
        await client.deposit_secret(secret=SECRET_BYTES)

    # Invalid JSON response body should raise SecretsApiError
    ekss.on_deposit_secret = bad_json(201)

    with pytest.raises(SecretsClient.SecretsApiError):
        await client.deposit_secret(secret=SECRET_BYTES)


@pytest.mark.parametrize(
    "status_code, exception_id",
    [(403, "decryptionError"), (422, "decodingError")],
)
async def test_deposition_rejected(
    ekss: EkssApiMock,
    client: SecretsClient,
    caplog: pytest.LogCaptureFixture,
    status_code: int,
    exception_id: str,
):
    """Test that an unusable secret raises SecretRejectedError and logs only the
    exception ID
    """
    description = "Free text from EKSS"
    ekss.on_deposit_secret = respond(
        status_code,
        json={"exception_id": exception_id, "description": description, "data": {}},
    )

    with (
        caplog.at_level(logging.ERROR, logger="fis.adapters.outbound.secrets"),
        pytest.raises(SecretsClient.SecretRejectedError) as exc_info,
    ):
        await client.deposit_secret(secret=SECRET_BYTES)

    assert exc_info.value.exception_id == exception_id
    assert exception_id in caplog.text
    assert description not in caplog.text


@pytest.mark.parametrize(
    "status_code, body",
    [
        (401, None),
        (404, {"detail": "Not Found"}),
        (422, {"detail": [{"msg": "String should have at least 10 characters"}]}),
        (403, {"exception_id": "secretInsertionError"}),
        (403, {"exception_id": {"nested": "decryptionError"}}),
        (403, ["decryptionError"]),
    ],
    ids=["no_body", "not_found", "validation", "other_id", "id_not_str", "list"],
)
async def test_deposition_other_client_errors(
    ekss: EkssApiMock, client: SecretsClient, status_code: int, body: object
):
    """Test that any other 4xx raises a plain SecretsApiError"""
    ekss.on_deposit_secret = respond(status_code, json=body)

    with pytest.raises(SecretsClient.SecretsApiError) as exc_info:
        await client.deposit_secret(secret=SECRET_BYTES)

    assert not isinstance(exc_info.value, SecretsClient.SecretRejectedError)


async def test_deposition_rejected_bad_json(ekss: EkssApiMock, client: SecretsClient):
    """Test that a 4xx without a JSON body raises a plain SecretsApiError"""
    ekss.on_deposit_secret = bad_json(403)

    with pytest.raises(SecretsClient.SecretsApiError) as exc_info:
        await client.deposit_secret(secret=SECRET_BYTES)

    assert not isinstance(exc_info.value, SecretsClient.SecretRejectedError)


async def test_happy_deletion(ekss: EkssApiMock, client: SecretsClient):
    """Test that a secret ID is sent to the right URL/HTTP method"""
    # 204 No Content is the normal success response
    ekss.on_delete_secret = respond(204)

    await client.delete_secret(secret_id=SECRET_ID)

    assert len(ekss.requests) == 1
    request = ekss.requests[0]
    assert request.method == "DELETE"
    assert str(request.url) == f"{BASE_URL}/secrets/{SECRET_ID}"

    # 404 should also be treated as success (already gone)
    ekss.on_delete_secret = respond(404)

    await client.delete_secret(secret_id=SECRET_ID)  # should not raise


async def test_deletion_errors(ekss: EkssApiMock, client: SecretsClient):
    """Test the various error handling when deleting secrets"""
    # Non-204/404 status code should raise SecretsApiError
    ekss.on_delete_secret = respond(500)

    with pytest.raises(SecretsClient.SecretsApiError):
        await client.delete_secret(secret_id=SECRET_ID)

    # Network-level error should also raise SecretsApiError
    ekss.on_delete_secret = fail_to_connect("Connection refused")

    with pytest.raises(SecretsClient.SecretsApiError):
        await client.delete_secret(secret_id=SECRET_ID)
