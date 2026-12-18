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
"""Models for internal representation"""

from pydantic import (
    UUID4,
    BaseModel,
    Field,
    NonNegativeFloat,
    SecretBytes,
    model_validator,
)

from ghga_event_schemas.pydantic_ import FileUploadState
from ghga_service_commons.utils.utc_dates import UTCDatetime


class BaseFileInformation(BaseModel):
    """Basic file information - all that is needed for interrogation."""

    id: UUID4 = Field(default=..., description="Unique identifier for the file upload")
    storage_alias: str = Field(
        default=..., description="The storage alias of the Data Hub housing the file"
    )
    bucket_id: str = Field(
        default=...,
        description="The name of the bucket where the file is currently stored",
    )
    object_id: UUID4 = Field(
        default=..., description="The ID of the file specific to its S3 bucket."
    )
    decrypted_sha256: str | None = Field(
        default=None,
        description=(
            "SHA-256 checksum of the entire unencrypted file content. This will be"
            + " None when the FileUpload is still in the init state."
        ),
    )
    decrypted_size: int = Field(
        default=..., description="The size of the unencrypted file"
    )
    encrypted_size: int = Field(
        default=..., description="The encrypted size of the file before re-encryption"
    )
    part_size: int = Field(
        default=...,
        description="The number of bytes in each file part (last part is likely smaller)",
    )


class FileUnderInterrogation(BaseFileInformation):
    """A user-submitted file upload that needs to be interrogated"""

    box_id: UUID4 | None = Field(
        default=None,
        description="The ID of the FileUploadBox this file is associated with.",
    )
    state: FileUploadState = Field(
        default="init", description="The state of the FileUpload"
    )
    state_updated: UTCDatetime = Field(
        default=..., description="Timestamp of when state was updated"
    )
    interrogated: bool = Field(
        default=False, description="Indicates whether interrogation has been completed"
    )
    can_remove: bool = Field(
        default=False,
        description="Indicates whether the file can be deleted from the interrogation bucket",
    )
    leased_until: UTCDatetime | None = Field(
        default=None, description="The time at which the lease expires, if held"
    )
    leased_by: UUID4 | None = Field(
        default=None,
        description="The claimant ID of the DHFS instance holding the lease, if any",
    )
    claimed_at: UTCDatetime | None = Field(
        default=None, description="Timestamp of when the file was last claimed"
    )
    times_claimed: int = Field(
        default=0, description="The number of times the file has been claimed"
    )

    @model_validator(mode="after")
    def validate_conditional_fields(self) -> FileUnderInterrogation:
        """Validate that conditional fields are set based on passed status."""
        if not self.decrypted_sha256 and self.state not in [
            "init",
            "failed",
            "cancelled",
        ]:
            raise ValueError(
                f"The field decrypted_sha256 cannot be empty when state is {self.state}."
            )
        return self


class ClaimedFile(BaseFileInformation):
    """A file leased to a DHFS instance, including the output object ID"""

    reencrypted_object_id: UUID4 = Field(
        default=...,
        description=(
            "The ID under which the DHFS instance writes the re-encrypted object to"
            + " the interrogation bucket. Each claim issues a new one."
        ),
    )


class ObjectLedgerRecord(BaseModel):
    """A record of an object that a DHFS instance may write to the interrogation
    bucket of a Data Hub.

    FIS stores one for each object ID it issues with a claim or accepts in a success
    report, so that the cleanup can tell abandoned objects from unknown ones.
    """

    object_id: UUID4 = Field(
        default=..., description="The ID of the object in the interrogation bucket"
    )
    file_id: UUID4 = Field(
        default=..., description="The ID of the file the object belongs to"
    )
    storage_alias: str = Field(
        default=..., description="The storage alias of the Data Hub housing the object"
    )
    file_upload_deleted: bool = Field(
        default=False, description="Whether UCS deleted the file's FileUpload"
    )


class Claimant(BaseModel):
    """Identifies the DHFS instance that claims, renews or releases a file"""

    claimant_id: UUID4 = Field(
        default=..., description="The ID the DHFS instance generated at startup"
    )


class UploadBoxPriorityEntry(BaseModel):
    """One file upload box in the upload box priority list"""

    box_id: UUID4 = Field(default=..., description="The ID of the FileUploadBox")


class UploadBoxPriority(BaseModel):
    """The order in which the files of upload boxes are interrogated.

    FIS stores this subset of the `UploadBoxPriority` event published by RS.
    """

    id: str = Field(
        default=..., description="The fixed ID of the single priority document"
    )
    version: int = Field(
        default=..., description="A counter indicating resource version"
    )
    entries: list[UploadBoxPriorityEntry] = Field(
        default=...,
        description="The boxes in priority order. Index 0 is the highest priority.",
    )


class InterrogationReport(BaseModel):
    """Contains the results of file interrogation.

    This is the model stored in the FIS database.
    """

    file_id: UUID4 = Field(
        default=..., description="Unique identifier for the file upload"
    )
    storage_alias: str = Field(
        default=..., description="The storage alias of the Data Hub housing the file"
    )
    interrogated_at: UTCDatetime = Field(
        default=..., description="Timestamp showing when interrogation finished"
    )
    passed: bool = Field(..., description="Whether the interrogation was a success")
    bucket_id: str | None = Field(
        default=None,
        description=(
            "The name of the interrogation bucket the file is stored in, if the"
            + " interrogation was successful"
        ),
    )
    object_id: UUID4 | None = Field(
        default=None,
        description=(
            "The ID of the file specific to its S3 bucket, if the interrogation was"
            + " successful."
        ),
    )

    encrypted_parts_md5: list[str] | None = Field(
        default=None, description="Conditional upon success"
    )
    encrypted_parts_sha256: list[str] | None = Field(
        default=None, description="Conditional upon success"
    )
    encrypted_size: int | None = Field(
        default=None,
        description=(
            "The size of the encrypted file content without envelope, if interrogation"
            + " is successful."
        ),
    )
    reason: str | None = Field(
        default=None,
        description="Conditional upon failure, contains reason for failure",
    )
    wall_time_seconds: NonNegativeFloat | None = Field(
        default=None,
        description=(
            "Elapsed time of processing all file parts in seconds, if DHFS sent it"
        ),
    )
    stage_seconds: dict[str, NonNegativeFloat] | None = Field(
        default=None,
        description=(
            "Seconds spent in each processing stage, summed over all file parts, if"
            + " DHFS sent it. Parts run concurrently, so the sum can exceed the wall time."
        ),
    )


class InterrogationReportWithSecret(InterrogationReport):
    """An InterrogationReport which might contain the file encryption secret.

    This is the model expected by the HTTP API.
    """

    secret: SecretBytes | None = Field(
        default=None, description="Encrypted file encryption secret"
    )

    @model_validator(mode="after")
    def validate_conditional_fields(self) -> InterrogationReportWithSecret:
        """Validate that conditional fields are set based on passed status."""
        if self.passed:
            for attr in [
                "bucket_id",
                "object_id",
                "encrypted_parts_md5",
                "encrypted_parts_sha256",
                "secret",
                "encrypted_size",
            ]:
                if getattr(self, attr) is None:
                    raise ValueError(f"{attr} must not be None when passed is True")

        elif self.reason is None:
            raise ValueError("reason must not be None when passed is False")
        return self
