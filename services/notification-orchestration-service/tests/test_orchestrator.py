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
"""Tests for event sub/pub"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from logot import Logot, logged
from pydantic import UUID4

from ghga_event_schemas import pydantic_ as event_schemas
from hexkit.providers.akafka.testutils import ExpectedEvent
from nos.adapters.outbound.event_pub import email_key
from nos.core import notifications
from nos.core.orchestrator import NEUTRAL_USER_NAME
from tests.conftest import TEST_USER
from tests.fixtures.joint import JointFixture
from tests.fixtures.utils import (
    ACCESS_REQUEST_ID,
    DATASET_ID,
    FULL_FORM,
    make_access_request,
)

pytestmark = pytest.mark.asyncio()

# Differs from the LS Login email, so that both must reach the data steward notification
CONTACT_EMAIL = "doe@institute.org"

# Late on 8 December in UTC, but already 9 December in Europe/Berlin
VERIFIED_AT = datetime(2026, 12, 8, 23, 30, tzinfo=UTC)


def iva_state_payload(user_id: UUID4, state: event_schemas.IvaState) -> dict[str, Any]:
    """Succinctly create the payload for an IVA state change event."""
    return event_schemas.UserIvaState(
        user_id=user_id,
        state=state,
        value=None,
        type=None,
    ).model_dump()


@pytest.mark.parametrize(
    "user_notification_content, user_kwargs, ds_notification_content, ds_kwargs, status",
    [
        (  # Test access request created
            notifications.ACCESS_REQUEST_CREATED_TO_USER,
            {"dataset_id": DATASET_ID},
            notifications.ACCESS_REQUEST_CREATED_TO_DS,
            {
                "full_user_name": TEST_USER.name,
                "requester_emails": notifications.requester_emails(
                    contact_email=CONTACT_EMAIL,
                    ls_login_email=TEST_USER.email,
                    verified_at=None,
                ),
                "dataset_id": DATASET_ID,
                "dataset_title": "A Great Dataset",
                "dac_alias": "Some DAC",
                "dac_email": "dac@some.org",
                "request_text": "Please grant me access to this data.",
                "request_url": f"https://data.ghga.de/access-request-manager/{ACCESS_REQUEST_ID}",
            },
            "pending",
        ),
        (  # Test access request allowed
            notifications.ACCESS_REQUEST_ALLOWED_TO_USER,
            {
                "dataset_id": DATASET_ID,
                "note_to_requester": "\nThe Data Steward has also included the following note:\nThank you",
            },
            notifications.ACCESS_REQUEST_ALLOWED_TO_DS,
            {
                "full_user_name": TEST_USER.name,
                "dataset_id": DATASET_ID,
                "ticket_id": "#123456",
            },
            "allowed",
        ),
        (  # Test access request denied
            notifications.ACCESS_REQUEST_DENIED_TO_USER,
            {
                "dataset_id": DATASET_ID,
                "note_to_requester": "\nThe Data Steward has also included the following note:\nThank you",
            },
            notifications.ACCESS_REQUEST_DENIED_TO_DS,
            {
                "full_user_name": TEST_USER.name,
                "dataset_id": DATASET_ID,
                "ticket_id": "#123456",
            },
            "denied",
        ),
    ],
    ids=["created", "allowed", "denied"],
)
# The DAC is notified only of requests with a form, which these requests lack
@pytest.mark.parametrize(
    "config_overrides",
    [{}, {"notify_dac_on_access_request": True}],
    ids=["dac-not-notified", "dac-notified"],
)
async def test_access_request(
    joint_fixture: JointFixture,
    user_notification_content: notifications.Notification,
    user_kwargs: dict[str, Any],
    ds_notification_content: notifications.Notification,
    ds_kwargs: dict[str, Any],
    status: str,
):
    """Test that the access request created event is processed correctly.

    Test will also check idempotence.
    """
    test_user = await joint_fixture.user_dao.get_by_id(TEST_USER.user_id)

    user_notification = event_schemas.EmailNotification(
        recipient_email=test_user.email,
        subject=user_notification_content.subject.format(**user_kwargs),
        recipient_name=test_user.name,
        plaintext_body=user_notification_content.text.format(**user_kwargs),
    )

    data_steward_notification = event_schemas.EmailNotification(
        recipient_email=joint_fixture.config.central_data_stewardship_email,
        subject=ds_notification_content.subject.format(**ds_kwargs),
        recipient_name="Data Steward",
        plaintext_body=ds_notification_content.text.format(**ds_kwargs),
    )

    expected = [
        ExpectedEvent(
            payload=user_notification.model_dump(),
            type_=joint_fixture.config.email_notification_type,
            key=email_key(test_user.email),
        ),
        ExpectedEvent(
            payload=data_steward_notification.model_dump(),
            type_=joint_fixture.config.email_notification_type,
            key=email_key(joint_fixture.config.central_data_stewardship_email),
        ),
    ]

    # Create the kafka event that would be published by the access request service
    payload = make_access_request(
        test_user.user_id, status, contact_email=CONTACT_EMAIL
    ).model_dump()
    await joint_fixture.kafka.publish_event(
        payload=payload,
        type_="upserted",
        topic=joint_fixture.config.access_request_topic,
    )

    # Consume the event, triggering the generation of two notifications
    async with joint_fixture.kafka.expect_events(
        events=expected,
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)

    # Publish and consume event again to check idempotence
    await joint_fixture.kafka.publish_event(
        payload=payload,
        type_="upserted",
        topic=joint_fixture.config.access_request_topic,
    )

    async with joint_fixture.kafka.record_events(
        in_topic=joint_fixture.config.notification_topic
    ) as recorder:
        await joint_fixture.event_subscriber.run(forever=False)
    assert not recorder.recorded_events


@pytest.mark.parametrize(
    "status, ds_notification",
    [
        ("allowed", notifications.ACCESS_REQUEST_ALLOWED_TO_DS),
        ("denied", notifications.ACCESS_REQUEST_DENIED_TO_DS),
    ],
    ids=["allowed", "denied"],
)
async def test_access_request_no_ticket_id(
    joint_fixture: JointFixture,
    status: str,
    ds_notification: notifications.Notification,
):
    """Test that the GHGA Ticket ID is set to "Missing" in the data steward notification
    when the access request is published without a ticket ID. Only affects the
    allowed/denied notifications, not the created notification.
    """
    # Create an access request payload and clear out the ticket
    access_request = make_access_request(TEST_USER.user_id, status=status).model_dump()
    access_request["ticket_id"] = ""

    # Publish the access request event
    await joint_fixture.kafka.publish_event(
        payload=access_request,
        type_="upserted",
        topic=joint_fixture.config.access_request_topic,
    )

    # Both allowed/denied notifications use the same kwargs for the data steward
    ds_kwargs = {
        "full_user_name": TEST_USER.name,
        "dataset_id": DATASET_ID,
        "ticket_id": "Missing",
    }

    # Define the event that should be published by the NOS when the trigger is consumed
    expected_notification = event_schemas.EmailNotification(
        recipient_email=joint_fixture.config.central_data_stewardship_email,
        subject=ds_notification.subject.format(**ds_kwargs),
        recipient_name="Data Steward",
        plaintext_body=ds_notification.text.format(**ds_kwargs),
    )

    # Consume the message and check the recorded events to check the subject line
    # of the published notification
    async with joint_fixture.kafka.record_events(
        in_topic=joint_fixture.config.notification_topic
    ) as recorder:
        await joint_fixture.event_subscriber.run(forever=False)
    assert recorder.recorded_events
    assert len(recorder.recorded_events) == 2  # One for the user, one for the ds
    for event in recorder.recorded_events:
        if event.key == email_key(joint_fixture.config.central_data_stewardship_email):
            assert event.payload == expected_notification.model_dump()


async def test_missing_user_id_access_requests(
    joint_fixture: JointFixture, logot: Logot
):
    """Test for error handling in case of invalid user id, specifically for the access
    request events.
    """
    payload = make_access_request(uuid4()).model_dump()
    await joint_fixture.kafka.publish_event(
        payload=payload,
        type_="upserted",
        topic=joint_fixture.config.access_request_topic,
    )

    async with joint_fixture.kafka.record_events(
        in_topic=joint_fixture.config.kafka_dlq_topic, capture_headers=True
    ) as recorder:
        await joint_fixture.event_subscriber.run(forever=False)
    assert recorder.recorded_events
    assert recorder.recorded_events[0].headers is not None
    assert (
        recorder.recorded_events[0].headers.get("exc_class", "") == "MissingUserError"
    )
    logot.assert_logged(
        logged.error(
            "Unable to publish 'Access Request Created' notification as"
            + f" user ID {payload['user_id']!r} was not found in the database."
        )
    )


async def test_missing_user_id_iva_state_changes(
    joint_fixture: JointFixture, logot: Logot
):
    """Test for error handling in case of missing user id, specifically for the IVA
    state change events.
    """
    payloads = (
        iva_state_payload(uuid4(), event_schemas.IvaState.CODE_REQUESTED),
        iva_state_payload(uuid4(), event_schemas.IvaState.CODE_TRANSMITTED),
        iva_state_payload(uuid4(), event_schemas.IvaState.UNVERIFIED),
    )

    event_types = (
        joint_fixture.config.iva_state_changed_type,  # requested
        joint_fixture.config.iva_state_changed_type,  # transmitted
        joint_fixture.config.iva_state_changed_type,  # unverified
    )
    notification_names = (
        "IVA Code Requested",
        "IVA Code Transmitted",
        "IVA Unverified",
    )
    for payload, event_type, notification_name in zip(
        payloads, event_types, notification_names, strict=True
    ):
        await joint_fixture.kafka.publish_event(
            payload=payload,
            type_=event_type,
            topic=joint_fixture.config.iva_state_changed_topic,
        )

        async with joint_fixture.kafka.record_events(
            in_topic=joint_fixture.config.kafka_dlq_topic, capture_headers=True
        ) as recorder:
            await joint_fixture.event_subscriber.run(forever=False)
        assert recorder.recorded_events
        assert recorder.recorded_events[0].headers is not None
        assert (
            recorder.recorded_events[0].headers.get("exc_class", "")
            == "MissingUserError"
        )
        logot.assert_logged(
            logged.error(
                f"Unable to publish '{notification_name}' notification as user"
                + f" ID {payload['user_id']!r} was not found in the database."
            )
        )


@pytest.mark.parametrize(
    "iva_state,expected_user_notification,expected_ds_notification",
    [
        (
            event_schemas.IvaState.CODE_REQUESTED,
            notifications.IVA_CODE_REQUESTED_TO_USER,
            notifications.IVA_CODE_REQUESTED_TO_DS,
        ),
        (
            event_schemas.IvaState.CODE_TRANSMITTED,
            notifications.IVA_CODE_TRANSMITTED_TO_USER,
            None,
        ),
        (
            event_schemas.IvaState.UNVERIFIED,
            notifications.IVA_UNVERIFIED_TO_USER,
            notifications.IVA_UNVERIFIED_TO_DS,
        ),
    ],
)
async def test_iva_state_change(
    joint_fixture: JointFixture,
    iva_state: event_schemas.IvaState,
    expected_user_notification: notifications.Notification | None,
    expected_ds_notification: notifications.Notification | None,
):
    """Test that the IVA state change events are translated into the proper notification.

    This does not check the wording or content of the notifications, only that the
    correct notifications are generated for each state change.
    """
    # Prepare triggering event (the IVA state change event).
    trigger_event = event_schemas.UserIvaState(
        user_id=TEST_USER.user_id,
        state=iva_state,
        value=None,
        type=event_schemas.IvaType.FAX,
    )

    # Publish the trigger event
    await joint_fixture.kafka.publish_event(
        payload=trigger_event.model_dump(),
        type_=joint_fixture.config.iva_state_changed_type,
        topic=joint_fixture.config.iva_state_changed_topic,
        key=str(TEST_USER.user_id),
    )

    # Build a notification payload for the user, if applicable
    user_notification = (
        event_schemas.EmailNotification(
            recipient_email=TEST_USER.email,
            subject=expected_user_notification.subject,
            recipient_name=TEST_USER.name,
            plaintext_body=expected_user_notification.text.format(
                helpdesk_email=joint_fixture.config.helpdesk_email,
            ),
        )
        if expected_user_notification
        else None
    )

    # Build a notification payload for the data steward, if applicable
    data_steward_notification = (
        event_schemas.EmailNotification(
            recipient_email=joint_fixture.config.central_data_stewardship_email,
            subject=expected_ds_notification.subject,
            recipient_name="Data Steward",
            plaintext_body=expected_ds_notification.text.format(
                full_user_name=TEST_USER.name,
                email=TEST_USER.email,
                type=trigger_event.type.value.lower(),
            ),
        )
        if expected_ds_notification
        else None
    )

    if (
        data_steward_notification
        and expected_ds_notification == notifications.IVA_UNVERIFIED_TO_DS
    ):
        assert data_steward_notification.plaintext_body.startswith("\nThe 'fax' IVA")

    # Combine the two notifications into a list of expected events
    expected_events = [
        ExpectedEvent(
            payload=notification.model_dump(),
            type_=joint_fixture.config.email_notification_type,
        )
        for notification in [user_notification, data_steward_notification]
        if notification
    ]

    # Consume the event and verify that the expected events are published
    async with joint_fixture.kafka.expect_events(
        events=expected_events,
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)


async def test_all_ivas_reset(joint_fixture: JointFixture):
    """Test that the 'all IVA invalidated' events are translated into a notification."""
    # Prepare triggering event (the IVA state change event).
    trigger_event = event_schemas.UserIvaState(
        user_id=TEST_USER.user_id,
        state=event_schemas.IvaState.UNVERIFIED,
        value=None,
        type=None,
    )

    # Publish the trigger event
    await joint_fixture.kafka.publish_event(
        payload=trigger_event.model_dump(),
        type_=joint_fixture.config.iva_state_changed_type,
        topic=joint_fixture.config.iva_state_changed_topic,
        key=f"all-{TEST_USER.user_id}",
    )

    # Define the event that should be published by the NOS when the trigger is consumed
    helpdesk_email = joint_fixture.config.helpdesk_email
    expected_notification = event_schemas.EmailNotification(
        recipient_email=TEST_USER.email,
        recipient_name=TEST_USER.name,
        subject="Contact Address Invalidation",
        plaintext_body=f"""
All of your registered contact addresses now need re-verification due to the establishment of a new 2nd authentication factor.

If you have any questions, please contact the GHGA Helpdesk: {helpdesk_email}
""",
    )

    expected_event = ExpectedEvent(
        payload=expected_notification.model_dump(),
        type_=joint_fixture.config.email_notification_type,
    )

    # consume the event and verify that the expected event is published
    async with joint_fixture.kafka.expect_events(
        events=[expected_event],
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)


async def test_second_factor_recreated_notification(joint_fixture: JointFixture):
    """Test that the second factor recreated event is translated into a notification."""
    # Prepare triggering event (the second factor recreated event).
    payload = event_schemas.UserID(user_id=TEST_USER.user_id)

    # Publish the trigger event
    await joint_fixture.kafka.publish_event(
        payload=payload.model_dump(),
        type_=joint_fixture.config.second_factor_recreated_type,
        topic=joint_fixture.config.auth_topic,
        key=str(TEST_USER.user_id),
    )

    # Define the event that should be published by the NOS when the trigger is consumed
    expected_notification_content = (
        notifications.SECOND_FACTOR_RECREATED_TO_USER.formatted(
            helpdesk_email=joint_fixture.config.helpdesk_email
        )
    )

    expected_notification = event_schemas.EmailNotification(
        recipient_email=TEST_USER.email,
        recipient_name=TEST_USER.name,
        subject=expected_notification_content.subject,
        plaintext_body=expected_notification_content.text,
    )

    expected_event = ExpectedEvent(
        payload=expected_notification.model_dump(),
        type_=joint_fixture.config.email_notification_type,
    )

    # consume the event and verify that the expected event is published
    async with joint_fixture.kafka.expect_events(
        events=[expected_event],
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)


async def test_iva_verified_event_sub(joint_fixture: JointFixture):
    """Test that the IVA verified event is quietly ignored. This is a regression test
    for having removed the notification.
    """
    # Prepare triggering event (the IVA state change event).
    iva_event = iva_state_payload(uuid4(), event_schemas.IvaState.VERIFIED)

    # Publish the trigger event
    await joint_fixture.kafka.publish_event(
        payload=iva_event,
        type_=joint_fixture.config.iva_state_changed_type,
        topic=joint_fixture.config.iva_state_changed_topic,
        key=str(TEST_USER.user_id),
    )

    async with joint_fixture.kafka.record_events(
        in_topic=joint_fixture.config.kafka_dlq_topic
    ) as recorder:
        # Run the event subscriber to process the event
        await joint_fixture.event_subscriber.run(forever=False)

    assert not recorder.recorded_events, "IVA Verified event would be sent to DLQ!"


async def test_send_code_via_sms(
    joint_fixture: JointFixture,
):
    """Test that the IVA send code events are translated into the proper notification.

    This does not check the wording or content of the notifications, only that the
    correct notifications are generated for each send code event.
    """
    test_payload = {
        "value": "+491234567890",
        "code": "123456",
        "type": event_schemas.IvaType.PHONE,
        "user_id": str(TEST_USER.user_id),
    }

    # Prepare triggering event (the IVA send code event).
    trigger_event = event_schemas.UserIvaCode(**test_payload)

    # Publish the trigger event
    await joint_fixture.kafka.publish_event(
        payload=trigger_event.model_dump(),
        type_=joint_fixture.config.iva_send_code_type,
        topic=joint_fixture.config.iva_state_changed_topic,
        key=test_payload["user_id"],
    )

    # Build a notification payload for the user
    user_notification = event_schemas.SmsNotification(
        phone=test_payload["value"],
        text=notifications.IVA_SEND_CODE_TRANSMISSION.text.format(
            code=test_payload["code"]
        ),
        contains_code=True,
    )

    # Build the list of expected events
    expected_events = [
        ExpectedEvent(
            payload=user_notification.model_dump(),
            type_=joint_fixture.config.sms_notification_type,
        )
    ]
    # Consume the event and verify that the expected events are published
    async with joint_fixture.kafka.expect_events(
        events=expected_events,
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)


async def test_iva_code_failure_is_dropped(
    joint_fixture: JointFixture, caplog: pytest.LogCaptureFixture
):
    """A failed IVA code event is dropped, not sent to the DLQ, and its log is clean.

    The DLQ would store the plain code and the phone number, so neither may reach it
    or the log.
    """
    payload = {
        "value": "+491234567890",
        "code": "734591",
        "type": "Pigeon",
        "user_id": str(TEST_USER.user_id),
    }
    key = f"iva-{uuid4()}"
    await joint_fixture.kafka.publish_event(
        payload=payload,
        type_=joint_fixture.config.iva_send_code_type,
        topic=joint_fixture.config.iva_state_changed_topic,
        key=key,
    )

    # aiokafka's own debug log traces raw records, so it stays at INFO
    caplog.set_level("INFO")
    for logger in ("nos", "hexkit"):
        caplog.set_level("DEBUG", logger=logger)
    async with (
        joint_fixture.kafka.record_events(
            in_topic=joint_fixture.config.kafka_dlq_topic
        ) as dlq_recorder,
        joint_fixture.kafka.record_events(
            in_topic=joint_fixture.config.notification_topic
        ) as notification_recorder,
    ):
        await joint_fixture.event_subscriber.run(forever=False)

    assert not dlq_recorder.recorded_events
    assert not notification_recorder.recorded_events
    dropped = [r for r in caplog.records if "Dropped" in r.getMessage()]
    assert [r.levelname for r in dropped] == ["ERROR"]
    assert f"with key {key} after EventSchemaValidationError" in caplog.text
    assert payload["code"] not in caplog.text
    assert payload["value"] not in caplog.text


async def test_access_request_with_form_is_stored(joint_fixture: JointFixture):
    """An access request with a form, including its dates, can be stored."""
    form = event_schemas.AccessRequestForm.model_validate(
        {
            "requester": {
                "institution": {"name": "Example University"},
                "street": "Example Street 1",
                "postcode": "12345",
                "city": "Example City",
                "country": "DE",
                "is_responsible_investigator": True,
            },
            "project": {
                "title": "A project",
                "aims": "Some aims.",
                "analysis": "Some analysis.",
                "lay_summary": "Some summary.",
                "purpose": "HMB",
                "commercial": False,
            },
            "ethics": {
                "status": "approved",
                "committee": "Some committee",
                "approval_date": "2026-01-14T23:00:00Z",
                "reference": "S-1/2026",
            },
            "data_handling": {
                "location": "hpc",
                "environment": "Institutional HPC cluster.",
                "security_confirmed": True,
                "has_data_protection_concept": False,
                "dpo": {"name": "Dr. Data Protector", "email": "dpo@example.org"},
                "it_security": {"email": "it@example.org"},
            },
        }
    )
    access_request = make_access_request(TEST_USER.user_id).model_copy(
        update={"form": form}
    )

    await joint_fixture.orchestrator.upsert_access_request(
        access_request=access_request
    )

    db = joint_fixture.mongodb.client[joint_fixture.config.db_name]
    stored = db["accessRequests"].find_one({"_id": access_request.id})
    assert stored
    assert stored["form"]["ethics"]["approval_date"] == datetime(
        2026, 1, 14, 23, tzinfo=UTC
    )


@pytest.mark.parametrize(
    "ls_login_id",
    [None, "test.user@lifescience-ri.eu"],
    ids=["stored-without-ls-login-id", "with-ls-login-id"],
)
async def test_access_request_created_with_form(
    joint_fixture: JointFixture, ls_login_id: str | None
):
    """Only the email to the data steward lists the answers to the form.

    The LS Login ID is listed with them when NOS knows it.
    """
    if ls_login_id:
        await joint_fixture.user_dao.upsert(
            TEST_USER.model_copy(update={"ext_id": ls_login_id})
        )
    access_request = make_access_request(
        TEST_USER.user_id, contact_email=CONTACT_EMAIL
    ).model_copy(update={"form": FULL_FORM, "iva_id": uuid4()})
    answers = notifications.form_answers(
        access_request=access_request,
        form=FULL_FORM,
        full_user_name=TEST_USER.name,
        email=CONTACT_EMAIL,
        ls_login_id=ls_login_id,
    )
    user_notification = notifications.ACCESS_REQUEST_CREATED_TO_USER.formatted(
        dataset_id=DATASET_ID
    )
    ds_notification = notifications.ACCESS_REQUEST_WITH_FORM_CREATED_TO_DS.formatted(
        full_user_name=TEST_USER.name,
        requester_emails=notifications.requester_emails(
            contact_email=CONTACT_EMAIL,
            ls_login_email=TEST_USER.email,
            verified_at=None,
        ),
        dataset_id=DATASET_ID,
        dataset_title="A Great Dataset",
        dac_alias="Some DAC",
        dac_email="dac@some.org",
        request_url=f"https://data.ghga.de/access-request-manager/{ACCESS_REQUEST_ID}",
        form_answers=answers,
    )
    expected = [
        ExpectedEvent(
            payload=event_schemas.EmailNotification(
                recipient_email=TEST_USER.email,
                subject=user_notification.subject,
                recipient_name=TEST_USER.name,
                plaintext_body=user_notification.text,
            ).model_dump(),
            type_=joint_fixture.config.email_notification_type,
            key=email_key(TEST_USER.email),
        ),
        ExpectedEvent(
            payload=event_schemas.EmailNotification(
                recipient_email=joint_fixture.config.central_data_stewardship_email,
                subject=ds_notification.subject,
                recipient_name="Data Steward",
                plaintext_body=ds_notification.text,
            ).model_dump(),
            type_=joint_fixture.config.email_notification_type,
            key=email_key(joint_fixture.config.central_data_stewardship_email),
        ),
    ]

    await joint_fixture.kafka.publish_event(
        payload=access_request.model_dump(mode="json"),
        type_="upserted",
        topic=joint_fixture.config.access_request_topic,
    )
    async with joint_fixture.kafka.expect_events(
        events=expected,
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)
    assert "Approval date: 2026-03-15" in ds_notification.text
    assert (f"LS Login ID: {ls_login_id}\n" in ds_notification.text) == bool(
        ls_login_id
    )


async def test_ls_login_id_added_sends_no_email(joint_fixture: JointFixture):
    """A user published again with only the LS Login ID added is stored silently.

    The auth service publishes all users again once the user event carries the ID,
    which must not send every user a "re-registered" email.
    """
    updated_user = TEST_USER.model_copy(
        update={"ext_id": "test.user@lifescience-ri.eu"}
    )

    async with joint_fixture.kafka.record_events(
        in_topic=joint_fixture.config.notification_topic
    ) as recorder:
        await joint_fixture.orchestrator.upsert_user_data(updated_user)

    assert not recorder.recorded_events
    stored_user = await joint_fixture.user_dao.get_by_id(TEST_USER.user_id)
    assert stored_user.ext_id == "test.user@lifescience-ri.eu"


@pytest.mark.parametrize(
    "config_overrides", [{"notify_dac_on_access_request": True}], ids=["dac-notified"]
)
@pytest.mark.parametrize(
    "contact_email, verified_at, copy_email, email_status",
    [
        (CONTACT_EMAIL, VERIFIED_AT, CONTACT_EMAIL, "verified on 2026-12-09"),
        (CONTACT_EMAIL, None, TEST_USER.email, "not verified"),
        (TEST_USER.email, None, TEST_USER.email, "LS Login email"),
        (None, None, TEST_USER.email, "LS Login email"),
    ],
    ids=["verified", "old-request", "ls-login-email", "without-contact-email"],
)
async def test_access_request_created_to_dac(
    joint_fixture: JointFixture,
    contact_email: str | None,
    verified_at: datetime | None,
    copy_email: str,
    email_status: str,
):
    """A request with a form is sent only to the DAC, the requester and the helpdesk.

    The requester is in copy at a verified contact email, or else at the LS Login
    email, and the helpdesk in blind copy and as the reply address. The email of the
    request is shown with its status.
    """
    ls_login_id = "test.user@lifescience-ri.eu"
    await joint_fixture.user_dao.upsert(
        TEST_USER.model_copy(update={"ext_id": ls_login_id})
    )
    access_request = make_access_request(
        TEST_USER.user_id, contact_email=contact_email
    ).model_copy(
        update={
            "form": FULL_FORM,
            "iva_id": uuid4(),
            "iva_type": event_schemas.IvaType.PHONE,
            "iva_value": "+49 6221 123456",
            "contact_email_verified_at": verified_at,
        }
    )
    shown_email = contact_email or TEST_USER.email
    # The test user has a title, by which the email to the DAC names them
    requester_name = f"Dr. {TEST_USER.name}"
    helpdesk_email = joint_fixture.config.helpdesk_email
    notification = notifications.ACCESS_REQUEST_CREATED_TO_DAC.formatted(
        request_id=ACCESS_REQUEST_ID,
        dataset_id=DATASET_ID,
        dataset_title="A Great Dataset",
        dac_alias="Some DAC",
        full_user_name=requester_name,
        helpdesk_email=helpdesk_email,
        form_answers=notifications.form_answers(
            access_request=access_request,
            form=FULL_FORM,
            full_user_name=requester_name,
            email=shown_email,
            ls_login_id=ls_login_id,
            email_status=email_status,
            requester_heading="Requester",
        ),
    )
    expected = [
        ExpectedEvent(
            payload=event_schemas.EmailNotification(
                recipient_email="dac@some.org",
                email_cc=[copy_email],
                email_bcc=[helpdesk_email],
                reply_to=helpdesk_email,
                subject=notification.subject,
                recipient_name=f"{requester_name} and members of the Some DAC",
                plaintext_body=notification.text,
            ).model_dump(),
            type_=joint_fixture.config.email_notification_type,
            key=email_key("dac@some.org"),
        )
    ]

    await joint_fixture.kafka.publish_event(
        payload=access_request.model_dump(mode="json"),
        type_="upserted",
        topic=joint_fixture.config.access_request_topic,
    )
    async with joint_fixture.kafka.expect_events(
        events=expected,
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)

    assert notification.subject == (
        f"New Data Access Request for {DATASET_ID} – {requester_name}"
        f" (DAR-ID: {ACCESS_REQUEST_ID})"
    )
    text = notification.text
    assert (
        f"Requester\n=========\nName: {requester_name}\n"
        f"LS Login ID: {ls_login_id}\nEmail: {shown_email} ({email_status})\n"
    ) in text
    assert "IVA type: SMS\nIVA value: +49 6221 123456\n" in text
    assert "Approval date: 2026-03-15" in text
    assert f"write to {helpdesk_email}." in text


@pytest.mark.parametrize(
    "contact_email, verified_at, recipient, email_status",
    [
        (CONTACT_EMAIL, VERIFIED_AT, CONTACT_EMAIL, "verified on 2026-12-09"),
        (TEST_USER.email, None, TEST_USER.email, "LS Login email"),
        (CONTACT_EMAIL, None, TEST_USER.email, "not verified"),
        ("jürgen@bücher.de", VERIFIED_AT, "jürgen@bücher.de", "verified on 2026-12-09"),
    ],
    ids=["verified", "ls-login-email", "old-request", "verified-non-ascii"],
)
@pytest.mark.parametrize("status", ["pending", "allowed", "denied"])
async def test_requester_notification_recipient(
    joint_fixture: JointFixture,
    status: str,
    contact_email: str,
    verified_at: datetime | None,
    recipient: str,
    email_status: str,
):
    """Requester notifications go to a verified contact email, else to the LS Login one.

    The notice to the data steward of a new request shows how the contact email was
    verified. A non-ASCII address works too, since events are keyed by its hash.
    """
    access_request = make_access_request(
        TEST_USER.user_id, status=status, contact_email=contact_email
    ).model_copy(update={"contact_email_verified_at": verified_at})

    async with joint_fixture.kafka.record_events(
        in_topic=joint_fixture.config.notification_topic
    ) as recorder:
        await joint_fixture.orchestrator.upsert_access_request(
            access_request=access_request
        )

    ds_email = joint_fixture.config.central_data_stewardship_email
    events = {
        str(event.payload["recipient_email"]): event.payload
        for event in recorder.recorded_events
    }
    assert sorted(events) == sorted([recipient, ds_email])
    assert sorted(event.key for event in recorder.recorded_events) == sorted(
        [email_key(recipient), email_key(ds_email)]
    )
    assert events[recipient]["recipient_email"] == recipient
    assert events[recipient]["email_cc"] == []
    if status == "pending":
        assert f"({email_status})" in str(events[ds_email]["plaintext_body"])


@pytest.mark.parametrize(
    "email",
    [CONTACT_EMAIL, "doe@xn--bcher-kva.de"],
    ids=["ascii", "internationalized-domain"],
)
async def test_send_contact_email_code(
    joint_fixture: JointFixture, caplog: pytest.LogCaptureFixture, email: str
):
    """The code goes to the address in the event, in the fixed text.

    The notification is keyed by a hash of the address, which need not be ASCII.
    Neither the code nor the address is logged or stored.
    """
    code_event = event_schemas.ContactEmailCode(
        user_id=TEST_USER.user_id, email=email, code="AB2CD3"
    )
    key = f"contact-email-{TEST_USER.user_id}"
    event_id = uuid4()
    await joint_fixture.kafka.publish_event(
        payload=code_event.model_dump(),
        type_=joint_fixture.config.contact_email_code_type,
        topic=joint_fixture.config.contact_email_code_topic,
        key=key,
        event_id=event_id,
    )
    notification = notifications.CONTACT_EMAIL_CODE_TO_USER.formatted(
        code="AB2CD3", helpdesk_email=joint_fixture.config.helpdesk_email
    )
    expected = ExpectedEvent(
        payload=event_schemas.EmailNotification(
            # As validated, which gives an internationalized domain in Unicode
            recipient_email=code_event.email,
            recipient_name=TEST_USER.name,
            subject=notification.subject,
            plaintext_body=notification.text,
            contains_code=True,
        ).model_dump(),
        type_=joint_fixture.config.email_notification_type,
        key=email_key(code_event.email),
    )

    # aiokafka's own debug log traces raw records, so it stays at INFO
    caplog.set_level("INFO")
    for logger in ("nos", "hexkit"):
        caplog.set_level("DEBUG", logger=logger)
    async with joint_fixture.kafka.expect_events(
        events=[expected],
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)

    assert "AB2CD3" not in caplog.text
    assert code_event.email not in caplog.text
    db = joint_fixture.mongodb.client[joint_fixture.config.db_name]
    for collection in db.list_collection_names():
        for document in db[collection].find():
            assert "AB2CD3" not in str(document), collection
            assert str(event_id) not in str(document), collection


async def test_contact_email_code_for_an_unknown_user(joint_fixture: JointFixture):
    """A user not known yet gets the code with a neutral greeting."""
    user_id = uuid4()
    key = f"contact-email-{user_id}"
    await joint_fixture.kafka.publish_event(
        payload={"user_id": str(user_id), "email": CONTACT_EMAIL, "code": "AB2CD3"},
        type_=joint_fixture.config.contact_email_code_type,
        topic=joint_fixture.config.contact_email_code_topic,
        key=key,
    )
    notification = notifications.CONTACT_EMAIL_CODE_TO_USER.formatted(
        code="AB2CD3", helpdesk_email=joint_fixture.config.helpdesk_email
    )
    expected = ExpectedEvent(
        payload=event_schemas.EmailNotification(
            recipient_email=CONTACT_EMAIL,
            recipient_name=NEUTRAL_USER_NAME,
            subject=notification.subject,
            plaintext_body=notification.text,
            contains_code=True,
        ).model_dump(),
        type_=joint_fixture.config.email_notification_type,
        key=email_key(CONTACT_EMAIL),
    )
    async with joint_fixture.kafka.expect_events(
        events=[expected],
        in_topic=joint_fixture.config.notification_topic,
    ):
        await joint_fixture.event_subscriber.run(forever=False)


async def test_contact_email_code_failure_is_dropped(
    joint_fixture: JointFixture, caplog: pytest.LogCaptureFixture
):
    """A failed code event is dropped, not sent to the DLQ, and its log is clean.

    The DLQ would store the plain code and the address, so neither may reach it or the
    log.
    """
    payload = {"user_id": str(TEST_USER.user_id), "email": "doe@", "code": "AB2CD3"}
    await joint_fixture.kafka.publish_event(
        payload=payload,
        type_=joint_fixture.config.contact_email_code_type,
        topic=joint_fixture.config.contact_email_code_topic,
        key=f"contact-email-{payload['user_id']}",
    )

    # aiokafka's own debug log traces raw records, so it stays at INFO
    caplog.set_level("INFO")
    for logger in ("nos", "hexkit"):
        caplog.set_level("DEBUG", logger=logger)
    async with (
        joint_fixture.kafka.record_events(
            in_topic=joint_fixture.config.kafka_dlq_topic
        ) as dlq_recorder,
        joint_fixture.kafka.record_events(
            in_topic=joint_fixture.config.notification_topic
        ) as notification_recorder,
    ):
        await joint_fixture.event_subscriber.run(forever=False)

    assert not dlq_recorder.recorded_events
    assert not notification_recorder.recorded_events
    dropped = [r for r in caplog.records if "Dropped" in r.getMessage()]
    assert [r.levelname for r in dropped] == ["ERROR"]
    assert "after EventSchemaValidationError" in caplog.text
    assert "AB2CD3" not in caplog.text
    assert payload["email"] not in caplog.text
