# Copyright 2021 - 2024 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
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

"""Shared steps for the user features with prefix test_1*

Also covers the portal feature 501
"""

import json
import re
import time
from datetime import datetime, timedelta

from fixtures import (  # noqa: RUF100
    Config,
    ConnectorFixture,
    JointFixture,
    Response,
)
from ghga_service_commons.utils.utc_dates import now_as_utc
from pytest_bdd import (  # noqa: RUF100
    given,
    then,
    when,
)

from steps.utils import USER_PHONE_NUMBERS, parse

SMS_TIMEOUT = 15  # seconds to wait for the lox24 mock to receive the SMS
SMS_INTERVAL = 0.1
EXPECTED_SMS_TEXT = r"Your verification code is: [A-Z0-9]{6}"
EXPECTED_SMS_SENDER = "GHGA"


@when(
    parse('"{full_name}" retrieves their user data'),
    target_fixture="response",
)
def user_fetches_own_info(full_name: str, fixtures: JointFixture):
    """Fetches the user data for the given user from the UMS.

    Use session authentication if exist otherwise no authentication.
    """
    sub = fixtures.auth.get_sub(full_name)
    session = fixtures.auth.get_saved_session(
        name=full_name, state_store=fixtures.state
    )
    user_id = session.user_id if session else sub
    url = f"{fixtures.config.ums_url}/users/{user_id}"
    headers = fixtures.auth.headers(session)
    return fixtures.http.get(url, headers=headers)


@then(parse('the expected user data of "{full_name}" is returned'))
def user_gets_id(full_name: str, fixtures: JointFixture, response: Response):
    title, name = fixtures.auth.split_title(full_name)
    email = fixtures.auth.get_email(full_name)
    sub = fixtures.auth.get_sub(full_name)
    user = response.json()
    assert isinstance(user, dict)
    user_id = user["id"]
    assert user_id and "-" in user_id and len(user_id) > 6 and "@" not in user_id
    all_changed_user_data = fixtures.state.get_state("changed user data") or {}
    changed_user_data = all_changed_user_data.get(sub) or {}
    title = changed_user_data.get("title", title)
    email = changed_user_data.get("email", email)
    assert user["name"] == name
    assert user["title"] == title
    assert user["email"] == email
    assert user["ext_id"] == sub
    assert user["status"] == "active"
    registration_date = user.get("registration_date")
    assert registration_date and isinstance(registration_date, str)
    registration_date = registration_date.replace("Z", "+00:00")
    # the data steward has been pre-registered when the test bed first started,
    # but other users should have registered only when this test was running
    registration_timedelta = timedelta(
        seconds=60 * 60 * 24 * 365 if name == "Data Steward" else 60
    )
    assert (
        now_as_utc() - registration_timedelta
        < datetime.fromisoformat(registration_date)
        <= now_as_utc()
    )
    registered_users = fixtures.state.get_state("registered users") or {}
    registered_users[sub] = user_id
    fixtures.state.set_state("registered users", registered_users)


@then(parse('the response error message is "{expected_reason}"'))
def check_reason(expected_reason: str, response: Response):
    assert expected_reason in response.json()["detail"]


@given(parse('the user "{full_name}" is not yet registered'))
def user_not_yet_registered(full_name: str, fixtures: JointFixture):
    registered_users = fixtures.state.get_state("registered users") or {}
    sub = fixtures.auth.get_sub(full_name)
    fixtures.mongo.remove_documents(
        fixtures.config.ums_db_name,
        fixtures.config.ums_users_collection,
        {"ext_id": sub},
    )
    if sub in registered_users:
        del registered_users[sub]
        fixtures.state.set_state("registered users", registered_users)
    assert sub not in registered_users
    changed_user_data = fixtures.state.get_state("changed user data") or {}
    if sub in changed_user_data:
        del changed_user_data[sub]
        fixtures.state.set_state("changed user data", changed_user_data)


@when(parse('"{full_name}" registers as a new user'), target_fixture="response")
def user_registers(full_name: str, fixtures: JointFixture):
    auth = fixtures.auth
    title, name = auth.split_title(full_name)
    email = auth.get_email(name)
    sub = auth.get_sub(name)
    user_data = {
        "name": name,
        "title": title,
        "email": email,
        "ext_id": sub,
    }
    url = f"{fixtures.config.ums_url}/users"
    session = auth.get_saved_session(name=full_name, state_store=fixtures.state)
    headers = auth.headers(session=session)
    return fixtures.http.post(url, json=user_data, headers=headers)


@then(
    parse('"{authorized_user_name}" changes the status of "{user_name}" to "{status}"'),
)
def user_account_inactivation(
    authorized_user_name: str,
    user_name: str,
    status: str,
    fixtures: JointFixture,
):
    auth = fixtures.auth

    user_session = fixtures.auth.get_saved_session(
        name=user_name, state_store=fixtures.state
    )  # Get existing session of active in user
    assert user_session

    user_id = user_session.user_id
    assert user_id

    authorized_user_session = fixtures.auth.get_saved_session(
        name=authorized_user_name, state_store=fixtures.state
    )

    # Change user account status
    assert status in ["active", "inactive"]
    user_data = {
        "status": status,
    }
    url = f"{fixtures.config.ums_url}/users/{user_id}"
    headers = auth.headers(session=authorized_user_session)
    response = fixtures.http.patch(url, json=user_data, headers=headers)
    assert response.status_code == 204, f"Unable to update user status: {response.text}"
    sub = fixtures.auth.get_sub(user_name)
    fixtures.state.set_state(f"status-{sub}", status)


@when(parse('"{name}" tries to log in'), target_fixture="response")
def user_tries_to_login(name: str, fixtures: JointFixture) -> Response:
    sub = fixtures.auth.get_sub(name)
    email = fixtures.auth.get_email(name)
    external_token = fixtures.auth.oidc_login(
        name=name, email=email, sub=sub, valid_seconds=10
    )
    auth_headers = {"Authorization": f"Bearer {external_token}"}
    url = fixtures.config.auth_adapter_url + "/rpc/login"
    return fixtures.http.post(url, headers=auth_headers)


def _sms_requests(fixtures: JointFixture) -> list[dict]:
    """Get the SMS requests the lox24 mock received during the last minute."""
    since = (now_as_utc() - timedelta(minutes=1)).isoformat()
    url = (
        fixtures.config.lox24_mock_url.rstrip("/")
        + f"/__admin/requests?url=/sms&method=POST&since={since}"
    )
    response = fixtures.http.get(url)
    assert response.status_code == 200, response.text
    return response.json().get("requests", [])


def wait_for_sms(recipient: str, phone: str, fixtures: JointFixture) -> dict:
    """Wait until the lox24 mock has received exactly one SMS for the number.

    The SMS must come from GHGA as the sender.
    Returns the body of the request that the notification service sent to the mock.
    """
    slept: float = 0
    requests: list[dict] = []
    while slept < SMS_TIMEOUT:
        requests = [
            r
            for r in _sms_requests(fixtures)
            if json.loads(r["request"]["body"]).get("phone") == phone
        ]
        if requests:
            break
        time.sleep(SMS_INTERVAL)
        slept += SMS_INTERVAL
    assert len(requests) == 1, f"Expected one SMS for {recipient}, got {len(requests)}"
    sms_body = json.loads(requests[0]["request"]["body"])
    assert sms_body.get("sender_id") == EXPECTED_SMS_SENDER, (
        f"SMS sender does not match expected: {sms_body}"
    )
    return sms_body


def check_sms_received_at(full_name: str, phone: str, fixtures: JointFixture) -> str:
    """Check that the number received exactly one SMS with a verification code.

    Returns the verification code from the SMS.
    """
    sms_body = wait_for_sms(full_name, phone, fixtures)
    assert re.search(EXPECTED_SMS_TEXT, sms_body.get("text", "")), (
        f"SMS body does not match expected pattern: {sms_body}"
    )
    return sms_body["text"].split(": ")[1].strip()


@then(
    parse(
        '"{full_name}" receives an SMS at the "{which}" number'
        " for IVA verification code"
    )
)
def check_sms_received_at_which(full_name: str, which: str, fixtures: JointFixture):
    """Check the SMS to the main or the other number of the suite."""
    check_sms_received_at(full_name, USER_PHONE_NUMBERS[which], fixtures)


@then(parse('"{full_name}" receives an SMS for IVA verification code'))
def check_sms_received(full_name: str, fixtures: JointFixture):
    """Check the SMS to the phone address of feature 110 and keep its code."""
    verification_code = check_sms_received_at(
        full_name, USER_PHONE_NUMBERS["main"], fixtures
    )
    # the SMS is only sent for the Phone IVA, so the state key needs no IVA type
    fixtures.state.set_state("Phone iva_verification_code", verification_code)
