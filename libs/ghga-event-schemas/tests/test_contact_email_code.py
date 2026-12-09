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

"""Test the event that requests a verification code for a contact email."""

import pytest
from pydantic import ValidationError

from ghga_event_schemas.pydantic_ import ContactEmailCode

USER_ID = "b2a6e1f4-6f3d-4c8e-9a51-0e8c2d7f4a90"


def test_contact_email_code_round_trips():
    """The event validates and serializes back unchanged."""
    event = ContactEmailCode(user_id=USER_ID, email="me@example.org", code="AB23CD")
    dumped = event.model_dump(mode="json")
    assert dumped == {"user_id": USER_ID, "email": "me@example.org", "code": "AB23CD"}
    assert ContactEmailCode.model_validate(dumped) == event


def test_contact_email_code_rejects_invalid_email():
    """The event only carries a valid email address."""
    with pytest.raises(ValidationError):
        ContactEmailCode(user_id=USER_ID, email="not an email", code="AB23CD")


def test_contact_email_code_rejects_empty_code():
    """The event always carries a code."""
    with pytest.raises(ValidationError):
        ContactEmailCode(user_id=USER_ID, email="me@example.org", code="")
