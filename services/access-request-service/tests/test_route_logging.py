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

"""Test that the routes log unexpected errors without personal data."""

import pytest
from pydantic import BaseModel, EmailStr, ValidationError

from ars.adapters.inbound.fastapi_.routes import log_unexpected_error
from hexkit.protocols.dao import PreconditionFailedError


class Contact(BaseModel):
    """A model whose invalid input is personal data."""

    name: str
    email: EmailStr


def invalid_contact() -> ValidationError:
    """Return the error for a contact with personal data in its invalid input."""
    try:
        Contact.model_validate({"name": "Erika Example", "email": "erika@invalid"})
    except ValidationError as error:
        return error
    raise AssertionError("The contact should be invalid")


def logged_text(caplog: pytest.LogCaptureFixture) -> str:
    """Return everything that was logged, with tracebacks."""
    return "\n".join(
        f"{record.getMessage()} {record.exc_text or ''} {record.exc_info or ''}"
        for record in caplog.records
    )


def test_validation_error_is_logged_without_input(caplog: pytest.LogCaptureFixture):
    """A validation error is logged by its location, without the invalid input."""
    log_unexpected_error("Could not create access request", invalid_contact())
    text = logged_text(caplog)
    assert "Could not create access request: invalid data at email" in text
    assert "erika@invalid" not in text
    assert "Erika Example" not in text


def test_validation_error_as_cause_is_logged_without_input(
    caplog: pytest.LogCaptureFixture,
):
    """A validation error that caused another error is not logged with its input."""
    try:
        try:
            raise invalid_contact()
        except ValidationError as error:
            raise RuntimeError("Could not store the request") from error
    except RuntimeError as error:
        log_unexpected_error("Could not create access request", error)
    text = logged_text(caplog)
    assert "invalid data at email" in text
    assert "erika@invalid" not in text


def test_failed_precondition_is_logged_without_the_request(
    caplog: pytest.LogCaptureFixture,
):
    """A concurrent change is logged without the stored request it expected."""
    precondition = {"email": "erika@example.org", "iva_value": "+49 6221 123456"}
    try:
        try:
            raise PreconditionFailedError(id_="some-id", precondition=precondition)
        except PreconditionFailedError as error:
            raise RuntimeError("The access request is being changed") from error
    except RuntimeError as error:
        log_unexpected_error("Could not send verification SMS", error)
    text = logged_text(caplog)
    assert "Could not send verification SMS: the access request kept changing" in text
    assert "erika@example.org" not in text
    assert "123456" not in text


def test_other_errors_are_logged_with_traceback(caplog: pytest.LogCaptureFixture):
    """Other errors are logged with their message and traceback."""
    try:
        raise RuntimeError("Database unavailable")
    except RuntimeError as error:
        log_unexpected_error("Could not get access request", error)
    [record] = caplog.records
    assert record.getMessage() == "Could not get access request: Database unavailable"
    assert record.exc_info
