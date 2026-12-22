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

"""Tests for API Calls"""

import json
from functools import partial
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghga_connector import exceptions
from ghga_connector.config import (
    Config,
    get_crypt4gh_public_key,
    get_download_api_url,
    get_upload_api_url,
    get_work_package_api_url,
    set_runtime_config,
)
from ghga_connector.core import async_client
from ghga_service_commons.http.mock_api import respond
from ghga_service_commons.utils.response_signatures import sign_body
from tests.fixtures import set_runtime_test_config  # noqa: F401
from tests.fixtures.config import (
    TEST_WKVS_PUBLIC_KEY,
    TEST_WKVS_SIGNING_KEY,
    get_test_config,
)
from tests.fixtures.mock_api.apis import (
    WKVS_VALUES,
    MockApis,
    mock_apis,  # noqa: F401
    signed_values,
)
from tests.fixtures.utils import TEST_STORAGE_ALIAS1

pytestmark = [pytest.mark.asyncio]


@pytest.fixture(scope="function", autouse=True)
def apply_test_config():
    """Apply default test config"""
    with patch("ghga_connector.config.CONFIG", get_test_config()):
        yield


async def test_set_runtime_config(mock_apis: MockApis):  # noqa: F811
    """Test set_runtime_config and related code"""
    # Make a list of the ctx var retrieval functions
    ctx_var_getter_fns = [
        get_download_api_url,
        partial(get_crypt4gh_public_key, TEST_STORAGE_ALIAS1),
        get_upload_api_url,
        get_work_package_api_url,
    ]
    async with async_client(purpose="download") as client:
        # Verify that all the context vars are empty before calling config setup
        for func in ctx_var_getter_fns:
            with pytest.raises(ValueError):
                _ = func()  # type: ignore[operator]

        # Set up runtime config
        async with set_runtime_config(client):
            # verify values are now set (from mock api)
            for func in ctx_var_getter_fns:
                value = func()  # type: ignore[operator]
                assert isinstance(value, str)
                assert len(value) > 0


async def test_upload_concurrency_defaults():
    """By default 4 files upload at once and share 10 parts in flight."""
    defaults = type(get_test_config()).model_fields
    assert defaults["max_concurrent_files"].default == 4
    assert defaults["max_concurrent_uploads"].default == 10


async def load_runtime_config() -> None:
    """Fetch the well-known values the way every command does."""
    async with async_client(purpose="download") as client:
        async with set_runtime_config(client):
            pass


async def test_values_signed_with_other_key(mock_apis: MockApis):  # noqa: F811
    """Values signed with a key the Connector doesn't trust ask the user to update."""
    # Sign the values with a key other than the trusted one
    other_key = Ed25519PrivateKey.generate()
    mock_apis.wkvs.on_get_values = signed_values(WKVS_VALUES, signing_key=other_key)

    # Loading the values fails with the error that asks for an update
    with pytest.raises(exceptions.WellKnownValuesKeyUnknownError, match="latest"):
        await load_runtime_config()


async def test_changed_values(mock_apis: MockApis):  # noqa: F811
    """Values changed after signing are untrusted."""
    # Sign the values, then serve a changed body with the original signature
    signed_body = json.dumps(WKVS_VALUES).encode()
    headers = sign_body(body=signed_body, private_key=TEST_WKVS_SIGNING_KEY)
    changed_values = {**WKVS_VALUES, "ucs_api_url": "https://attacker.example"}
    mock_apis.wkvs.on_get_values = respond(
        200, content=json.dumps(changed_values).encode(), headers=headers
    )

    # Loading the values fails on the signature
    with pytest.raises(
        exceptions.WellKnownValuesUntrustedError, match="doesn't verify"
    ):
        await load_runtime_config()


async def test_unsigned_values(mock_apis: MockApis):  # noqa: F811
    """Values without a signature, as from an older WKVS, are untrusted."""
    # Serve the values without the signature headers
    mock_apis.wkvs.on_get_values = respond(200, json=WKVS_VALUES)

    # Loading the values fails on the missing header
    with pytest.raises(exceptions.WellKnownValuesUntrustedError, match="lacks"):
        await load_runtime_config()


@pytest.mark.parametrize(
    "custom_key", [True, False], ids=["custom_key", "built_in_key"]
)
async def test_custom_key_warning(
    custom_key: bool,
    mock_apis: MockApis,  # noqa: F811
    monkeypatch,
    capsys,
):
    """A key other than the built-in one prints a warning; the built-in one doesn't."""
    # Make the test key the built-in key, unless the case is about a custom key
    if not custom_key:
        monkeypatch.setattr(
            "ghga_connector.config.WKVS_PUBLIC_KEY", TEST_WKVS_PUBLIC_KEY
        )

    # Load the values, which verify in both cases
    await load_runtime_config()

    # The warning appears only for the custom key
    assert ("wkvs_public_key" in capsys.readouterr().err) == custom_key


async def test_invalid_wkvs_public_key():
    """The config rejects a public key that is not a base64 raw Ed25519 key."""
    with pytest.raises(ValueError, match="wkvs_public_key"):
        Config(wkvs_public_key="not a key")
