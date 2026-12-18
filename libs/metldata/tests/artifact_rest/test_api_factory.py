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

"""Test the api_factory module."""

from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from jwcrypto import jwk, jwt

from ghga_service_commons.api.testing import AsyncTestClient
from ghga_service_commons.utils.jwt_helpers import (
    generate_jwk,
    sign_and_serialize_token,
)
from ghga_service_commons.utils.utc_dates import UTCDatetime, now_as_utc
from hexkit.protocols.dao import DaoFactoryProtocol
from hexkit.providers.mongodb.testutils import MongoDbFixture
from metldata.artifacts_rest.api_factory import rest_api_factory
from metldata.artifacts_rest.artifact_info import ArtifactInfo, get_artifact_info_dict
from metldata.artifacts_rest.config import RSAuthConfig
from metldata.artifacts_rest.models import MAX_FILE_GOVERNANCE_QUERY_ACCESSIONS
from metldata.load.aggregator import MongoDbAggregator
from metldata.load.file_governance import get_file_governance_dao
from metldata.load.models import FileGovernanceRecord
from metldata.load.stats import create_stats_using_aggregator
from tests.artifact_rest.test_load_artifacts import load_example_artifact_resources
from tests.fixtures.artifact_info import EXAMPLE_ARTIFACT_INFOS, MINIMAL_ARTIFACT_INFO

pytestmark = pytest.mark.asyncio()

RS_SIGNING_KEY = generate_jwk()
RS_AUTH_CONFIG = RSAuthConfig(auth_key=RS_SIGNING_KEY.export(private_key=False))


def rs_auth_headers(
    *,
    work_type: str = "query_file_governance",
    signing_key: jwk.JWK = RS_SIGNING_KEY,
    valid_seconds: int = 60,
) -> dict[str, str]:
    """Return the auth header of a work order token, by default one that RS signs to
    query file governance.
    """
    token = sign_and_serialize_token(
        {"work_type": work_type}, key=signing_key, valid_seconds=valid_seconds
    )
    return {"Authorization": f"Bearer {token}"}


async def get_example_app_client(
    dao_factory: DaoFactoryProtocol,
    artifact_infos: list[ArtifactInfo] = EXAMPLE_ARTIFACT_INFOS,
) -> httpx2.AsyncClient:
    """Return a test client for a FastAPI generated using the artifact_rest_factory."""
    router = await rest_api_factory(
        artifact_infos=artifact_infos,
        dao_factory=dao_factory,
        rs_auth_config=RS_AUTH_CONFIG,
    )

    app = FastAPI()
    app.include_router(router)
    return AsyncTestClient(app)


async def test_health_check(mongodb: MongoDbFixture):
    """Test that the health check endpoint works."""
    async with await get_example_app_client(dao_factory=mongodb.dao_factory) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "OK"}


async def test_artifacts_info_endpoint(mongodb: MongoDbFixture):
    """Test happy path of using the artifacts info endpoint."""
    expected_infos = EXAMPLE_ARTIFACT_INFOS

    async with await get_example_app_client(dao_factory=mongodb.dao_factory) as client:
        response = await client.options("/artifacts")

    response_json = response.json()
    assert isinstance(response_json, list)
    observed_infos = [ArtifactInfo(**info) for info in response_json]
    assert observed_infos == expected_infos


@pytest.mark.parametrize(
    "artifact_name, expected_info",
    [(info.name, info) for info in EXAMPLE_ARTIFACT_INFOS],
)
async def test_artifact_info_endpoint(
    artifact_name: str,
    expected_info: ArtifactInfo,
    mongodb: MongoDbFixture,
):
    """Test happy path of using the artifact info endpoint."""
    async with await get_example_app_client(dao_factory=mongodb.dao_factory) as client:
        response = await client.options(f"/artifacts/{artifact_name}")

    observed_info = ArtifactInfo(**response.json())
    assert observed_info == expected_info


async def test_get_artifact_resource_endpoint(mongodb: MongoDbFixture):
    """Test happy path of using the get artifact resource endpoint."""
    # load example resources and prepare client:
    await load_example_artifact_resources(dao_factory=mongodb.dao_factory)

    # Get an example resource:
    artifact_name = MINIMAL_ARTIFACT_INFO.name
    class_name = "File"
    resource_id = "test_sample_01_R1"
    async with await get_example_app_client(
        dao_factory=mongodb.dao_factory,
        artifact_infos=[MINIMAL_ARTIFACT_INFO],
    ) as client:
        response = await client.get(
            f"/artifacts/{artifact_name}/classes/{class_name}/resources/{resource_id}"
        )

    assert response.status_code == 200
    observed_resource = response.json()
    # check that the right object was return using an example slot:
    expected_checksum = (
        "1c8aed294d5dec3740a175f6b655725fa668bfe41311e74f7ca9d85c91371b4e"
    )
    assert observed_resource["checksum"] == expected_checksum
    # check that the ID is included in the resource:
    assert observed_resource["alias"] == resource_id


@pytest.mark.parametrize(
    "artifact_name, class_name, resource_id",
    [
        ("embedded_dataset", "Dataset", "test_sample_01_R1"),
        (MINIMAL_ARTIFACT_INFO.name, "NoSuchClass", "test_sample_01_R1"),
        (MINIMAL_ARTIFACT_INFO.name, "File", "no_such_resource"),
    ],
    ids=["unknown_artifact", "unknown_class", "unknown_resource"],
)
async def test_get_artifact_resource_not_found(
    artifact_name: str, class_name: str, resource_id: str, mongodb: MongoDbFixture
):
    """Test that an unknown artifact, class or resource gives a 404, not a 500."""
    await load_example_artifact_resources(dao_factory=mongodb.dao_factory)

    async with await get_example_app_client(
        dao_factory=mongodb.dao_factory,
        artifact_infos=[MINIMAL_ARTIFACT_INFO],
    ) as client:
        response = await client.get(
            f"/artifacts/{artifact_name}/classes/{class_name}/resources/{resource_id}"
        )

    assert response.status_code == 404


async def test_get_stats_endpoint(mongodb: MongoDbFixture):
    """Test happy path of using the get stats endpoint."""
    # load example resources and prepare client:
    await load_example_artifact_resources(dao_factory=mongodb.dao_factory)

    artifact_infos = [MINIMAL_ARTIFACT_INFO]

    async with MongoDbAggregator.construct(config=mongodb.config) as db_aggregator:
        await create_stats_using_aggregator(
            artifact_infos=get_artifact_info_dict(artifact_infos=artifact_infos),
            primary_artifact_name=artifact_infos[-1].name,
            primary_dataset_name="Dataset",
            db_aggregator=db_aggregator,
        )

    # Get the global summary statistics:
    async with await get_example_app_client(
        dao_factory=mongodb.dao_factory,
        artifact_infos=artifact_infos,
    ) as client:
        response = await client.get("/stats")

    assert response.status_code == 200
    observed_stats = response.json()
    assert isinstance(observed_stats, dict)

    raw_observed_created = observed_stats.pop("created")
    if isinstance(raw_observed_created, str) and raw_observed_created.endswith("Z"):
        raw_observed_created = raw_observed_created.replace("Z", "+00:00")

    observed_created = UTCDatetime.fromisoformat(raw_observed_created)
    assert abs((now_as_utc() - observed_created).seconds) < 5

    expected_stats = {
        "id": "global",
        "resource_stats": {
            "Dataset": {"count": 2},
            "File": {"count": 4, "stats": {"format": [{"value": "fastq", "count": 4}]}},
        },
    }
    assert observed_stats == expected_stats


async def test_query_file_governance_endpoint(mongodb: MongoDbFixture):
    """Test that the file governance query returns the nested data access policy of
    each known file accession and null for an unknown one.
    """
    data_access_policy_1 = {
        "accession": "GHGAP00000000000001",
        "content": {"name": "Policy 1", "policy_text": "Text 1"},
        "data_access_committee": {
            "accession": "GHGAC00000000000001",
            "alias": "committee_1",
            "content": {"email": "committee_1@example.org"},
        },
    }
    data_access_policy_2 = {
        "accession": None,
        "content": {"name": "Policy 2", "policy_text": "Text 2"},
        "data_access_committee": {
            "accession": None,
            "alias": "committee_2",
            "content": {"email": "committee_2@example.org"},
        },
    }
    file_governance_dao = await get_file_governance_dao(dao_factory=mongodb.dao_factory)
    for index, data_access_policy in enumerate(
        [data_access_policy_1, data_access_policy_2], start=1
    ):
        await file_governance_dao.insert(
            FileGovernanceRecord.model_validate(
                {
                    "file_accession": f"GHGAF0000000000000{index}",
                    "dataset_accession": f"GHGAD0000000000000{index}",
                    "data_access_policy": data_access_policy,
                }
            )
        )

    async with await get_example_app_client(dao_factory=mongodb.dao_factory) as client:
        response = await client.post(
            "/file-governance/query",
            json={
                "file_accessions": [
                    "GHGAF00000000000001",
                    "GHGAF00000000000002",
                    "GHGAF99999999999999",
                ]
            },
            headers=rs_auth_headers(),
        )

    assert response.status_code == 200
    assert response.json() == {
        "GHGAF00000000000001": data_access_policy_1,
        "GHGAF00000000000002": data_access_policy_2,
        "GHGAF99999999999999": None,
    }


async def test_query_file_governance_empty_batch(mongodb: MongoDbFixture):
    """Test that an empty batch of file accessions gives an empty result."""
    async with await get_example_app_client(dao_factory=mongodb.dao_factory) as client:
        response = await client.post(
            "/file-governance/query",
            json={"file_accessions": []},
            headers=rs_auth_headers(),
        )

    assert response.status_code == 200
    assert response.json() == {}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {
            "file_accessions": [
                f"GHGAF{index:014d}"
                for index in range(MAX_FILE_GOVERNANCE_QUERY_ACCESSIONS + 1)
            ]
        },
    ],
    ids=["missing_file_accessions", "too_many_file_accessions"],
)
async def test_query_file_governance_invalid_body(
    body: dict[str, list[str]], mongodb: MongoDbFixture
):
    """Test that a body without file accessions or with more than the maximum
    number of them gives a 422.
    """
    async with await get_example_app_client(dao_factory=mongodb.dao_factory) as client:
        response = await client.post(
            "/file-governance/query", json=body, headers=rs_auth_headers()
        )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "token_settings",
    [
        None,
        {"work_type": "download"},
        {"signing_key": generate_jwk()},
        {"valid_seconds": -120},
    ],
    ids=["no_token", "other_work_type", "other_signing_key", "expired_token"],
)
async def test_query_file_governance_unauthorized(
    token_settings: dict[str, Any] | None, mongodb: MongoDbFixture
):
    """Test that a file governance query without a valid work order token of RS for
    this query gives a 401, including a token that RS's key signs for other work.
    """
    # Sign the token now, so that only the expired case is expired:
    headers = {} if token_settings is None else rs_auth_headers(**token_settings)

    # Query with that token:
    async with await get_example_app_client(dao_factory=mongodb.dao_factory) as client:
        response = await client.post(
            "/file-governance/query",
            json={"file_accessions": ["GHGAF00000000000001"]},
            headers=headers,
        )

    # The query is rejected as unauthenticated:
    assert response.status_code == 401


async def test_query_file_governance_token_without_expiry(mongodb: MongoDbFixture):
    """Test that a work order token of RS without an expiry gives a 401, since
    without the `exp` check an expired token would pass.
    """
    # Sign a token for this query that has no `exp` claim:
    token = jwt.JWT(
        header={"alg": "ES256"},
        claims={
            "work_type": "query_file_governance",
            "iat": int(now_as_utc().timestamp()),
        },
    )
    token.make_signed_token(RS_SIGNING_KEY)

    # Query with that token:
    async with await get_example_app_client(dao_factory=mongodb.dao_factory) as client:
        response = await client.post(
            "/file-governance/query",
            json={"file_accessions": ["GHGAF00000000000001"]},
            headers={"Authorization": f"Bearer {token.serialize()}"},
        )

    # The query is rejected as unauthenticated:
    assert response.status_code == 401
