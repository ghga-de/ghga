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

"""Port definition for the RDUBManager."""

from abc import ABC, abstractmethod
from collections.abc import Collection

from pydantic import UUID4, PositiveInt

from ghga_service_commons.auth.ghga import AuthContext
from ghga_service_commons.utils.utc_dates import UTCDatetime
from rs.core.models import (
    PID,
    BoxRequeueResult,
    BoxRetrievalResults,
    BoxUploadsPage,
    FileStateCounts,
    FileUploadBox,
    GrantId,
    GrantWithBoxInfo,
    HubStorageSummary,
    ResearchDataUploadBox,
    UploadBoxState,
)


class RDUBManagerPort(ABC):
    """Port for a class that executes operations surrounding ResearchDataUploadBoxes"""

    class BoxAccessError(RuntimeError):
        """Raised when a ResearchDataUploadBox cannot be accessed."""

    class BoxNotFoundError(RuntimeError):
        """Raised when a ResearchDataUploadBox is not found in the DB."""

        def __init__(self, *, box_id: UUID4):
            msg = f"The ResearchDataUploadBox with ID {box_id} was not found in the DB."
            super().__init__(msg)

    class GrantNotFoundError(RuntimeError):
        """Raised when unable to revoke a grant because it doesn't exist."""

        def __init__(self, *, grant_id: UUID4) -> None:
            msg = f"Failed to revoke grant {grant_id} because it doesn't exist."
            super().__init__(msg)

    class AccessionMapError(RuntimeError):
        """Raised when an operation fails for a reason directly related to the accession
        map.

        `error_type` is always set and indicates the specific failure:
        - "archived": box is already archived; no item lists populated.
        - "duplicate_file_ids": a file ID appears more than once; `affected_file_ids`
          contains the duplicated IDs.
        - "unknown_file_ids": map references file IDs not present in the box;
          `affected_file_ids` contains them.
        - "unmapped_file_ids": active box files are absent from the map;
          `affected_file_ids` contains them.
        - "accession_conflict": accessions already mapped to different file IDs or
          attributed to a different study; `conflicting_accessions` contains them.
        - "unknown_accessions": accessions not registered yet (no unmapped entry);
          `unknown_accessions` contains them.
        """

        def __init__(
            self,
            message: str = "",
            *,
            error_type: str,
            conflicting_accessions: list[str] | None = None,
            unknown_accessions: list[str] | None = None,
            affected_file_ids: list[str] | None = None,
        ) -> None:
            self.error_type = error_type
            self.conflicting_accessions = conflicting_accessions or []
            self.unknown_accessions = unknown_accessions or []
            self.affected_file_ids = affected_file_ids or []
            super().__init__(message)

    class ArchivalPrereqsError(RuntimeError):
        """Raised when the pre-requisites for box archival are not met."""

    class BoxVersionError(RuntimeError):
        """Raised when changes to a resource can't be made because the request
        references a version of the resource that is not current.
        """

    class BoxUpdateConflictError(RuntimeError):
        """Raised when a change could not be recorded on the ResearchDataUploadBox
        because it kept being changed by concurrent writes.

        Raised from two places, both on purpose:
        - By the event consumer, so the event is retried and then dead-lettered
          rather than committed and lost.
        - By a core call whose change is already applied elsewhere, where it
          must not read as a version conflict the caller could retry. It has no
          handler in the router, so it surfaces as a 500 rather than a 409.
        """

    class BoxIncompleteOrFailedError(RuntimeError):
        """Raised when locking or archiving is rejected because files have incomplete
        uploads. This also includes files that failed interrogation and require some
        kind of resolution one way or the other.
        - `incomplete_uploads`: uploads that have not finished yet. When locking, a
          user may retry with `force=True` to lock the box and let them run to
          completion. When archiving, they must finish (or be removed) first.
        - `need_attention`: files that failed interrogation. These have to be
          manually resolved by the submitter or a Data Steward. Since file deletion
          requires an unlocked box, resolving them on a locked box means unlocking it,
          deleting (or re-uploading) the offending files, and locking it again. A
          file that was only deleted then counts as `not_uploaded`.
        - `not_uploaded`: uploads that failed or were deleted and were not uploaded
          again. They only block locking; a user may upload the files again or retry
          with `force=True`.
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

    class BoxTitleExistsError(RuntimeError):
        """Raised when trying to create an upload box with a title that already
        exists.
        """

    class BoxMaxSizeTooLowError(RuntimeError):
        """Raised when the requested max_size is smaller than the bytes already
        uploaded.
        """

    class BoxStateError(RuntimeError):
        """Raised when an operation is incompatible with the box's current state
        (e.g. an archived box cannot be deleted).
        """

        def __init__(self, *, operation: str, state: UploadBoxState):
            self.state = state
            super().__init__(f"Cannot {operation} because the box state is '{state}'.")

    class StateChangeError(RuntimeError):
        """Raised when there is an attempt to make an invalid state change for
        a Research Data Upload Box.
        """

        def __init__(self, *, old_state: UploadBoxState, new_state: UploadBoxState):
            msg = (
                f"Research Data Upload Boxes cannot be changed from '{old_state}'"
                + f" to '{new_state}'."
            )
            super().__init__(msg)

    class FileUploadNotFoundError(RuntimeError):
        """Raised when a FileUpload is not found in the file box service."""

        def __init__(self, *, file_id: UUID4):
            msg = f"The FileUpload with ID {file_id} was not found."
            super().__init__(msg)

    class FileUploadStateError(RuntimeError):
        """Raised when a FileUpload cannot be requeued because it isn't in the
        'failed_interrogation' state.
        """

    class RequeueError(RuntimeError):
        """Raised when a FileUpload cannot be requeued because its uploaded object is
        no longer in the inbox.
        """

    @abstractmethod
    async def create_research_data_upload_box(
        self,
        *,
        title: str,
        description: str,
        storage_alias: str,
        max_size: PositiveInt,
        data_steward_id: UUID4,
    ) -> UUID4:
        """Create a new research data upload box.

        This operation:
        1. Creates a FileUploadBox in the service that owns them
        2. Creates a ResearchDataUploadBox locally
        3. Emits events and audit records

        Returns:
            The UUID of the newly created research data upload box

        Raises:
            BoxTitleExistsError: If a box with the given title already exists.
            OperationError: If there's a problem creating a corresponding FileUploadBox.
        """
        ...

    @abstractmethod
    async def update_research_data_upload_box(  # noqa: PLR0913
        self,
        *,
        box_id: UUID4,
        version: int,
        title: str | None,
        description: str | None,
        auth_context: AuthContext,
        state: UploadBoxState | None = None,
        max_size: PositiveInt | None = None,
        force: bool = False,
    ) -> None:
        """Update a research data upload box.

        Raises:
            BoxNotFoundError: If the research data upload box doesn't exist.
            BoxAccessError: If the user doesn't have access to the research data
                upload box.
            BoxVersionError: If the requested ResearchDataUploadBox version is outdated
                or the FileUploadBox version is outdated when updating the
                FileUploadBox.
            StateChangeError: If the requested state transition is invalid.
            OperationError: If there's a problem updating the corresponding
                FileUploadBox.
            BoxIncompleteOrFailedError: If locking with `force` unset and the box has
                ongoing uploads, files that failed interrogation, or failed or deleted
                uploads, or if archiving a box that still has uninterrogated files or
                files that failed interrogation.
            ArchivalPrereqsError: If trying to archive the box and prerequisites
                aren't met.
            BoxSizeTooSmallError: If the new max_size is smaller than bytes already
                uploaded.
            ValueError: If state and max_size are both specified.
        """
        ...

    @abstractmethod
    async def grant_upload_access(  # noqa: PLR0913
        self,
        *,
        user_id: UUID4,
        iva_id: UUID4,
        box_id: UUID4,
        valid_from: UTCDatetime,
        valid_until: UTCDatetime,
        granting_user_id: UUID4,
    ) -> GrantId:
        """Grant upload access to a user for a specific research data upload box.

        Returns the created grant ID.

        Raises:
            AccessAPIError: if there's a problem communicating with the access API.
            BoxNotFoundError: If the box doesn't exist.
        """
        ...

    @abstractmethod
    async def revoke_upload_access_grant(self, grant_id: UUID4) -> None:
        """Revoke a user's access to an upload box.

        Raises:
            GrantNotFoundError: if the grant wasn't found in the access API.
            AccessAPIError: if there's a problem communicating with the access API.
        """
        ...

    @abstractmethod
    async def get_upload_access_grants(
        self,
        *,
        user_id: UUID4 | None = None,
        iva_id: UUID4 | None = None,
        box_id: UUID4 | None = None,
        valid: bool | None = None,
    ) -> list[GrantWithBoxInfo]:
        """Get a list of upload grants with the associated box titles and descriptions.
        Results are sorted by validity, user ID, IVA ID, box ID, and grant ID.

        Raises:
            AccessAPIError: If there's a problem communicating with the access API.
        """
        ...

    @abstractmethod
    async def get_upload_box_files(  # noqa: PLR0913
        self,
        *,
        box_id: UUID4,
        auth_context: AuthContext,
        skip: int = 0,
        limit: int | None = None,
        sort: list[str] | None = None,
        with_checksums: bool = False,
    ) -> BoxUploadsPage:
        """Get a page of file uploads for a research data upload box.

        `skip`, `limit`, and `sort` are normally forwarded to the file box service's
        paginated endpoint. `sort` is a list of FileUpload field names to sort by, each
        optionally prefixed with a dash to denote descending order; when omitted, the
        file box service's default ordering (by alias) is used.
        Returns a BoxUploadsPage with the page's file uploads and the total unpaginated
        count.
        It is assumed that `skip`, `limit`, and `sort` are validated beforehand - they
        are not validated in this method.

        A sort order involving the accession is applied by the implementation itself,
        since accessions are unknown to the file box service.

        `with_checksums` determines whether the per-part checksum lists
        (`encrypted_parts_md5` and `encrypted_parts_sha256`) are populated or null.

        Raises:
            BoxNotFoundError: If the box doesn't exist.
            BoxAccessError: If the user doesn't have access to the box.
            OperationError: If there's a problem querying the file box service.
            AccessAPIError: If there's a problem querying the access api
        """
        ...

    @abstractmethod
    async def upsert_file_upload_box(self, file_upload_box: FileUploadBox) -> None:
        """Handle FileUploadBox update events from file box service.

        Updates the corresponding ResearchDataUploadBox with latest file count and size.

        Other methods can update the same document (e.g. change description), so each
        attempt is guarded on the version it reads and retried against a fresh copy.

        Raises:
            BoxUpdateConflictError: If the RDUB kept changing underneath.
        """

    @abstractmethod
    async def get_research_data_upload_box(
        self, *, box_id: UUID4, auth_context: AuthContext
    ) -> ResearchDataUploadBox:
        """Retrieve a Research Data Upload Box by ID.

        For regular users, the access api will be queried. For Data Stewards, this check
        is skipped.

        Raises:
            BoxAccessError: If the user doesn't have access to the box
            BoxNotFoundError: If the box doesn't exist
            AccessAPIError: If there's a problem querying the access api
        """
        ...

    @abstractmethod
    async def get_research_data_upload_boxes(
        self,
        *,
        auth_context: AuthContext,
        skip: int | None = None,
        limit: int | None = None,
        state: UploadBoxState | None = None,
    ) -> BoxRetrievalResults:
        """Retrieve all Research Data Upload Boxes, optionally paginated.

        For data stewards, returns all boxes. For regular users, only returns boxes
        they have access to according to the Access API.

        Results are sorted first by state ("open" first), then by most
        recently changed, and then by box ID. Results can also be filtered to show boxes
        with a chosen state.

        Returns a BoxRetrievalResults instance with the boxes and unpaginated count.
        """
        ...

    @abstractmethod
    async def get_file_state_counts(
        self, *, box_ids: Collection[UUID4] | None = None
    ) -> dict[UUID4, FileStateCounts]:
        """Get the number of file uploads per state for the open and locked research
        data upload boxes, keyed by the box ID.

        If `box_ids` is given, only the boxes among them are counted, else all of them.
        All states are included, also `init`, `failed` and `cancelled`, which do not
        count toward a box's `file_count`. Boxes without file uploads and states
        without file uploads are absent from the result. Archived boxes are absent
        too, since all their files are archived.

        Raises:
            OperationError: If there's a problem querying the file box service.
        """
        ...

    @abstractmethod
    async def get_storage_overview(self) -> list[HubStorageSummary]:
        """Aggregate upload box storage statistics per data hub (storage alias)."""
        ...

    @abstractmethod
    async def delete_file_upload(
        self,
        *,
        box_id: UUID4,
        file_id: UUID4,
        auth_context: AuthContext,
    ) -> None:
        """Delete a FileUpload from an upload box.

        Requires either the Data Steward role or upload access to the box.

        The box must be unlocked. Since a box can be locked while uploads are still
        ongoing, a locked box may hold files that need to be deleted (e.g. ones that
        failed interrogation). In such a case, a Data Steward will have to unlock
        the box first and lock it again after the deletion.

        Raises:
            BoxNotFoundError: If the box doesn't exist.
            BoxAccessError: If the user doesn't have access to the box.
            BoxStateError: If the box is locked.
            OperationError: If there's a problem communicating with the file box
                service.
        """
        ...

    @abstractmethod
    async def requeue_single_file_upload(
        self, *, box_id: UUID4, file_id: UUID4, data_steward_id: UUID4
    ) -> None:
        """Requeue a file upload that failed interrogation.

        The file is set back to the inbox state so it gets interrogated again.
        The uploaded object remains in S3, so no re-upload is needed.
        Only files that failed interrogation can be requeued.

        The box can be locked, since files that failed interrogation still
        have to be resolved after the box is locked.

        Raises:
            BoxNotFoundError: If the box doesn't exist.
            BoxStateError: If the box is archived.
            FileUploadNotFoundError: If the file upload doesn't exist.
            FileUploadStateError: If the file upload isn't in the 'failed_interrogation'
                state.
            RequeueError: If the file upload's object is no longer in the inbox.
            OperationError: If there's a problem communicating with the file box
                service.
        """
        ...

    @abstractmethod
    async def requeue_all_box_uploads(
        self, *, box_id: UUID4, data_steward_id: UUID4
    ) -> BoxRequeueResult:
        """Requeue every file upload in a box that failed interrogation.

        Files that couldn't be requeued due to an error are reported in the
        result's `skipped` list rather than failing the whole operation. The
        result's `requeued` list contains the IDs of all requeued files.

        Raises:
            BoxNotFoundError: If the box doesn't exist.
            BoxStateError: If the box is archived.
            OperationError: If there's a problem communicating with the file box
                service.
        """
        ...

    @abstractmethod
    async def delete_research_data_upload_box(
        self,
        *,
        box_id: UUID4,
        version: int,
        user_id: UUID4,
    ) -> None:
        """Delete a ResearchDataUploadBox and its corresponding FileUploadBox.

        The RDUB (and FUB) must be not be in the 'archived' state.
        The version must match what is in the database.

        First, the file list is retrieved from UCS. Then any corresponding file
        accession mappings are deleted from UCS. Then the FileUploadBox and associated
        FileUploads are deleted, followed by any valid upload grants, and finally the
        ResearchDataUploadBox.

        Raises:
            BoxNotFoundError: If the box doesn't exist.
            BoxVersionError: If the requested ResearchDataUploadBox version is outdated,
                or the associated FileUploadBox version is outdated.
            BoxStateError: If the box is archived and cannot be deleted.
            OperationError: If there's a problem communicating with the file box
                service.
        """
        ...

    @abstractmethod
    async def store_accession_map(
        self,
        *,
        box_id: UUID4,
        box_version: int,
        accession_map: dict[PID, UUID4],
        study_id: PID,
    ) -> None:
        """Update the file accession map for a given box and publish an outbox event.
        This results in a version increment for the ResearchDataUploadBox.

        **Cancelled and 'failed' files are ignored. Files in the 'failed_interrogation'
        state still require a mapping, since they are expected to be resolved rather
        than dropped.**

        Check the specified ResearchDataUploadBox to verify it exists, that the version
        stated in the request is current, and the box has not already been archived.

        Next, check the mapping to verify that every file ID is specified exactly
        once (and thus mapping is 1:1). This does not mean that the mapping contains
        all accessions in the study, just all the accessions associated with the upload
        box.

        Then retrieve the latest list of files in the box from the File Box API to
        verify that:
        - each file ID in the mapping exists in the retrieved list of files
        - all file IDs in the box are included in the mapping

        Finally, submit the accession map to the file controller and update the RDUB
        version.

        Raises:
            BoxNotFoundError: If the box doesn't exist
            BoxVersionError: If the requested ResearchDataUploadBox version is outdated
            AccessionMapError: In all cases `error_type` is set. See the class
            docstring for the full mapping of `error_type` values to populated fields.
            Raised when the box is archived, any file IDs are duplicated, unknown, or
            unmapped, or any accessions conflict with existing immutable mappings.
        """
        ...
