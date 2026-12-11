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

"""Outbound port for sending SMS notifications"""

from abc import ABC, abstractmethod

__all__ = ["SmsNotifierPort"]


class SmsNotifierPort(ABC):
    """A port for sending a text message to a phone number."""

    @abstractmethod
    async def send_sms(
        self, *, phone: str, text: str, key: str, contains_code: bool = False
    ) -> None:
        """Send the given text to the given phone number in E.164 format.

        The key identifies what the SMS is about. It must not contain the phone
        number, since keys are more widely visible than the message itself.
        Set `contains_code` when the text carries a verification code, so that the
        notification service drops the SMS if sending fails instead of keeping it
        in its dead letter queue.
        """
        ...
