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

"""Contains pydantic BaseModel-based versions of the schemas.

Please note, these pydantic-based schemas are the source of truth for all other
schema representations such as json-schema.
"""

from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import UUID4, BaseModel, ConfigDict, EmailStr, Field

from ghga_service_commons.utils.utc_dates import UTCDatetime


class MetadataDatasetStage(StrEnum):
    """The current stage that a metadata dataset is in."""

    DOWNLOAD = "download"
    UPLOAD = "upload"


class MetadataDatasetFile(BaseModel):
    """
    A file as that is part of a Dataset.
    Only fields relevant to the WPS are included for now. May be extended.
    """

    accession: str = Field(..., description="The file accession.")
    description: str | None = Field(..., description="The description of the file.")
    file_extension: str = Field(
        ..., description="The file extension with a leading dot."
    )
    model_config = ConfigDict(title="metadata_dataset_file", extra="allow")


class MetadataDatasetID(BaseModel):
    """Simplified model to pass dataset ID to claims repository for deletion"""

    accession: str = Field(..., description="The dataset accession.")


class SearchableResourceInfo(BaseModel):
    """Model containing only identifying information about an artifact's resource"""

    accession: str = Field(..., description="The resource accession.")
    class_name: str = Field(
        ...,
        description="The name of the class this artifact resource corresponds to.",
    )


class SearchableResource(SearchableResourceInfo):
    """Model containing resource content in addition to the accession and class name"""

    content: dict[str, Any] = Field(
        ..., description="The metadata content of this artifact resource."
    )


class ArtifactTag(BaseModel):
    """A model representing a tag for an artifact (artifact name and study accession)."""

    study_accession: str = Field(
        ..., description="The ID of the study this artifact pertains to."
    )
    artifact_name: str = Field(
        ..., description="The name of the artifact, e.g. 'added_accessions'."
    )


class Artifact(ArtifactTag):
    """A model representing an artifact."""

    content: dict[str, Any] = Field(
        ..., description="The metadata content of the artifact."
    )


class MetadataDatasetOverview(MetadataDatasetID):
    """
    Overview of files contained in a dataset.
    Only fields relevant to the WPS are included for now. May be extended.
    """

    title: str = Field(..., description="The title of the dataset")
    stage: MetadataDatasetStage = Field(
        ..., description="The current stage of this dataset"
    )
    description: str | None = Field(..., description="The description of the dataset")
    dac_alias: str = Field(..., description="The alias of the Data Access Committee")
    dac_email: EmailStr = Field(
        ..., description="The email address of the Data Access Committee"
    )
    files: list[MetadataDatasetFile] = Field(
        ..., description="Files contained in the dataset"
    )
    model_config = ConfigDict(title="metadata_dataset_overview", extra="allow")


class UploadDateModel(BaseModel):
    """
    Custom base model for common datetime validation.
    Models containing upload_date datetimes should be derived from this.
    """

    upload_date: UTCDatetime = Field(
        ...,
        description="The date and time when this file was uploaded.",
    )


class FileAccessionModel(BaseModel):
    """Base model for events that contain a file accession."""

    accession: str = Field(
        ..., description="The public ID of the file as present in the metadata catalog."
    )


class MetadataSubmissionFiles(FileAccessionModel):
    """
    Models files that are associated with or affected by a new or updated metadata
    submission.
    """

    file_name: str = Field(
        ...,
        description="The name of the file as it was submitted.",
        examples=["treatment_R1.fastq.gz"],
    )
    decrypted_size: int = Field(
        ...,
        description="The size of the entire decrypted file content in bytes.",
    )
    decrypted_sha256: str = Field(
        ..., description="The SHA-2 checksum of the entire decrypted file content."
    )


class MetadataSubmissionUpserted(BaseModel):
    """
    This event when a new metadata submission is created or an existing one is
    updated.
    """

    associated_files: list[MetadataSubmissionFiles]
    model_config = ConfigDict(title="metadata_submission_upserted")


class InterrogationSuccess(BaseModel):
    """Event model informing services that file interrogation succeeded."""

    file_id: UUID4 = Field(
        default=..., description="Unique identifier for the file upload"
    )
    secret_id: str | None = Field(
        default=None,
        description="The internal ID of the Data Hub-generated decryption secret",
    )
    storage_alias: str = Field(
        default=..., description="The storage alias of the Data Hub housing the file"
    )
    bucket_id: str = Field(
        default=...,
        description="The name of the interrogation bucket the file is stored in",
    )
    object_id: UUID4 = Field(
        default=..., description="The ID of the file specific to its S3 bucket."
    )
    interrogated_at: UTCDatetime = Field(
        default=..., description="Time that the report was generated"
    )
    encrypted_parts_md5: list[str] = Field(
        default=..., description="The MD5 checksum for each file part, in sequence"
    )
    encrypted_parts_sha256: list[str] = Field(
        default=..., description="The SHA256 checksum for each file part, in sequence"
    )
    encrypted_size: int = Field(
        default=...,
        description=("The size of the encrypted file content without envelope."),
    )


class InterrogationFailure(BaseModel):
    """Event model informing services that file interrogation failed."""

    file_id: UUID4 = Field(
        default=..., description="Unique identifier for the file upload"
    )
    storage_alias: str = Field(
        default=..., description="The storage alias of the Data Hub housing the file"
    )
    interrogated_at: UTCDatetime = Field(
        default=..., description="Time that the report was generated"
    )
    reason: str = Field(
        default=...,
        description="The text of the error that caused interrogation to fail",
    )


class FileInternallyRegistered(BaseModel):
    """An event schema communicating that a file has been copied into permanent storage."""

    file_id: UUID4 = Field(..., description="Unique identifier for the file upload")
    archive_date: UTCDatetime = Field(
        ...,
        description="The date and time when this file was archived.",
    )
    storage_alias: str = Field(
        default=..., description="The storage alias of the Data Hub housing the file"
    )
    bucket_id: str = Field(
        ..., description="The ID/name of the S3 bucket used to store the file."
    )
    secret_id: str = Field(
        default=..., description="The ID of the file decryption secret."
    )
    decrypted_size: int = Field(..., description="The size of the unencrypted file")
    encrypted_size: int = Field(
        default=..., description="The encrypted size of the file before re-encryption"
    )
    decrypted_sha256: str = Field(
        default=...,
        description="SHA-256 checksum of the entire unencrypted file content",
    )
    encrypted_parts_md5: list[str] = Field(
        default=..., description="The MD5 checksum of each encrypted file part"
    )
    encrypted_parts_sha256: list[str] = Field(
        default=..., description="The SHA-256 checksum of each encrypted file part"
    )
    part_size: int = Field(
        default=...,
        description="The number of bytes in each file part (last part is likely smaller)",
    )


class FileRegisteredForDownload(BaseModel):
    """
    This event is triggered when a newly uploaded file becomes available for
    download via a GA4GH DRS-compatible API.
    """

    file_id: UUID4 = Field(..., description="Unique identifier for the file")
    decrypted_sha256: str = Field(
        ...,
        description="The SHA-256 checksum of the entire decrypted file content.",
    )
    archive_date: UTCDatetime = Field(
        ...,
        description="The date and time when this file was archived.",
    )
    model_config = ConfigDict(title="file_registered_for_download")


class NonStagedFileRequested(BaseModel):
    """
    This event type is triggered when a user requests to download a file that is not
    yet present in the download bucket and needs to be staged.
    """

    file_id: UUID4 = Field(..., description="Unique identifier for the file upload")
    storage_alias: str = Field(
        default=..., description="The storage alias of the Data Hub housing the file"
    )
    target_bucket_id: str = Field(
        ...,
        description="The ID of the S3 bucket to which the object should be copied.",
    )
    target_object_id: UUID4 = Field(
        ..., description="The ID to use for the file in the download bucket."
    )
    decrypted_sha256: str = Field(
        ...,
        description="The SHA-256 checksum of the entire decrypted file content.",
    )
    model_config = ConfigDict(title="non_staged_file_requested")


class FileStagedForDownload(NonStagedFileRequested):
    """This event type is triggered when a file is staged to the outbox storage."""

    model_config = ConfigDict(title="file_staged_for_download")


class FileDownloadServed(NonStagedFileRequested):
    """
    This event type is triggered when a the content of a file was served
    for download. This event might be useful for auditing.
    """

    context: str = Field(
        ...,
        description=(
            "The context in which the download was served (e.g. the ID of the data"
            + " access request)."
        ),
    )
    model_config = ConfigDict(title="file_download_served")


class EmailNotification(BaseModel):
    """
    This event is emitted by services that desire to send an email notification.
    It is picked up by the notification service.
    """

    recipient_email: EmailStr = Field(
        ..., description="The primary recipient of the email"
    )
    email_cc: list[EmailStr] = Field(
        default=[], description="The list of recipients cc'd on the email"
    )
    email_bcc: list[EmailStr] = Field(
        default=[], description="The list of recipients bcc'd on the email"
    )
    subject: str = Field(..., description="The subject line for the notification")
    recipient_name: str = Field(
        ...,
        description="The full name of the recipient to be used in the greeting section",
    )
    plaintext_body: str = Field(
        ..., description="The basic text for the notification body"
    )
    # Optional, so that events without it and older notification services still work
    reply_to: EmailStr | None = Field(
        default=None,
        description="The address that replies should go to, if not the sender",
    )
    contains_code: bool = Field(
        default=False,
        description=(
            "Whether the body carries a verification code, so that a failed email is"
            + " dropped instead of being kept in a dead letter queue"
        ),
    )
    model_config = ConfigDict(title="email_notification")


class SmsNotification(BaseModel):
    """
    This event is emitted by services that desire to send an SMS notification.
    It is picked up by the notification service.
    """

    phone: str = Field(..., description="The primary recipient of the sms")
    text: str = Field(..., description="The text for the notification body")
    contains_code: bool = Field(
        default=False,
        description=(
            "Whether the text carries a verification code, so that a failed SMS is"
            + " dropped instead of being kept in a dead letter queue"
        ),
    )
    model_config = ConfigDict(title="sms_notification")


class FileDeletionRequested(BaseModel):
    """
    This event is emitted when a request to delete a certain file from the file
    backend has been made.
    """

    file_id: UUID4 = Field(..., description="Unique identifier for the file")
    model_config = ConfigDict(title="file_deletion_requested")


class FileDeletionSuccess(FileDeletionRequested):
    """This event is emitted when a service has deleted a file from its database as well
    as the S3 buckets it controls.
    """

    model_config = ConfigDict(title="file_deletion_success")


class UserID(BaseModel):
    """Generic event payload to relay a user ID."""

    user_id: UUID4 = Field(..., description="The user ID")


class AcademicTitle(StrEnum):
    """Academic title"""

    DR = "Dr."
    PROF = "Prof."


class User(UserID):
    """Event used to publish user data changes via outbox pattern."""

    name: str = Field(
        default=...,
        description="Full name of the user",
        examples=["Rosalind Franklin"],
    )
    title: AcademicTitle | None = Field(
        default=None, title="Academic title", description="Academic title of the user"
    )
    email: EmailStr = Field(
        default=...,
        description="Preferred e-mail address of the user",
        examples=["user@home.org"],
    )
    # Optional, since events published before this field existed lack it
    ext_id: str | None = Field(
        default=None,
        title="External ID",
        description="The LS Login ID of the user",
        examples=["user@lifescience-ri.eu"],
    )


class IvaType(StrEnum):
    """The type of IVA"""

    PHONE = "Phone"
    FAX = "Fax"
    POSTAL_ADDRESS = "PostalAddress"
    IN_PERSON = "InPerson"


class IvaState(StrEnum):
    """The state of an IVA"""

    UNVERIFIED = "Unverified"
    CODE_REQUESTED = "CodeRequested"
    CODE_CREATED = "CodeCreated"
    CODE_TRANSMITTED = "CodeTransmitted"
    VERIFIED = "Verified"


class AccessRequestStatus(StrEnum):
    """The status of an access request."""

    ALLOWED = "allowed"
    DENIED = "denied"
    PENDING = "pending"


class ResearchPurpose(StrEnum):
    """The primary purpose of the research, as a Data Use Ontology (DUO) code."""

    DS = "DS"
    HMB = "HMB"
    POA = "POA"
    MDS = "MDS"
    OTHER = "OTHER"


class EthicsStatus(StrEnum):
    """The status of the ethics approval for a research project."""

    APPROVED = "approved"
    APPLIED = "applied"
    NOT_REQUIRED = "not_required"


class DataLocation(StrEnum):
    """Where the requested data will be stored and analysed."""

    HPC = "hpc"
    WORKSTATION = "workstation"
    CLOUD = "cloud"
    OTHER = "other"


class _FormModel(BaseModel):
    """Base of the models that hold the answers to a form.

    They are frozen, since the answers do not change once given.
    """

    model_config = ConfigDict(frozen=True)


class ContactPerson(_FormModel):
    """A person named as a contact in an access request form."""

    name: str = Field(..., description="Full name of the person")
    email: EmailStr = Field(..., description="E-mail address of the person")


class ItSecurityContact(_FormModel):
    """The IT security contact, which can be a team without a personal name."""

    name: str | None = Field(
        default=None, description="Name of the person or team, if given"
    )
    email: EmailStr = Field(..., description="E-mail address of the person or team")


class Institution(_FormModel):
    """The institution of the requester."""

    name: str = Field(..., description="Name of the institution")
    ror_id: str | None = Field(
        default=None,
        description="ROR ID of the institution, if it was picked from the ROR registry",
        examples=["https://ror.org/04cdgtt98"],
    )


class AccessRequestRequester(_FormModel):
    """The requester and their institution, as given in the access request form."""

    institution: Institution = Field(..., description="Institution of the requester")
    department: str | None = Field(
        default=None, description="Department or group within the institution"
    )
    street: str = Field(..., description="Street address of the institution")
    postcode: str = Field(..., description="Postcode of the institution")
    city: str = Field(..., description="City of the institution")
    country: str = Field(
        ...,
        description="Country of the institution as ISO 3166-1 alpha-2 code",
        examples=["DE", "ES", "GB"],
    )
    is_responsible_investigator: bool = Field(
        ...,
        description="Whether the requester is the responsible investigator",
    )
    responsible_investigator: ContactPerson | None = Field(
        default=None,
        description="The responsible investigator, if not the requester",
    )
    orcid: str | None = Field(
        default=None,
        description="ORCID iD of the requester",
        examples=["0000-0002-1825-0097"],
    )


class AccessRequestProject(_FormModel):
    """The research project, as described in the access request form."""

    title: str = Field(..., description="Title of the project")
    aims: str = Field(..., description="Aims of the project")
    analysis: str = Field(..., description="The planned analysis of the data")
    keywords: list[str] = Field(
        default_factory=list, description="Keywords describing the project"
    )
    lay_summary: str = Field(..., description="Summary of the project for laypersons")
    purpose: ResearchPurpose = Field(
        ..., description="Primary purpose of the research as a DUO code"
    )
    purpose_details: str | None = Field(
        default=None,
        description="Details on the purpose, required if the purpose is OTHER",
    )
    disease: str | None = Field(
        default=None,
        description="The disease studied, if the purpose is disease-specific",
    )
    commercial: bool = Field(..., description="Whether the research is commercial")


class AccessRequestEthics(_FormModel):
    """The ethics approval, as given in the access request form."""

    status: EthicsStatus = Field(..., description="Status of the ethics approval")
    committee: str | None = Field(
        default=None, description="The ethics committee that approved the project"
    )
    approval_date: UTCDatetime | None = Field(
        default=None,
        description="Day of the ethics approval, as the start of that day"
        " in the Europe/Berlin time zone",
        examples=["2026-03-14T23:00:00Z"],
    )
    reference: str | None = Field(
        default=None, description="Reference number of the ethics approval"
    )
    reason_not_required: str | None = Field(
        default=None, description="Why no ethics approval is required"
    )


class AccessRequestDataHandling(_FormModel):
    """How the data will be handled, as given in the access request form."""

    location: DataLocation = Field(
        ..., description="Where the data will be stored and analysed"
    )
    cloud_provider: str | None = Field(
        default=None, description="The cloud provider, if the data goes to a cloud"
    )
    cloud_region: str | None = Field(
        default=None, description="The cloud region, if the data goes to a cloud"
    )
    environment: str = Field(
        ..., description="Description of the computing environment"
    )
    security_confirmed: bool = Field(
        default=False,
        description=(
            "Whether the requester confirmed encryption at rest and the access limits"
        ),
    )
    has_data_protection_concept: bool = Field(
        ..., description="Whether a data protection concept exists"
    )
    dpo: ContactPerson = Field(..., description="The data protection officer")
    it_security: ItSecurityContact = Field(
        ..., description="The IT security officer or team"
    )


class AccessRequestForm(_FormModel):
    """The answers to the extended access request form.

    The form also asks for a note to the Data Access Committee, but the note is not
    held here: it stays in the `request_text` field of the access request, because
    requests made before the form existed already have it.

    The rules between fields, such as a disease being required for a disease-specific
    purpose, are enforced by the service accepting the form, not by this schema.
    """

    version: int = Field(default=1, description="Version of the form")
    requester: AccessRequestRequester = Field(
        ..., description="The requester and their institution"
    )
    project: AccessRequestProject = Field(..., description="The research project")
    ethics: AccessRequestEthics = Field(..., description="The ethics approval")
    data_handling: AccessRequestDataHandling = Field(
        ..., description="How the data will be handled"
    )


class AccessRequestDetails(UserID):
    """Event used to convey the details an access request."""

    id: UUID4 = Field(..., description="The access request ID")
    dataset_id: str = Field(..., description="The dataset ID")
    dataset_title: str = Field(..., description="The dataset title")
    dataset_description: str | None = Field(
        default=None, description="A description of the dataset"
    )
    contact_email: EmailStr | None = Field(
        default=None,
        description="The contact e-mail address the requester entered for this"
        " request, which can differ from the e-mail address of the user account",
    )
    contact_email_verified_at: UTCDatetime | None = Field(
        default=None,
        description="When the requester verified the contact e-mail address with a"
        " code, None if it is the e-mail address of the user account or was never"
        " verified",
    )
    status: AccessRequestStatus = Field(
        default=...,
        description="The status of the access request",
    )
    request_text: str = Field(
        default="",
        description="Note from the requester to the Data Access Committee,"
        " empty if the requester left none",
    )
    iva_id: UUID4 | None = Field(
        default=None,
        description="ID of the IVA selected for the request, if one was selected",
    )
    iva_type: IvaType | None = Field(
        default=None,
        description="Type of the selected IVA, as it was when the request was made",
    )
    iva_value: str | None = Field(
        default=None,
        description="Value of the selected IVA, as it was when the request was made",
    )
    form: AccessRequestForm | None = Field(
        default=None,
        description="The answers to the extended access request form,"
        " absent for requests made before the form existed",
    )
    dac_alias: str = Field(
        ...,
        description="The alias of the Data Access Committee responsible for the dataset",
    )
    dac_email: EmailStr = Field(
        ..., description="The email address of the Data Access Committee"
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
    access_starts: UTCDatetime = Field(
        ...,
        description="The beginning of the access request's validity period as a UTC datetime",
    )
    access_ends: UTCDatetime = Field(
        ...,
        description="The end of the access request's validity period as a UTC datetime",
    )


class UserIvaState(UserID):
    """Notification event for state changes of a user's IVA(s)."""

    value: str | None = Field(
        ..., description="The value of the IVA (None = all IVAs of the user)"
    )
    type: IvaType | None = Field(
        ..., description="The type of the IVA (None = all IVAs of the user)"
    )
    state: IvaState = Field(..., description="The new state of the IVA")

    model_config = ConfigDict(title="iva_state_change")


class UserIvaCode(UserID):
    """Notification requesting transmission of a verification code for a user's IVA."""

    value: str = Field(..., description="The value of the IVA")
    type: IvaType = Field(..., description="The type of the IVA")
    code: str = Field(..., description="The verification code for the IVA")

    model_config = ConfigDict(title="iva_send_code")


class ContactEmailCode(UserID):
    """Notification requesting transmission of a verification code for a contact
    e-mail address that a user wants to give in access requests.
    """

    email: EmailStr = Field(
        ..., description="The contact e-mail address to be verified"
    )
    code: str = Field(
        ...,
        min_length=1,
        description="The verification code to be sent to that e-mail address",
    )

    model_config = ConfigDict(title="contact_email_code")


UploadBoxState = Literal["open", "locked", "archived"]


class ResearchDataUploadBox(BaseModel):
    """A class representing a ResearchDataUploadBox."""

    id: UUID4 = Field(
        default_factory=uuid4,
        description="Unique identifier for the research data upload box",
    )
    version: int = Field(..., description="A counter indicating resource version")
    state: UploadBoxState = Field(
        ..., description="Current state of the research data upload box"
    )
    title: str = Field(..., description="Short meaningful name for the box")
    description: str = Field(..., description="Describes the upload box in more detail")
    last_changed: UTCDatetime = Field(..., description="Timestamp of the latest change")
    changed_by: UUID4 = Field(
        ..., description="ID of the user who performed the latest change"
    )
    file_upload_box_id: UUID4 = Field(..., description="The ID of the file upload box.")
    file_upload_box_version: int = Field(
        ..., description="A counter indicating resource version"
    )
    file_upload_box_state: UploadBoxState = Field(
        ..., description="Current state of the file upload box"
    )
    file_count: int = Field(default=0, description="The number of files in the box")
    size: int = Field(
        default=0, description="The total size of all files in the box, in bytes."
    )
    max_size: int = Field(
        ...,
        description="The maximum number of bytes allowed to be uploaded to the box across all files.",
    )
    storage_alias: str = Field(..., description="S3 storage alias to use for uploads")
    model_config = ConfigDict(title="research_data_upload_box")


class UploadBoxPriorityEntry(BaseModel):
    """One research data upload box in the upload box priority order."""

    research_data_upload_box_id: UUID4 = Field(
        ..., description="The ID of the research data upload box"
    )
    file_upload_box_id: UUID4 = Field(
        ..., description="The ID of the file upload box of the research data upload box"
    )
    model_config = ConfigDict(title="upload_box_priority_entry")


class UploadBoxPriority(BaseModel):
    """The order in which the files of research data upload boxes are re-encrypted.

    The list holds every research data upload box that is not archived.
    """

    id: str = Field(
        ...,
        description="The fixed ID of the single priority document",
        examples=["global"],
    )
    version: int = Field(..., description="A counter indicating resource version")
    changed_by: UUID4 | None = Field(
        ...,
        description="ID of the user who performed the latest change, or None if the"
        + " system made it",
    )
    last_changed: UTCDatetime = Field(..., description="Timestamp of the latest change")
    reordered_by: UUID4 | None = Field(
        ...,
        description="ID of the data steward who last saved a new order, or None if"
        + " none has yet",
    )
    reordered_at: UTCDatetime | None = Field(
        ...,
        description="When a data steward last saved a new order, or None if none has"
        + " yet",
    )
    entries: list[UploadBoxPriorityEntry] = Field(
        ...,
        description="The boxes in priority order. Index 0 is the highest priority.",
    )
    model_config = ConfigDict(title="upload_box_priority")


FileUploadState = Literal[
    "init",
    "inbox",
    "failed",
    "cancelled",
    "interrogated",
    "failed_interrogation",
    "awaiting_archival",
    "archived",
]


class FileUpload(BaseModel):
    """A FileUpload.

    Contains all information required for a file's journey from upload initiation to
    permanent archival.
    """

    id: UUID4 = Field(default=..., description="Unique identifier for the file upload")
    box_id: UUID4 = Field(
        default=...,
        description="The ID of the FileUploadBox this file is associated with",
    )
    alias: str = Field(
        default=...,
        description="The submitted alias from the metadata (unique within the box)",
    )
    state: FileUploadState = Field(
        default="init", description="The state of the FileUpload"
    )
    state_updated: UTCDatetime = Field(
        default=..., description="Timestamp of when state was updated"
    )
    storage_alias: str = Field(
        default=..., description="The storage alias of the Data Hub housing the file"
    )
    bucket_id: str = Field(
        default=...,
        description="The name of the bucket where the file is currently stored",
    )
    object_id: UUID4 = Field(
        default=..., description="The ID of the file specific to its S3 bucket"
    )
    secret_id: str | None = Field(
        default=None,
        description="The internal ID of the Data Hub-generated decryption secret",
    )
    decrypted_size: int = Field(
        default=..., description="The size of the unencrypted file"
    )
    encrypted_size: int = Field(
        default=...,
        description=(
            "The size of the encrypted file content. When the file is in the inbox, this"
            + " includes the Crypt4GH envelope. After re-encryption, the file no longer"
            + " contains an envelope, so the value is slightly smaller."
        ),
    )
    decrypted_sha256: str | None = Field(
        default=None,
        description="SHA-256 checksum of the entire unencrypted file content",
    )
    encrypted_parts_md5: list[str] | None = Field(
        default=None, description="The MD5 checksum for each file part, in sequence"
    )
    encrypted_parts_sha256: list[str] | None = Field(
        default=None, description="The SHA256 checksum for each file part, in sequence"
    )
    part_size: int = Field(
        default=...,
        description="The number of bytes in each file part (last part is likely smaller)",
    )
    failure_reason: str | None = Field(
        default=None,
        description="The reason for upload or interrogation failure, if applicable.",
    )
    model_config = ConfigDict(title="file_upload")


class FileUploadBox(BaseModel):
    """A class representing a box that bundles files belonging to the same upload."""

    id: UUID4 = Field(..., description="The ID of the box.")
    version: int = Field(..., description="A counter indicating resource version")
    state: UploadBoxState = Field(..., description="Current state of the box")
    file_count: int = Field(..., description="The number of files in the box")
    size: int = Field(
        ..., description="The total size of all files in the box, in bytes"
    )
    max_size: int = Field(
        ...,
        description="The maximum number of bytes allowed to be uploaded to the box across all files.",
    )
    storage_alias: str = Field(..., description="S3 storage alias to use for uploads")
    model_config = ConfigDict(title="file_upload_box")


class AuditRecord(BaseModel):
    """A generic record for audit purposes."""

    id: UUID4 = Field(
        default_factory=uuid4, description="A unique identifier for the record"
    )
    created: UTCDatetime = Field(
        ..., description="Timestamp when the record was created"
    )
    service: str = Field(
        ..., description="Name of the service that generated the record"
    )
    label: str = Field(..., description="Short label describing the action")
    description: str = Field(..., description="Detailed description of the action")
    user_id: UUID4 | None = Field(
        default=None, description="ID of the user who performed the action"
    )
    correlation_id: UUID4 = Field(
        ..., description="Correlation ID for tracing requests"
    )
    action: Literal["C", "R", "U", "D"] | None = Field(
        default=None, description="CRUD operation type"
    )
    entity: str | None = Field(default=None, description="Type of entity affected")
    entity_id: str | None = Field(default=None, description="ID of the entity affected")
    model_config = ConfigDict(title="audit_record")


class FileAccessionMapping(FileAccessionModel):
    """A class used to associate a file ID with an accession number"""

    file_id: UUID4 = Field(
        default=..., description="Unique identifier for the file upload"
    )
    model_config = ConfigDict(title="file_accession_mapping")
