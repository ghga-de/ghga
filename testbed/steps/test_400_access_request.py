# Copyright 2021 - 2024 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
# for the German Human Genome-Phenome Archive (GHGA)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Step definitions for requesting access in the frontend"""

import random
from datetime import UTC, datetime, timedelta
from string import ascii_uppercase, digits
from time import sleep
from typing import Any

from ghga_service_commons.utils.utc_dates import now_as_utc

from .conftest import (
    JointFixture,
    Notification,
    Response,
    StateStorage,
    fetch_data_stewardship,
    given,
    parse,
    restore_data_stewardship,
    scenarios,
    then,
    when,
)
from .conftest_1x import wait_for_sms
from .utils import DAC_PHONE_NUMBER

scenarios("../features/400_access_request.feature")

# A shortened form of the text the portal's dialog prefills; ARS takes any text
# that holds the code
DAC_SMS_TEXT = (
    "GHGA: Please enter verification code {code} in the helpdesk ticket"
    " to confirm DAC approval."
)

# The answers to the access request form, with every follow-up question triggered
ACCESS_REQUEST_FORM: dict[str, Any] = {
    "version": 1,
    "requester": {
        "institution": {
            "name": "German Cancer Research Center",
            "ror_id": "https://ror.org/04cdgtt98",
        },
        "department": "Division of Genome Research",
        "street": "Im Neuenheimer Feld 280",
        "postcode": "69120",
        "city": "Heidelberg",
        "country": "DE",
        "is_responsible_investigator": False,
        "responsible_investigator": {
            "name": "Prof. Dr. Erika Example",
            "email": "erika.example@uni-example.de",
        },
        "orcid": "0000-0002-1825-0097",
    },
    "project": {
        "title": "Germline variants and response to chemotherapy",
        "aims": "Find germline variants associated with complete response.",
        "analysis": "Association tests, with the results published.",
        "keywords": ["germline variants", "chemotherapy"],
        "lay_summary": "We look for inherited differences that change how tumours"
        " respond to chemotherapy.",
        "purpose": "DS",
        "disease": "breast cancer (MONDO:0007254)",
        "commercial": False,
    },
    "ethics": {
        "status": "approved",
        "committee": "Ethics Committee of the Medical Faculty Heidelberg",
        "approval_date": "2026-03-14T23:00:00Z",
        "reference": "S-123/2026",
    },
    "data_handling": {
        "location": "cloud",
        "cloud_provider": "de.NBI Cloud",
        "cloud_region": "Heidelberg",
        "environment": "Encrypted virtual machine with 64 cores and 512 GB RAM.",
        "security_confirmed": True,
        "has_data_protection_concept": True,
        "dpo": {"name": "Dr. Data Protector", "email": "dpo@uni-example.de"},
        "it_security": {"name": "IT Security Team", "email": "it@uni-example.de"},
    },
}


def contains_answers(actual: Any, expected: Any) -> bool:
    """Check that the actual answers contain the expected ones.

    The service also returns the optional answers that were left out, as None.
    """
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            contains_answers(actual.get(key), value) for key, value in expected.items()
        )
    return actual == expected


@when(
    parse('"{full_name}" requests access to the test dataset "{alias}"'),
    target_fixture="response",
)
def request_access_for_dataset(full_name: str, alias: str, fixtures: JointFixture):
    return submit_access_request(full_name, alias, fixtures)


def submit_access_request(
    full_name: str, alias: str, fixtures: JointFixture, email: str | None = None
) -> Response:
    """Submit an access request with the form answers and the phone IVA.

    The contact email is the LS Login email unless another one is given.
    """
    iva = fixtures.state.get_state("Phone iva")
    assert iva["id"]
    session = fixtures.auth.get_saved_session(
        name=full_name, state_store=fixtures.state
    )
    assert session
    headers = fixtures.auth.headers(session=session)
    datasets = fixtures.state.get_state("all available datasets")
    assert alias in datasets
    dataset_id = datasets[alias]["accession"]
    url = f"{fixtures.config.ars_url}/access-requests"
    date_now = now_as_utc()
    data = {
        "user_id": session.user_id,
        "iva_id": iva["id"],
        "dataset_id": dataset_id,
        "email": email or session.email,
        "request_text": "Can I access the test dataset?",
        "access_starts": date_now.isoformat(),
        "access_ends": (date_now + timedelta(days=365)).isoformat(),
        "form": ACCESS_REQUEST_FORM,
    }

    return fixtures.http.post(url, headers=headers, json=data)


@then("the email lists the form answers")
def check_form_answers_in_email(fixtures: JointFixture, notification: Notification):
    """Check that the email lists the answers, the IVA, the LS Login ID and the note."""
    text = notification.body_text
    iva = fixtures.state.get_state("Phone iva")
    expected_lines = [
        f"LS Login ID: {fixtures.auth.get_sub('Dr. John Doe')}",
        f"IVA ID: {iva['id']}",
        f"IVA type: SMS\nIVA value: {iva['value']}",
        "Institution: German Cancer Research Center (https://ror.org/04cdgtt98)",
        "Responsible investigator: name: Prof. Dr. Erika Example",
        "Project title: Germline variants and response to chemotherapy",
        "Disease: breast cancer (MONDO:0007254)",
        # The start of the day in Europe/Berlin, which is the day before in UTC
        "Approval date: 2026-03-15",
        "Cloud provider: de.NBI Cloud",
        "IT security officer: email: it@uni-example.de",
        "Note to the DAC:\nCan I access the test dataset?",
    ]
    for line in expected_lines:
        assert line in text, f"{line!r} is missing in the email:\n{text}"


@when(
    parse('"{full_name}" updates "{field}" of the request to "{value}"'),
    target_fixture="response",
)
def update_access_request(
    full_name: str, field: str, value: str, fixtures: JointFixture, requests
):
    assert len(requests) == 1
    session = fixtures.auth.get_saved_session(
        name=full_name, state_store=fixtures.state
    )
    headers = fixtures.auth.headers(session=session)
    assert session
    field_key = field.lower().replace(" ", "_")
    data = {field_key: value}
    access_request_id = requests[0]["id"]
    url = f"{fixtures.config.ars_url}/access-requests/{access_request_id}"
    return fixtures.http.patch(url, headers=headers, json=data)


@when(
    parse('"{full_name}" sends a verification code to the DAC'),
    target_fixture="response",
)
def send_verification_sms(full_name: str, fixtures: JointFixture, requests) -> Response:
    """Send a new verification code for the request and keep it in the state."""
    assert len(requests) == 1
    session = fixtures.auth.get_saved_session(
        name=full_name, state_store=fixtures.state
    )
    headers = fixtures.auth.headers(session=session)
    assert session
    # six uppercase letters or digits, like the IVA SMS code; ARS takes 4 to 16
    # letters or digits
    code = "".join(random.choices(ascii_uppercase + digits, k=6))
    fixtures.state.set_state("DAC verification code", code)
    access_request_id = requests[0]["id"]
    url = (
        f"{fixtures.config.ars_url}/access-requests/{access_request_id}"
        "/verification-sms"
    )
    data = {
        "phone": DAC_PHONE_NUMBER,
        "text": DAC_SMS_TEXT.format(code=code),
        "code": code,
    }
    return fixtures.http.post(url, headers=headers, json=data)


@then("the DAC receives an SMS with the verification code")
def check_dac_sms(fixtures: JointFixture):
    """Check that the DAC number received the steward's text unchanged."""
    code = fixtures.state.get_state("DAC verification code")
    sms = wait_for_sms("the DAC", DAC_PHONE_NUMBER, fixtures)
    assert sms["text"] == DAC_SMS_TEXT.format(code=code), sms


@then("the internal note of the request records the verification code")
def check_note_records_code(fixtures: JointFixture, requests):
    """Check that the stored note holds the code the steward compares later."""
    assert len(requests) == 1
    code = fixtures.state.get_state("DAC verification code")
    note = requests[0]["internal_note"] or ""
    assert f"Verification code {code} sent" in note, note


@when(
    parse('"{full_name}" fetches the list of access requests for "{alias}"'),
    target_fixture="response",
)
def fetch_access_requests(fixtures: JointFixture, full_name: str, alias: str | None):
    session = fixtures.auth.get_saved_session(
        name=full_name, state_store=fixtures.state
    )
    headers = fixtures.auth.headers(session=session)
    url = f"{fixtures.config.ars_url}/access-requests"

    params = {}
    if alias and alias != "all":
        datasets = fixtures.state.get_state("all available datasets")
        assert alias in datasets
        dataset_id = datasets[alias]["accession"]
        params["dataset_id"] = dataset_id
    return fixtures.http.get(url, headers=headers, params=params)


@then(
    parse('there is one request for test dataset "{alias}" from "{name}"'),
    target_fixture="requests",
)
def there_is_one_request(
    alias: str,
    name: str,
    state: StateStorage,
    response: Response,
):
    datasets = state.get_state("all available datasets")
    assert alias in datasets
    dataset_id = datasets[alias]["accession"]
    requests = response.json()
    requests = [
        request
        for request in requests
        if request["dataset_id"] == dataset_id and request["full_user_name"] == name
    ]
    assert len(requests) == 1
    return requests


@when(
    parse('"{approver_name}" allows the pending requests from "{requester_name}"'),
    target_fixture="allowed_requests",
)
def allow_pending_request(
    approver_name: str, requester_name: str, fixtures: JointFixture
):
    url = f"{fixtures.config.ars_url}/access-requests"
    session = fixtures.auth.get_saved_session(
        name=approver_name, state_store=fixtures.state
    )
    headers = fixtures.auth.headers(session=session)
    response = fixtures.http.get(url, headers=headers)
    assert response.status_code == 200
    requests = response.json()
    requests = [
        request
        for request in requests
        if request["status"] == "pending"
        and request["full_user_name"] == requester_name
    ]
    assert len(requests) == 2  # both for DS_A and DS_B
    for request in requests:
        request_id = request["id"]
        url = f"{fixtures.config.ars_url}/access-requests/{request_id}"
        data = {"status": "allowed"}
        response = fixtures.http.patch(url, headers=headers, json=data)
        assert response.status_code == 204, f"Failed to allow request {response.text}"
    return requests


@then("the user have access to the two test datasets")
def user_has_access_to_datasets(fixtures: JointFixture, allowed_requests):
    assert len(allowed_requests) == 2
    available_datasets = fixtures.state.get_state("all available datasets")
    requested_datasets = [request["dataset_id"] for request in allowed_requests]
    datasets_with_access = {
        alias: dataset["accession"]
        for alias, dataset in available_datasets.items()
        if dataset["accession"] in requested_datasets
    }
    fixtures.state.set_state("datasets users can access", datasets_with_access)


@then(parse('the request for dataset "{alias}" holds the form answers'))
def request_holds_form_answers(alias: str, fixtures: JointFixture, requests):
    datasets = fixtures.state.get_state("all available datasets")
    assert alias in datasets
    dataset_id = datasets[alias]["accession"]
    requests = [request for request in requests if request["dataset_id"] == dataset_id]
    assert len(requests) == 1
    assert contains_answers(requests[0]["form"], ACCESS_REQUEST_FORM)


@then(parse('the "{field}" of the request for dataset "{alias}" is "{value}"'))
def there_are_access_requests(
    field: str, alias: str, value: str, fixtures: JointFixture, requests
):
    datasets = fixtures.state.get_state("all available datasets")
    _field = field.lower().replace(" ", "_")
    assert alias in datasets
    dataset_id = datasets[alias]["accession"]
    requests = [request for request in requests if request["dataset_id"] == dataset_id]
    assert len(requests) == 1
    request = requests[0]
    assert request[_field] == value
    fixtures.state.set_state(f"access request {alias} {_field}", value)
