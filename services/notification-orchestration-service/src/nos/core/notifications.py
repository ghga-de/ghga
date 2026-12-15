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
"""The content of all notification and confirmation emails."""

import logging
from datetime import datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from ghga_event_schemas.pydantic_ import (
    AccessRequestDetails,
    AccessRequestForm,
    DataLocation,
    EthicsStatus,
    IvaType,
    ResearchPurpose,
)

log = logging.getLogger(__name__)


class NotificationError(RuntimeError):
    """Raised for notification-related errors."""


class NotificationInterpolationError(NotificationError):
    """Raised when notification interpolation fails."""

    def __init__(self, interp_args: dict) -> None:
        # Only the keys, since the values can hold personal data from the form
        message = f"Unable to format notification with keys {sorted(interp_args)}"
        super().__init__(message)


class Notification(NamedTuple):
    """A notification with a subject and a body text."""

    subject: str
    text: str

    def formatted(self, **kwargs) -> Notification:
        """Perform string interpolation on the `text` attribute.

        Returns a new Notification object with the subject and interpolated
        text of the original.

        Raises a NotificationInterpolationError if the required template keys are not
        provided.
        """
        try:
            return Notification(
                self.subject.format(**kwargs), self.text.format(**kwargs)
            )
        except KeyError as err:
            interpolation_error = NotificationInterpolationError(kwargs)
            log.error(interpolation_error, exc_info=True)
            raise interpolation_error from err


ACCESS_REQUEST_CREATED_TO_USER = Notification(
    "Your data download access request has been registered",
    """
Your request to download the dataset {dataset_id} has been registered.

You should be contacted by one of our Data Stewards within the next three working days.
""",
)

EMAIL_LINE = "Email address of the user: {email} ({status})"

CONTACT_EMAIL_LINE = "Contact email for this request: {contact_email} ({status})"

LS_LOGIN_EMAIL_LINE = "LS Login email address of the user: {ls_login_email}"

# The status of a contact email, as the admin UI of the portal shows it
LS_LOGIN_EMAIL_STATUS = "LS Login email"
VERIFIED_STATUS = "verified on {day}"
NOT_VERIFIED_STATUS = "not verified"


def is_ls_login_email(*, contact_email: str | None, ls_login_email: str) -> bool:
    """Tell whether the contact email of a request is the LS Login email.

    Requests published before the contact email was part of the event have none,
    and their requester gets the emails at the LS Login email.
    """
    return not contact_email or contact_email.lower() == ls_login_email.lower()


def contact_email_status(
    *,
    contact_email: str | None,
    ls_login_email: str,
    verified_at: datetime | None,
) -> str:
    """Describe how the contact email of a request was verified.

    The LS Login email needs no verification. A different contact email without a
    verification date belongs to a request made before contact emails were verified.
    """
    if is_ls_login_email(contact_email=contact_email, ls_login_email=ls_login_email):
        return LS_LOGIN_EMAIL_STATUS
    if verified_at:
        return VERIFIED_STATUS.format(day=local_day(verified_at))
    return NOT_VERIFIED_STATUS


def requester_emails(
    *,
    contact_email: str | None,
    ls_login_email: str,
    verified_at: datetime | None,
) -> str:
    """Describe the emails of a requester for the data steward notification.

    The two emails are told apart only when they differ.
    """
    status = contact_email_status(
        contact_email=contact_email,
        ls_login_email=ls_login_email,
        verified_at=verified_at,
    )
    if is_ls_login_email(contact_email=contact_email, ls_login_email=ls_login_email):
        return EMAIL_LINE.format(email=ls_login_email, status=status)
    contact_line = CONTACT_EMAIL_LINE.format(contact_email=contact_email, status=status)
    ls_login_line = LS_LOGIN_EMAIL_LINE.format(ls_login_email=ls_login_email)
    return f"{contact_line}\n{ls_login_line}"


ACCESS_REQUEST_CREATED_TO_DS = Notification(
    "{dataset_id} - New Data Access Request by {full_user_name}",
    """
{full_user_name} requested to download the following dataset:

Dataset ID: {dataset_id}
Title: {dataset_title}
DAC: {dac_alias} ({dac_email})

Full message from requester:
{request_text}

{requester_emails}

Link to the Access Request in the Data Portal:
{request_url}
""",
)

ACCESS_REQUEST_WITH_FORM_CREATED_TO_DS = Notification(
    ACCESS_REQUEST_CREATED_TO_DS.subject,
    """
{full_user_name} requested to download the following dataset:

Dataset ID: {dataset_id}
Title: {dataset_title}
DAC: {dac_alias} ({dac_email})

{form_answers}

{requester_emails}

Link to the Access Request in the Data Portal:
{request_url}
""",
)

# One email to the DAC and the requester, with the helpdesk in blind copy. It does not
# mention the helpdesk ticket, since the DAC and the requester should not see that
# GHGA tracks the request in one. The data stewards own the wording.
ACCESS_REQUEST_CREATED_TO_DAC = Notification(
    "New Data Access Request for {dataset_id} – {full_user_name}"
    " (DAR-ID: {request_id})",
    """
A new data access request has been submitted in the GHGA Data Portal for the dataset {dataset_id}.
This message is addressed to both the requester and the responsible Data Access Committee (DAC), so that all further communication about the request can take place directly between you.

Information for the requester
=============================
The DAC evaluates your request and may contact you with questions.
Please allow at least four weeks for the evaluation.
GHGA is not involved in the evaluation.

Information for the DAC
=======================
Please evaluate the request and reply to this email with:
- your decision
- the expiration date of the approval
- the name of the approved requester
- confirmation that you verified the requester through the IVA given below

If you need help regarding the GHGA Data Portal, please see our documentation at https://docs.ghga.de/ or write to {helpdesk_email}.

Access request details
======================
Request ID: {request_id}
Dataset ID: {dataset_id}
Dataset title: {dataset_title}
DAC: {dac_alias}

{form_answers}
""",
)


def name_with_title(*, name: str, title: str | None) -> str:
    """Put the academic title, if any, in front of a user's name."""
    return f"{title} {name}" if title else name


def dac_email_greeting_name(*, full_user_name: str, dac_alias: str) -> str:
    """Name both addressees of the email to the DAC for the greeting.

    The notification service greets one recipient name, so this joins the requester
    and the DAC into one.
    """
    return f"{full_user_name} and members of the {dac_alias}"


# Services store a day without a time as the start of that day in this time zone
LOCAL_TIME_ZONE = ZoneInfo("Europe/Berlin")

# The labels and choices follow the wording of the access request form in the portal
PURPOSES = {
    ResearchPurpose.DS: "Research on a specific disease",
    ResearchPurpose.HMB: "Health, medical or biomedical research",
    ResearchPurpose.POA: "Population or ancestry research",
    ResearchPurpose.MDS: "Methods or tool development",
    ResearchPurpose.OTHER: "Other",
}

# The IVA type labels follow the wording of the portal's account page
IVA_TYPES = {
    IvaType.PHONE: "SMS",
    IvaType.FAX: "Fax",
    IvaType.POSTAL_ADDRESS: "Postal Address",
    IvaType.IN_PERSON: "In Person",
}

ETHICS_STATUSES = {
    EthicsStatus.APPROVED: "Approved",
    EthicsStatus.APPLIED: "Applied for",
    EthicsStatus.NOT_REQUIRED: "Not required in my jurisdiction",
}

DATA_LOCATIONS = {
    DataLocation.HPC: "Institutional HPC or server",
    DataLocation.WORKSTATION: "Workstation",
    DataLocation.CLOUD: "Cloud",
    DataLocation.OTHER: "Other",
}

SECURITY_STATEMENT = (
    "The data stays encrypted at rest, is processed only on systems under"
    " my institution's IT security policy, and is accessible only to me."
)


def local_day(timestamp: datetime) -> str:
    """Format a stored day as an ISO date in the local time zone.

    A start of day in Europe/Berlin falls on the day before in UTC, so the UTC date
    would be off by one.
    """
    return timestamp.astimezone(LOCAL_TIME_ZONE).date().isoformat()


def yes_no(value: bool) -> str:
    """Show a yes/no answer."""
    return "Yes" if value else "No"


class Paragraph(str):
    """A free text answer, shown below its label even when it is short."""


def _section(title: str, answers: list[tuple[str, str | None]]) -> str:
    """Render a section with a title and one answer per label.

    Answers without a value are left out, and so is a section without answers.
    A paragraph starts on the line after its label and is set apart by blank lines.
    A label that is a question or a sentence gets no colon.
    The title is underlined with `=`, which the notification service renders at its
    top heading level, so that no heading in an answer renders larger.
    """
    lines = [title, "=" * len(title)]
    for label, value in answers:
        if not value or not value.strip():
            continue
        lead = label if label.endswith(("?", ".")) else f"{label}:"
        if isinstance(value, Paragraph):
            if len(lines) > 2 and lines[-1]:
                lines.append("")
            lines.extend([lead, value.strip(), ""])
        else:
            lines.append(f"{lead} {value}")
    if len(lines) == 2:
        return ""
    return "\n".join(lines).rstrip()


def _optional_paragraph(text: str | None) -> Paragraph | None:
    """Mark a free text answer as a paragraph, if it was given."""
    return Paragraph(text) if text else None


def form_answers(  # noqa: PLR0913
    *,
    access_request: AccessRequestDetails,
    form: AccessRequestForm,
    full_user_name: str,
    email: str,
    ls_login_id: str | None = None,
    email_status: str | None = None,
    requester_heading: str = "You",
) -> str:
    """List the answers to the access request form in plain text, section by section.

    The sections and labels are the ones the requester saw in the form. The IVA and
    the access period are not part of the form object but are answers in the form.
    The LS Login ID is not an answer; it is shown when NOS knows it, and users stored
    before the user event carried it have none.
    The `email_status`, if given, follows the email in parentheses.
    The first section is headed `requester_heading`: "You" as in the form, or another
    heading where the email is not addressed to the requester alone.
    """
    requester = form.requester
    project = form.project
    ethics = form.ethics
    handling = form.data_handling
    institution = requester.institution
    investigator = requester.responsible_investigator
    sections = [
        _section(
            requester_heading,
            [
                ("Name", full_user_name),
                ("LS Login ID", ls_login_id),
                ("Email", f"{email} ({email_status})" if email_status else email),
                (
                    "IVA ID",
                    str(access_request.iva_id) if access_request.iva_id else None,
                ),
                (
                    "IVA type",
                    IVA_TYPES[access_request.iva_type]
                    if access_request.iva_type
                    else None,
                ),
                ("IVA value", access_request.iva_value),
                (
                    "Institution",
                    f"{institution.name} ({institution.ror_id})"
                    if institution.ror_id
                    else institution.name,
                ),
                ("Department or group", requester.department),
                ("Street and number", requester.street),
                ("Postcode", requester.postcode),
                ("City", requester.city),
                ("Country", requester.country),
                (
                    "Are you legally responsible for this project"
                    " (responsible investigator)?",
                    "Yes"
                    if requester.is_responsible_investigator
                    else "No, I work under a responsible investigator",
                ),
                (
                    "Responsible investigator: name",
                    investigator.name if investigator else None,
                ),
                (
                    "Responsible investigator: email",
                    investigator.email if investigator else None,
                ),
                ("ORCID", requester.orcid),
            ],
        ),
        _section(
            "Project",
            [
                ("Project title", project.title),
                ("Specific aims", _optional_paragraph(project.aims)),
                (
                    "Analysis plan and use of results",
                    _optional_paragraph(project.analysis),
                ),
                ("Keywords", ", ".join(project.keywords)),
                ("Lay summary", _optional_paragraph(project.lay_summary)),
                (
                    "Primary purpose",
                    f"{PURPOSES[project.purpose]} ({project.purpose})",
                ),
                ("Disease", project.disease),
                (
                    "Details on the purpose",
                    _optional_paragraph(project.purpose_details),
                ),
                (
                    "Is the project for-profit, or funded or carried out"
                    " with a commercial partner?",
                    yes_no(project.commercial),
                ),
            ],
        ),
        _section(
            "Ethics",
            [
                ("Ethics approval for this project", ETHICS_STATUSES[ethics.status]),
                ("Ethics committee", ethics.committee),
                (
                    "Approval date",
                    local_day(ethics.approval_date) if ethics.approval_date else None,
                ),
                ("Reference number", ethics.reference),
                ("Why not required?", _optional_paragraph(ethics.reason_not_required)),
            ],
        ),
        _section(
            "Data handling and data protection",
            [
                (
                    "Where will the data be stored, decrypted and analysed?",
                    DATA_LOCATIONS[handling.location],
                ),
                ("Cloud provider", handling.cloud_provider),
                ("Region", handling.cloud_region),
                (
                    "Location and specification of the environment",
                    _optional_paragraph(handling.environment),
                ),
                (
                    SECURITY_STATEMENT,
                    "Confirmed" if handling.security_confirmed else "Not confirmed",
                ),
                (
                    "Is there a data protection concept for this processing"
                    " at your institution?",
                    yes_no(handling.has_data_protection_concept),
                ),
                ("Data protection officer: name", handling.dpo.name),
                ("Data protection officer: email", handling.dpo.email),
                ("IT security officer: name", handling.it_security.name),
                ("IT security officer: email", handling.it_security.email),
                ("Project start", local_day(access_request.access_starts)),
                ("Project end", local_day(access_request.access_ends)),
            ],
        ),
        _section(
            "Additional information",
            [("Note to the DAC", _optional_paragraph(access_request.request_text))],
        ),
    ]
    return "\n\n".join(section for section in sections if section)


ACCESS_REQUEST_ALLOWED_TO_USER = Notification(
    "Your data download access request has been accepted",
    """
We are glad to inform you that your request to download the dataset {dataset_id} has been accepted.

You can now start downloading the dataset as explained in the GHGA Data Portal.
For help, please see the guide at https://docs.ghga.de/user_stories/accessing_data/
{note_to_requester}
""",
)

ACCESS_REQUEST_ALLOWED_TO_DS = Notification(
    "{dataset_id} - Access Request for {full_user_name} has been approved - GHGA Helpdesk Ticket {ticket_id}",
    """
The request by {full_user_name} to download the dataset {dataset_id} has been approved and access has been granted.
""",
)

ACCESS_REQUEST_DENIED_TO_USER = Notification(
    "Your data download access request has been rejected",
    """
Unfortunately, your request to download the dataset {dataset_id} has been rejected.

Please contact the Data Controller or Data Access Committee for information about this decision.
{note_to_requester}
""",
)

ACCESS_REQUEST_DENIED_TO_DS = Notification(
    "{dataset_id} - Access Request for {full_user_name} has been rejected - GHGA Helpdesk Ticket {ticket_id}",
    """
The request by {full_user_name} to download the dataset {dataset_id} has been rejected and access has not been granted.
""",
)

ALL_IVAS_INVALIDATED_TO_USER = Notification(
    "Contact Address Invalidation",
    """
All of your registered contact addresses now need re-verification due to the establishment of a new 2nd authentication factor.

If you have any questions, please contact the GHGA Helpdesk: {helpdesk_email}
""",
)

IVA_CODE_REQUESTED_TO_USER = Notification(
    "Contact Address Verification Request Received",
    """
A verification code will be sent to you soon via the specified contact address.
""",
)

IVA_CODE_REQUESTED_TO_DS = Notification(
    "IVA Request Received",
    """
{full_user_name} has requested an IVA verification code.

LS Login email address of the user: {email}
""",
)

IVA_CODE_TRANSMITTED_TO_USER = Notification(
    "Contact Address Verification Code Transmitted",
    """
We sent a verification code to the address specified by your contact address.
Please check for the verification code and submit it on the GHGA Data Portal.
""",
)


IVA_UNVERIFIED_TO_USER = Notification(
    "Contact Address Invalidation",
    """
One of your contact addresses has been invalidated due to failed verification.

To see each of your current contact addresses alongside its verification status, please visit your account page.

If you have any questions, please contact the GHGA Helpdesk: {helpdesk_email}
""",
)

IVA_UNVERIFIED_TO_DS = Notification(
    "IVA Unverified",
    """
The '{type}' IVA of {full_user_name} has been marked as unverified, due to too many failed verification attempts.

LS Login email address of the user: {email}
""",
)

IVA_SEND_CODE_TRANSMISSION = Notification(
    "IVA Verification Code",
    """
Your verification code is: {code}
""",
)

# A fixed text without content from the user, since it goes to an address that the
# user typed and that may belong to someone else
CONTACT_EMAIL_CODE_TO_USER = Notification(
    "GHGA contact email verification code",
    """
Your verification code is: {code}

Please enter this code in the access request form of the GHGA Data Portal to confirm that you receive emails at this address.
The code can be used once and expires after a short time; you can request a new code in the form.

If you did not request this code, you can ignore this email: the address will not be used unless the code is entered.
If you have any questions, please contact the GHGA Helpdesk: {helpdesk_email}
""",
)

USER_REREGISTERED_TO_USER = Notification(
    "Account Details Changed",
    """
Your account details were recently updated. The changed details include: {changed_details}.

If you did not make these changes or have questions, please contact the GHGA Helpdesk immediately at {helpdesk_email}.
""",
)

SECOND_FACTOR_RECREATED_TO_USER = Notification(
    "2FA Setup Recreated",
    """
The setup for authentication with a 2FA authenticator app has been changed.

If you did not make these changes or have questions, please contact the GHGA Helpdesk immediately at {helpdesk_email}.
""",
)
