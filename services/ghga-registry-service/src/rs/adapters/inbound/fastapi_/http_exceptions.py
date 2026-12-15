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

"""A collection of http exceptions."""

from pydantic import UUID4, BaseModel

from ghga_service_commons.httpyexpect.server import HttpCustomExceptionBase
from rs.constants import (
    EXC_ID_ACCESSION_MAP_ERROR,
    EXC_ID_ARCHIVAL_PREREQS_NOT_MET,
    EXC_ID_BOX_MAX_SIZE_TOO_LOW,
    EXC_ID_BOX_NOT_FOUND,
    EXC_ID_BOX_STATE_ERROR,
    EXC_ID_BOX_TITLE_EXISTS,
    EXC_ID_BOX_VERSION_OUTDATED,
    EXC_ID_FILE_UPLOAD_NOT_FOUND,
    EXC_ID_FILE_UPLOAD_STATE_ERROR,
    EXC_ID_GRANT_NOT_FOUND,
    EXC_ID_INCOMPLETE_OR_FAILED,
    EXC_ID_INTERNAL_ERROR,
    EXC_ID_INVALID_STATE_CHANGE,
    EXC_ID_NOT_AUTHORIZED,
    EXC_ID_REQUEUE_ERROR,
    EXC_ID_STUDY_NOT_FOUND,
)

__all__ = [
    "HttpAccessionMapError",
    "HttpArchivalPrereqsError",
    "HttpBoxMaxSizeTooLowError",
    "HttpBoxNotFoundError",
    "HttpBoxStateError",
    "HttpBoxTitleExistsError",
    "HttpBoxVersionError",
    "HttpFileUploadNotFoundError",
    "HttpFileUploadStateError",
    "HttpGrantNotFoundError",
    "HttpIncompleteOrFailedError",
    "HttpInternalError",
    "HttpNotAuthorizedError",
    "HttpRequeueError",
    "HttpStateChangeError",
    "HttpStudyNotFoundError",
]


class HttpAccessionMapError(HttpCustomExceptionBase):
    """Thrown when an accession map submission fails for any map-related reason.

    The `error_type` field in the response body identifies the specific failure.
    See `RDUBManagerPort.AccessionMapError` for the full set of values and which
    accompanying lists are populated for each.
    """

    exception_id = EXC_ID_ACCESSION_MAP_ERROR

    class DataModel(BaseModel):
        """Model for exception data"""

        error_type: str
        conflicting_accessions: list[str] = []
        unknown_accessions: list[str] = []
        affected_file_ids: list[str] = []

    def __init__(
        self,
        *,
        error_type: str,
        conflicting_accessions: list[str] | None = None,
        unknown_accessions: list[str] | None = None,
        affected_file_ids: list[str] | None = None,
        status_code: int = 409,
    ):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description="Accession map submission failed.",
            data={
                "error_type": error_type,
                "conflicting_accessions": conflicting_accessions or [],
                "unknown_accessions": unknown_accessions or [],
                "affected_file_ids": affected_file_ids or [],
            },
        )


class HttpBoxTitleExistsError(HttpCustomExceptionBase):
    """Thrown when a FileUploadBox with the given title already exists."""

    exception_id = EXC_ID_BOX_TITLE_EXISTS

    class DataModel(BaseModel):
        """Model for exception data"""

        title: str

    def __init__(self, *, title: str, status_code: int = 409):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=(
                f"A ResearchDataUploadBox with the title '{title}' already exists."
            ),
            data={"title": title},
        )


class HttpArchivalPrereqsError(HttpCustomExceptionBase):
    """Thrown when archival prerequisites are not met (e.g. files missing
    accessions).
    """

    exception_id = EXC_ID_ARCHIVAL_PREREQS_NOT_MET

    def __init__(self, *, status_code: int = 409):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description="Archival prerequisites are not met.",
            data={},
        )


class HttpBoxMaxSizeTooLowError(HttpCustomExceptionBase):
    """Thrown when the requested max size is smaller than bytes already uploaded."""

    exception_id = EXC_ID_BOX_MAX_SIZE_TOO_LOW

    def __init__(self, *, status_code: int = 409):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=(
                "The requested max size is lower than the bytes already uploaded."
            ),
            data={},
        )


class HttpStateChangeError(HttpCustomExceptionBase):
    """Thrown when the requested box state transition is not permitted."""

    exception_id = EXC_ID_INVALID_STATE_CHANGE

    def __init__(self, *, status_code: int = 409):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description="The requested state change is invalid.",
            data={},
        )


class HttpBoxVersionError(HttpCustomExceptionBase):
    """Thrown when a request references an outdated resource version."""

    exception_id = EXC_ID_BOX_VERSION_OUTDATED

    def __init__(self, *, status_code: int = 409):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description="The resource version is out of date. Please fetch the latest data and try again.",
            data={},
        )


class HttpBoxStateError(HttpCustomExceptionBase):
    """Thrown when an operation is incompatible with the box's current state."""

    exception_id = EXC_ID_BOX_STATE_ERROR

    class DataModel(BaseModel):
        """Model for exception data"""

        state: str

    def __init__(
        self, *, state: str, operation: str = "deleted", status_code: int = 409
    ):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=f"A box in the '{state}' state cannot be {operation}.",
            data={"state": state},
        )


class HttpBoxNotFoundError(HttpCustomExceptionBase):
    """Thrown when a FileUploadBox with given ID could not be found."""

    exception_id = EXC_ID_BOX_NOT_FOUND

    class DataModel(BaseModel):
        """Model for exception data"""

        box_id: UUID4

    def __init__(self, *, box_id: UUID4, status_code: int = 404):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=(f"FileUploadBox with ID {box_id} not found."),
            data={"box_id": str(box_id)},
        )


class HttpFileUploadNotFoundError(HttpCustomExceptionBase):
    """Thrown when a FileUpload with given ID could not be found."""

    exception_id = EXC_ID_FILE_UPLOAD_NOT_FOUND

    class DataModel(BaseModel):
        """Model for exception data"""

        file_id: UUID4

    def __init__(self, *, file_id: UUID4, status_code: int = 404):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=(f"FileUpload with ID {file_id} not found."),
            data={"file_id": str(file_id)},
        )


class HttpFileUploadStateError(HttpCustomExceptionBase):
    """Thrown when a FileUpload is not in a state that allows a requeue."""

    exception_id = EXC_ID_FILE_UPLOAD_STATE_ERROR

    class DataModel(BaseModel):
        """Model for exception data"""

        file_id: UUID4

    def __init__(self, *, file_id: UUID4, reason: str, status_code: int = 409):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=reason,
            data={"file_id": str(file_id)},
        )


class HttpRequeueError(HttpCustomExceptionBase):
    """Thrown when a FileUpload can't be requeued because its uploaded object is no
    longer in the inbox.
    """

    exception_id = EXC_ID_REQUEUE_ERROR

    class DataModel(BaseModel):
        """Model for exception data"""

        file_id: UUID4

    def __init__(self, *, file_id: UUID4, reason: str, status_code: int = 500):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=reason,
            data={"file_id": str(file_id)},
        )


class HttpGrantNotFoundError(HttpCustomExceptionBase):
    """Thrown when an upload access grant with given ID could not be found."""

    exception_id = EXC_ID_GRANT_NOT_FOUND

    class DataModel(BaseModel):
        """Model for exception data"""

        grant_id: UUID4

    def __init__(self, *, grant_id: UUID4, status_code: int = 404):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=(f"Upload access grant with ID {grant_id} not found."),
            data={"grant_id": str(grant_id)},
        )


class HttpStudyNotFoundError(HttpCustomExceptionBase):
    """Thrown when a study with given ID could not be found."""

    exception_id = EXC_ID_STUDY_NOT_FOUND

    class DataModel(BaseModel):
        """Model for exception data"""

        study_id: str

    def __init__(self, *, study_id: str, status_code: int = 404):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=(f"Study with ID {study_id} not found."),
            data={"study_id": study_id},
        )


class HttpNotAuthorizedError(HttpCustomExceptionBase):
    """Thrown when the user is not authorized to perform the requested action."""

    exception_id = EXC_ID_NOT_AUTHORIZED

    def __init__(self, *, status_code: int = 403):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description="Not authorized",
            data={},
        )


class HttpIncompleteOrFailedError(HttpCustomExceptionBase):
    """Thrown when locking a box is rejected because there are unfinished uploads,
    files that failed re-encryption and need attention, and/or uploads that failed or
    were deleted and were not uploaded again.
    """

    exception_id = EXC_ID_INCOMPLETE_OR_FAILED

    class DataModel(BaseModel):
        """Model for exception data"""

        incomplete_uploads: list[UUID4]
        need_attention: list[UUID4]
        not_uploaded: list[UUID4]

    def __init__(
        self,
        *,
        incomplete_uploads: list[UUID4],
        need_attention: list[UUID4],
        not_uploaded: list[UUID4],
        status_code: int = 409,
    ):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=(
                "Cannot update box: there are ongoing uploads, re-encryption failures"
                + " that need attention and/or failed or deleted uploads."
            ),
            data={
                "incomplete_uploads": [str(fid) for fid in incomplete_uploads],
                "need_attention": [str(fid) for fid in need_attention],
                "not_uploaded": [str(fid) for fid in not_uploaded],
            },
        )


class HttpInternalError(HttpCustomExceptionBase):
    """Thrown for otherwise unhandled exceptions"""

    exception_id = EXC_ID_INTERNAL_ERROR

    def __init__(
        self,
        *,
        message: str = "An internal server error has occurred.",
        status_code: int = 500,
    ):
        """Construct message and init the exception."""
        super().__init__(
            status_code=status_code,
            description=message,
            data={},
        )
