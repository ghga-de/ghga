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

"""Ports centered around outbound http calls"""

from abc import ABC, abstractmethod

from pydantic import UUID4, PositiveInt

from ghga_service_commons.utils.utc_dates import UTCDatetime
from rs.core.models import (
    BoxRequeueResult,
    FileStateCounts,
    FileUploadWithAccession,
    GrantId,
    UploadGrant,
)


class AccessClientPort(ABC):
    """An adapter for interacting with the access API to manage upload access grants"""

    class AccessAPIError(RuntimeError):
        """Raised when there's an error while communicating with the Access API"""

    class GrantNotFoundError(RuntimeError):
        """Raise when an the access API reports that it failed to find a grant."""

    @abstractmethod
    async def grant_upload_access(
        self,
        *,
        user_id: UUID4,
        iva_id: UUID4,
        box_id: UUID4,
        valid_from: UTCDatetime,
        valid_until: UTCDatetime,
    ) -> GrantId:
        """Grant upload access to a user for a box.

        Returns the created grant ID.

        Raises:
            AccessAPIError: if there's a problem during the operation.
        """

    @abstractmethod
    async def revoke_upload_access(self, *, grant_id: UUID4) -> None:
        """Revoke a user's access to an upload box.

        Raises:
            GrantNotFoundError: if the grant wasn't found.
            AccessAPIError: if there's a problem during the operation.
        """

    @abstractmethod
    async def get_upload_access_grants(
        self,
        *,
        user_id: UUID4 | None = None,
        iva_id: UUID4 | None = None,
        box_id: UUID4 | None = None,
        valid: bool | None = None,
    ) -> list[UploadGrant]:
        """Get a list of upload grants.

        Raises:
            AccessAPIError: if there's a problem during the operation.
        """

    @abstractmethod
    async def get_accessible_upload_boxes(self, user_id: UUID4) -> list[UUID4]:
        """Get list of upload box IDs accessible to a user.

        Raises:
            AccessAPIError: if there's a problem during the operation.
        """

    @abstractmethod
    async def check_box_access(self, *, user_id: UUID4, box_id: UUID4) -> bool:
        """Check if a user has access to a specific upload box.

        Raises:
            AccessAPIError: if there's a problem during the operation.
        """


class FileBoxClientPort(ABC):
    """An adapter for interacting with the service that owns FileUploadBoxes.

    This class is responsible for WOT generation and all pertinent error handling.
    """

    class OperationError(RuntimeError):
        """Raised when there's an error while communicating with the service"""

    class FUBVersionError(RuntimeError):
        """Raised when the requested version of a FileUploadBox is out of date."""

        def __init__(self, *, box_id: UUID4):
            msg = f"Requested version of FileUploadBox {box_id} is out of date."
            super().__init__(msg)

    class FUBStatsUnavailableError(RuntimeError):
        """Raised when the owning service applied the operation but could not update
        the FileUploadBox stats.

        The operation itself succeeded, so callers must not roll back. The stats and
        the box version arrive later via the FileUploadBox outbox event.
        """

        def __init__(self, *, box_id: UUID4):
            msg = f"FileUploadBox {box_id} stats could not be updated by its owner."
            super().__init__(msg)

    class FUBMaxSizeTooLowError(RuntimeError):
        """Raised when the new max_size is smaller than the bytes already uploaded."""

    class FUBIncompleteOrFailedError(RuntimeError):
        """Raised when locking or archiving is rejected because some files are still
        being uploaded, failed interrogation and need attention, or were not uploaded.

        The owning service reports the groups separately:
        - `incomplete_uploads`: files still in the `init` state. When archiving,
          this also includes files in the `inbox` state.
        - `need_attention`: files that failed interrogation and must be resolved.
        - `not_uploaded`: uploads that failed or were deleted and were not uploaded
          again. They only block locking.
        """

        def __init__(
            self,
            *,
            incomplete_uploads: list[UUID4],
            need_attention: list[UUID4],
            not_uploaded: list[UUID4] | None = None,
        ):
            self.incomplete_uploads = incomplete_uploads
            self.need_attention = need_attention
            self.not_uploaded = not_uploaded or []
            super().__init__(
                f"{len(incomplete_uploads)} file(s) are incomplete,"
                + f" {len(need_attention)} file(s) need attention and"
                + f" {len(self.not_uploaded)} file(s) were not uploaded."
            )

    class FUBStateError(RuntimeError):
        """Raised when the FileUploadBox's state precludes the operation, i.e. it is
        locked or archived.
        """

    class FileUploadNotFoundError(RuntimeError):
        """Raised when the FileUpload doesn't exist in the owning service."""

        def __init__(self, *, file_id: UUID4):
            msg = f"FileUpload {file_id} was not found in the owning service."
            super().__init__(msg)

    class FileUploadStateError(RuntimeError):
        """Raised when the owning service refuses to requeue a FileUpload because it
        isn't in the 'failed_interrogation' state.
        """

    class RequeueError(RuntimeError):
        """Raised when the owning service can't requeue a FileUpload because its
        uploaded object is no longer in the inbox.
        """

    @abstractmethod
    async def create_file_upload_box(
        self, *, storage_alias: str, max_size: PositiveInt
    ) -> UUID4:
        """Create a new FileUploadBox in owning service.

        Raises:
            OperationError if there's a problem with the operation.
        """

    @abstractmethod
    async def lock_file_upload_box(
        self, *, box_id: UUID4, version: int, force: bool = False
    ) -> None:
        """Lock a FileUploadBox in the owning service.

        Raises:
            FUBIncompleteOrFailedError if force=False and there are incomplete uploads,
                failed files that require attention, or failed or deleted uploads.
            FUBVersionError if the remote box version differs from `version`.
            OperationError if there's a problem with the operation.
            FUBStatsUnavailableError if the operation succeeded but the owning
                service could not recompute the box stats.
        """

    @abstractmethod
    async def unlock_file_upload_box(self, *, box_id: UUID4, version: int) -> None:
        """Unlock a FileUploadBox in the owning service.

        Raises:
            FUBVersionError if the remote box version differs from `version`.
            OperationError if there's a problem with the operation.
            FUBStatsUnavailableError if the operation succeeded but the owning
                service could not recompute the box stats.
        """

    @abstractmethod
    async def get_file_upload_list(  # noqa: PLR0913
        self,
        *,
        box_id: UUID4,
        skip: int = 0,
        limit: int | None = None,
        sort: list[str] | None = None,
        with_checksums: bool = False,
        missing_box_ok: bool = False,
    ) -> tuple[list[FileUploadWithAccession], int]:
        """Get a page of file uploads in a FileUploadBox.

        Returns a 2-tuple of the page's file uploads and the total (unpaginated) count.
        It is assumed that `skip`, `limit`, and `sort` are validated beforehand - they
        are not validated in this method.

        `skip`, `limit`, and `sort` are forwarded to the owning service's paginated
        endpoint. `sort` is a list of FileUpload field names to sort by, each optionally
        prefixed with a dash to denote descending order. When omitted, the owning
        service's default ordering (by alias) is used.

        `with_checksums` is forwarded to the owning service to control whether the
        per-part checksum lists (`encrypted_parts_md5` and `encrypted_parts_sha256`) are
        included on each file upload. When False, the owning service returns None for
        those fields.

        If the FileUploadBox does not exist and `missing_box_ok` is set to True, this
        method will return an empty page. Otherwise it will raise an OperationError.

        Raises:
            OperationError if there's a problem with the operation.
        """

    @abstractmethod
    async def get_all_file_uploads(
        self,
        *,
        box_id: UUID4,
        with_checksums: bool = False,
        missing_box_ok: bool = False,
    ) -> list[FileUploadWithAccession]:
        """Get every file upload in a FileUploadBox by paging through the endpoint.

        Use this instead of `get_file_upload_list` when the complete set of uploads is
        required (e.g. for deletion or validation) rather than a single page.

        `with_checksums` determines if per-part checksum lists are populated or `None`.

        If the FileUploadBox does not exist and `missing_box_ok` is set to True, this
        method will return an empty list. Otherwise it will raise an OperationError.

        Raises:
            OperationError if there's a problem with the operation.
        """

    @abstractmethod
    async def get_file_state_counts(
        self, *, box_ids: list[UUID4]
    ) -> dict[UUID4, FileStateCounts]:
        """Get the number of file uploads per state in each of the given
        FileUploadBoxes.

        All states are included, also those that do not count toward a box's
        `file_count`. Boxes without file uploads, including unknown ones, are absent
        from the result, as are states without file uploads.

        Raises:
            OperationError if there's a problem with the operation.
        """

    @abstractmethod
    async def archive_file_upload_box(self, *, box_id: UUID4, version: int) -> None:
        """Archive a FileUploadBox in the owning service.

        Raises:
            FUBIncompleteOrFailedError if the box still contains uploads that have not
                been interrogated yet or files that failed interrogation.
            FUBVersionError if the remote box version differs from `version`.
            OperationError if there's any other problem with the operation.
            FUBStatsUnavailableError if the operation succeeded but the owning
                service could not recompute the box stats.
        """

    @abstractmethod
    async def resize_file_upload_box(
        self, *, box_id: UUID4, version: int, max_size: PositiveInt
    ) -> None:
        """Resize a FileUploadBox in the owning service.

        Raises:
            FUBVersionError if the remote box version differs from `version`.
            FUBMaxSizeTooLowError if the new max_size is smaller than bytes already
            uploaded.
            OperationError if there's a problem with the operation.
        """

    @abstractmethod
    async def delete_file_upload(self, *, box_id: UUID4, file_id: UUID4) -> None:
        """Delete a FileUpload from a FileUploadBox in the owning service.

        Raises:
            FUBStateError if the FileUploadBox is locked.
            OperationError if there's any other problem with the operation.
            FUBStatsUnavailableError if the file was deleted but the owning
                service could not update the box stats.
        """

    @abstractmethod
    async def delete_file_upload_box(self, *, box_id: UUID4, version: int) -> None:
        """Delete a FileUploadBox and all its FileUploads in the owning service.

        A 404 (box not found) is treated as success so that retries after a partial
        deletion are idempotent.

        Raises:
            FUBVersionError if the remote box version differs from `version`.
            OperationError if there's any other problem with the operation.
        """

    @abstractmethod
    async def requeue_single_file_upload(
        self, *, box_id: UUID4, file_id: UUID4
    ) -> None:
        """Requeue a FileUpload that failed interrogation in the owning service.

        The uploaded object is still in the inbox, so the file is only set back to the
        inbox state - it does not have to be uploaded again.

        Raises:
            FileUploadNotFoundError if the FileUpload doesn't exist.
            FUBStateError if the FileUploadBox is archived.
            FileUploadStateError if the FileUpload isn't in the 'failed_interrogation'
                state.
            RequeueError if the FileUpload's uploaded object is no longer in the inbox.
            OperationError if there's any other problem with the operation.
        """

    @abstractmethod
    async def requeue_all_box_uploads(self, *, box_id: UUID4) -> BoxRequeueResult:
        """Requeue every FileUpload in a FileUploadBox that failed interrogation.

        Files that couldn't be requeued due to an error are reported in the result's
        `skipped` list instead of failing the whole operation.

        Raises:
            FUBStateError if the FileUploadBox is archived.
            OperationError if there's any other problem with the operation.
        """
