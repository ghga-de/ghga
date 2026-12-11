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
"""Translators that target the event publishing protocol."""

from hashlib import sha256

from pydantic import UUID4

from ghga_event_schemas import pydantic_ as event_schemas
from ghga_event_schemas.configs import NotificationEventsConfig
from hexkit.custom_types import JsonObject
from hexkit.protocols.eventpub import EventPublisherProtocol
from nos.core.notifications import Notification
from nos.ports.outbound.notification_emitter import NotificationEmitterPort

__all__ = ["NotificationEmitter", "NotificationEmitterConfig", "email_key"]


def email_key(email: str) -> str:
    """Derive the event key for notifications to the given e-mail address.

    The key is a hash, not the address, for two reasons: event keys must be ASCII,
    which an address need not be, and keys are logged on every publish and consume,
    where an address does not belong. The full SHA-256 keeps distinct addresses
    from sharing a key, and lower case keeps one address on one partition.
    """
    return sha256(email.strip().lower().encode()).hexdigest()


class NotificationEmitterConfig(NotificationEventsConfig):
    """Config for sending notification events."""


class NotificationEmitter(NotificationEmitterPort):
    """Translator from NotificationEmitterPort to EventPublisherProtocol."""

    def __init__(
        self,
        *,
        config: NotificationEmitterConfig,
        event_publisher: EventPublisherProtocol,
    ):
        """Initialize with config and a provider of the EventPublisherProtocol."""
        self._event_topic = config.notification_topic
        self._email_notification_type = config.email_notification_type
        self._sms_notification_type = config.sms_notification_type
        self._event_publisher = event_publisher

    async def email_notify(  # noqa: PLR0913
        self,
        *,
        email: str,
        full_name: str,
        notification: Notification,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        reply_to: str | None = None,
        contains_code: bool = False,
    ) -> None:
        """Send notification to the specified email address.

        Copies go to the addresses in `cc` and blind copies to those in `bcc`.
        Replies go to `reply_to` instead of the sender, if it is given.
        The event is keyed by a hash of the address, see `email_key`.
        Set `contains_code` when the text carries a verification code, so that the
        notification service drops the notification if sending fails instead of
        keeping it in its dead letter queue.
        """
        payload: JsonObject = event_schemas.EmailNotification(
            recipient_email=email,
            email_cc=cc or [],
            email_bcc=bcc or [],
            reply_to=reply_to,
            recipient_name=full_name,
            subject=notification.subject,
            plaintext_body=notification.text,
            contains_code=contains_code,
        ).model_dump()

        await self._event_publisher.publish(
            payload=payload,
            type_=self._email_notification_type,
            # a hash: keys must be ASCII and are logged, unlike addresses
            key=email_key(email),
            topic=self._event_topic,
        )

    async def sms_notify(
        self,
        *,
        user_id: UUID4,
        phone: str,
        notification: Notification,
        contains_code: bool = False,
    ) -> None:
        """Send notification to the specified phone number of the given user.

        The event is keyed by the user, since keys are logged, where a phone number
        does not belong, and a hash would not hide it: phone numbers are few enough
        to hash them all.
        Set `contains_code` when the text carries a verification code, so that the
        notification service drops the notification if sending fails instead of
        keeping it in its dead letter queue.
        """
        payload: JsonObject = event_schemas.SmsNotification(
            phone=phone,
            text=notification.text,
            contains_code=contains_code,
        ).model_dump()

        await self._event_publisher.publish(
            payload=payload,
            type_=self._sms_notification_type,
            key=str(user_id),
            topic=self._event_topic,
        )
