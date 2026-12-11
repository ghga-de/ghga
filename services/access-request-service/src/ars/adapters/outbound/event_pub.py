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

"""Adapters that send SMS notifications and verification codes as events"""

from pydantic import UUID4, Field
from pydantic_settings import BaseSettings

from ars.ports.outbound.contact_email_codes import ContactEmailCodeNotifierPort
from ars.ports.outbound.sms import SmsNotifierPort
from ghga_event_schemas.configs import ContactEmailCodeEventsConfig
from ghga_event_schemas.pydantic_ import ContactEmailCode, SmsNotification
from hexkit.protocols.eventpub import EventPublisherProtocol

__all__ = [
    "ContactEmailCodeNotifier",
    "ContactEmailCodeNotifierConfig",
    "SmsNotifier",
    "SmsNotifierConfig",
]


class SmsNotifierConfig(BaseSettings):
    """Config for publishing SMS notification events."""

    notification_topic: str = Field(
        default=...,
        description="Name of the topic used for notification events.",
        examples=["notifications"],
    )
    sms_notification_type: str = Field(
        default=...,
        description="The type used for SMS notification events.",
        examples=["sms_notification"],
    )


class SmsNotifier(SmsNotifierPort):
    """Publishes SMS notification events, which the notification service sends."""

    def __init__(
        self, *, config: SmsNotifierConfig, event_publisher: EventPublisherProtocol
    ):
        """Initialize with config and an event publisher."""
        self._topic = config.notification_topic
        self._type = config.sms_notification_type
        self._event_publisher = event_publisher

    async def send_sms(
        self, *, phone: str, text: str, key: str, contains_code: bool = False
    ) -> None:
        """Send the given text to the given phone number in E.164 format.

        The event is published with the given key.
        """
        payload = SmsNotification(
            phone=phone, text=text, contains_code=contains_code
        ).model_dump()
        await self._event_publisher.publish(
            payload=payload, type_=self._type, key=key, topic=self._topic
        )


class ContactEmailCodeNotifierConfig(ContactEmailCodeEventsConfig):
    """Config for publishing contact e-mail code events."""


class ContactEmailCodeNotifier(ContactEmailCodeNotifierPort):
    """Publishes contact e-mail code events, which the notification service sends.

    The event publisher must not be an outbox or a persistent publisher:
    either would store the plain code next to its hash.
    """

    def __init__(
        self,
        *,
        config: ContactEmailCodeNotifierConfig,
        event_publisher: EventPublisherProtocol,
    ):
        """Initialize with config and an event publisher."""
        self._topic = config.contact_email_code_topic
        self._type = config.contact_email_code_type
        self._event_publisher = event_publisher

    async def send_code(self, *, user_id: UUID4, email: str, code: str) -> None:
        """Send the given verification code to the given e-mail address.

        The event is keyed by the user, since keys are more widely visible than
        the payload and must not contain the address.
        """
        payload = ContactEmailCode(user_id=user_id, email=email, code=code).model_dump()
        await self._event_publisher.publish(
            payload=payload,
            type_=self._type,
            key=f"contact-email-{user_id}",
            topic=self._topic,
        )
