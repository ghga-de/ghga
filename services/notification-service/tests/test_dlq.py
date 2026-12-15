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

"""Test to make sure that the DLQ is correctly set up for this service."""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.handlers import Sink

from ghga_service_commons.http.mock_api import respond
from hexkit.custom_types import JsonObject
from hexkit.providers.akafka import KafkaEventSubscriber
from hexkit.providers.akafka.testutils import KafkaFixture
from hexkit.providers.mongodb.testutils import MongoDbFixture
from ns.config import Config
from ns.inject import prepare_core, prepare_event_subscriber
from tests.fixtures.config import get_config
from tests.fixtures.lox24 import Lox24Mock
from tests.fixtures.utils import get_free_port

pytestmark = pytest.mark.asyncio()

CODE = "734591"
RECIPIENT = "requester@example.org"
PHONE = "+491701234567"

CODE_EMAIL: JsonObject = {
    "recipient_email": RECIPIENT,
    "subject": "Your verification code",
    "recipient_name": "Yolanda Martinez",
    "plaintext_body": f"Your verification code is {CODE}.",
    "contains_code": True,
}

CODE_SMS: JsonObject = {
    "phone": PHONE,
    "text": f"Your verification code is {CODE}.",
    "contains_code": True,
}


class RefusingHandler(Sink):
    """Refuses every recipient, naming it in the reply as real mail servers do."""

    async def handle_RCPT(  # noqa: N802
        self, server, session, envelope, address, rcpt_options
    ):
        """Refuse the recipient"""
        return f"550 5.1.1 <{address}>: Recipient address rejected"


def capture_own_logs(caplog: pytest.LogCaptureFixture) -> None:
    """Capture the debug logs of this service and of hexkit.

    Tests do not configure logging, which keeps the Kafka client's own debug logs
    out of production logs, so they are left out here.
    """
    for name in ("ns", "hexkit"):
        caplog.set_level(logging.DEBUG, logger=name)


@asynccontextmanager
async def dlq_subscriber(
    *, kafka: KafkaFixture, mongodb: MongoDbFixture, lox24: Lox24Mock, port: int
) -> AsyncGenerator[tuple[Config, KafkaEventSubscriber]]:
    """Provide a subscriber with the DLQ enabled, sending email to the given port."""
    config = get_config(
        sources=[kafka.config, mongodb.config],
        kafka_enable_dlq=True,
        smtp_host="127.0.0.1",
        smtp_port=port,
        smtp_auth=None,
        smtp_timeout=1,
    )
    async with (
        prepare_core(
            config=config, sms_transport_override=lox24.as_transport()
        ) as notifier,
        prepare_event_subscriber(
            config=config, notifier_override=notifier
        ) as event_subscriber,
    ):
        yield config, event_subscriber


async def test_event_subscriber_dlq(kafka: KafkaFixture, mongodb: MongoDbFixture):
    """Verify that if we get an error when consuming an event, it gets published to the DLQ."""
    config = get_config(sources=[kafka.config, mongodb.config], kafka_enable_dlq=True)
    assert config.kafka_enable_dlq

    # Publish an event with a bogus payload to a topic/type this service expects
    await kafka.publish_event(
        payload={"some_key": "some_value"},
        type_=config.email_notification_type,
        topic=config.notification_topic,
        key="test",
    )
    async with kafka.record_events(in_topic=config.kafka_dlq_topic) as recorder:
        # Consume the event, which should error and get sent to the DLQ
        async with prepare_event_subscriber(config=config) as event_subscriber:
            await event_subscriber.run(forever=False)
    assert recorder.recorded_events
    assert len(recorder.recorded_events) == 1
    event = recorder.recorded_events[0]
    assert event.key == "test"
    assert event.payload == {"some_key": "some_value"}


async def test_consume_from_retry(kafka: KafkaFixture, mongodb: MongoDbFixture):
    """Verify that this service will correctly get events from the retry topic"""
    config = get_config(sources=[kafka.config, mongodb.config], kafka_enable_dlq=True)
    assert config.kafka_enable_dlq

    sample_notification = {
        "recipient_email": "test@example.com",
        "email_cc": ["test2@test.com", "test3@test.com"],
        "email_bcc": ["test4@test.com", "test5@test.com"],
        "subject": "Test123",
        "recipient_name": "Yolanda Martinez",
        "plaintext_body": "Where are you, where are you, Yolanda?",
    }

    # Publish an event with a proper payload to a topic/type this service expects
    await kafka.publish_event(
        payload=sample_notification,
        type_=config.email_notification_type,
        topic="retry-" + config.service_name,
        key="test",
        headers={"original_topic": config.notification_topic},
    )

    # Consume the event
    async with prepare_event_subscriber(config=config) as event_subscriber:
        await event_subscriber.run(forever=False)


@pytest.mark.parametrize("valid", [True, False], ids=["valid", "invalid"])
async def test_failed_code_email_is_dropped(
    valid: bool,
    kafka: KafkaFixture,
    mongodb: MongoDbFixture,
    lox24: Lox24Mock,
    caplog: pytest.LogCaptureFixture,
):
    """A failed email that carries a code never reaches the DLQ or the log."""
    capture_own_logs(caplog)
    payload: JsonObject = CODE_EMAIL if valid else {**CODE_EMAIL, "subject": None}
    # nothing listens on the port, so sending fails
    async with dlq_subscriber(
        kafka=kafka, mongodb=mongodb, lox24=lox24, port=get_free_port()
    ) as (config, event_subscriber):
        await kafka.publish_event(
            payload=payload,
            type_=config.email_notification_type,
            topic=config.notification_topic,
            key="test",
        )
        async with kafka.record_events(in_topic=config.kafka_dlq_topic) as recorder:
            await event_subscriber.run(forever=False)

    assert not recorder.recorded_events
    assert "Dropped a notification carrying a code" in caplog.text
    assert "Key=test" in caplog.text
    assert CODE not in caplog.text
    assert RECIPIENT not in caplog.text


@pytest.mark.parametrize("valid", [True, False], ids=["valid", "invalid"])
async def test_failed_code_sms_is_dropped(
    valid: bool,
    kafka: KafkaFixture,
    mongodb: MongoDbFixture,
    lox24: Lox24Mock,
    caplog: pytest.LogCaptureFixture,
):
    """A failed SMS that carries a code never reaches the DLQ or the log."""
    capture_own_logs(caplog)
    payload: JsonObject = CODE_SMS if valid else {**CODE_SMS, "phone": None}
    # the gateway repeats the number and the text in its error, as Lox24 does
    lox24.on_send_sms = respond(
        400, json={"body": f"Send SMS to {PHONE}: {CODE_SMS['text']}"}
    )
    async with dlq_subscriber(
        kafka=kafka, mongodb=mongodb, lox24=lox24, port=get_free_port()
    ) as (config, event_subscriber):
        await kafka.publish_event(
            payload=payload,
            type_=config.sms_notification_type,
            topic=config.notification_topic,
            key="test",
        )
        async with kafka.record_events(in_topic=config.kafka_dlq_topic) as recorder:
            await event_subscriber.run(forever=False)

    assert not recorder.recorded_events
    assert "Dropped a notification carrying a code" in caplog.text
    assert "Key=test" in caplog.text
    assert CODE not in caplog.text
    assert PHONE not in caplog.text


async def test_refused_recipient_is_not_named(
    kafka: KafkaFixture,
    mongodb: MongoDbFixture,
    lox24: Lox24Mock,
    caplog: pytest.LogCaptureFixture,
):
    """A refused address reaches neither the log nor the DLQ header."""
    capture_own_logs(caplog)
    port = get_free_port()
    controller = Controller(RefusingHandler(), hostname="127.0.0.1", port=port)
    controller.start()
    try:
        async with dlq_subscriber(
            kafka=kafka, mongodb=mongodb, lox24=lox24, port=port
        ) as (config, event_subscriber):
            payload: JsonObject = {**CODE_EMAIL, "contains_code": False}
            await kafka.publish_event(
                payload=payload,
                type_=config.email_notification_type,
                topic=config.notification_topic,
                key="test",
            )
            async with kafka.record_events(
                in_topic=config.kafka_dlq_topic, capture_headers=True
            ) as recorder:
                await event_subscriber.run(forever=False)
    finally:
        controller.stop()

    # Without a code, the email still goes to the DLQ, which keeps its payload
    [event] = recorder.recorded_events
    assert event.payload == payload
    assert event.headers
    exc_msg = event.headers["exc_msg"]
    assert "SMTPRecipientsRefused" in exc_msg
    assert "550" in exc_msg
    assert RECIPIENT not in exc_msg
    assert RECIPIENT not in caplog.text
