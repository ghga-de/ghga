# Copyright 2021 - 2026 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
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

"""Step definitions for verifying a contact email and using it in an access request"""

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .conftest import (
    JointFixture,
    Notification,
    Response,
    StateStorage,
    given,
    parse,
    scenarios,
    then,
    wait_for_email,
    when,
)
from .test_400_access_request import fetch_access_requests, submit_access_request

scenarios("../features/401_contact_email_verification.feature")

# Another address of John Doe than his LS Login email
CONTACT_EMAIL = "john.doe.lab@home.org"

# A verification code: 6 letters and digits without the ambiguous ones (O, I, 0, 1),
# with at least 2 letters and 2 digits, so no word or number of the email text matches
CODE_PATTERN = re.compile(
    r"\b(?=[A-Z2-9]*[A-Z][A-Z2-9]*[A-Z])(?=[A-Z2-9]*\d[A-Z2-9]*\d)[A-HJ-NP-Z2-9]{6}\b"
)

# NOS shows the verification day in the time zone of the data stewards
LOCAL_TIME_ZONE = ZoneInfo("Europe/Berlin")


def user_headers(full_name: str, fixtures: JointFixture) -> dict[str, str]:
    """Get the headers of the saved session of the user."""
    session = fixtures.auth.get_saved_session(
        name=full_name, state_store=fixtures.state
    )
    assert session, f"No session found for {full_name}"
    return fixtures.auth.headers(session=session)


def list_contact_emails(fixtures: JointFixture) -> list[dict[str, Any]]:
    """List the contact emails John Doe has verified."""
    response = fixtures.http.get(
        f"{fixtures.config.ars_url}/contact-emails",
        headers=user_headers("Dr. John Doe", fixtures),
    )
    assert response.status_code == 200, response.text
    return response.json()


@given("no contact email has been verified yet")
def no_contact_email_verified(fixtures: JointFixture):
    """Remove the verified contact emails and the codes sent.

    Removing the records of sent codes also lifts the daily limit of codes,
    so the feature can run again on the same day.
    """
    config = fixtures.config
    fixtures.mongo.empty_databases(
        config.ars_db_name,
        collection_names=[
            config.ars_contact_emails_collection,
            config.ars_contact_email_codes_collection,
            config.ars_sent_contact_email_codes_collection,
        ],
    )
    # a run that failed before its request was denied left it pending
    fixtures.mongo.remove_documents(
        config.ars_db_name,
        config.ars_access_requests_collection,
        query={"email": CONTACT_EMAIL},
    )
    fixtures.state.unset_state("verified contact email")


@when(
    parse('"{full_name}" asks for a code for the contact email'),
    target_fixture="response",
)
def ask_for_code(full_name: str, fixtures: JointFixture) -> Response:
    return fixtures.http.post(
        f"{fixtures.config.ars_url}/contact-emails/codes",
        headers=user_headers(full_name, fixtures),
        json={"email": CONTACT_EMAIL},
    )


@then(
    parse('"{notification_type}" email was sent to the contact email'),
    target_fixture="notification",
)
def check_email_sent_to_contact_email(
    notification_type: str, fixtures: JointFixture
) -> Notification:
    """Check that the email went to the contact email and not to the LS Login email."""
    notification = wait_for_email(notification_type, CONTACT_EMAIL, fixtures)
    ls_login_email = fixtures.auth.get_email("Dr. John Doe")
    assert notification.recipients == [CONTACT_EMAIL]
    assert ls_login_email not in notification.cc
    return notification


@when(
    parse('"{full_name}" enters the code from the email'),
    target_fixture="response",
)
def enter_code(
    full_name: str, fixtures: JointFixture, notification: Notification
) -> Response:
    codes = CODE_PATTERN.findall(notification.body_text)
    assert len(codes) == 1, f"Expected one code in the email:\n{notification.body_text}"
    response = fixtures.http.post(
        f"{fixtures.config.ars_url}/contact-emails",
        headers=user_headers(full_name, fixtures),
        json={"email": CONTACT_EMAIL, "code": codes[0]},
    )
    if response.status_code == 201:
        fixtures.state.set_state("verified contact email", response.json())
    return response


@then("the contact email is listed as verified")
def contact_email_listed(fixtures: JointFixture):
    verified = fixtures.state.get_state("verified contact email")
    assert verified["email"] == CONTACT_EMAIL
    assert verified["id"]
    assert list_contact_emails(fixtures) == [verified]


@then("no contact email is listed as verified")
def no_contact_email_listed(fixtures: JointFixture):
    assert list_contact_emails(fixtures) == []


@when(
    parse(
        '"{full_name}" requests access to the test dataset "{alias}"'
        " with the contact email"
    ),
    target_fixture="response",
)
def request_access_with_contact_email(
    full_name: str, alias: str, fixtures: JointFixture
) -> Response:
    return submit_access_request(full_name, alias, fixtures, email=CONTACT_EMAIL)


def verification_day(state: StateStorage) -> str:
    """Get the day the contact email was verified, as NOS shows it."""
    verified = state.get_state("verified contact email")
    verified_at = datetime.fromisoformat(verified["verified_at"])
    return verified_at.astimezone(LOCAL_TIME_ZONE).date().isoformat()


@then("the email has the contact email in copy with its verification date")
def check_contact_email_in_copy(fixtures: JointFixture, notification: Notification):
    """Check that the requester's copy goes to the contact email, which the email
    shows with its verification date.
    """
    assert notification.cc == [CONTACT_EMAIL]
    assert fixtures.auth.get_email("Dr. John Doe") not in notification.recipients
    line = f"{CONTACT_EMAIL} (verified on {verification_day(fixtures.state)})"
    assert line in notification.body_text, (
        f"{line!r} is missing in the email:\n{notification.body_text}"
    )


@when(
    parse('"{full_name}" removes the contact email'),
    target_fixture="response",
)
def remove_contact_email(full_name: str, fixtures: JointFixture) -> Response:
    verified = fixtures.state.get_state("verified contact email")
    return fixtures.http.delete(
        f"{fixtures.config.ars_url}/contact-emails/{verified['id']}",
        headers=user_headers(full_name, fixtures),
    )


@when(
    parse('"{full_name}" fetches the list of access requests for "{alias}"'),
    target_fixture="response",
)
def fetch_requests(full_name: str, alias: str, fixtures: JointFixture) -> Response:
    # the step of feature 400 is bound to its own module
    return fetch_access_requests(fixtures, full_name, alias)


@then(
    parse('there is one "{status}" request for test dataset "{alias}" from "{name}"'),
    target_fixture="access_request",
)
def there_is_one_request_with_status(
    status: str, alias: str, name: str, state: StateStorage, response: Response
) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    dataset_id = state.get_state("all available datasets")[alias]["accession"]
    requests = [
        request
        for request in response.json()
        if request["dataset_id"] == dataset_id
        and request["full_user_name"] == name
        and request["status"] == status
    ]
    assert len(requests) == 1
    return requests[0]


@then("the request has the contact email with its verification date")
def request_has_contact_email(state: StateStorage, access_request: dict[str, Any]):
    verified = state.get_state("verified contact email")
    assert access_request["email"] == CONTACT_EMAIL
    verified_at = access_request["contact_email_verified_at"]
    assert verified_at
    assert datetime.fromisoformat(verified_at) == datetime.fromisoformat(
        verified["verified_at"]
    )


@when(parse('"{full_name}" denies the request'), target_fixture="response")
def deny_request(
    full_name: str, fixtures: JointFixture, access_request: dict[str, Any]
) -> Response:
    return fixtures.http.patch(
        f"{fixtures.config.ars_url}/access-requests/{access_request['id']}",
        headers=user_headers(full_name, fixtures),
        json={"status": "denied"},
    )
