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

"""Unit tests for the API"""

import logging
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from jwcrypto.jwk import JWK
from pydantic import UUID4

from fis.constants import (
    DHFS_USER_AGENT_PREFIX,
    GHGA,
    OLD_DHFS_USER_AGENT_PREFIX,
)
from fis.core import models
from fis.ports.inbound.interrogation import InterrogationHandlerPort
from fis.ports.outbound.secrets import SecretsClientPort
from ghga_service_commons.api.testing import AsyncTestClient
from ghga_service_commons.utils.jwt_helpers import sign_and_serialize_token
from hexkit.utils import now_utc_ms_prec
from tests_fis.fixtures.config import LEASE_DURATION
from tests_fis.fixtures.joint import JointRig
from tests_fis.fixtures.utils import create_file_under_interrogation

pytestmark = pytest.mark.asyncio()

HUB1 = "HUB1"
HUB2 = "HUB2"


class JWTTestFactory:
    """A small class that generates signed JWTs for testing based on configuration"""

    def __init__(self, data_hub_jwt_keys: dict[str, JWK]):
        """This class is for testing purposes only!"""
        self._storage_aliases = data_hub_jwt_keys

    def make_jwt(self, storage_alias: str) -> str:
        """Sign and serialize an auth token for the specified storage_alias"""
        claims: dict[str, str] = {"iss": GHGA, "aud": GHGA, "sub": storage_alias}
        assert storage_alias in self._storage_aliases, (
            f"Misuse of JWTTestFactory: {storage_alias} is not configured as a storage"
            + f"  alias. Options are: {','.join(self._storage_aliases)}"
        )
        return sign_and_serialize_token(
            claims=claims, key=self._storage_aliases[storage_alias], valid_seconds=60
        )

    def auth_header(self, storage_alias: str) -> dict[str, str]:
        """Create an auth header using the `make_jwt()` method"""
        return {"Authorization": f"Bearer {self.make_jwt(storage_alias)}"}


@pytest.fixture()
def jwt_factory(data_hub_jwks):
    """Returns a configured JWTTestFactory"""
    return JWTTestFactory(data_hub_jwks)


ROUTES_LOGGER = "fis.adapters.inbound.fastapi_.routes"
TEST_USER_AGENT = f"{DHFS_USER_AGENT_PREFIX}/2.0.0"
WRONG_USER_AGENT = f"{DHFS_USER_AGENT_PREFIX}/1.0.4"


async def test_health(rest_client: AsyncTestClient, caplog: pytest.LogCaptureFixture):
    """Test the GET /health endpoint"""
    url = "/health"
    response = await rest_client.get(url)
    assert response.status_code == 200

    # No User-Agent header → logged as unknown client, no storage alias
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        response = await rest_client.get(
            url, headers={"User-Agent": "Boto3/1.2.3 Python/3.12"}
        )
        assert response.status_code == 200
    assert "Boto3/1.2.3 Python/3.12" in caplog.text
    assert "health endpoint" in caplog.text
    assert "originating from" not in caplog.text
    caplog.clear()

    # With User-Agent header → client name and version logged, still no storage alias
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        response = await rest_client.get(url, headers={"User-Agent": TEST_USER_AGENT})
        assert response.status_code == 200
    assert DHFS_USER_AGENT_PREFIX in caplog.text
    assert "2.0.0" in caplog.text
    assert "health endpoint" in caplog.text
    assert "originating from" not in caplog.text

    # Non-DHFS client in proper Name/version format is not version-filtered
    response = await rest_client.get(
        url, headers={"User-Agent": "SomeOtherClient/1.0.4"}
    )
    assert response.status_code == 200

    # DHFS with an unparsable version string is rejected
    response = await rest_client.get(
        url, headers={"User-Agent": f"{DHFS_USER_AGENT_PREFIX}/not-a-version"}
    )
    assert response.status_code == 426

    # With unaccepted DHFS version, 426
    response = await rest_client.get(url, headers={"User-Agent": WRONG_USER_AGENT})
    assert response.status_code == 426

    # DHFS pre-v2 User Agent string should get rejected
    prev2_header = {"User-Agent": f"{OLD_DHFS_USER_AGENT_PREFIX}/1.0.4"}
    response = await rest_client.get(url, headers=prev2_header)
    assert response.status_code == 426


async def test_list_uploads(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Test the GET /storages/{storage_alias}/uploads endpoint"""
    url = f"/storages/{HUB1}/uploads"

    # Assert no auth returns a 401
    response = await rest_client.get(url)
    assert response.status_code == 401

    # Assert improper auth returns a 403
    wrong_hub_headers = jwt_factory.auth_header(HUB2)
    response = await rest_client.get(url, headers=wrong_hub_headers)
    assert response.status_code == 403

    # Verify wrong DHFS version but right auth header returns 426
    right_auth_headers = jwt_factory.auth_header(HUB1)
    right_auth_headers["user-agent"] = WRONG_USER_AGENT
    response = await rest_client.get(url, headers=right_auth_headers)
    assert response.status_code == 426

    # Verify that right auth header and right DHFS version result in success
    correct_headers = right_auth_headers
    correct_headers["user-agent"] = TEST_USER_AGENT
    response = await rest_client.get(url, headers=correct_headers)
    assert response.status_code == 200
    assert response.json() == []

    # Verify response when files exist
    files = [create_file_under_interrogation(HUB1) for _ in range(5)]
    files_expected = [models.BaseFileInformation(**file.model_dump()) for file in files]
    for file in files:
        await rig.file_dao.insert(file)

    response = await rest_client.get(url, headers=correct_headers)
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    files_received = [models.BaseFileInformation(**item) for item in data]
    files_received_sorted = sorted(files_received, key=lambda f: f.id)
    files_expected_sorted = sorted(files_expected, key=lambda f: f.id)
    for a, b in zip(files_received_sorted, files_expected_sorted, strict=True):
        assert a.model_dump() == b.model_dump()

    # Verify user agent logging includes client name and storage alias
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        await rest_client.get(
            url,
            headers={**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT},
        )
    assert DHFS_USER_AGENT_PREFIX in caplog.text
    assert "2.0.0" in caplog.text
    assert HUB1 in caplog.text


async def test_validate_version(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Test the GET /storages/{storage_alias}/validate-version endpoint"""
    url = f"/storages/{HUB1}/validate-version"
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    # Assert no auth returns a 401
    response = await rest_client.get(url, headers={"User-Agent": TEST_USER_AGENT})
    assert response.status_code == 401

    # Assert improper auth returns a 403, even with an accepted DHFS version
    wrong_hub_headers = {**jwt_factory.auth_header(HUB2), "User-Agent": TEST_USER_AGENT}
    response = await rest_client.get(url, headers=wrong_hub_headers)
    assert response.status_code == 403

    # Verify wrong DHFS version but right auth header returns 426
    right_auth_headers = {
        **jwt_factory.auth_header(HUB1),
        "User-Agent": WRONG_USER_AGENT,
    }
    response = await rest_client.get(url, headers=right_auth_headers)
    assert response.status_code == 426

    # Verify that right auth header and right DHFS version result in an empty 204
    correct_headers = {**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT}
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        response = await rest_client.get(url, headers=correct_headers)
    assert response.status_code == 204
    assert not response.content
    assert "validate_version endpoint" in caplog.text
    assert HUB1 in caplog.text

    # Verify that the file is untouched
    assert (await rig.file_dao.get_by_id(file.id)).model_dump() == file.model_dump()


async def test_claim_upload(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Test the POST /rpc/storages/{storage_alias}/uploads/claim endpoint"""
    url = f"/rpc/storages/{HUB1}/uploads/claim"
    claimant_id = uuid4()
    body = {"claimant_id": str(claimant_id)}

    # Assert no auth returns a 401
    response = await rest_client.post(
        url, json=body, headers={"User-Agent": TEST_USER_AGENT}
    )
    assert response.status_code == 401

    # Assert improper auth returns a 403
    wrong_hub_headers = {**jwt_factory.auth_header(HUB2), "User-Agent": TEST_USER_AGENT}
    response = await rest_client.post(url, json=body, headers=wrong_hub_headers)
    assert response.status_code == 403

    # Verify wrong DHFS version but right auth header returns 426
    right_auth_headers = {
        **jwt_factory.auth_header(HUB1),
        "User-Agent": WRONG_USER_AGENT,
    }
    response = await rest_client.post(url, json=body, headers=right_auth_headers)
    assert response.status_code == 426

    # Verify that a body without a valid claimant ID returns a 422
    correct_headers = {**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT}
    for bad_body in [None, {}, {"claimant_id": "not-a-uuid"}]:
        response = await rest_client.post(url, json=bad_body, headers=correct_headers)
        assert response.status_code == 422

    # Verify that a claim with no waiting file returns an empty 204
    response = await rest_client.post(url, json=body, headers=correct_headers)
    assert response.status_code == 204
    assert not response.content

    # Verify that a claim serves the waiting file and leases it to the caller
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        response = await rest_client.post(url, json=body, headers=correct_headers)
    assert response.status_code == 200
    claimed_file = models.ClaimedFile(**response.json())
    expected_file = models.BaseFileInformation(**file.model_dump())
    assert models.BaseFileInformation(**claimed_file.model_dump()) == expected_file
    assert (await rig.file_dao.get_by_id(file.id)).leased_by == claimant_id

    # Verify that the response carries the object ID that the ledger recorded
    object_id = claimed_file.reencrypted_object_id
    assert (await rig.object_ledger_dao.get_by_id(object_id)).file_id == file.id
    assert "claim_upload endpoint" in caplog.text
    assert HUB1 in caplog.text

    # Verify that the leased file isn't served again
    response = await rest_client.post(url, json=body, headers=correct_headers)
    assert response.status_code == 204


@pytest.mark.parametrize(
    "error, status_code",
    [
        (InterrogationHandlerPort.FileClaimError(storage_alias=HUB1), 503),
        (RuntimeError("Unexpected"), 500),
    ],
    ids=["claim_error", "unexpected_error"],
)
async def test_claim_upload_errors(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status_code: int,
):
    """Test that the claim endpoint returns 503 when the claim keeps losing races,
    and 500 for any other error.
    """
    monkeypatch.setattr(
        rig.interrogation_handler, "claim_file", AsyncMock(side_effect=error)
    )
    response = await rest_client.post(
        f"/rpc/storages/{HUB1}/uploads/claim",
        json={"claimant_id": str(uuid4())},
        headers={**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT},
    )
    assert response.status_code == status_code


def make_leased_file(
    storage_alias: str, *, claimant_id: UUID4
) -> models.FileUnderInterrogation:
    """Make a file leased to the claimant, as a first claim of it would"""
    file = create_file_under_interrogation(storage_alias)
    claim_time = now_utc_ms_prec()
    file.leased_until = claim_time + LEASE_DURATION
    file.leased_by = claimant_id
    file.claimed_at = claim_time
    file.times_claimed = 1
    return file


@pytest.mark.parametrize("action", ["renew", "release"])
async def test_lease_endpoint_checks(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    action: str,
):
    """Test that the renew and release endpoints check the token, the DHFS version,
    the claimant ID and the file ID, and leave the file alone when a check fails.
    """
    # Lease a file of HUB1 to the caller
    claimant_id = uuid4()
    file = make_leased_file(HUB1, claimant_id=claimant_id)
    await rig.file_dao.insert(file)
    url = f"/rpc/storages/{HUB1}/uploads/{file.id}/{action}"
    body = {"claimant_id": str(claimant_id)}

    # Assert no auth returns a 401
    response = await rest_client.post(
        url, json=body, headers={"User-Agent": TEST_USER_AGENT}
    )
    assert response.status_code == 401

    # Assert improper auth returns a 403
    wrong_hub_headers = {**jwt_factory.auth_header(HUB2), "User-Agent": TEST_USER_AGENT}
    response = await rest_client.post(url, json=body, headers=wrong_hub_headers)
    assert response.status_code == 403

    # Verify wrong DHFS version but right auth header returns 426
    right_auth_headers = {
        **jwt_factory.auth_header(HUB1),
        "User-Agent": WRONG_USER_AGENT,
    }
    response = await rest_client.post(url, json=body, headers=right_auth_headers)
    assert response.status_code == 426

    # Verify that a body without a valid claimant ID returns a 422
    correct_headers = {**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT}
    for bad_body in [None, {}, {"claimant_id": "not-a-uuid"}]:
        response = await rest_client.post(url, json=bad_body, headers=correct_headers)
        assert response.status_code == 422

    # Verify that a file ID that isn't a UUID returns a 422
    response = await rest_client.post(
        f"/rpc/storages/{HUB1}/uploads/not-a-uuid/{action}",
        json=body,
        headers=correct_headers,
    )
    assert response.status_code == 422

    # None of the failed requests touched the file
    assert await rig.file_dao.get_by_id(file.id) == file


async def test_renew_lease(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Test the POST /rpc/storages/{storage_alias}/uploads/{file_id}/renew endpoint"""
    headers = {**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT}
    claimant_id = uuid4()
    body = {"claimant_id": str(claimant_id)}

    # Lease a file to the caller, with a lease that ran out a minute ago, so the
    #  renewal visibly moves it
    file = make_leased_file(HUB1, claimant_id=claimant_id)
    file.leased_until = now_utc_ms_prec() - timedelta(minutes=1)
    await rig.file_dao.insert(file)
    url = f"/rpc/storages/{HUB1}/uploads/{file.id}/renew"

    # Verify that the holder's renewal returns an empty 204 and extends the lease
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        response = await rest_client.post(url, json=body, headers=headers)
    assert response.status_code == 204
    assert not response.content
    renewed_file = await rig.file_dao.get_by_id(file.id)
    assert renewed_file.leased_until
    assert renewed_file.leased_until > now_utc_ms_prec()
    assert "renew_lease endpoint" in caplog.text
    assert HUB1 in caplog.text

    # Verify that anyone else gets a 409 that says why, and the lease stays
    response = await rest_client.post(
        url, json={"claimant_id": str(uuid4())}, headers=headers
    )
    assert response.status_code == 409
    assert "no longer holds the lease" in response.text
    assert await rig.file_dao.get_by_id(file.id) == renewed_file

    # Verify that an unknown file, or a file of another Data Hub, returns a 404
    other_hub_file = make_leased_file(HUB2, claimant_id=claimant_id)
    await rig.file_dao.insert(other_hub_file)
    for file_id in [uuid4(), other_hub_file.id]:
        response = await rest_client.post(
            f"/rpc/storages/{HUB1}/uploads/{file_id}/renew", json=body, headers=headers
        )
        assert response.status_code == 404
    assert await rig.file_dao.get_by_id(other_hub_file.id) == other_hub_file


async def test_release_file(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Test the POST /rpc/storages/{storage_alias}/uploads/{file_id}/release endpoint"""
    headers = {**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT}
    claimant_id = uuid4()
    body = {"claimant_id": str(claimant_id)}

    # Lease one file to the caller and another to a different claimant
    file = make_leased_file(HUB1, claimant_id=claimant_id)
    other_holder_file = make_leased_file(HUB1, claimant_id=uuid4())
    for leased_file in [file, other_holder_file]:
        await rig.file_dao.insert(leased_file)
    url = f"/rpc/storages/{HUB1}/uploads/{file.id}/release"

    # Verify that the holder's release returns an empty 204 and clears the holder
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        response = await rest_client.post(url, json=body, headers=headers)
    assert response.status_code == 204
    assert not response.content
    released_file = await rig.file_dao.get_by_id(file.id)
    assert released_file.leased_by is None
    assert "release_file endpoint" in caplog.text
    assert HUB1 in caplog.text

    # Verify that a retried release returns a 204 too, and changes nothing
    response = await rest_client.post(url, json=body, headers=headers)
    assert response.status_code == 204
    assert await rig.file_dao.get_by_id(file.id) == released_file

    # Verify that releasing someone else's file returns a 204, and changes nothing
    response = await rest_client.post(
        f"/rpc/storages/{HUB1}/uploads/{other_holder_file.id}/release",
        json=body,
        headers=headers,
    )
    assert response.status_code == 204
    assert await rig.file_dao.get_by_id(other_holder_file.id) == other_holder_file

    # Verify that an unknown file, or a file of another Data Hub, returns a 404
    other_hub_file = make_leased_file(HUB2, claimant_id=claimant_id)
    await rig.file_dao.insert(other_hub_file)
    for file_id in [uuid4(), other_hub_file.id]:
        response = await rest_client.post(
            f"/rpc/storages/{HUB1}/uploads/{file_id}/release",
            json=body,
            headers=headers,
        )
        assert response.status_code == 404
    assert await rig.file_dao.get_by_id(other_hub_file.id) == other_hub_file


async def test_endpoints_after_file_deletion(
    rest_client: AsyncTestClient, rig: JointRig, jwt_factory: JWTTestFactory
):
    """Test that a report, renewal or release for a file that UCS deleted after it
    was claimed gets a 404 and doesn't change the object ledger.
    """
    headers = {**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT}
    claimant_id = uuid4()
    body = {"claimant_id": str(claimant_id)}

    # Store a waiting file and claim it, which issues an object
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)
    claimed_file = await rig.interrogation_handler.claim_file(
        storage_alias=HUB1, claimant_id=claimant_id
    )
    assert claimed_file
    object_id = claimed_file.reencrypted_object_id

    # Delete the file as the deletion event from UCS would
    await rig.interrogation_handler.delete_file(file_id=file.id)
    ledger = [record async for record in rig.object_ledger_dao.find_all(filter_={})]
    assert ledger == [
        models.ObjectLedgerRecord(
            object_id=object_id,
            file_id=file.id,
            storage_alias=HUB1,
            file_upload_deleted=True,
        )
    ]

    # Submit a success report for the claimed object
    report = {
        "file_id": str(file.id),
        "storage_alias": HUB1,
        "bucket_id": "interrogation1",
        "object_id": str(object_id),
        "interrogated_at": now_utc_ms_prec().isoformat(),
        "passed": True,
        "secret": "c2VjcmV0X2RhdGFfaGVyZQ==",
        "encrypted_parts_md5": ["abc123"],
        "encrypted_parts_sha256": ["sha256_1"],
        "encrypted_size": 1234,
    }
    response = await rest_client.post(
        f"/storages/{HUB1}/interrogation-reports", json=report, headers=headers
    )
    assert response.status_code == 404

    # Renew and release the lease
    for action in ["renew", "release"]:
        response = await rest_client.post(
            f"/rpc/storages/{HUB1}/uploads/{file.id}/{action}",
            json=body,
            headers=headers,
        )
        assert response.status_code == 404

    # The secret wasn't deposited, and the ledger didn't change
    rig.secrets_client.deposit_secret.assert_not_called()
    assert [
        record async for record in rig.object_ledger_dao.find_all(filter_={})
    ] == ledger


@pytest.mark.parametrize(
    "action, handler_method",
    [("renew", "renew_lease"), ("release", "release_file")],
)
@pytest.mark.parametrize(
    "error, status_code",
    [
        (InterrogationHandlerPort.FileUpdateError(file_id=uuid4()), 503),
        (RuntimeError("Unexpected"), 500),
    ],
    ids=["update_error", "unexpected_error"],
)
async def test_lease_endpoint_errors(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    handler_method: str,
    error: Exception,
    status_code: int,
):
    """Test that the renew and release endpoints return 503 when the write keeps
    losing races, and 500 for any other error.
    """
    # Make the core raise the error
    monkeypatch.setattr(
        rig.interrogation_handler, handler_method, AsyncMock(side_effect=error)
    )

    response = await rest_client.post(
        f"/rpc/storages/{HUB1}/uploads/{uuid4()}/{action}",
        json={"claimant_id": str(uuid4())},
        headers={**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT},
    )
    assert response.status_code == status_code


async def test_get_removable_files(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Test the POST /storages/{storage_alias}/uploads/can_remove endpoint"""
    url = f"/storages/{HUB1}/uploads/can_remove"

    # Store an archived file and an interrogated one, each with a recorded object
    file_removable = create_file_under_interrogation(HUB1)
    file_removable.state = "archived"
    file_not_removable = create_file_under_interrogation(HUB1)
    file_not_removable.state = "interrogated"
    object_ids_by_file = {}
    for file in (file_removable, file_not_removable):
        await rig.file_dao.insert(file)
        record = models.ObjectLedgerRecord(
            object_id=uuid4(), file_id=file.id, storage_alias=HUB1
        )
        await rig.object_ledger_dao.insert(record)
        object_ids_by_file[file.id] = record.object_id

    # Ask about both objects and one FIS has no record of
    file_ids = [
        object_ids_by_file[file_removable.id],
        object_ids_by_file[file_not_removable.id],
        uuid4(),
    ]

    # Assert no auth returns a 401
    response = await rest_client.post(url, json=[str(id) for id in file_ids])
    assert response.status_code == 401

    # Assert improper auth returns a 403
    wrong_hub_headers = jwt_factory.auth_header(HUB2)
    response = await rest_client.post(
        url, json=[str(id) for id in file_ids], headers=wrong_hub_headers
    )
    assert response.status_code == 403

    # Verify wrong DHFS version but right auth header returns 426
    right_auth_headers = jwt_factory.auth_header(HUB1)
    right_auth_headers["user-agent"] = WRONG_USER_AGENT
    response = await rest_client.post(
        url, json=[str(id) for id in file_ids], headers=right_auth_headers
    )
    assert response.status_code == 426

    # Verify that this works with correct auth and correct DHFS version
    correct_headers = jwt_factory.auth_header(HUB1)
    correct_headers["user-agent"] = TEST_USER_AGENT
    response = await rest_client.post(
        url, json=[str(id) for id in file_ids], headers=correct_headers
    )
    assert response.status_code == 200

    # Only the object of the archived file comes back, not the unknown object
    assert response.json() == [str(object_ids_by_file[file_removable.id])]

    # Test with empty list
    response = await rest_client.post(url, json=[], headers=correct_headers)
    assert response.status_code == 200
    assert response.json() == []

    # Verify that including a non-uuid value results in a 422
    response = await rest_client.post(url, json=["blahblah"], headers=correct_headers)
    assert response.status_code == 422

    # Verify user agent logging includes client name and storage alias
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        await rest_client.post(
            url,
            json=[],
            headers={**correct_headers, "User-Agent": TEST_USER_AGENT},
        )
    assert DHFS_USER_AGENT_PREFIX in caplog.text
    assert "2.0.0" in caplog.text
    assert HUB1 in caplog.text


async def test_post_interrogation_report(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Test the POST /storages/{storage_alias}/interrogation-reports endpoint"""
    url = f"/storages/{HUB1}/interrogation-reports"

    # Create a file in the DAO that we can report on
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)

    # Create a successful interrogation report
    success_report = {
        "file_id": str(file.id),
        "storage_alias": file.storage_alias,
        "bucket_id": "interrogation1",
        "object_id": str(file.object_id),
        "interrogated_at": now_utc_ms_prec().isoformat(),
        "passed": True,
        "secret": "c2VjcmV0X2RhdGFfaGVyZQ==",
        "encrypted_parts_md5": ["abc123", "def456"],
        "encrypted_parts_sha256": ["sha256_1", "sha256_2"],
        "encrypted_size": 1234,
    }

    # Make sure that not supplying auth headers returns 401
    response = await rest_client.post(url, json=success_report)
    assert response.status_code == 401

    # Make sure that supplying an invalid token for another hub returns 403
    wrong_hub_headers = jwt_factory.auth_header(HUB2)
    response = await rest_client.post(
        url, json=success_report, headers=wrong_hub_headers
    )
    assert response.status_code == 403

    # Submit interrogation report with valid token
    correct_headers = jwt_factory.auth_header(HUB1)
    correct_headers["user-agent"] = TEST_USER_AGENT
    response = await rest_client.post(url, json=success_report, headers=correct_headers)
    assert response.status_code == 201

    # Verify that FIS updated the state of the FileUnderInterrogation object
    updated_file = await rig.file_dao.get_by_id(file.id)
    assert updated_file.interrogated is True
    assert updated_file.state == "interrogated"

    # Create another file for failed interrogation
    file2 = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file2)

    # Create a failed interrogation report
    failure_report = {
        "file_id": str(file2.id),
        "storage_alias": file2.storage_alias,
        "interrogated_at": now_utc_ms_prec().isoformat(),
        "passed": False,
        "reason": "Checksum mismatch",
    }

    # Test failed interrogation report
    response = await rest_client.post(url, json=failure_report, headers=correct_headers)
    assert response.status_code == 201

    # Verify file was updated and marked for removal
    updated_file2 = await rig.file_dao.get_by_id(file2.id)
    assert updated_file2.interrogated is True
    assert updated_file2.state == "failed_interrogation"
    assert updated_file2.can_remove is True

    # Test file not found returns 404
    non_existent_report = success_report.copy()
    non_existent_report.update({"file_id": str(uuid4())})
    response = await rest_client.post(
        url, json=non_existent_report, headers=correct_headers
    )
    assert response.status_code == 404
    assert "not found" in response.json()["detail"].lower()

    # Test that a report needs the hub's own alias on both the file and the report, and
    # that the answer doesn't reveal that the file exists
    foreign_file = create_file_under_interrogation(HUB2)
    own_file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(foreign_file)
    await rig.file_dao.insert(own_file)
    for reported_file, report_alias in [
        (foreign_file, HUB1),
        (foreign_file, HUB2),
        (own_file, HUB2),
    ]:
        refused_report = {
            **failure_report,
            "file_id": str(reported_file.id),
            "storage_alias": report_alias,
        }
        response = await rest_client.post(
            url, json=refused_report, headers=correct_headers
        )
        assert response.status_code == 404
        assert response.json() == {"detail": f"File {reported_file.id} not found."}
        assert await rig.file_dao.get_by_id(reported_file.id) == reported_file

    # Test validation error: passed=True without checksums
    invalid_success_report = {
        "file_id": str(file.id),
        "storage_alias": file.storage_alias,
        "bucket_id": "interrogation1",
        "interrogated_at": now_utc_ms_prec().isoformat(),
        "passed": True,
        "secret": "c2VjcmV0X2RhdGFfaGVyZQ==",
    }
    response = await rest_client.post(
        url, json=invalid_success_report, headers=correct_headers
    )
    assert response.status_code == 422

    # Test validation error: passed=False without reason
    invalid_failure_report = {
        "file_id": str(file2.id),
        "storage_alias": file2.storage_alias,
        "interrogated_at": now_utc_ms_prec().isoformat(),
        "passed": False,
    }
    response = await rest_client.post(
        url, json=invalid_failure_report, headers=correct_headers
    )
    assert response.status_code == 422

    # Verify wrong DHFS version but right auth header returns 426
    correct_headers["user-agent"] = WRONG_USER_AGENT  # temporarily override
    response = await rest_client.post(url, json=success_report, headers=correct_headers)
    assert response.status_code == 426

    # Now the happy case: check user agent logging includes client name and storage alias
    correct_headers["user-agent"] = TEST_USER_AGENT  # restore correct value
    with caplog.at_level(logging.INFO, logger=ROUTES_LOGGER):
        await rest_client.post(url, json=success_report, headers=correct_headers)
    assert DHFS_USER_AGENT_PREFIX in caplog.text
    assert "2.0.0" in caplog.text
    assert HUB1 in caplog.text


@pytest.mark.parametrize(
    "method, url, body",
    [
        ("GET", "/storages/UNKNOWN/uploads", None),
        ("GET", "/storages/UNKNOWN/validate-version", None),
        ("POST", "/storages/UNKNOWN/uploads/can_remove", []),
        ("POST", "/storages/UNKNOWN/interrogation-reports", {}),
        ("POST", "/rpc/storages/UNKNOWN/uploads/claim", {"claimant_id": str(uuid4())}),
        (
            "POST",
            f"/rpc/storages/UNKNOWN/uploads/{uuid4()}/renew",
            {"claimant_id": str(uuid4())},
        ),
        (
            "POST",
            f"/rpc/storages/UNKNOWN/uploads/{uuid4()}/release",
            {"claimant_id": str(uuid4())},
        ),
    ],
    ids=[
        "list_uploads",
        "validate_version",
        "can_remove",
        "interrogation_reports",
        "claim_upload",
        "renew_lease",
        "release_file",
    ],
)
async def test_unknown_storage_alias(
    rest_client: AsyncTestClient,
    jwt_factory: JWTTestFactory,
    method: str,
    url: str,
    body: list | dict | None,
):
    """Test that a storage alias without a configured auth key gets a 403, not a 500"""
    headers = {**jwt_factory.auth_header(HUB1), "User-Agent": TEST_USER_AGENT}
    response = await rest_client.request(method, url, json=body, headers=headers)
    assert response.status_code == 403


async def test_post_interrogation_report_secret_rejected(
    rest_client: AsyncTestClient,
    rig: JointRig,
    jwt_factory: JWTTestFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Test that a rejected secret gets a 422 and a log without the secret"""
    url = f"/storages/{HUB1}/interrogation-reports"
    file = create_file_under_interrogation(HUB1)
    await rig.file_dao.insert(file)
    rig.secrets_client.deposit_secret.side_effect = (
        SecretsClientPort.SecretRejectedError(exception_id="decryptionError")
    )
    secret = "c2VjcmV0X2RhdGFfaGVyZQ=="
    report = {
        "file_id": str(file.id),
        "storage_alias": file.storage_alias,
        "bucket_id": "interrogation1",
        "object_id": str(file.object_id),
        "interrogated_at": now_utc_ms_prec().isoformat(),
        "passed": True,
        "secret": secret,
        "encrypted_parts_md5": ["abc123"],
        "encrypted_parts_sha256": ["sha256_1"],
        "encrypted_size": 1234,
    }
    headers = jwt_factory.auth_header(HUB1)
    headers["user-agent"] = TEST_USER_AGENT

    with caplog.at_level(logging.ERROR, logger=ROUTES_LOGGER):
        response = await rest_client.post(url, json=report, headers=headers)

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "decryptionError" in detail
    assert str(file.id) in detail
    assert secret not in detail

    records = [r for r in caplog.records if r.name == ROUTES_LOGGER]
    assert len(records) == 1
    record = records[0]
    assert record.__dict__["file_id"] == file.id
    assert record.__dict__["storage_alias"] == HUB1
    assert record.__dict__["cause"] == "decryptionError"
    assert record.exc_info is None
    assert str(file.id) in record.getMessage()
    assert HUB1 in record.getMessage()
    assert secret not in caplog.text
