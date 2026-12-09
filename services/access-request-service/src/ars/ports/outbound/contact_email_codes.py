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

"""Outbound port for sending verification codes to contact e-mail addresses"""

from abc import ABC, abstractmethod

from pydantic import UUID4

__all__ = ["ContactEmailCodeNotifierPort"]


class ContactEmailCodeNotifierPort(ABC):
    """A port for sending a verification code to a contact e-mail address."""

    @abstractmethod
    async def send_code(self, *, user_id: UUID4, email: str, code: str) -> None:
        """Send the given verification code to the given e-mail address.

        The notification service writes the e-mail with a fixed text,
        so nothing in it comes from the user.
        """
        ...
