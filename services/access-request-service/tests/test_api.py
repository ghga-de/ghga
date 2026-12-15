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

"""Integration test using the REST API of the access request service"""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

import pytest

from ghga_event_schemas.pydantic_ import AccessRequestForm
from ghga_service_commons.http.mock_api import respond
from hexkit.custom_types import JsonObject
from hexkit.providers.mongodb.testutils import MongoDbFixture
from hexkit.utils import now_utc_ms_prec
from tests.fixtures import AUTH_CLAIMS_DOE, AUTH_CLAIMS_STEWARD, RestFixture
from tests.fixtures.access_grants import IVA, AccessGrantsMock
from tests.fixtures.forms import FULL_FORM, form_with

pytestmark = pytest.mark.asyncio()

DATE_NOW = now_utc_ms_prec()
ONE_YEAR = timedelta(days=365)
DATASET_TITLE = "A Great Dataset"
DATASET_DESCRIPTION = "This is a description of A Great Dataset"
DAC_ALIAS = "Some DAC"
DAC_EMAIL = "dac@some.org"


def isoformat(date: datetime) -> str:
    """Get the ISO format of the given date with Zulu spelling."""
    return date.isoformat().replace("+00:00", "Z")


# Define the IDs as strings here because we're dealing with JSON in the tests
ID_OF_JOHN_DOE = "55203503-8b51-40db-957e-d1781c7fa8ab"
ID_OF_ROD_STEWARD = "4de34d83-f07f-4a93-b3f2-2b0a2c6088ba"
SOME_IVA_ID = "fc273599-cac8-4573-81e7-acfad3bf55b8"
CREATION_DATA: dict[str, Any] = {
    "user_id": ID_OF_JOHN_DOE,
    "dataset_id": "DS001",
    "iva_id": SOME_IVA_ID,
    "email": "me@john-doe.name",
    "request_text": "Can I access some dataset?",
    "access_starts": isoformat(DATE_NOW),
    "access_ends": isoformat(DATE_NOW + ONE_YEAR),
    "form": FULL_FORM,
}

BASE_GRANT_DATA = {
    "id": "cc6f8c95-f583-4b1b-8f0e-4103922a9259",
    "user_id": ID_OF_JOHN_DOE,
    "iva_id": SOME_IVA_ID,
    "dataset_id": "DS001",
    "created": isoformat(DATE_NOW - timedelta(days=14)),
    "valid_from": isoformat(DATE_NOW),
    "valid_until": isoformat(DATE_NOW + ONE_YEAR),
    "user_name": "John Doe",
    "user_title": None,
    "user_email": "doe@home.org",
}

GRANT_DATA = {
    **BASE_GRANT_DATA,
    "dataset_title": DATASET_TITLE,
    "dac_alias": DAC_ALIAS,
    "dac_email": DAC_EMAIL,
}


def assert_is_uuid(value: str) -> None:
    """Assert that the given value is a UUID"""
    assert isinstance(value, str)
    assert value.isascii()
    assert len(value) == 36
    assert value.count("-") == 4


def iso2timestamp(iso_date: str) -> float:
    """Get timestamp from given date in iso format."""
    if iso_date.endswith("Z"):  # convert from Zulu time
        iso_date = iso_date[:-1] + "+00:00"
    return datetime.fromisoformat(iso_date).timestamp()


def assert_same_datetime(date1: str, date2: str, max_diff_seconds=5) -> None:
    """Assert that the two given dates in iso format are very close."""
    assert abs(iso2timestamp(date2) - iso2timestamp(date1)) <= max_diff_seconds


def norm_payload(data: JsonObject) -> None:
    """Normalize all date strings in the given payload dict."""
    assert isinstance(data, dict)
    for key in data:
        if key in ("access_starts", "access_ends"):
            value = data[key]
            if value and isinstance(value, str) and value.endswith("+00:00"):
                data[key] = value[:-6] + "Z"  # convert to Zulu time


@pytest.fixture(name="use_test_dataset", autouse=True)
def test_dataset_fixture(config, mongodb: MongoDbFixture):
    """Populate the DB with a test dataset"""
    mongodb.client[config.db_name]["datasets"].insert_one(
        {
            "_id": "DS001",
            "title": DATASET_TITLE,
            "description": DATASET_DESCRIPTION,
            "dac_alias": DAC_ALIAS,
            "dac_email": DAC_EMAIL,
        }
    )


# John Doe's LS Login e-mail address is john@home.org (see AUTH_CLAIMS_DOE),
# and he verified me@john-doe.name, the contact e-mail of his requests, a while ago
CONTACT_EMAIL_VERIFIED_AT = DATE_NOW - timedelta(days=100)
CONTACT_EMAIL_ID = uuid5(UUID(ID_OF_JOHN_DOE), CREATION_DATA["email"])


@pytest.fixture(name="use_verified_contact_email", autouse=True)
def verified_contact_email_fixture(config, mongodb: MongoDbFixture):
    """Store the verification of John Doe's contact e-mail address"""
    user_id = UUID(ID_OF_JOHN_DOE)
    email = CREATION_DATA["email"]
    mongodb.client[config.db_name]["contactEmails"].insert_one(
        {
            "_id": CONTACT_EMAIL_ID,
            "user_id": user_id,
            "email": email,
            "verified_at": CONTACT_EMAIL_VERIFIED_AT,
            # far ahead, so that MongoDB does not purge the record during the tests
            "purge_at": CONTACT_EMAIL_VERIFIED_AT + timedelta(days=1000),
        }
    )


async def test_health_check(rest: RestFixture):
    """Test that the health check endpoint works."""
    response = await rest.rest_client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "OK"}


async def test_create_access_request(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that an active user can create an access request."""
    kafka = rest.kafka
    topic = rest.config.access_request_topic
    async with kafka.record_events(in_topic=topic) as recorder:
        response = await rest.rest_client.post(
            "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
        )

    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # check that an event was published for 'access request created'
    assert len(recorder.recorded_events) == 1
    recorded_event = recorder.recorded_events[0]
    assert recorded_event.key == access_request_id

    payload = recorded_event.payload
    norm_payload(payload)
    for key in ["user_id", "dataset_id", "request_text", "access_ends"]:
        assert payload[key] == CREATION_DATA[key]

    assert payload["status"] == "pending"
    assert payload["dataset_title"] == DATASET_TITLE
    assert payload["dataset_description"] == DATASET_DESCRIPTION
    assert payload["dac_alias"] == DAC_ALIAS
    assert payload["dac_email"] == DAC_EMAIL
    assert payload["iva_type"] == IVA["type"]
    assert payload["iva_value"] == IVA["value"]
    assert recorded_event.type_ == "upserted"


async def test_create_access_request_with_iva_of_somebody_else(
    rest: RestFixture, auth_headers_doe: dict[str, str], access_grants: AccessGrantsMock
):
    """Test that a request naming an IVA of another user is rejected."""
    access_grants.on_get_iva = respond(404, json={"detail": "The IVA was not found."})
    kafka = rest.kafka
    topic = rest.config.access_request_topic
    async with kafka.record_events(in_topic=topic) as recorder:
        response = await rest.rest_client.post(
            "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "The IVA does not belong to the requester"
    assert not recorder.recorded_events


async def test_get_access_request(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that users can get an individual access request."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # get own request as user
    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )

    assert response.status_code == 200
    request = response.json()

    assert isinstance(request, dict)
    assert request["id"] == access_request_id
    assert request["user_id"] == ID_OF_JOHN_DOE
    assert request["iva_id"] == SOME_IVA_ID
    assert request["iva_type"] == IVA["type"]
    assert request["iva_value"] == IVA["value"]
    assert request["dataset_id"] == "DS001"
    assert request["status"] == "pending"

    # get request as data steward
    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_steward
    )

    assert response.status_code == 200
    request_as_steward = response.json()

    assert isinstance(request_as_steward, dict)
    assert request_as_steward == request


async def test_get_access_request_of_other_user(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that users cannot get individual access requests of others."""
    client = rest.rest_client
    # create access request as data steward
    response = await client.post(
        "/access-requests",
        # the steward has not verified John's contact e-mail, but has an own one
        json={
            **CREATION_DATA,
            "user_id": ID_OF_ROD_STEWARD,
            "email": AUTH_CLAIMS_STEWARD["email"],
        },
        headers=auth_headers_steward,
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # should not be found when requesting as user
    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )
    assert response.status_code == 404
    msg = str(response.json()["detail"])
    assert msg == "Access request not found"


async def test_get_non_existing_access_request(
    rest: RestFixture,
    auth_headers_steward: dict[str, str],
):
    """Test that users cannot get individual access requests of others."""
    client = rest.rest_client

    # get non-existing request
    response = await client.get(
        f"/access-requests/{uuid4()}", headers=auth_headers_steward
    )
    assert response.status_code == 404
    msg = str(response.json()["detail"])
    assert msg == "Access request not found"


async def test_get_access_request_unauthorized(rest: RestFixture):
    """Test that getting an individual access request needs authorization."""
    client = rest.rest_client
    # test unauthenticated
    response = await client.get(f"/access-requests/{uuid4()}")
    assert response.status_code == 401


async def test_create_access_request_unauthorized(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that creating an access request needs authorization."""
    client = rest.rest_client
    # test without authentication
    response = await client.post("/access-requests", json=CREATION_DATA)
    assert response.status_code == 401

    # test creating an access request for another user
    response = await client.post(
        "/access-requests",
        json={**CREATION_DATA, "user_id": str(uuid4())},
        headers=auth_headers_doe,
    )
    assert response.status_code == 403


async def test_create_access_request_that_is_too_long(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that an access request that is too long cannot be created."""
    response = await rest.rest_client.post(
        "/access-requests",
        json={
            **CREATION_DATA,
            "access_ends": isoformat(DATE_NOW + 3 * ONE_YEAR),
        },
        headers=auth_headers_doe,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Access end date is invalid"


async def test_create_access_request_with_form(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that the form is stored, returned and published with the request."""
    client = rest.rest_client
    kafka = rest.kafka
    topic = rest.config.access_request_topic
    async with kafka.record_events(in_topic=topic) as recorder:
        response = await client.post(
            "/access-requests",
            json=CREATION_DATA,
            headers=auth_headers_doe,
        )
    assert response.status_code == 201
    access_request_id = response.json()
    # the form as returned, with the optional answers that were left out
    full_form = AccessRequestForm.model_validate(FULL_FORM).model_dump(mode="json")

    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert response.json()["form"] == full_form

    assert len(recorder.recorded_events) == 1
    payload = recorder.recorded_events[0].payload
    # compared as models, since the event writes UTC as +00:00 and the API as Z
    assert AccessRequestForm.model_validate(
        payload["form"]
    ) == AccessRequestForm.model_validate(FULL_FORM)
    assert payload["iva_id"] == SOME_IVA_ID


async def test_create_access_request_without_note(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that the note to the DAC can be left out."""
    client = rest.rest_client
    data = {key: value for key, value in CREATION_DATA.items() if key != "request_text"}
    response = await client.post(
        "/access-requests", json=data, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()

    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert response.json()["request_text"] == ""


async def test_create_access_request_with_unknown_form_key(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that an access request whose form has an unknown key is rejected."""
    form = form_with(FULL_FORM, "project", motto="Share data")
    response = await rest.rest_client.post(
        "/access-requests",
        json={**CREATION_DATA, "form": form},
        headers=auth_headers_doe,
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "extra_forbidden"


async def test_create_access_request_with_invalid_form(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that an access request with an invalid form is rejected."""
    form = form_with(FULL_FORM, "data_handling", environment=" ")
    response = await rest.rest_client.post(
        "/access-requests",
        json={**CREATION_DATA, "form": form},
        headers=auth_headers_doe,
    )
    assert response.status_code == 422
    assert "data_handling.environment is required" in str(response.json()["detail"])

    response = await rest.rest_client.get("/access-requests", headers=auth_headers_doe)
    assert response.status_code == 200
    assert response.json() == []


async def test_create_access_request_with_invalid_dataset_id(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that an access request must have a valid dataset ID."""
    response = await rest.rest_client.post(
        "/access-requests",
        json={
            **CREATION_DATA,
            "dataset_id": "This is not a valid dataset ID!",
        },
        headers=auth_headers_doe,
    )
    assert response.status_code == 422
    msg = str(response.json()["detail"])
    assert "dataset_id" in msg
    assert "String should match pattern" in msg


async def test_create_access_request_with_nonexistent_dataset_id(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that an access request must have a dataset ID which exists in the database."""
    response = await rest.rest_client.post(
        "/access-requests",
        json={
            **CREATION_DATA,
            "dataset_id": "DS404",
        },
        headers=auth_headers_doe,
    )
    assert response.status_code == 404
    msg = str(response.json()["detail"])
    assert msg == "Dataset not found"


async def test_get_access_requests(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that users can get their access requests."""
    client = rest.rest_client
    # create two access requests for different users
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id_doe = response.json()
    assert_is_uuid(access_request_id_doe)
    response = await client.post(
        "/access-requests",
        # the steward has not verified John's contact e-mail, but has an own one
        json={
            **CREATION_DATA,
            "user_id": ID_OF_ROD_STEWARD,
            "email": AUTH_CLAIMS_STEWARD["email"],
        },
        headers=auth_headers_steward,
    )
    assert response.status_code == 201
    access_request_id_steward = response.json()
    assert_is_uuid(access_request_id_steward)
    assert access_request_id_steward != access_request_id_doe

    # get own requests as user
    response = await client.get("/access-requests", headers=auth_headers_doe)

    assert response.status_code == 200
    requests = response.json()

    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]
    assert request["id"] == access_request_id_doe
    assert request["user_id"] == ID_OF_JOHN_DOE
    assert request["iva_id"] == SOME_IVA_ID
    assert request["dataset_id"] == "DS001"
    assert request["status"] == "pending"

    # get all requests as data steward
    response = await client.get("/access-requests", headers=auth_headers_steward)

    assert response.status_code == 200
    requests = response.json()

    assert isinstance(requests, list)
    assert len(requests) == 2
    request = requests[0]
    # last made request comes first
    assert request["id"] == access_request_id_steward
    assert request["user_id"] == ID_OF_ROD_STEWARD
    assert request["dataset_id"] == "DS001"
    assert request["status"] == "pending"
    request = requests[1]
    assert request["id"] == access_request_id_doe
    assert request["user_id"] == ID_OF_JOHN_DOE
    assert request["dataset_id"] == "DS001"
    assert request["status"] == "pending"


async def test_get_access_requests_unauthorized(rest: RestFixture):
    """Test that getting access requests needs authorization."""
    client = rest.rest_client
    # test unauthenticated
    response = await client.get("/access-requests")
    assert response.status_code == 401


async def test_filter_access_requests(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that when getting access requests these can be filtered."""
    client = rest.rest_client
    # create an access request
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201

    # without filter
    response = await client.get("/access-requests", headers=auth_headers_doe)
    assert response.status_code == 200
    assert len(response.json()) == 1

    # various filters
    response = await client.get(
        f"/access-requests?user_id={ID_OF_JOHN_DOE}", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert len(response.json()) == 1

    response = await client.get(
        f"/access-requests?user_id={uuid4()}", headers=auth_headers_doe
    )
    assert response.status_code == 403  # only data steward can filter for other users

    response = await client.get(
        f"/access-requests?user_id={uuid4()}", headers=auth_headers_steward
    )
    assert response.status_code == 200
    assert len(response.json()) == 0

    response = await client.get(
        "/access-requests?dataset_id=DS001", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert len(response.json()) == 1

    response = await client.get(
        "/access-requests?dataset_id=DS002", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert len(response.json()) == 0

    response = await client.get(
        "/access-requests?status=pending", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert len(response.json()) == 1

    response = await client.get(
        "/access-requests?status=allowed", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert len(response.json()) == 0

    # combined filter
    response = await client.get(
        f"/access-requests?user_id={ID_OF_JOHN_DOE}&dataset_id=DS001&status=pending",
        headers=auth_headers_doe,
    )
    assert response.status_code == 200
    assert len(response.json()) == 1


async def test_patch_access_request_status(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
    access_grants: AccessGrantsMock,
):
    """Test that data stewards can change the status of access requests."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # set status to allowed as data steward
    kafka = rest.kafka
    topic = rest.config.access_request_topic
    async with kafka.record_events(in_topic=topic) as recorder:
        response = await rest.rest_client.patch(
            f"/access-requests/{access_request_id}",
            json={"status": "allowed"},
            headers=auth_headers_steward,
        )
        assert response.status_code == 204

    # check that access has been granted
    grant_request = access_grants.last_request
    assert grant_request is not None
    assert grant_request.method == "POST"
    assert str(grant_request.url) == (
        f"http://access/users/{ID_OF_JOHN_DOE}/ivas/{SOME_IVA_ID}/datasets/DS001"
    )
    validity = json.loads(grant_request.content)
    # validity period may start a bit later because integration tests can be slow
    assert_same_datetime(validity["valid_from"], CREATION_DATA["access_starts"], 300)
    assert validity["valid_until"] == CREATION_DATA["access_ends"]

    # check that an event was published for 'access request allowed'
    assert len(recorder.recorded_events) == 1
    recorded_event = recorder.recorded_events[0]
    assert recorded_event.key == access_request_id

    payload = recorded_event.payload
    norm_payload(payload)
    for key in ["user_id", "dataset_id", "request_text", "access_ends"]:
        assert payload[key] == CREATION_DATA[key]

    assert payload["status"] == "allowed"
    assert payload["dataset_title"] == DATASET_TITLE
    assert payload["dataset_description"] == DATASET_DESCRIPTION
    assert payload["dac_alias"] == DAC_ALIAS
    assert payload["dac_email"] == DAC_EMAIL
    assert recorded_event.type_ == "upserted"

    # get request as user
    response = await client.get("/access-requests", headers=auth_headers_doe)

    assert response.status_code == 200
    requests = response.json()

    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]
    assert request["id"] == access_request_id
    assert request["user_id"] == ID_OF_JOHN_DOE
    assert request["iva_id"] == SOME_IVA_ID
    assert request["dataset_id"] == "DS001"
    assert request["status"] == "allowed"
    assert request["status_changed"]
    assert request["changed_by"] is None  # cannot see internals
    assert_same_datetime(request["access_starts"], CREATION_DATA["access_starts"], 300)
    assert request["access_ends"] == CREATION_DATA["access_ends"]

    # get request as data steward
    response = await client.get("/access-requests", headers=auth_headers_steward)

    assert response.status_code == 200
    requests = response.json()

    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]
    assert request["id"] == access_request_id
    assert request["user_id"] == ID_OF_JOHN_DOE
    assert request["iva_id"] == SOME_IVA_ID
    assert request["dataset_id"] == "DS001"
    assert request["status"] == "allowed"
    assert request["status_changed"]
    assert request["changed_by"] == ID_OF_ROD_STEWARD  # can see internals
    assert_same_datetime(request["access_starts"], CREATION_DATA["access_starts"], 300)
    assert request["access_ends"] == CREATION_DATA["access_ends"]


async def test_patch_access_request_with_another_iva(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
    access_grants: AccessGrantsMock,
):
    """Test that data stewards can change the status and IVA of access requests."""
    another_iva = str(uuid4())

    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # set status to allowed as data steward
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={"iva_id": another_iva, "status": "allowed"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # check that access has been granted using the other IVA
    grant_request = access_grants.last_request
    assert grant_request is not None
    assert grant_request.method == "POST"
    assert str(grant_request.url) == (
        f"http://access/users/{ID_OF_JOHN_DOE}/ivas/{another_iva}/datasets/DS001"
    )

    # get request back as user
    response = await client.get("/access-requests", headers=auth_headers_doe)

    assert response.status_code == 200
    requests = response.json()

    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]
    assert request["id"] == access_request_id
    assert request["user_id"] == ID_OF_JOHN_DOE
    # make sure that the IVA has been changed
    assert request["iva_id"] == another_iva
    assert request["dataset_id"] == "DS001"
    assert request["status"] == "allowed"
    assert request["status_changed"]
    assert request["changed_by"] is None


async def test_must_be_data_steward_to_patch_access_request(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
):
    """Test that only data stewards can change the status of access requests."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # set status without authentication
    response = await client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "allowed"},
    )
    assert response.status_code == 401
    # set status to allowed as the same user
    response = await client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "allowed"},
        headers=auth_headers_doe,
    )
    assert response.status_code == 403


async def test_patch_non_existing_access_request(
    rest: RestFixture,
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards get an error when patching non-existing requests."""
    response = await rest.rest_client.patch(
        f"/access-requests/{uuid4()}",
        json={"status": "allowed"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "Access request not found"


async def test_patch_only_iva_id(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards can change just the IVA ID of a request."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    another_iva = str(uuid4())
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        # note: the data steward is not bound to the date restrictions
        json={"iva_id": another_iva},
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # get request back as user
    response = await client.get("/access-requests", headers=auth_headers_doe)

    assert response.status_code == 200
    requests = response.json()
    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]

    # make sure that only the IVA ID has been changed
    assert request["id"] == access_request_id
    assert request["user_id"] == ID_OF_JOHN_DOE
    assert request["iva_id"] == another_iva
    assert request["status"] == "pending"
    assert request["status_changed"] is None
    assert request["changed_by"] is None
    assert_same_datetime(request["access_starts"], CREATION_DATA["access_starts"], 300)
    assert request["access_ends"] == CREATION_DATA["access_ends"]


async def test_patch_only_access_duration(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards can change just the access duration of a request."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    access_starts = isoformat(DATE_NOW + ONE_YEAR)
    access_ends = isoformat(DATE_NOW + 4 * ONE_YEAR)

    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        # note: the data steward is not bound to the date restrictions
        json={
            "access_starts": access_starts,
            "access_ends": access_ends,
        },
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # get request back as user
    response = await client.get("/access-requests", headers=auth_headers_doe)

    assert response.status_code == 200
    requests = response.json()
    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]

    # make sure that only the access duration has been changed
    assert request["id"] == access_request_id
    assert request["user_id"] == ID_OF_JOHN_DOE
    assert request["iva_id"] == SOME_IVA_ID
    assert request["status"] == "pending"
    assert request["status_changed"] is None
    assert request["changed_by"] is None
    assert request["access_starts"] == access_starts
    assert request["access_ends"] == access_ends


async def test_patch_invalid_access_duration(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards get an error when providing an invalid duration."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    expected_message = "Access end date must be later than access start date"

    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={"access_ends": CREATION_DATA["access_starts"]},
        headers=auth_headers_steward,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == expected_message

    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={"access_ends": CREATION_DATA["access_starts"]},
        headers=auth_headers_steward,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == expected_message

    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={
            "access_starts": CREATION_DATA["access_ends"],
            "access_ends": CREATION_DATA["access_starts"],
        },
        headers=auth_headers_steward,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == expected_message


async def test_patch_access_duration_for_allowed_request(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards cannot change the duration of an allowed request."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # set status to allowed as data steward
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "allowed"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # try to change the end date of the request
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={"access_ends": isoformat(DATE_NOW + 2 * ONE_YEAR)},
        headers=auth_headers_steward,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Access request has already been processed"


async def test_patch_state_change_of_denied_request(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards cannot change the state of a denied request."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # set status to allowed as data steward
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "denied"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # try to change the state of the request
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "pending"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Access request has already been processed"
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "allowed"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Access request has already been processed"


async def test_patch_request_whose_access_period_has_passed(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
    access_grants: AccessGrantsMock,
):
    """Test that a request whose period has passed can be denied but not allowed."""
    client = rest.rest_client
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()

    # a request cannot be created with a past period, so move it there in the DB
    past = DATE_NOW - timedelta(days=30)
    rest.mongodb.client[rest.config.db_name]["accessRequests"].update_many(
        {}, {"$set": {"access_starts": past, "access_ends": past + timedelta(days=7)}}
    )

    response = await client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "allowed"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "The access period has ended; set a new end date before allowing"
    )
    # no grant was requested, the last call was the IVA lookup at creation
    assert access_grants.last_request
    assert access_grants.last_request.method == "GET"

    response = await client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "denied", "note_to_requester": "Please ask again"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    response = await client.get("/access-requests", headers=auth_headers_steward)
    assert response.status_code == 200
    request = response.json()[0]
    assert request["status"] == "denied"
    assert request["note_to_requester"] == "Please ask again"
    assert request["access_ends"] == isoformat(past + timedelta(days=7))


async def test_patch_status_when_granting_access_fails(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
    access_grants: AccessGrantsMock,
):
    """Test that a failed access grant is a server error without internal details."""
    client = rest.rest_client
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()

    access_grants.on_grant_access = respond(500)
    response = await client.patch(
        f"/access-requests/{access_request_id}",
        json={"status": "allowed"},
        headers=auth_headers_steward,
    )
    assert response.status_code == 500
    assert response.json()["detail"] == "Access request could not be modified."

    # the request stays pending, so the steward can try again
    response = await client.get("/access-requests", headers=auth_headers_steward)
    assert response.status_code == 200
    assert response.json()[0]["status"] == "pending"


async def test_patch_everything_when_allowing_request(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
    access_grants: AccessGrantsMock,
):
    """Test that data stewards can modify multiple fields when allowing a request."""
    new_iva = str(uuid4())

    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    access_starts = isoformat(DATE_NOW + 2 * ONE_YEAR)
    access_ends = isoformat(DATE_NOW + 3 * ONE_YEAR)

    # set status to allowed and patch everything as data steward
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={
            "status": "allowed",
            "iva_id": new_iva,
            "access_starts": access_starts,
            "access_ends": access_ends,
            "ticket_id": "some-ticket-id",
            "internal_note": "Some internal note",
            "note_to_requester": "Some note to requester",
        },
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # check that access has been granted using the new IVA
    grant_request = access_grants.last_request
    assert grant_request is not None
    assert grant_request.method == "POST"
    assert str(grant_request.url) == (
        f"http://access/users/{ID_OF_JOHN_DOE}/ivas/{new_iva}/datasets/DS001"
    )

    # get request as data steward
    response = await client.get("/access-requests", headers=auth_headers_steward)

    assert response.status_code == 200
    requests = response.json()
    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]

    # make sure that everything has been changed
    assert request["id"] == access_request_id
    assert request["user_id"] == ID_OF_JOHN_DOE
    assert request["iva_id"] == new_iva
    assert request["dataset_id"] == "DS001"
    assert request["status"] == "allowed"
    assert request["status_changed"]
    assert request["changed_by"] == ID_OF_ROD_STEWARD
    assert request["access_starts"] == access_starts
    assert request["access_ends"] == access_ends
    assert request["ticket_id"] == "some-ticket-id"
    assert request["internal_note"] == "Some internal note"
    assert request["note_to_requester"] == "Some note to requester"

    # the requester gets the request without the internal fields
    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )
    assert response.status_code == 200
    own_request = response.json()
    assert own_request["changed_by"] is None
    assert own_request["internal_note"] is None
    assert own_request == {**request, "changed_by": None, "internal_note": None}


async def test_patch_ticket_id_and_notes(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test setting the ticket ID and notes of a pending request."""
    client = rest.rest_client
    # create access request as user
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    assert_is_uuid(access_request_id)

    # set ticket ID as data steward
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={
            "ticket_id": "some-ticket-id",
        },
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # get request as data steward
    response = await client.get("/access-requests", headers=auth_headers_steward)

    assert response.status_code == 200
    requests = response.json()
    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]

    # make sure that the ticket ID has been set
    assert request["id"] == access_request_id
    assert request["ticket_id"] == "some-ticket-id"
    assert request["internal_note"] is None
    assert request["note_to_requester"] is None
    assert request["status"] == "pending"
    assert not request["status_changed"]

    # set notes as data steward
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={
            "internal_note": "Some internal note",
            "note_to_requester": "Some note to requester",
        },
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # get request as data steward
    response = await client.get("/access-requests", headers=auth_headers_steward)

    assert response.status_code == 200
    requests = response.json()
    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]

    # make sure that notes have been set
    assert request["id"] == access_request_id
    assert request["ticket_id"] == "some-ticket-id"
    assert request["internal_note"] == "Some internal note"
    assert request["note_to_requester"] == "Some note to requester"
    assert request["status"] == "pending"
    assert not request["status_changed"]

    # reset ticket ID and notes as data steward
    response = await rest.rest_client.patch(
        f"/access-requests/{access_request_id}",
        json={
            "ticket_id": "",
            "internal_note": "",
            "note_to_requester": "",
        },
        headers=auth_headers_steward,
    )
    assert response.status_code == 204

    # get request as data steward
    response = await client.get("/access-requests", headers=auth_headers_steward)

    assert response.status_code == 200
    requests = response.json()
    assert isinstance(requests, list)
    assert len(requests) == 1
    request = requests[0]

    # make sure that everything has been changed
    assert request["id"] == access_request_id
    assert request["ticket_id"] is None
    assert request["internal_note"] is None
    assert request["note_to_requester"] is None
    assert request["status"] == "pending"
    assert not request["status_changed"]


async def test_get_own_access_grants(
    rest: RestFixture,
    access_grants: AccessGrantsMock,
    auth_headers_doe: dict[str, str],
):
    """Test that users can get their own access grants."""
    client = rest.rest_client

    user_id = GRANT_DATA["user_id"]

    # mock getting the access grants of the user
    access_grants.on_get_grants = respond(200, json=[BASE_GRANT_DATA])

    # get own access grants as user without specifying a user ID
    response = await client.get("/access-grants", headers=auth_headers_doe)

    assert response.status_code == 200
    grants = response.json()
    assert grants == [GRANT_DATA]
    assert access_grants.last_request is not None
    assert dict(access_grants.last_request.url.params) == {"user_id": user_id}

    # get own access grants specifying a user ID
    response = await client.get(
        f"/access-grants?user_id={user_id}", headers=auth_headers_doe
    )

    assert response.status_code == 200
    grants = response.json()
    assert grants == [GRANT_DATA]
    assert dict(access_grants.last_request.url.params) == {"user_id": user_id}


async def test_get_other_access_grants(
    rest: RestFixture,
    access_grants: AccessGrantsMock,
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards can get access grants of other users."""
    client = rest.rest_client

    user_id = GRANT_DATA["user_id"]

    # mock getting the access grants
    access_grants.on_get_grants = respond(200, json=[BASE_GRANT_DATA])

    # get access grants of a specific user as data steward
    response = await client.get(
        f"/access-grants?user_id={user_id}", headers=auth_headers_steward
    )

    assert response.status_code == 200
    grants = response.json()
    assert grants == [GRANT_DATA]
    assert access_grants.last_request is not None
    assert dict(access_grants.last_request.url.params) == {"user_id": user_id}

    # get access grants of all users
    response = await client.get("/access-grants", headers=auth_headers_steward)

    assert response.status_code == 200
    grants = response.json()
    assert grants == [GRANT_DATA]
    assert not access_grants.last_request.url.params


async def test_get_filtered_access_grants(
    rest: RestFixture,
    access_grants: AccessGrantsMock,
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards can get a filtered list of access grants."""
    client = rest.rest_client

    user_id = GRANT_DATA["user_id"]
    iva_id = GRANT_DATA["iva_id"]
    dataset_id = GRANT_DATA["dataset_id"]

    query = f"user_id={user_id}&iva_id={iva_id}&dataset_id={dataset_id}&valid=true"

    # mock getting the filtered access grant list
    access_grants.on_get_grants = respond(200, json=[BASE_GRANT_DATA])

    # get filtered access grant list
    response = await client.get(
        f"/access-grants?{query}",
        headers=auth_headers_steward,
    )

    assert response.status_code == 200
    grants = response.json()
    assert grants == [GRANT_DATA]
    assert access_grants.last_request is not None
    assert dict(access_grants.last_request.url.params) == {
        "user_id": user_id,
        "iva_id": iva_id,
        "dataset_id": dataset_id,
        "valid": "true",
    }


async def test_get_access_grants_unauthorized(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that getting access grants needs authorization."""
    client = rest.rest_client

    # test without authentication
    response = await client.get("/access-grants")
    assert response.status_code == 401

    # test getting access grants for another user
    response = await client.get(
        f"/access-grants?user_id={uuid4()}",
        headers=auth_headers_doe,
    )
    assert response.status_code == 403


async def test_get_access_grants_with_invalid_claims(
    rest: RestFixture,
    access_grants: AccessGrantsMock,
    auth_headers_steward: dict[str, str],
):
    """Test that getting access grants when claims repository returns invalid data."""
    client = rest.rest_client

    access_grants.on_get_grants = respond(200, json={"foo": "bar"})

    # test getting access grants when there is a downstream schema mismatch
    response = await client.get(
        "/access-grants",
        headers=auth_headers_steward,
    )
    assert response.status_code == 500
    assert response.json()["detail"] == "Access requests could not be fetched."


async def test_get_access_grants_with_missing_dataset(
    rest: RestFixture,
    access_grants: AccessGrantsMock,
    auth_headers_steward: dict[str, str],
):
    """Test that if a grant is missing its dataset we get an error."""
    client = rest.rest_client

    access_grants.on_get_grants = respond(
        200, json=[{**BASE_GRANT_DATA, "dataset_id": "non-existing-dataset-id"}]
    )

    # test getting access grants when the corresponding dataset is not found
    # (this should not crash the service, but log and return an error
    # since it indicates that the database is out of sync with upstream services)
    response = await client.get(
        "/access-grants",
        headers=auth_headers_steward,
    )
    assert response.status_code == 500
    assert response.json()["detail"] == "Access requests could not be fetched."


async def test_revoke_existing_access_grant(
    rest: RestFixture,
    access_grants: AccessGrantsMock,
    auth_headers_steward: dict[str, str],
):
    """Test that an existing access grant can be revoked."""
    client = rest.rest_client

    grant_id = GRANT_DATA["id"]

    # revoke the access grant
    response = await client.delete(
        f"/access-grants/{grant_id}",
        headers=auth_headers_steward,
    )

    assert response.status_code == 204
    assert not response.content

    # check that the grant has been revoked upstream
    revoke_request = access_grants.last_request
    assert revoke_request is not None
    assert revoke_request.method == "DELETE"
    assert str(revoke_request.url) == f"http://access/grants/{grant_id}"


async def test_revoke_non_existing_access_grant(
    rest: RestFixture,
    access_grants: AccessGrantsMock,
    auth_headers_steward: dict[str, str],
):
    """Test that we get the proper error when revoking a non-existent access grant."""
    client = rest.rest_client

    grant_id = GRANT_DATA["id"]

    # mock revoking an access grant that does not exist
    access_grants.on_revoke_grant = respond(404)

    response = await client.delete(
        f"/access-grants/{grant_id}",
        headers=auth_headers_steward,
    )

    assert response.status_code == 404
    msg = str(response.json()["detail"])
    assert msg == "Access grant not found"


async def test_revoke_access_grant_unauthorized(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
):
    """Test that we need proper authorization to revoke an access grant."""
    client = rest.rest_client

    grant_id = GRANT_DATA["id"]

    # get filtered access grant list
    response = await client.delete(
        f"/access-grants/{grant_id}",
        headers=auth_headers_doe,
    )
    assert response.status_code == 403


SMS_DATA = {
    "phone": "+49 1512 3456789",
    "text": "Please send the code AB23CD to the GHGA helpdesk.",
    "code": "AB23CD",
}


async def test_send_verification_sms(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
):
    """Test that data stewards can send a verification SMS for a request."""
    client = rest.rest_client
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()

    config = rest.config
    async with rest.kafka.record_events(in_topic=config.notification_topic) as recorder:
        response = await client.post(
            f"/access-requests/{access_request_id}/verification-sms",
            json=SMS_DATA,
            headers=auth_headers_steward,
        )
        assert response.status_code == 200
        returned_note = response.json()["internal_note"]

    assert len(recorder.recorded_events) == 1
    event = recorder.recorded_events[0]
    assert event.type_ == config.sms_notification_type
    assert event.key == access_request_id
    assert event.payload == {
        "phone": "+4915123456789",
        "text": SMS_DATA["text"],
        "contains_code": True,
    }

    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_steward
    )
    assert response.status_code == 200
    note = response.json()["internal_note"]
    assert note.endswith(": Verification code AB23CD sent to +49…6789 by Rod Steward.")
    assert returned_note == note

    # the requester must not see the code
    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert response.json()["internal_note"] is None


async def test_send_verification_sms_as_user(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Test that only data stewards can send a verification SMS."""
    response = await rest.rest_client.post(
        f"/access-requests/{uuid4()}/verification-sms",
        json=SMS_DATA,
        headers=auth_headers_doe,
    )
    assert response.status_code == 403


async def test_send_verification_sms_for_non_existing_request(
    rest: RestFixture, auth_headers_steward: dict[str, str]
):
    """Test that sending a verification SMS for an unknown request fails."""
    response = await rest.rest_client.post(
        f"/access-requests/{uuid4()}/verification-sms",
        json=SMS_DATA,
        headers=auth_headers_steward,
    )
    assert response.status_code == 404


@pytest.mark.parametrize("phone", ["01512 3456789", "+49 6221 42 4242"])
async def test_send_verification_sms_with_invalid_phone(
    rest: RestFixture, auth_headers_steward: dict[str, str], phone: str
):
    """Test that a phone number without prefix or a landline number is rejected."""
    response = await rest.rest_client.post(
        f"/access-requests/{uuid4()}/verification-sms",
        json={**SMS_DATA, "phone": phone},
        headers=auth_headers_steward,
    )
    assert response.status_code == 422


async def test_create_access_request_with_the_ls_login_email(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """A request whose contact e-mail is the LS Login e-mail needs no verification
    and gets no verification date.
    """
    client = rest.rest_client
    response = await client.post(
        "/access-requests",
        json={**CREATION_DATA, "email": AUTH_CLAIMS_DOE["email"].upper()},
        headers=auth_headers_doe,
    )
    assert response.status_code == 201
    access_request_id = response.json()

    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )
    assert response.status_code == 200
    assert response.json()["contact_email_verified_at"] is None
    assert response.json()["contact_email_is_login_email"] is True


async def test_create_access_request_with_a_verified_email(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """A request whose contact e-mail differs from the LS Login e-mail gets the
    date on which the requester verified it.
    """
    client = rest.rest_client
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()

    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )
    assert response.status_code == 200
    request = response.json()
    assert request["email"] == CREATION_DATA["email"] != AUTH_CLAIMS_DOE["email"]
    assert request["contact_email_verified_at"] == isoformat(CONTACT_EMAIL_VERIFIED_AT)
    assert request["contact_email_is_login_email"] is False


async def test_create_access_request_with_an_unverified_email(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """A request whose contact e-mail is neither the LS Login e-mail nor verified
    is rejected with its own error, and nothing is stored.
    """
    client = rest.rest_client
    response = await client.post(
        "/access-requests",
        json={**CREATION_DATA, "email": "other@john-doe.name"},
        headers=auth_headers_doe,
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "The contact e-mail address is not verified"

    response = await client.get("/access-requests", headers=auth_headers_doe)
    assert response.status_code == 200
    assert response.json() == []


async def test_create_access_request_with_an_expired_email(
    rest: RestFixture, auth_headers_doe: dict[str, str], mongodb: MongoDbFixture
):
    """A request whose contact e-mail verification has expired is rejected."""
    mongodb.client[rest.config.db_name]["contactEmails"].update_one(
        {"email": CREATION_DATA["email"]},
        {"$set": {"verified_at": DATE_NOW - timedelta(days=366)}},
    )
    response = await rest.rest_client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 409


async def test_client_cannot_set_the_verification_date(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """The verification date is set by the service, never by the client."""
    response = await rest.rest_client.post(
        "/access-requests",
        json={
            **CREATION_DATA,
            "email": "other@john-doe.name",
            "contact_email_verified_at": isoformat(DATE_NOW),
        },
        headers=auth_headers_doe,
    )
    assert response.status_code == 422


async def _send_code(rest: RestFixture, headers: dict[str, str], email: str) -> str:
    """Send a code to the given address and return the code from the event."""
    config = rest.config
    async with rest.kafka.record_events(
        in_topic=config.contact_email_code_topic
    ) as recorder:
        response = await rest.rest_client.post(
            "/contact-emails/codes", json={"email": email}, headers=headers
        )
        assert response.status_code == 204
    assert len(recorder.recorded_events) == 1
    event = recorder.recorded_events[0]
    assert event.type_ == config.contact_email_code_type
    code = event.payload["code"]
    assert isinstance(code, str)
    return code


async def test_verify_contact_email_and_use_it(
    rest: RestFixture, auth_headers_doe: dict[str, str], mongodb: MongoDbFixture
):
    """Test the whole flow: send a code, confirm it, list the address, use it."""
    client = rest.rest_client
    config = rest.config
    email = "Jane.Doe@Example.ORG"

    async with rest.kafka.record_events(
        in_topic=config.contact_email_code_topic
    ) as recorder:
        response = await client.post(
            "/contact-emails/codes", json={"email": email}, headers=auth_headers_doe
        )
        assert response.status_code == 204
    assert len(recorder.recorded_events) == 1
    event = recorder.recorded_events[0]
    assert event.type_ == "contact_email_code"
    # the key must not hold the address, since keys are more widely visible
    assert event.key == f"contact-email-{ID_OF_JOHN_DOE}"
    code = event.payload["code"]
    assert isinstance(code, str) and len(code) == 6
    assert event.payload == {
        "user_id": ID_OF_JOHN_DOE,
        "email": "jane.doe@example.org",
        "code": code,
    }

    # only a salted hash of the code is stored, in no collection the plain code
    db = mongodb.client[config.db_name]
    pending = db["contactEmailCodes"].find_one({"email": "jane.doe@example.org"})
    assert pending
    assert pending["attempts"] == 0
    assert len(pending["code_hash"]) > 32
    for collection in db.list_collection_names():
        assert code not in str(list(db[collection].find())), collection

    response = await client.post(
        "/contact-emails",
        json={"email": email, "code": f" {code.lower()} "},
        headers=auth_headers_doe,
    )
    assert response.status_code == 201
    verified = response.json()
    assert verified["email"] == "jane.doe@example.org"
    assert verified["id"] == str(uuid5(UUID(ID_OF_JOHN_DOE), verified["email"]))
    assert_same_datetime(verified["verified_at"], isoformat(now_utc_ms_prec()))
    assert iso2timestamp(verified["valid_until"]) - iso2timestamp(
        verified["verified_at"]
    ) == pytest.approx(ONE_YEAR.total_seconds())

    # the code is used up, but sending it again, as by a double click, succeeds
    assert db["contactEmailCodes"].count_documents({}) == 0
    response = await client.post(
        "/contact-emails", json={"email": email, "code": code}, headers=auth_headers_doe
    )
    assert response.status_code == 201
    assert response.json() == verified

    response = await client.get("/contact-emails", headers=auth_headers_doe)
    assert response.status_code == 200
    assert response.json() == [
        verified,
        {
            "id": str(CONTACT_EMAIL_ID),
            "email": CREATION_DATA["email"],
            "verified_at": isoformat(CONTACT_EMAIL_VERIFIED_AT),
            "valid_until": isoformat(CONTACT_EMAIL_VERIFIED_AT + ONE_YEAR),
        },
    ]

    response = await client.post(
        "/access-requests",
        json={**CREATION_DATA, "email": email},
        headers=auth_headers_doe,
    )
    assert response.status_code == 201
    response = await client.get(
        f"/access-requests/{response.json()}", headers=auth_headers_doe
    )
    assert response.json()["contact_email_verified_at"] == verified["verified_at"]


async def test_list_includes_expired_addresses(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
    mongodb: MongoDbFixture,
):
    """The list holds the user's own addresses, the expired ones included."""
    expired_at = DATE_NOW - timedelta(days=500)
    mongodb.client[rest.config.db_name]["contactEmails"].update_one(
        {"email": CREATION_DATA["email"]}, {"$set": {"verified_at": expired_at}}
    )
    response = await rest.rest_client.get("/contact-emails", headers=auth_headers_doe)
    assert response.status_code == 200
    assert response.json() == [
        {
            "id": str(CONTACT_EMAIL_ID),
            "email": CREATION_DATA["email"],
            "verified_at": isoformat(expired_at),
            "valid_until": isoformat(expired_at + ONE_YEAR),
        }
    ]

    response = await rest.rest_client.get(
        "/contact-emails", headers=auth_headers_steward
    )
    assert response.status_code == 200
    assert response.json() == []


async def test_send_code_to_an_address_that_needs_none(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """No code is sent to the LS Login e-mail or to an unexpired verified address."""
    for email in (AUTH_CLAIMS_DOE["email"].upper(), CREATION_DATA["email"]):
        response = await rest.rest_client.post(
            "/contact-emails/codes", json={"email": email}, headers=auth_headers_doe
        )
        assert response.status_code == 409


async def test_send_too_many_codes(rest: RestFixture, auth_headers_doe: dict[str, str]):
    """Only the configured number of codes per user can be sent in 24 hours,
    across all addresses.
    """
    per_day = rest.config.contact_email_codes_per_day
    for n in range(per_day):
        await _send_code(rest, auth_headers_doe, f"address{n}@example.org")
    response = await rest.rest_client.post(
        "/contact-emails/codes",
        json={"email": "one-more@example.org"},
        headers=auth_headers_doe,
    )
    assert response.status_code == 429


async def test_confirm_wrong_and_missing_codes(
    rest: RestFixture, auth_headers_doe: dict[str, str]
):
    """Wrong codes are refused until the code is voided after the last attempt."""
    client = rest.rest_client
    email = "jane@example.org"

    response = await client.post(
        "/contact-emails",
        json={"email": email, "code": "AB23CD"},
        headers=auth_headers_doe,
    )
    assert response.status_code == 410

    code = await _send_code(rest, auth_headers_doe, email)
    wrong_code = "AB23CD" if code != "AB23CD" else "AB23CE"
    max_attempts = rest.config.contact_email_code_max_attempts
    for _ in range(max_attempts - 1):
        response = await client.post(
            "/contact-emails",
            json={"email": email, "code": wrong_code},
            headers=auth_headers_doe,
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "The verification code is not correct"
    response = await client.post(
        "/contact-emails",
        json={"email": email, "code": wrong_code},
        headers=auth_headers_doe,
    )
    assert response.status_code == 429

    response = await client.post(
        "/contact-emails", json={"email": email, "code": code}, headers=auth_headers_doe
    )
    assert response.status_code == 410


async def test_confirm_an_expired_code(
    rest: RestFixture, auth_headers_doe: dict[str, str], mongodb: MongoDbFixture
):
    """An expired code is refused, even before the database has purged it."""
    email = "jane@example.org"
    code = await _send_code(rest, auth_headers_doe, email)
    mongodb.client[rest.config.db_name]["contactEmailCodes"].update_one(
        {"email": email}, {"$set": {"expires": DATE_NOW - timedelta(seconds=1)}}
    )
    response = await rest.rest_client.post(
        "/contact-emails", json={"email": email, "code": code}, headers=auth_headers_doe
    )
    assert response.status_code == 410


async def test_contact_email_endpoints_need_authentication(rest: RestFixture):
    """All contact e-mail endpoints need an authenticated user."""
    client = rest.rest_client
    response = await client.get("/contact-emails")
    assert response.status_code == 401
    response = await client.post("/contact-emails/codes", json={"email": "a@b.org"})
    assert response.status_code == 401
    response = await client.post(
        "/contact-emails", json={"email": "a@b.org", "code": "AB23CD"}
    )
    assert response.status_code == 401
    response = await client.delete(f"/contact-emails/{CONTACT_EMAIL_ID}")
    assert response.status_code == 401


async def test_remove_contact_email(
    rest: RestFixture,
    auth_headers_doe: dict[str, str],
    auth_headers_steward: dict[str, str],
    mongodb: MongoDbFixture,
):
    """A user removes an own address by its ID, with the code pending for it,
    while requests made with the address keep it; another user's ID is not found.
    """
    client = rest.rest_client
    db = mongodb.client[rest.config.db_name]
    response = await client.post(
        "/access-requests", json=CREATION_DATA, headers=auth_headers_doe
    )
    assert response.status_code == 201
    access_request_id = response.json()
    # the verification has expired, and a new code is pending
    db["contactEmails"].update_one(
        {"_id": CONTACT_EMAIL_ID},
        {"$set": {"verified_at": DATE_NOW - timedelta(days=500)}},
    )
    await _send_code(rest, auth_headers_doe, CREATION_DATA["email"])
    assert db["contactEmailCodes"].count_documents({"_id": CONTACT_EMAIL_ID}) == 1

    # neither an ID of another user nor one that does not exist is found
    for contact_email_id, headers in (
        (CONTACT_EMAIL_ID, auth_headers_steward),
        (uuid4(), auth_headers_doe),
    ):
        response = await client.delete(
            f"/contact-emails/{contact_email_id}", headers=headers
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "The contact e-mail address was not found"
    assert db["contactEmails"].count_documents({"_id": CONTACT_EMAIL_ID}) == 1

    response = await client.delete(
        f"/contact-emails/{CONTACT_EMAIL_ID}", headers=auth_headers_doe
    )
    assert response.status_code == 204
    assert db["contactEmails"].count_documents({}) == 0
    assert db["contactEmailCodes"].count_documents({}) == 0
    response = await client.get("/contact-emails", headers=auth_headers_doe)
    assert response.json() == []
    response = await client.delete(
        f"/contact-emails/{CONTACT_EMAIL_ID}", headers=auth_headers_doe
    )
    assert response.status_code == 404

    response = await client.get(
        f"/access-requests/{access_request_id}", headers=auth_headers_doe
    )
    request = response.json()
    assert request["email"] == CREATION_DATA["email"]
    assert request["contact_email_verified_at"] == isoformat(CONTACT_EMAIL_VERIFIED_AT)

    response = await client.delete(
        "/contact-emails/not-an-id", headers=auth_headers_doe
    )
    assert response.status_code == 422


async def test_contact_email_collections_have_indexes(
    rest: RestFixture, mongodb: MongoDbFixture
):
    """The collections have the unique and the purging indexes."""
    db = mongodb.client[rest.config.db_name]

    def index_options(collection: str) -> dict[str, Mapping[str, Any]]:
        return {
            "+".join(index["key"]): index for index in db[collection].list_indexes()
        }

    verified = index_options("contactEmails")
    assert "user_id" in verified
    assert verified["purge_at"]["expireAfterSeconds"] == 0
    pending = index_options("contactEmailCodes")
    assert set(pending) == {"_id", "expires"}
    assert pending["expires"]["expireAfterSeconds"] == 0
    sent = index_options("sentContactEmailCodes")
    assert sent["sent"]["expireAfterSeconds"] == 24 * 60 * 60
    assert "user_id" in sent
