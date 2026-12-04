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

"""Tests for the rules of the access request form and the creation data."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from ars.core.form import is_valid_orcid
from ars.core.models import AccessRequestCreationData
from tests.fixtures.forms import FULL_FORM, MINIMAL_FORM, form_with

START = datetime(2026, 12, 1, tzinfo=UTC)

CREATION_DATA: dict[str, Any] = {
    "user_id": "55203503-8b51-40db-957e-d1781c7fa8ab",
    "iva_id": "fc273599-cac8-4573-81e7-acfad3bf55b8",
    "dataset_id": "DS001",
    "email": "me@john-doe.name",
    "access_starts": START,
    "access_ends": START.replace(year=2027),
    "form": MINIMAL_FORM,
}


def creation_errors(**changes: Any) -> str | None:
    """Validate the creation data with the given changes and return the error."""
    try:
        AccessRequestCreationData.model_validate({**CREATION_DATA, **changes})
    except ValidationError as error:
        return str(error)
    return None


@pytest.mark.parametrize(
    "orcid, valid",
    [
        ("0000-0002-1825-0097", True),
        ("0000-0001-5109-3700", True),
        ("0000-0002-1694-233X", True),
        ("0000-0002-1825-0098", False),
        ("0000-0002-1694-2330", False),
        ("0000000218250097", False),
        ("https://orcid.org/0000-0002-1825-0097", False),
        ("0000-0002-1825-009", False),
        ("0000-0002-1825-0097\n", False),
        ("\u0660\u0660\u0660\u0660-0002-1825-0097", False),
    ],
)
def test_orcid_check_digit(orcid: str, valid: bool):
    """The ORCID iD must have the right format and check digit."""
    assert is_valid_orcid(orcid) is valid


@pytest.mark.parametrize("form", [FULL_FORM, MINIMAL_FORM])
def test_valid_creation_data(form: dict[str, Any]):
    """Creation data with a full and a minimal form is valid."""
    assert creation_errors(form=form) is None


@pytest.mark.parametrize("field", ["form", "iva_id"])
def test_creation_data_needs_form_and_iva(field: str):
    """Creation data needs a form and an IVA, though stored requests may lack them."""
    data = {key: value for key, value in CREATION_DATA.items() if key != field}
    with pytest.raises(ValidationError, match=f"{field}\n  Field required"):
        AccessRequestCreationData.model_validate(data)
    with pytest.raises(ValidationError, match=f"{field}\n .* input_value=None"):
        AccessRequestCreationData.model_validate({**data, field: None})


def test_request_text_is_optional_and_limited():
    """The note to the DAC may be empty but must not be too long."""
    assert creation_errors(request_text="") is None
    assert creation_errors(request_text="x" * 1000) is None
    error = creation_errors(request_text="x" * 1001)
    assert error and "at most 1000 characters" in error


@pytest.mark.parametrize(
    "section, changes, message",
    [
        # requester
        ("requester", {"street": " "}, "requester.street is required"),
        ("requester", {"postcode": ""}, "requester.postcode is required"),
        ("requester", {"city": ""}, "requester.city is required"),
        ("requester", {"country": "Germany"}, "requester.country must be"),
        ("requester", {"country": "de"}, "requester.country must be"),
        ("requester", {"country": "DE\n"}, "requester.country must be"),
        (
            "requester",
            {"institution": {"name": " "}},
            "requester.institution.name is required",
        ),
        (
            "requester",
            {"institution": {"name": "DKFZ", "ror_id": "04cdgtt98"}},
            "requester.institution.ror_id must be",
        ),
        (
            "requester",
            {"institution": {"name": "DKFZ", "ror_id": "https://ror.org/14cdgtt98"}},
            "requester.institution.ror_id must be",
        ),
        (
            "requester",
            {"institution": {"name": "DKFZ", "ror_id": "https://ror.org/04cdgtt98\n"}},
            "requester.institution.ror_id must be",
        ),
        (
            "requester",
            {"responsible_investigator": None},
            "requester.responsible_investigator is required",
        ),
        (
            "requester",
            {"responsible_investigator": {"name": "", "email": "ri@example.org"}},
            "requester.responsible_investigator.name is required",
        ),
        ("requester", {"orcid": "0000-0002-1825-0098"}, "requester.orcid must be"),
        (
            "requester",
            {"institution": {"name": "x" * 151}},
            "requester.institution.name must have at most 150",
        ),
        ("requester", {"department": "x" * 151}, "requester.department must have"),
        ("requester", {"street": "x" * 151}, "requester.street must have at most"),
        ("requester", {"postcode": "1" * 151}, "requester.postcode must have"),
        ("requester", {"city": "x" * 151}, "requester.city must have at most"),
        (
            "requester",
            {"responsible_investigator": {"name": "x" * 151, "email": "a@b.de"}},
            "requester.responsible_investigator.name must have at most 150",
        ),
        # project
        ("project", {"title": ""}, "project.title is required"),
        ("project", {"title": "x" * 151}, "project.title must have at most 150"),
        ("project", {"aims": "x" * 1001}, "project.aims must have at most 1000"),
        (
            "project",
            {"analysis": "x" * 1501},
            "project.analysis must have at most 1500",
        ),
        (
            "project",
            {"lay_summary": "x" * 1001},
            "project.lay_summary must have at most 1000",
        ),
        (
            "project",
            {"keywords": ["a", "b", "c", "d", "e", "f"]},
            "project.keywords must have at most 5 entries",
        ),
        (
            "project",
            {"keywords": ["a", " "]},
            "project.keywords must not contain empty entries",
        ),
        (
            "project",
            {"keywords": ["x" * 100, "y" * 100]},
            "project.keywords must have at most 200 characters",
        ),
        ("project", {"disease": None}, "project.disease is required"),
        ("project", {"disease": " "}, "project.disease is required"),
        ("project", {"disease": "x" * 151}, "project.disease must have at most"),
        (
            "project",
            {"purpose": "OTHER", "purpose_details": None},
            "project.purpose_details is required",
        ),
        (
            "project",
            {"purpose": "OTHER", "purpose_details": " "},
            "project.purpose_details is required",
        ),
        (
            "project",
            {"purpose_details": "x" * 301},
            "project.purpose_details must have at most 300",
        ),
        # ethics
        ("ethics", {"committee": None}, "ethics.committee is required"),
        ("ethics", {"approval_date": None}, "ethics.approval_date is required"),
        ("ethics", {"reference": ""}, "ethics.reference is required"),
        ("ethics", {"committee": "x" * 151}, "ethics.committee must have at most"),
        ("ethics", {"reference": "x" * 151}, "ethics.reference must have at most"),
        (
            "ethics",
            {"status": "not_required", "reason_not_required": None},
            "ethics.reason_not_required is required",
        ),
        (
            "ethics",
            {"status": "not_required", "reason_not_required": "x" * 301},
            "ethics.reason_not_required must have at most 300",
        ),
        # data handling
        (
            "data_handling",
            {"cloud_provider": None},
            "data_handling.cloud_provider is required",
        ),
        (
            "data_handling",
            {"cloud_region": ""},
            "data_handling.cloud_region is required",
        ),
        (
            "data_handling",
            {"cloud_provider": "x" * 151},
            "data_handling.cloud_provider must have at most 150",
        ),
        (
            "data_handling",
            {"cloud_region": "x" * 151},
            "data_handling.cloud_region must have at most 150",
        ),
        (
            "data_handling",
            {"dpo": {"name": "x" * 151, "email": "dpo@example.org"}},
            "data_handling.dpo.name must have at most 150",
        ),
        (
            "data_handling",
            {"it_security": {"name": "x" * 151, "email": "it@example.org"}},
            "data_handling.it_security.name must have at most 150",
        ),
        (
            "data_handling",
            {"environment": "x" * 501},
            "data_handling.environment must have at most 500",
        ),
        (
            "data_handling",
            {"dpo": {"name": " ", "email": "dpo@example.org"}},
            "data_handling.dpo.name is required",
        ),
    ],
)
def test_invalid_form(section: str, changes: dict[str, Any], message: str):
    """Each rule of the form is checked."""
    error = creation_errors(form=form_with(FULL_FORM, section, **changes))
    assert error and message in error


@pytest.mark.parametrize(
    "section, changes",
    [
        (
            "requester",
            {"is_responsible_investigator": True, "responsible_investigator": None},
        ),
        ("project", {"purpose": "HMB", "disease": None}),
        ("project", {"purpose": "HMB", "purpose_details": None}),
        ("project", {"purpose": "OTHER", "disease": None}),
        ("ethics", {"status": "applied", "committee": None, "reference": None}),
        (
            "ethics",
            {"status": "not_required", "reason_not_required": "Anonymised data only."},
        ),
        ("data_handling", {"location": "hpc", "cloud_provider": None}),
        ("data_handling", {"location": "other", "cloud_region": None}),
    ],
)
def test_follow_ups_only_required_after_their_trigger(
    section: str, changes: dict[str, Any]
):
    """A follow-up answer is required only when its trigger answer is chosen."""
    assert creation_errors(form=form_with(FULL_FORM, section, **changes)) is None


def test_form_version_must_be_known():
    """Only the current version of the form is accepted."""
    error = creation_errors(form={**MINIMAL_FORM, "version": 2})
    assert error and "version must be 1" in error


def creation_form(form: dict[str, Any]) -> dict[str, Any]:
    """Get the form as the creation data keeps it, with all answers, in JSON mode."""
    data = AccessRequestCreationData.model_validate({**CREATION_DATA, "form": form})
    assert data.form
    return data.form.model_dump(mode="json")


def test_full_form_is_kept():
    """A form whose follow-ups are all triggered keeps all its answers."""
    form = creation_form(FULL_FORM)
    for section, answers in FULL_FORM.items():
        if isinstance(answers, dict):
            for key, value in answers.items():
                assert form[section][key] == value


def test_untriggered_follow_ups_are_dropped():
    """Answers to follow-up questions whose trigger was not chosen are not kept."""
    form = form_with(FULL_FORM, "requester", is_responsible_investigator=True)
    form = form_with(form, "project", purpose="HMB")
    form = form_with(
        form, "ethics", status="not_required", reason_not_required="Anonymous data."
    )
    form = form_with(form, "data_handling", location="hpc")
    kept = creation_form(form)
    assert kept["requester"]["responsible_investigator"] is None
    assert kept["project"]["disease"] is None
    assert kept["ethics"] == {
        "status": "not_required",
        "committee": None,
        "approval_date": None,
        "reference": None,
        "reason_not_required": "Anonymous data.",
    }
    assert kept["data_handling"]["cloud_provider"] is None
    assert kept["data_handling"]["cloud_region"] is None

    form = form_with(form, "ethics", status="applied")
    assert creation_form(form)["ethics"]["reason_not_required"] is None


def test_blank_optional_answers_are_dropped():
    """An optional answer that holds only white space is kept as not given."""
    form = form_with(
        MINIMAL_FORM,
        "requester",
        institution={"name": "Example University", "ror_id": ""},
        department=" ",
        orcid="",
    )
    form = form_with(form, "project", purpose_details=" ")
    form = form_with(
        form, "data_handling", it_security={"name": "", "email": "it@example.org"}
    )
    kept = creation_form(form)
    assert kept["requester"]["institution"]["ror_id"] is None
    assert kept["requester"]["department"] is None
    assert kept["requester"]["orcid"] is None
    assert kept["project"]["purpose_details"] is None
    assert kept["data_handling"]["it_security"]["name"] is None


def test_all_problems_are_reported():
    """The error lists every rule the form breaks, not just the first."""
    form = form_with(MINIMAL_FORM, "project", title="", purpose="DS")
    form = form_with(form, "data_handling", environment=" ")
    error = creation_errors(form=form)
    assert error
    for message in (
        "project.title is required",
        "project.disease is required",
        "data_handling.environment is required",
    ):
        assert message in error


def test_missing_answer_is_rejected_by_schema():
    """An answer the schema requires cannot be left out."""
    error = creation_errors(form=form_with(MINIMAL_FORM, "project", aims=None))
    assert error and "form.project.aims" in error


def test_unknown_answer_is_rejected():
    """A key the form does not know is rejected, also in a nested section."""
    form = form_with(FULL_FORM, "project", motto="Share data")
    error = creation_errors(form=form)
    assert error and "form.project.motto" in error
    form = form_with(
        FULL_FORM, "data_handling", dpo={"name": "A", "email": "a@b.de", "phone": "1"}
    )
    error = creation_errors(form=form)
    assert error and "form.data_handling.dpo.phone" in error
