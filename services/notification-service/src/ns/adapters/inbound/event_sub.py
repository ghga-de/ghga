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
"""Event subscriber details for notification events"""

import logging
from contextlib import suppress
from uuid import UUID

from ghga_event_schemas.configs import NotificationEventsConfig
from ghga_event_schemas.pydantic_ import EmailNotification, SmsNotification
from ghga_event_schemas.validation import get_validated_payload
from hexkit.custom_types import Ascii, JsonObject
from hexkit.protocols.eventsub import EventSubscriberProtocol
from ns.models import EventId
from ns.ports.inbound.notifier import NotifierPort
from ns.ports.outbound.dao import EventIdDaoPort, ResourceNotFoundError

log = logging.getLogger(__name__)


class EventSubTranslatorConfig(NotificationEventsConfig):
    """Config for the event subscriber"""


class EventSubTranslator(EventSubscriberProtocol):
    """A translator that can consume Notification events"""

    def __init__(
        self,
        *,
        config: EventSubTranslatorConfig,
        notifier: NotifierPort,
        event_id_dao: EventIdDaoPort,
    ):
        self.topics_of_interest = [config.notification_topic]
        self.types_of_interest = [
            config.email_notification_type,
            config.sms_notification_type,
        ]
        self._config = config
        self._notifier = notifier
        self._event_id_dao = event_id_dao

    async def _send_email_notification(self, *, payload: JsonObject):
        """Validates the schema, then makes a call to the notifier with the payload"""
        validated_payload = get_validated_payload(
            payload=payload, schema=EmailNotification
        )

        await self._notifier.send_email_notification(notification=validated_payload)

    async def _send_sms_notification(self, *, payload: JsonObject):
        """Validates the schema, then makes a call to the notifier with the payload"""
        validated_payload = get_validated_payload(
            payload=payload, schema=SmsNotification
        )

        await self._notifier.send_sms_notification(notification=validated_payload)

    async def _consume_validated(
        self,
        *,
        payload: JsonObject,
        type_: Ascii,
        topic: Ascii,
        key: Ascii,
        event_id: UUID,
    ) -> None:
        """Consumes an event.

        A notification that carries a verification code is dropped when it fails,
        since the dead letter queue would keep the code in plain text while it is
        still valid, which is days for some codes. Every other error goes to the DLQ.
        Nothing retries a dropped notification, so the log names the event key, by
        which its publisher tells whose code was lost.
        """
        # Read the flag from the raw payload, so that it also holds for an invalid one
        if payload.get("contains_code") is not True:
            await self._process(payload=payload, type_=type_, event_id=event_id)
            return
        try:
            await self._process(payload=payload, type_=type_, event_id=event_id)
        except Exception as error:
            # Only the class: the error text may contain the recipient's address
            log.error(
                "Dropped a notification carrying a code after %s. Key=%s, event_id=%s",
                type(error).__name__,
                key,
                event_id,
            )

    async def _process(
        self, *, payload: JsonObject, type_: Ascii, event_id: UUID
    ) -> None:
        """Sends a notification once, raising any error."""
        # Don't need to check for topic and type because we only subscribe to one topic
        # and hexkit ensures that the event is of the correct type.
        with suppress(ResourceNotFoundError):
            _ = await self._event_id_dao.get_by_id(event_id)
            log.info("Notification already processed, skipping. Event_id=%s", event_id)
            return

        log.info("Processing notification. Event_id=%s", event_id)
        match type_:
            case self._config.email_notification_type:
                await self._send_email_notification(payload=payload)
            case self._config.sms_notification_type:
                await self._send_sms_notification(payload=payload)
            case _:
                log.critical("Unexpected event type. Event_id=%s", event_id)

        # If successfully processed, retain the event ID
        log.info("Notification sent successfully. Event_id=%s", event_id)
        await self._event_id_dao.insert(EventId(event_id=event_id))
