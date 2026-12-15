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

"""Test the email notification event."""

from typing import Any

import pytest
from pydantic import ValidationError

from ghga_event_schemas.pydantic_ import EmailNotification

# An email notification as published before the reply address was added
OLD_PAYLOAD: dict[str, Any] = {
    "recipient_email": "dac@example.org",
    "email_cc": ["requester@example.org"],
    "email_bcc": ["helpdesk@example.org"],
    "subject": "A subject",
    "recipient_name": "Rosalind Franklin",
    "plaintext_body": "A body",
}


def test_email_notification_without_reply_to():
    """An event published before the reply address existed is still valid."""
    assert EmailNotification.model_validate(OLD_PAYLOAD).reply_to is None


def test_email_notification_with_reply_to():
    """The reply address is carried through a round trip."""
    payload = {**OLD_PAYLOAD, "reply_to": "helpdesk@example.org"}
    notification = EmailNotification.model_validate(payload)
    assert notification.reply_to == "helpdesk@example.org"
    assert notification.model_dump(mode="json") == {**payload, "contains_code": False}


def test_email_notification_without_contains_code():
    """An event published before the flag existed carries no code."""
    assert EmailNotification.model_validate(OLD_PAYLOAD).contains_code is False


def test_email_notification_with_invalid_reply_to():
    """The reply address must be an email address."""
    with pytest.raises(ValidationError):
        EmailNotification.model_validate({**OLD_PAYLOAD, "reply_to": "nobody"})
