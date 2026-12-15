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

"""Tests for the content of the notifications."""

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

import pytest

from ghga_event_schemas.pydantic_ import (
    AccessRequestEthics,
    DataLocation,
    EthicsStatus,
    IvaType,
    ResearchPurpose,
)
from nos.core.notifications import (
    ACCESS_REQUEST_CREATED_TO_DAC,
    ACCESS_REQUEST_WITH_FORM_CREATED_TO_DS,
    CONTACT_EMAIL_CODE_TO_USER,
    DATA_LOCATIONS,
    ETHICS_STATUSES,
    IVA_TYPES,
    PURPOSES,
    contact_email_status,
    form_answers,
    local_day,
    name_with_title,
    requester_emails,
)
from tests.fixtures.utils import FULL_FORM, MINIMAL_FORM, make_access_request

IVA_ID = UUID("8b4f6bd5-5b2b-4c57-8d8a-1f6e46b8b4a1")

FULL_FORM_ANSWERS = """\
You
===
Name: Dr. John Doe
LS Login ID: john.doe@lifescience-ri.eu
Email: doe@institute.org
IVA ID: 8b4f6bd5-5b2b-4c57-8d8a-1f6e46b8b4a1
IVA type: SMS
IVA value: +49 6221 123456
Institution: Example University (https://ror.org/04cdgtt98)
Department or group: Department of Genomics
Street and number: Example Street 1
Postcode: 12345
City: Example City
Country: DE
Are you legally responsible for this project (responsible investigator)? \
No, I work under a responsible investigator
Responsible investigator: name: Prof. Jane Lead
Responsible investigator: email: lead@example.org
ORCID: 0000-0002-1825-0097

Project
=======
Project title: Rare variants in early-onset disease

Specific aims:
Find rare variants.
Compare them with controls.

Analysis plan and use of results:
Variant calling and burden tests.

Keywords: rare disease, WGS

Lay summary:
We look for rare changes in the genome.

Primary purpose: Research on a specific disease (DS)
Disease: Early-onset epilepsy

Details on the purpose:
Also a replication of an earlier family study.

Is the project for-profit, or funded or carried out with a commercial partner? No

Ethics
======
Ethics approval for this project: Approved
Ethics committee: Ethics Committee of Example University
Approval date: 2026-03-15
Reference number: S-123/2026

Data handling and data protection
=================================
Where will the data be stored, decrypted and analysed? Cloud
Cloud provider: Example Cloud
Region: eu-central-1

Location and specification of the environment:
A dedicated, encrypted project space.

The data stays encrypted at rest, is processed only on systems under my \
institution's IT security policy, and is accessible only to me. Confirmed
Is there a data protection concept for this processing at your institution? Yes
Data protection officer: name: Dr. Data Protector
Data protection officer: email: dpo@example.org
IT security officer: name: IT Security Team
IT security officer: email: it@example.org
Project start: 2026-04-01
Project end: 2028-03-31

Additional information
======================
Note to the DAC:
Please grant me access to this data."""


# Late on 8 December in UTC, but already 9 December in Europe/Berlin
VERIFIED_AT = datetime(2026, 12, 8, 23, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    "contact_email, verified_at, status",
    [
        ("doe@institute.org", VERIFIED_AT, "verified on 2026-12-09"),
        ("doe@institute.org", None, "not verified"),
        ("Doe@Home.org", None, "LS Login email"),
        (None, None, "LS Login email"),
    ],
    ids=["verified", "old-request", "ls-login-email", "without-contact-email"],
)
def test_contact_email_status(
    contact_email: str | None, verified_at: datetime | None, status: str
):
    """Test that the status names the LS Login email, the local day or no check."""
    assert (
        contact_email_status(
            contact_email=contact_email,
            ls_login_email="doe@home.org",
            verified_at=verified_at,
        )
        == status
    )


def test_requester_emails_verified():
    """Test that a verified contact email is shown with its day, beside the other."""
    text = requester_emails(
        contact_email="doe@institute.org",
        ls_login_email="doe@home.org",
        verified_at=VERIFIED_AT,
    )
    assert text == (
        "Contact email for this request: doe@institute.org (verified on 2026-12-09)\n"
        "LS Login email address of the user: doe@home.org"
    )


def test_requester_emails_not_verified():
    """Test that the contact email of an old request is shown as not verified."""
    text = requester_emails(
        contact_email="doe@institute.org",
        ls_login_email="doe@home.org",
        verified_at=None,
    )
    assert text == (
        "Contact email for this request: doe@institute.org (not verified)\n"
        "LS Login email address of the user: doe@home.org"
    )


@pytest.mark.parametrize(
    "contact_email",
    ["Doe@Home.org", None],
    ids=["same-ignoring-case", "without-contact-email"],
)
def test_requester_emails_ls_login_email(contact_email: str | None):
    """Test that one email is shown when the contact email is the LS Login email."""
    text = requester_emails(
        contact_email=contact_email, ls_login_email="doe@home.org", verified_at=None
    )
    assert text == "Email address of the user: doe@home.org (LS Login email)"


def test_form_answers_with_email_status():
    """Test that the status of the email follows the email in the form answers."""
    answers = form_answers(
        access_request=make_request_with_form(MINIMAL_FORM),
        form=MINIMAL_FORM,
        full_user_name="John Doe",
        email="doe@institute.org",
        email_status="verified on 2026-12-09",
    )
    assert "\nEmail: doe@institute.org (verified on 2026-12-09)\n" in answers


def test_contact_email_code_text():
    """Test that the code email holds the code and the helpdesk, and nothing else."""
    notification = CONTACT_EMAIL_CODE_TO_USER.formatted(
        code="AB2CD3", helpdesk_email="helpdesk@ghga.de"
    )
    assert notification.subject == "GHGA contact email verification code"
    assert notification.text == (
        "\nYour verification code is: AB2CD3\n\n"
        "Please enter this code in the access request form of the GHGA Data Portal"
        " to confirm that you receive emails at this address.\n"
        "The code can be used once and expires after a short time;"
        " you can request a new code in the form.\n\n"
        "If you did not request this code, you can ignore this email:"
        " the address will not be used unless the code is entered.\n"
        "If you have any questions, please contact the GHGA Helpdesk:"
        " helpdesk@ghga.de\n"
    )


@pytest.mark.parametrize(
    "timestamp, day",
    [
        (datetime(2026, 3, 14, 23, tzinfo=UTC), "2026-03-15"),  # start of day, winter
        (datetime(2026, 7, 14, 22, tzinfo=UTC), "2026-07-15"),  # start of day, summer
        (datetime(2028, 3, 31, 21, 59, 59, 999000, tzinfo=UTC), "2028-03-31"),  # end
    ],
    ids=["winter-start", "summer-start", "summer-end"],
)
def test_local_day(timestamp: datetime, day: str):
    """Test that a stored day is shown as the day in Europe/Berlin, not in UTC."""
    assert local_day(timestamp) == day


def make_request_with_form(form, **update):
    """Make an access request with the given form, IVA and access period."""
    return make_access_request(
        UUID("2bd4ec57-41d1-46bb-8ed4-7c2e30c9e0b8"),
        contact_email="doe@institute.org",
    ).model_copy(
        update={
            "form": form,
            "iva_id": IVA_ID,
            "iva_type": IvaType.PHONE,
            "iva_value": "+49 6221 123456",
            # 1 April 2026 to 31 March 2028 in Europe/Berlin
            "access_starts": datetime(2026, 3, 31, 22, tzinfo=UTC),
            "access_ends": datetime(2028, 3, 31, 21, 59, 59, 999000, tzinfo=UTC),
            **update,
        }
    )


def test_form_answers_full():
    """Test that every answer of a full form is listed under its section."""
    access_request = make_request_with_form(FULL_FORM)
    text = form_answers(
        access_request=access_request,
        form=FULL_FORM,
        full_user_name="Dr. John Doe",
        email="doe@institute.org",
        ls_login_id="john.doe@lifescience-ri.eu",
    )
    assert text == FULL_FORM_ANSWERS


def test_form_answers_requester_heading():
    """Test that the first section can take another heading for the DAC."""
    access_request = make_request_with_form(FULL_FORM)
    text = form_answers(
        access_request=access_request,
        form=FULL_FORM,
        full_user_name="Dr. John Doe",
        email="doe@institute.org",
        requester_heading="Requester",
    )
    assert text.startswith("Requester\n=========\nName: Dr. John Doe\nEmail:")
    assert text.removeprefix("Requester\n=========\n") == FULL_FORM_ANSWERS.replace(
        "LS Login ID: john.doe@lifescience-ri.eu\n", ""
    ).removeprefix("You\n===\n")


@pytest.mark.parametrize(
    "title, expected",
    [("Dr.", "Dr. John Doe"), ("Prof.", "Prof. John Doe"), (None, "John Doe")],
)
def test_name_with_title(title: str | None, expected: str):
    """Test that the academic title, if any, goes in front of the name."""
    assert name_with_title(name="John Doe", title=title) == expected


def test_dac_email_keeps_the_ticket_hidden():
    """Test that the email to the DAC and the requester does not mention a ticket."""
    dac_email = ACCESS_REQUEST_CREATED_TO_DAC
    assert "ticket" not in f"{dac_email.subject}\n{dac_email.text}".lower()


@pytest.mark.parametrize("note", ["", " \n"], ids=["no-note", "blank-note"])
def test_form_answers_minimal(note: str):
    """Test that optional answers that were not given are left out."""
    access_request = make_request_with_form(MINIMAL_FORM, request_text=note)
    text = form_answers(
        access_request=access_request,
        form=MINIMAL_FORM,
        full_user_name="Dr. John Doe",
        email="doe@institute.org",
    )
    assert "Institution: Example University\n" in text
    assert "Are you legally responsible for this project" in text
    assert "(responsible investigator)? Yes\n" in text
    assert "Primary purpose: Health, medical or biomedical research (HMB)" in text
    assert "commercial partner? Yes\n" in text
    assert "Ethics approval for this project: Applied for\n" in text
    assert (
        "Where will the data be stored, decrypted and analysed? Institutional HPC"
        in text
    )
    assert "at your institution? No\n" in text
    assert "IT security officer: email: it@example.org\n" in text
    for label in (
        "LS Login ID",
        "Department or group",
        "Responsible investigator",
        "ORCID",
        "Keywords",
        "Disease",
        "Details on the purpose",
        "Ethics committee",
        "Approval date",
        "Reference number",
        "Why not required?",
        "Cloud provider",
        "Region",
        "IT security officer: name",
        "Additional information",
    ):
        assert label not in text
    assert text.endswith("Project end: 2028-03-31")


def test_form_answers_ethics_not_required():
    """Test that the reason is listed when no ethics approval is required."""
    ethics = AccessRequestEthics(
        status=EthicsStatus.NOT_REQUIRED,
        reason_not_required="The data is fully anonymised.",
    )
    form = MINIMAL_FORM.model_copy(update={"ethics": ethics})
    text = form_answers(
        access_request=make_request_with_form(form),
        form=form,
        full_user_name="Dr. John Doe",
        email="doe@institute.org",
    )
    assert (
        "Ethics approval for this project: Not required in my jurisdiction\n\n"
        "Why not required?\nThe data is fully anonymised.\n\n"
    ) in text


@pytest.mark.parametrize(
    "texts, choices",
    [
        (PURPOSES, ResearchPurpose),
        (ETHICS_STATUSES, EthicsStatus),
        (DATA_LOCATIONS, DataLocation),
        (IVA_TYPES, IvaType),
    ],
    ids=["purposes", "ethics-statuses", "data-locations", "iva-types"],
)
def test_every_choice_has_a_text(texts: dict, choices: type[StrEnum]):
    """Test that the emails have a text for every choice the form offers."""
    assert set(texts) == set(choices)


def test_answers_with_braces_are_kept():
    """Test that braces in an answer are not taken as placeholders of the email."""
    answers = "Specific aims:\nCompare {cases} with {0} and {{controls}}."
    placeholders = dict.fromkeys(
        (
            "full_user_name",
            "dataset_id",
            "dataset_title",
            "dac_alias",
            "dac_email",
            "requester_emails",
            "request_url",
        ),
        "some value",
    )
    text = ACCESS_REQUEST_WITH_FORM_CREATED_TO_DS.formatted(
        **placeholders, form_answers=answers
    ).text
    assert answers in text
