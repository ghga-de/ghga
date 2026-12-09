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

"""Test the access request details event and its form."""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from ghga_event_schemas.pydantic_ import (
    AccessRequestDetails,
    DataLocation,
    EthicsStatus,
    IvaType,
    ResearchPurpose,
)

IVA_ID = "8c7e1c38-0d2a-4f1b-9a5e-3f6f4c8b2d11"

# An event as published before the form existed: no IVA ID, no form, and the request
# text, which is now the note to the DAC
OLD_PAYLOAD: dict[str, Any] = {
    "user_id": "b2a6e1f4-6f3d-4c8e-9a51-0e8c2d7f4a90",
    "id": "5f0e7c2a-3b1d-4e8f-a6c9-1d2e3f4a5b6c",
    "dataset_id": "GHGAD12345678901234",
    "dataset_title": "A dataset",
    "status": "pending",
    "request_text": "Please grant access.",
    "dac_alias": "Some DAC",
    "dac_email": "dac@example.org",
    "access_starts": "2026-12-01T00:00:00Z",
    "access_ends": "2027-12-01T00:00:00Z",
}

FORM: dict[str, Any] = {
    "version": 1,
    "requester": {
        "institution": {
            "name": "Some Institute",
            "ror_id": "https://ror.org/04cdgtt98",
        },
        "street": "Some Street 1",
        "postcode": "69120",
        "city": "Heidelberg",
        "country": "DE",
        "is_responsible_investigator": False,
        "responsible_investigator": {
            "name": "Ada Lovelace",
            "email": "ada@example.org",
        },
        "orcid": "0000-0002-1825-0097",
    },
    "project": {
        "title": "A project",
        "aims": "Some aims",
        "analysis": "Some analysis",
        "keywords": ["genomics", "cancer"],
        "lay_summary": "A summary",
        "purpose": "DS",
        "disease": "Breast cancer",
        "commercial": False,
    },
    "ethics": {
        "status": "approved",
        "committee": "Some committee",
        "approval_date": "2026-01-14T23:00:00Z",
        "reference": "S-123/2026",
    },
    "data_handling": {
        "location": "cloud",
        "cloud_provider": "Some provider",
        "cloud_region": "eu-central-1",
        "environment": "An isolated project space",
        "security_confirmed": True,
        "has_data_protection_concept": True,
        "dpo": {"name": "Grace Hopper", "email": "dpo@example.org"},
        "it_security": {"email": "security@example.org"},
    },
}


def test_old_event_validates():
    """An event in the old shape still validates and keeps the note to the DAC."""
    details = AccessRequestDetails.model_validate(OLD_PAYLOAD)
    assert details.iva_id is None
    assert details.iva_type is details.iva_value is None
    assert details.form is None
    assert details.request_text == "Please grant access."
    assert details.contact_email is details.contact_email_verified_at is None


def test_request_text_is_optional():
    """The note to the DAC can be left out and is then empty."""
    payload = deepcopy(OLD_PAYLOAD)
    del payload["request_text"]
    details = AccessRequestDetails.model_validate(payload)
    assert details.request_text == ""


def test_verified_contact_email_round_trips():
    """A contact email with its verification date validates and serializes back."""
    payload = deepcopy(OLD_PAYLOAD)
    payload.update(
        contact_email="requester@example.org",
        contact_email_verified_at="2026-11-30T12:34:56Z",
    )
    details = AccessRequestDetails.model_validate(payload)
    assert details.contact_email == "requester@example.org"
    assert details.contact_email_verified_at == datetime(
        2026, 11, 30, 12, 34, 56, tzinfo=UTC
    )

    dumped = details.model_dump(mode="json")
    assert AccessRequestDetails.model_validate(dumped) == details


def test_event_with_form_round_trips():
    """An event with IVA ID and form validates and serializes back unchanged."""
    payload = deepcopy(OLD_PAYLOAD)
    payload.update(
        iva_id=IVA_ID,
        iva_type="Phone",
        iva_value="+49 6221 123456",
        form=FORM,
    )
    details = AccessRequestDetails.model_validate(payload)
    form = details.form
    assert form is not None
    assert str(details.iva_id) == IVA_ID
    assert details.iva_type is IvaType.PHONE
    assert details.iva_value == "+49 6221 123456"
    assert form.project.purpose is ResearchPurpose.DS
    assert form.project.purpose_details is None
    assert form.ethics.status is EthicsStatus.APPROVED
    assert form.ethics.approval_date == datetime(2026, 1, 14, 23, tzinfo=UTC)
    assert form.data_handling.location is DataLocation.CLOUD
    assert form.data_handling.it_security.name is None

    dumped = details.model_dump(mode="json")
    assert AccessRequestDetails.model_validate(dumped) == details
    assert dumped["form"]["requester"]["department"] is None
    assert dumped["request_text"] == "Please grant access."


def test_keywords_are_optional():
    """A form without keywords gets an empty list."""
    form = deepcopy(FORM)
    del form["project"]["keywords"]
    details = AccessRequestDetails.model_validate({**OLD_PAYLOAD, "form": form})
    assert details.form is not None
    assert details.form.project.keywords == []


def test_security_confirmation_is_optional():
    """The security confirmation defaults to unticked."""
    form = deepcopy(FORM)
    del form["data_handling"]["security_confirmed"]
    details = AccessRequestDetails.model_validate({**OLD_PAYLOAD, "form": form})
    assert details.form is not None
    assert details.form.data_handling.security_confirmed is False


def test_form_is_frozen():
    """The answers in a form cannot be changed, down to its nested models."""
    details = AccessRequestDetails.model_validate({**OLD_PAYLOAD, "form": FORM})
    assert details.form is not None
    with pytest.raises(ValidationError):
        details.form.version = 2  # type: ignore[misc]
    with pytest.raises(ValidationError):
        details.form.data_handling.dpo.name = "Someone else"  # type: ignore[misc]


def test_form_keeps_purpose_details():
    """Details on the purpose are kept with the purpose."""
    form = deepcopy(FORM)
    form["project"].update(
        purpose="OTHER", disease=None, purpose_details="Teaching a course"
    )
    details = AccessRequestDetails.model_validate({**OLD_PAYLOAD, "form": form})
    assert details.form is not None
    assert details.form.project.purpose is ResearchPurpose.OTHER
    assert details.form.project.purpose_details == "Teaching a course"


def test_form_rejects_unknown_purpose():
    """A purpose outside the DUO codes is rejected."""
    form = deepcopy(FORM)
    form["project"]["purpose"] = "NPU"
    with pytest.raises(ValidationError):
        AccessRequestDetails.model_validate({**OLD_PAYLOAD, "form": form})


def test_form_requires_sections():
    """Each of the sections A to D must be present."""
    form = deepcopy(FORM)
    del form["ethics"]
    with pytest.raises(ValidationError):
        AccessRequestDetails.model_validate({**OLD_PAYLOAD, "form": form})
