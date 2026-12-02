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

"""Rules for the answers in an access request form.

The event schema defines the shape of the form; these are the rules it leaves out:
required texts, length limits, identifier formats and the follow-up answers that
become required when a certain answer is chosen, and are dropped otherwise.
"""

import re

from ghga_event_schemas.pydantic_ import (
    AccessRequestForm,
    DataLocation,
    EthicsStatus,
    ResearchPurpose,
)

__all__ = [
    "FORM_VERSION",
    "MAX_KEYWORDS",
    "MAX_NOTE_LENGTH",
    "form_errors",
    "is_valid_orcid",
    "normalize_form",
]

FORM_VERSION = 1
MAX_NOTE_LENGTH = 1000
MAX_KEYWORDS = 5
MAX_KEYWORDS_LENGTH = 200  # all keywords, joined with ", " as the portal shows them
MAX_LINE_LENGTH = 150  # a single-line answer, such as a name or the project title

# matched with fullmatch, and with [0-9] since \d also matches non-ASCII digits
ROR_ID_PATTERN = re.compile(r"https://ror\.org/0[a-hj-km-np-tv-z0-9]{6}[0-9]{2}")
ORCID_PATTERN = re.compile(r"[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]")
COUNTRY_PATTERN = re.compile(r"[A-Z]{2}")


def is_valid_orcid(orcid: str) -> bool:
    """Check the format and the check digit (ISO 7064 11,2) of an ORCID iD."""
    if not ORCID_PATTERN.fullmatch(orcid):
        return False
    digits = orcid.replace("-", "")
    total = 0
    for digit in digits[:-1]:
        total = (total + int(digit)) * 2
    remainder = (12 - total % 11) % 11
    return digits[-1] == ("X" if remainder == 10 else str(remainder))


class _Checker:
    """Collects the problems found in a form."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def require(self, path: str, value: object) -> None:
        """Require a value, which must not be blank if it is a text."""
        if value is None or (isinstance(value, str) and not value.strip()):
            self.errors.append(f"{path} is required")

    def limit(self, path: str, value: str | None, max_length: int) -> None:
        """Limit the length of an optional text."""
        if value and len(value) > max_length:
            self.errors.append(f"{path} must have at most {max_length} characters")

    def require_text(self, path: str, value: str | None, max_length: int) -> None:
        """Require a text and limit its length."""
        self.require(path, value)
        self.limit(path, value, max_length)

    def require_line(self, path: str, value: str | None) -> None:
        """Require a single-line text and limit its length."""
        self.require_text(path, value, MAX_LINE_LENGTH)

    def limit_line(self, path: str, value: str | None) -> None:
        """Limit the length of an optional single-line text."""
        self.limit(path, value, MAX_LINE_LENGTH)

    def check(self, condition: bool, message: str) -> None:
        """Record the message if the condition does not hold."""
        if not condition:
            self.errors.append(message)


def form_errors(form: AccessRequestForm) -> list[str]:
    """Return a description of each rule the form breaks, or an empty list."""
    checker = _Checker()
    require, require_text, check = checker.require, checker.require_text, checker.check
    require_line, limit_line = checker.require_line, checker.limit_line

    check(form.version == FORM_VERSION, f"version must be {FORM_VERSION}")

    requester = form.requester
    require_line("requester.institution.name", requester.institution.name)
    ror_id = requester.institution.ror_id
    check(
        not ror_id or bool(ROR_ID_PATTERN.fullmatch(ror_id)),
        "requester.institution.ror_id must be a ROR ID like https://ror.org/04cdgtt98",
    )
    limit_line("requester.department", requester.department)
    require_line("requester.street", requester.street)
    require_line("requester.postcode", requester.postcode)
    require_line("requester.city", requester.city)
    check(
        bool(COUNTRY_PATTERN.fullmatch(requester.country)),
        "requester.country must be an ISO 3166-1 alpha-2 code like DE",
    )
    if not requester.is_responsible_investigator:
        investigator = requester.responsible_investigator
        require("requester.responsible_investigator", investigator)
        if investigator:
            require_line("requester.responsible_investigator.name", investigator.name)
    check(
        not requester.orcid or is_valid_orcid(requester.orcid),
        "requester.orcid must be a valid ORCID iD like 0000-0002-1825-0097",
    )

    project = form.project
    require_line("project.title", project.title)
    require_text("project.aims", project.aims, 1000)
    require_text("project.analysis", project.analysis, 1500)
    require_text("project.lay_summary", project.lay_summary, 1000)
    keywords = project.keywords
    check(
        len(keywords) <= MAX_KEYWORDS,
        f"project.keywords must have at most {MAX_KEYWORDS} entries",
    )
    check(
        all(keyword.strip() for keyword in keywords),
        "project.keywords must not contain empty entries",
    )
    checker.limit("project.keywords", ", ".join(keywords), MAX_KEYWORDS_LENGTH)
    if project.purpose == ResearchPurpose.DS:
        require_line("project.disease", project.disease)
    if project.purpose == ResearchPurpose.OTHER:
        require("project.purpose_details", project.purpose_details)
    checker.limit("project.purpose_details", project.purpose_details, 300)

    ethics = form.ethics
    if ethics.status == EthicsStatus.APPROVED:
        require_line("ethics.committee", ethics.committee)
        require("ethics.approval_date", ethics.approval_date)
        require_line("ethics.reference", ethics.reference)
    elif ethics.status == EthicsStatus.NOT_REQUIRED:
        require("ethics.reason_not_required", ethics.reason_not_required)
    checker.limit("ethics.reason_not_required", ethics.reason_not_required, 300)

    handling = form.data_handling
    if handling.location == DataLocation.CLOUD:
        require_line("data_handling.cloud_provider", handling.cloud_provider)
        require_line("data_handling.cloud_region", handling.cloud_region)
    require_text("data_handling.environment", handling.environment, 500)
    check(
        handling.security_confirmed,
        "data_handling.security_confirmed must be true",
    )
    require_line("data_handling.dpo.name", handling.dpo.name)
    limit_line("data_handling.it_security.name", handling.it_security.name)

    return checker.errors


def _blank_to_none(value: str | None) -> str | None:
    """Treat an optional text that holds only white space as not given."""
    return value if value and value.strip() else None


def normalize_form(form: AccessRequestForm) -> AccessRequestForm:
    """Drop empty optional answers and the follow-ups of answers not chosen.

    The portal hides a follow-up question until its trigger answer is chosen,
    so an answer to it that arrives anyway is stale and is not kept.
    """
    requester = form.requester
    institution = requester.institution.model_copy(
        update={"ror_id": _blank_to_none(requester.institution.ror_id)}
    )
    requester = requester.model_copy(
        update={
            "institution": institution,
            "department": _blank_to_none(requester.department),
            "orcid": _blank_to_none(requester.orcid),
            "responsible_investigator": None
            if requester.is_responsible_investigator
            else requester.responsible_investigator,
        }
    )

    project = form.project
    project = project.model_copy(
        update={
            "purpose_details": _blank_to_none(project.purpose_details),
            "disease": _blank_to_none(project.disease)
            if project.purpose == ResearchPurpose.DS
            else None,
        }
    )

    ethics = form.ethics
    approved = ethics.status == EthicsStatus.APPROVED
    not_required = ethics.status == EthicsStatus.NOT_REQUIRED
    ethics = ethics.model_copy(
        update={
            "committee": _blank_to_none(ethics.committee) if approved else None,
            "approval_date": ethics.approval_date if approved else None,
            "reference": _blank_to_none(ethics.reference) if approved else None,
            "reason_not_required": _blank_to_none(ethics.reason_not_required)
            if not_required
            else None,
        }
    )

    handling = form.data_handling
    cloud = handling.location == DataLocation.CLOUD
    it_security = handling.it_security.model_copy(
        update={"name": _blank_to_none(handling.it_security.name)}
    )
    handling = handling.model_copy(
        update={
            "cloud_provider": _blank_to_none(handling.cloud_provider)
            if cloud
            else None,
            "cloud_region": _blank_to_none(handling.cloud_region) if cloud else None,
            "it_security": it_security,
        }
    )

    return form.model_copy(
        update={
            "requester": requester,
            "project": project,
            "ethics": ethics,
            "data_handling": handling,
        }
    )
