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

"""Defines dataclasses for business-logic data as well as request/reply models for use
in the API.
"""

from typing import Any
from uuid import UUID, uuid4

from pydantic import (
    UUID4,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from ars.core.form import MAX_NOTE_LENGTH, form_errors, normalize_form
from ars.core.phone import validate_phone_number
from ghga_event_schemas.pydantic_ import (
    AccessRequestForm,
    AccessRequestStatus,
    IvaType,
)
from ghga_service_commons.utils.accessions import DatasetAccession
from ghga_service_commons.utils.utc_dates import UTCDatetime

__all__ = [
    "AccessRequest",
    "AccessRequestCreationData",
    "AccessRequestData",
    "AccessRequestPatchData",
    "AccessRequestStatus",
    "ContactEmail",
    "ContactEmailCodeData",
    "ContactEmailData",
    "Dataset",
    "IvaBasicData",
    "PendingContactEmailCode",
    "SentContactEmailCode",
    "VerificationSmsData",
    "VerificationSmsResult",
    "VerifiedContactEmail",
]


class BaseDto(BaseModel):
    """Base model pre-configured for use as Dto."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Dataset(BaseDto):
    """Basic information about a dataset."""

    id: str = Field(default=..., description="ID of the dataset")
    title: str = Field(default=..., description="Title of the dataset")
    description: str | None = Field(
        default=None, description="Description of the dataset"
    )
    dac_alias: str = Field(
        default=..., description="The alias of the Data Access Committee"
    )
    dac_email: EmailStr = Field(
        default=..., description="The email address of the Data Access Committee"
    )


class AccessRequestData(BaseDto):
    """The data of an access request that the requester provides."""

    user_id: UUID4 = Field(
        default=..., description="ID of the user who requests access"
    )
    iva_id: UUID4 | None = Field(
        default=None,
        description="ID of the IVA to be used for this request,"
        " but this can also be specified later",
    )
    dataset_id: DatasetAccession = Field(
        default=..., description="ID of the dataset for which access is requested"
    )
    email: EmailStr = Field(
        default=..., description="Contact e-mail address of the requester"
    )
    request_text: str = Field(
        default="",
        description="Note from the requester to the Data Access Committee,"
        " empty if the requester left none",
    )
    access_starts: UTCDatetime = Field(
        default=..., description="Requested start date of access"
    )
    access_ends: UTCDatetime = Field(
        default=..., description="Requested end date of access"
    )
    form: AccessRequestForm | None = Field(
        default=None,
        description="The answers to the access request form,"
        " absent for requests made before the form existed",
    )


class AccessRequestCreationData(AccessRequestData):
    """All data necessary to create an access request.

    The rules checked here apply to new requests only, not to stored ones.
    """

    iva_id: UUID4 = Field(
        default=..., description="ID of the IVA to be used for this request"
    )
    request_text: str = Field(
        default="",
        max_length=MAX_NOTE_LENGTH,
        description="Note from the requester to the Data Access Committee,"
        " empty if the requester left none",
    )
    form: AccessRequestForm = Field(
        default=..., description="The answers to the access request form"
    )

    @field_validator("form", mode="before")
    @classmethod
    def form_has_no_unknown_keys(cls, form: Any) -> Any:
        """Reject keys the form does not know, down to its nested sections.

        The form model is shared with the event consumers, which must ignore unknown
        keys, so a client's form is checked strictly here instead.
        """
        if isinstance(form, dict):
            return AccessRequestForm.model_validate(form, extra="forbid")
        return form

    @field_validator("form")
    @classmethod
    def form_is_complete(cls, form: AccessRequestForm) -> AccessRequestForm:
        """Validate the answers in the form and drop those that do not apply."""
        form = normalize_form(form)
        if errors := form_errors(form):
            raise ValueError("The form is invalid: " + "; ".join(errors))
        return form


class AccessRequest(AccessRequestData):
    """All data that describes an access request."""

    id: UUID4 = Field(default_factory=uuid4, description="ID of the access request")
    iva_type: IvaType | None = Field(
        default=None,
        description="Type of the IVA, as it was when the request was made"
        " or the IVA was changed",
    )
    iva_value: str | None = Field(
        default=None,
        description="Value of the IVA, as it was when the request was made"
        " or the IVA was changed",
    )
    dataset_title: str = Field(default=..., description="Title of the dataset")
    dataset_description: str | None = Field(
        default=None, description="Description of the dataset"
    )
    dac_alias: str = Field(
        default=..., description="The alias of the Data Access Committee"
    )
    dac_email: EmailStr = Field(
        default=..., description="The email address of the Data Access Committee"
    )
    full_user_name: str = Field(
        default=...,
        description="The requester's full name including academic title",
    )
    request_created: UTCDatetime = Field(
        default=..., description="Creation date of the access request"
    )
    status: AccessRequestStatus = Field(
        default=AccessRequestStatus.PENDING,
        description="The status of this access request",
    )
    status_changed: UTCDatetime | None = Field(
        default=None, description="Last change date of the status of this request"
    )
    changed_by: UUID4 | None = Field(
        default=None,
        description="The ID of the data steward who made the status change",
    )
    ticket_id: str | None = Field(
        default=None,
        description="The ID of the ticket associated with the access request",
    )
    internal_note: str | None = Field(
        default=None,
        description="A note about the access request only visible to Data Stewards",
    )
    note_to_requester: str | None = Field(
        default=None,
        description="A note about the access request that is visible to the requester",
    )
    contact_email_verified_at: UTCDatetime | None = Field(
        default=None,
        description="When the requester verified the contact e-mail address with a"
        " code, as it was when the request was made. None if the contact e-mail"
        " address is the requester's LS Login e-mail address, and for requests"
        " made before contact e-mail addresses were verified.",
    )
    contact_email_is_login_email: bool = Field(
        default=False,
        description="Whether the contact e-mail address was the requester's LS"
        " Login e-mail address when the request was made. False for requests made"
        " before contact e-mail addresses were verified.",
    )


class AccessRequestPatchData(BaseDto):
    """All data that describes an access request patch."""

    iva_id: UUID4 | None = Field(
        default=None,
        description="ID of the IVA to be used for this request",
    )
    status: AccessRequestStatus | None = Field(
        default=None,
        description="The new status of this access request",
    )
    access_starts: UTCDatetime | None = Field(
        default=None, description="Modified start date of access"
    )
    access_ends: UTCDatetime | None = Field(
        default=None, description="Modified end date of access"
    )
    ticket_id: str | None = Field(
        default=None,
        description="The ID of the ticket associated with the access request",
    )
    internal_note: str | None = Field(
        default=None,
        description="A note about the access request only visible to Data Stewards",
    )
    note_to_requester: str | None = Field(
        default=None,
        description="A note about the access request that is visible to the requester",
    )


class IvaBasicData(BaseDto):
    """The type and value of an IVA, as the auth service reports them."""

    type: IvaType = Field(default=..., description="The type of the IVA")
    value: str = Field(default=..., description="The value of the IVA")


class BaseAccessGrant(BaseDto):
    """An access grant based on a corresponding claim with info about the user."""

    id: UUID4 = Field(  # actually UUID
        ..., description="Internal grant ID (same as claim ID)"
    )
    user_id: UUID4 = Field(  # actually UUID
        default=..., description="Internal user ID"
    )
    iva_id: UUID4 | None = Field(  # actually UUID
        default=None, description="ID of an IVA associated with this grant"
    )
    dataset_id: DatasetAccession = Field(
        default=..., description="ID of the dataset this grant is for"
    )

    created: UTCDatetime = Field(
        default=..., description="Date of creation of this grant"
    )
    valid_from: UTCDatetime = Field(default=..., description="Start date of validity")
    valid_until: UTCDatetime = Field(default=..., description="End date of validity")

    user_name: str = Field(default=..., description="Full name of the user")
    user_email: EmailStr = Field(
        default=...,
        description="The email address of the user",
    )
    user_title: str | None = Field(
        default=None, description="Academic title of the user"
    )


class AccessGrant(BaseAccessGrant):
    """An access grant with additional info about the dataset."""

    dataset_title: str = Field(default=..., description="Title of the dataset")
    dac_alias: str = Field(
        default=..., description="The alias of the Data Access Committee"
    )
    dac_email: EmailStr = Field(
        default=..., description="The email address of the Data Access Committee"
    )


class GrantValidity(BaseModel):
    """Start and end dates for validating access grants."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    valid_from: UTCDatetime = Field(
        ..., description="Start date of validity", examples=["2023-01-01T00:00:00Z"]
    )
    valid_until: UTCDatetime = Field(
        ..., description="End date of validity", examples=["2023-12-31T23:59:59Z"]
    )

    @model_validator(mode="after")
    def period_is_valid(self):
        """Validate that the dates of the period are in the right order."""
        if self.valid_until <= self.valid_from:
            raise ValueError("'valid_until' must be later than 'valid_from'")

        return self


class VerificationSmsData(BaseDto):
    """An SMS with a verification code for confirming an access request.

    A data steward sends it to a person authorized to act for the DAC,
    who sends the code back via the helpdesk.
    """

    phone: str = Field(
        default=...,
        description="Mobile phone number of the recipient with international prefix",
        examples=["+49 1512 3456789"],
    )
    text: str = Field(
        default=...,
        min_length=1,
        max_length=480,
        description="The text of the SMS, including the verification code",
    )
    code: str = Field(
        default=...,
        min_length=4,
        max_length=16,
        pattern=r"^[A-Za-z0-9]+$",
        description="The verification code contained in the text,"
        " to be recorded in the internal note of the access request",
    )

    @field_validator("phone")
    @classmethod
    def normalize_phone(cls, value: str) -> str:
        """Validate the phone number and normalize it to E.164 format."""
        return validate_phone_number(value)

    @model_validator(mode="after")
    def text_contains_code(self):
        """Validate that the code recorded in the internal note is the one sent."""
        if self.code not in self.text:
            raise ValueError("The text must contain the verification code")

        return self


class VerificationSmsResult(BaseDto):
    """The outcome of sending a verification SMS for an access request."""

    internal_note: str = Field(
        default=...,
        description="The internal note of the access request,"
        " including the record of the sent SMS",
    )


class ContactEmailData(BaseDto):
    """A contact e-mail address that the requester wants to verify."""

    email: EmailStr = Field(
        default=..., description="The contact e-mail address to send a code to"
    )


class ContactEmailCodeData(ContactEmailData):
    """A contact e-mail address with the verification code sent to it."""

    email: EmailStr = Field(
        default=..., description="The contact e-mail address the code was sent to"
    )
    code: str = Field(
        default=...,
        min_length=1,
        max_length=32,
        description="The verification code from the e-mail, in any letter case",
    )


class ContactEmail(BaseDto):
    """A contact e-mail address that the requester has verified."""

    id: UUID = Field(
        default=...,
        description="ID of the verified address, used to remove it"
        " without putting the address in a URL",
    )
    email: EmailStr = Field(
        default=..., description="The verified e-mail address, in lower case"
    )
    verified_at: UTCDatetime = Field(
        default=..., description="When the address was last verified"
    )
    valid_until: UTCDatetime = Field(
        default=...,
        description="When the verification expires or has expired;"
        " after that, the address must be verified again",
    )


class VerifiedContactEmail(BaseDto):
    """A verified contact e-mail address as stored, one per user and address."""

    id: UUID = Field(
        default=..., description="ID derived from the user ID and the e-mail address"
    )
    user_id: UUID4 = Field(default=..., description="ID of the user")
    email: EmailStr = Field(
        default=..., description="The verified e-mail address, in lower case"
    )
    verified_at: UTCDatetime = Field(
        default=..., description="When the address was last verified"
    )
    purge_at: UTCDatetime = Field(
        default=...,
        description="When the database purges the record, a while after the"
        " verification expired",
    )


class PendingContactEmailCode(BaseDto):
    """A verification code sent to a contact e-mail address, as stored.

    Only a salted hash of the code is kept. The record is purged when the code
    expires, since the address may belong to somebody else.
    """

    id: UUID = Field(
        default=..., description="ID derived from the user ID and the e-mail address"
    )
    user_id: UUID4 = Field(default=..., description="ID of the user")
    email: EmailStr = Field(
        default=..., description="The e-mail address to verify, in lower case"
    )
    code_hash: str = Field(default=..., description="Salted hash of the code")
    expires: UTCDatetime = Field(default=..., description="When the code expires")
    attempts: int = Field(
        default=0, ge=0, description="The number of wrong codes entered so far"
    )


class SentContactEmailCode(BaseDto):
    """The record that a verification code was sent, for limiting codes per user.

    It holds no e-mail address and is purged after a day.
    """

    id: UUID4 = Field(default_factory=uuid4, description="ID of the record")
    user_id: UUID4 = Field(default=..., description="ID of the user")
    sent: UTCDatetime = Field(default=..., description="When the code was sent")
