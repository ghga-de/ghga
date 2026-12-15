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

"""Outbound port for sending notifications."""

from abc import ABC, abstractmethod

from pydantic import UUID4

from nos.core.notifications import Notification

__all__ = ["NotificationEmitterPort"]


class NotificationEmitterPort(ABC):
    """Emits notification events."""

    @abstractmethod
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
        Set `contains_code` when the text carries a verification code, so that the
        notification service drops the notification if sending fails instead of
        keeping it in its dead letter queue.
        """
        ...

    @abstractmethod
    async def sms_notify(
        self,
        *,
        user_id: UUID4,
        phone: str,
        notification: Notification,
        contains_code: bool = False,
    ) -> None:
        """Send notification to the specified phone number of the given user.

        Set `contains_code` when the text carries a verification code, so that the
        notification service drops the notification if sending fails instead of
        keeping it in its dead letter queue.
        """
        ...
