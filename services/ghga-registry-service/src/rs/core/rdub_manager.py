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

"""Logic for creating and managing ResearchDataUploadBoxes."""

import logging
from collections import Counter
from collections.abc import Collection
from typing import Any
from uuid import UUID

from pydantic import UUID4, PositiveInt

from ghga_service_commons.auth.ghga import AuthContext
from ghga_service_commons.utils.utc_dates import UTCDatetime
from hexkit.protocols.dao import (
    NoHitsFoundError,
    ResourceNotFoundError,
    UniqueConstraintViolationError,
    race_condition_retries,
)
from hexkit.utils import now_utc_ms_prec
from rs.constants import RDUB_OWNED_FIELDS, STAMP_FIELDS, VALID_STATE_TRANSITIONS
from rs.core.models import (
    PID,
    BoxRequeueResult,
    BoxRetrievalResults,
    BoxUploadsPage,
    FileStateCounts,
    FileUploadBox,
    FileUploadWithAccession,
    GrantId,
    GrantWithBoxInfo,
    HubStorageSummary,
    ResearchDataUploadBox,
    UploadBoxState,
)
from rs.ports.inbound.files import FileControllerPort
from rs.ports.inbound.priority import UploadBoxPriorityManagerPort
from rs.ports.inbound.rdub_manager import RDUBManagerPort
from rs.ports.outbound.audit import AuditRepositoryPort
from rs.ports.outbound.dao import BoxDao
from rs.ports.outbound.http import AccessClientPort, FileBoxClientPort

log = logging.getLogger(__name__)

# How often to re-read and re-apply an inbound FileUploadBox update whose RDUB was
# changed by a request in the meantime. Should usually resolve in one attempt, but this
# acts as a reasonable cap.
MAX_UPSERT_ATTEMPTS = 3

__all__ = ["RDUBManager"]


def is_data_steward(auth_context: AuthContext) -> bool:
    """Returns a bool indicating if the auth context is for a Data Steward"""
    return "data_steward" in auth_context.roles


def _sort_file_uploads(
    file_uploads: list[FileUploadWithAccession], sort: list[str]
) -> None:
    """Sort file uploads in place according to the given sort specs.

    Each spec is a field name, optionally prefixed with a dash to denote descending
    order. Unset values sort below all other values, mirroring the way MongoDB orders
    null, so that this ordering matches the one of the delegated sorts.

    This is only used for sort orders that the file box service cannot provide itself
    (i.e. those involving the accession, which is not known to that service).
    """
    # Sort by the least significant key first, relying on the sort being stable
    for spec in reversed(sort):
        descending = spec.startswith("-")
        field_name = spec.removeprefix("-")

        def key(file_upload: FileUploadWithAccession, field_name=field_name):
            value = getattr(file_upload, field_name, None)
            # Unset values compare as smaller than any other value of the field
            return value is not None, value

        file_uploads.sort(key=key, reverse=descending)


class RDUBManager(RDUBManagerPort):
    """A class for executing operations surrounding ResearchDataUploadBoxes"""

    def __init__(  # noqa: PLR0913
        self,
        *,
        box_dao: BoxDao,
        file_controller: FileControllerPort,
        audit_repository: AuditRepositoryPort,
        file_upload_box_client: FileBoxClientPort,
        access_client: AccessClientPort,
        priority_manager: UploadBoxPriorityManagerPort,
    ):
        self._box_dao = box_dao
        self._priority_manager = priority_manager
        self._file_controller = file_controller
        self._audit_repository = audit_repository
        self._file_upload_box_client = file_upload_box_client
        self._access_client = access_client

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
        # Title uniqueness is checked upfront instead of relying on the unique index
        # to avoid chicken-egg problem with dependent FUB-RDUB creation
        if await self._box_dao.find_all(filter_={"title": title}).total_count():
            log.info(
                "ResearchDataUploadBox creation failed because a box with the title %s"
                + " already exists.",
                title,
            )
            raise self.BoxTitleExistsError()

        # Create FileUploadBox in external service
        file_upload_box_id = await self._file_upload_box_client.create_file_upload_box(
            storage_alias=storage_alias, max_size=max_size
        )

        # Create ResearchDataUploadBox
        box = ResearchDataUploadBox(
            version=0,
            state="open",
            title=title,
            description=description,
            last_changed=now_utc_ms_prec(),
            changed_by=data_steward_id,
            file_upload_box_id=file_upload_box_id,
            file_upload_box_version=0,
            file_upload_box_state="open",
            storage_alias=storage_alias,
            max_size=max_size,
        )

        # Store in repository & create audit record
        try:
            await self._box_dao.insert(box)
        except UniqueConstraintViolationError as err:
            log.info(
                "ResearchDataUploadBox creation failed because a box with the title %s"
                + " already exists. FileUploadBox was already created -"
                + " will attempt cleanup.",
                title,
                extra={"title": title, "fub_id": file_upload_box_id},
            )

            await self._file_upload_box_client.delete_file_upload_box(
                box_id=file_upload_box_id, version=0
            )
            log.info(
                "Cleanup complete - FileUploadBox %s was deleted.", file_upload_box_id
            )
            raise self.BoxTitleExistsError() from err

        await self._update_priority_list(box_id=box.id, user_id=data_steward_id)
        await self._audit_repository.log_box_created(box=box, user_id=data_steward_id)
        return box.id

    async def _update_priority_list(self, *, box_id: UUID4, user_id: UUID4) -> None:
        """Repair the priority list after a box was created, archived or deleted,
        which adds the box to the list or removes it.

        The box is stored at this point, so a failed list write does not fail the
        request. It is only logged: the next write to the list, or the next start of
        RS, repairs it.
        """
        message = (
            "Could not update the upload box priority list after a change to box %s."
            + " The next write to the list or the next start of RS repairs it."
        )
        try:
            await self._priority_manager.repair(user_id=user_id)
        except UploadBoxPriorityManagerPort.PriorityUpdateError:
            # race_condition_retries has logged the error already
            log.warning(message, box_id, extra={"box_id": box_id})
        except Exception:
            log.exception(message, box_id, extra={"box_id": box_id})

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
            ValueError: If state and max_size are both specified.
        """
        if state is not None and max_size is not None:
            raise ValueError("Cannot specify both state and max_size in same call")

        # Get existing box if user has access to it
        box = await self.get_research_data_upload_box(
            box_id=box_id, auth_context=auth_context
        )

        # Make sure the request is not based on outdated info
        if box.version != version:
            log.info(
                "Can't update RDUB %s because the request is outdated.",
                box_id,
                extra={
                    "box_id": box_id,
                    "current_version": box.version,
                    "requested_version": version,
                },
            )
            raise self.BoxVersionError(f"Research Data Upload Box {box_id} has changed")

        update = {
            "title": title,
            "description": description,
            "state": state,
            "max_size": max_size,
        }

        # See which fields in the update are different from the current values
        changed_fields = {
            field: value
            for field, value in update.items()
            if value is not None and getattr(box, field) != value
        }
        if not changed_fields:
            log.info(
                "RDUB update request for box %s did not contain any changes.", box_id
            )
            return

        # If not a data steward, the only acceptable update is to move from OPEN to
        # LOCKED
        is_ds = is_data_steward(auth_context)
        if not is_ds and not (
            changed_fields == {"state": "locked"} and box.state == "open"
        ):
            raise self.BoxAccessError("Unauthorized")

        # Update fields on the research data upload box instance
        updated_box = box.model_copy(update=changed_fields)
        user_id = UUID(auth_context.id)
        updated_box.changed_by = user_id
        updated_box.last_changed = now_utc_ms_prec()
        updated_box.version += 1

        if "state" in changed_fields:
            await self._apply_state_update(
                box=box, updated_box=updated_box, user_id=user_id, force=force
            )
        elif "max_size" in changed_fields:
            await self._apply_max_size_update(
                box=box, updated_box=updated_box, user_id=user_id
            )
        else:
            await self._apply_metadata_update(
                box=box, updated_box=updated_box, user_id=user_id
            )

    def _check_state_change_is_valid(
        self, *, old_state: UploadBoxState, new_state: UploadBoxState
    ) -> None:
        """Verify that the new state value for a box represents a valid transition.

        Raises:
            StateChangeError: If the state transition is invalid.
        """
        if (old_state, new_state) not in VALID_STATE_TRANSITIONS:
            raise self.StateChangeError(old_state=old_state, new_state=new_state)

    async def _handle_state_change(
        self,
        *,
        old_box: ResearchDataUploadBox,
        updated_box: ResearchDataUploadBox,
        force: bool = False,
    ) -> None:
        """Handle state change for a Research Data Upload Box and the corresponding
        FileUploadBox.
        """
        rdub_id = updated_box.id
        fub_id = updated_box.file_upload_box_id
        match (old_box.state, updated_box.state):
            case ("open", "locked"):  # lock the box
                try:
                    await self._file_upload_box_client.lock_file_upload_box(
                        box_id=fub_id,
                        version=old_box.file_upload_box_version,
                        force=force,
                    )
                except FileBoxClientPort.FUBIncompleteOrFailedError as incomplete_err:
                    raise self.BoxIncompleteOrFailedError(
                        incomplete_uploads=incomplete_err.incomplete_uploads,
                        need_attention=incomplete_err.need_attention,
                        not_uploaded=incomplete_err.not_uploaded,
                    ) from incomplete_err
            case ("locked", "open"):  # unlock the box
                if force:
                    log.debug(
                        "force=True is ignored for locked->open state changes on RDUB"
                        " %s",
                        rdub_id,
                    )
                await self._file_upload_box_client.unlock_file_upload_box(
                    box_id=fub_id, version=old_box.file_upload_box_version
                )
            case ("locked", "archived"):  # archive the box
                if force:
                    log.debug(
                        "force=True is ignored for locked->archived state changes on"
                        " RDUB %s",
                        rdub_id,
                    )
                # Check prerequisites using old version number for logging purposes
                await self._check_archival_prerequisites(box=old_box)

                # Use old box data because `updated_box` has already been, well, updated
                try:
                    await self._file_upload_box_client.archive_file_upload_box(
                        box_id=fub_id,
                        version=old_box.file_upload_box_version,
                    )
                except FileBoxClientPort.FUBIncompleteOrFailedError as incomplete_err:
                    raise self.BoxIncompleteOrFailedError(
                        incomplete_uploads=incomplete_err.incomplete_uploads,
                        need_attention=incomplete_err.need_attention,
                    ) from incomplete_err
                except FileBoxClientPort.FUBVersionError as version_err:
                    log.error(
                        "Can't archive RDUB %s because the associated FileUploadBox"
                        + " version has changed.",
                        rdub_id,
                        extra={
                            "box_id": rdub_id,
                            "file_upload_box_id": fub_id,
                            "request_file_upload_box_version": (
                                old_box.file_upload_box_version
                            ),
                        },
                    )
                    raise self.BoxVersionError(
                        f"File Upload Box {fub_id} version is out of date."
                    ) from version_err
            case _:
                # maybe we allowed a new state change but forgot to handle it here?
                raise NotImplementedError()

    async def _check_archival_prerequisites(
        self, *, box: ResearchDataUploadBox
    ) -> None:
        """Check prerequisites for archiving a research data upload box.

        Raises:
            BoxIncompleteOrFailedError: If the box holds files that have not been
                interrogated yet, or files that failed interrogation and have not been
                resolved.
            ArchivalPrereqsError: If there are any files in the box that don't yet have
                an accession assigned.
            OperationError: If there's a problem querying the file box service.
        """
        box_id = box.id

        # Get files list from File Box API - this always gets the latest data
        files = await self._file_upload_box_client.get_all_file_uploads(
            box_id=box.file_upload_box_id
        )

        if not files:
            # No files in box, nothing to check
            return

        # Block archival while any file is awaiting interrogation, or
        #  has failed interrogation and is still unresolved.
        incomplete_uploads = sorted(
            (f.id for f in files if f.state in ("init", "inbox")), key=str
        )
        need_attention = sorted(
            (f.id for f in files if f.state == "failed_interrogation"), key=str
        )
        if incomplete_uploads or need_attention:
            error = self.BoxIncompleteOrFailedError(
                incomplete_uploads=incomplete_uploads, need_attention=need_attention
            )
            log.info(
                error,
                extra={
                    "box_id": box_id,
                    "version": box.version,
                    "incomplete_uploads": str(incomplete_uploads),
                    "need_attention": str(need_attention),
                },
            )
            raise error

        # Make sure all remaining files have an accession number.
        file_ids_in_box = {
            f.id for f in files if f.state not in ("cancelled", "failed")
        }
        accessions = await self._file_controller.get_accessions_by_file_ids(
            file_ids=file_ids_in_box
        )
        mapped_file_ids = set(accessions)
        unassigned_files = file_ids_in_box - mapped_file_ids

        if unassigned_files:
            log.info(
                "Can't archive RDUB %s because not all files have been assigned an"
                " accession.",
                box_id,
                extra={
                    "box_id": box_id,
                    "version": box.version,
                    "file_ids": unassigned_files,
                },
            )
            raise self.ArchivalPrereqsError(
                f"The following files are missing an accession: {unassigned_files}"
            )

    async def _apply_metadata_update(
        self,
        *,
        box: ResearchDataUploadBox,
        updated_box: ResearchDataUploadBox,
        user_id: UUID,
    ) -> None:
        """Persist a title/description-only change and write the audit record.

        Raises:
            BoxVersionError: The RDUB changed after it was read.
            BoxTitleExistsError: Another box already has this title.
        """
        try:
            await self._persist_rdub_update(box=box, updated_box=updated_box)
        except UniqueConstraintViolationError as err:
            raise self.BoxTitleExistsError() from err
        await self._audit_repository.log_box_updated(box=updated_box, user_id=user_id)

    async def _persist_rdub_update(
        self,
        *,
        box: ResearchDataUploadBox,
        updated_box: ResearchDataUploadBox,
        remote_committed: bool = False,
    ) -> None:
        """Write this request's changes to the RDUB, retrying on a lost race.

        The DB document holds both RDUB and FUB contents, but updates come from
        two different paths: RS core logic (e.g. title/description updates, state
        changes) and the RS outbox consumer (FUB events from UCS). Since the two
        paths target the same resource, it's critical to avoid overwrites and race
        conditions.

        Only RDUB_OWNED_FIELDS are ever written from here. The core-logic path will
        never write updates that contain FUB fields, even when RS is the driver of that
        change, like with `max_size` updates. This way, the two update paths cannot
        contend over a field and the merge below cannot lose data. A resize is
        therefore invisible locally until the event arrives.

        When a DB write fails due to a `PreconditionFailedError`, we try again.
        There are three attempts. Each attempt re-reads, re-applies this request's
        own fields, and writes guarded on the versions it just read. If the attempts
        are exhausted, `remote_committed` determines which error to raise,
        BoxVersionError or BoxUpdateConflictError.

        Raises:
            BoxVersionError: Another request changed a field this one wants to write,
                or the write kept losing its race with `remote_committed` unset.
                In this case the request should be retried after fetching the latest
                box data.
            BoxUpdateConflictError: The write kept losing its race after an external
                commit and the conflict can't be resolved by merging the changes.
                In this case, the request should also be retried after fetching the
                latest box data, and any linked operations in UCS should be considered
                idempotent and safe for retrying.
        """
        changed_fields = {
            field: getattr(updated_box, field)
            for field in RDUB_OWNED_FIELDS
            if getattr(box, field) != getattr(updated_box, field)
        }

        def give_up() -> BaseException:
            if remote_committed:
                fub_id = box.file_upload_box_id
                return self.BoxUpdateConflictError(
                    "Applied the change elsewhere but could not record it on RDUB"
                    + f" {box.id}. It might now disagree with FileUploadBox {fub_id}."
                )
            return self.BoxVersionError(
                f"Research Data Upload Box {box.id} has changed"
            )

        async for attempt in race_condition_retries(
            description=f"update RDUB {box.id}",
            error_on_failure=give_up,
            logger=log,
        ):
            with attempt:
                current = await self._box_dao.get_by_id(box.id)
                contested = sorted(
                    field
                    for field in changed_fields
                    if field not in STAMP_FIELDS
                    and getattr(current, field) != getattr(box, field)
                )
                if contested:
                    log.info(
                        "Can't update RDUB %s because another request changed %s"
                        + " first.",
                        box.id,
                        ", ".join(contested),
                        extra={"box_id": box.id, "contested_fields": contested},
                    )
                    raise self.BoxVersionError(
                        f"Research Data Upload Box {box.id} has changed"
                    )
                merged = current.model_copy(
                    update={**changed_fields, "version": current.version + 1}
                )
                await self._box_dao.update(
                    merged,
                    precondition={
                        "version": current.version,
                        "file_upload_box_version": current.file_upload_box_version,
                    },
                )

    async def _apply_max_size_update(
        self,
        *,
        box: ResearchDataUploadBox,
        updated_box: ResearchDataUploadBox,
        user_id: UUID,
    ) -> None:
        """Resize the FileUploadBox, persist the change, and write the audit record.

        The owning service is called first and the local write only happens once it
        confirms, so a failure there leaves nothing to undo.

        Neither `max_size` nor `file_upload_box_version` is written locally: UCS
        reports them back through the FileUploadBox outbox event.
        The local write records only `last_changed` and `changed_by`.

        Raises:
            BoxVersionError: The FUB version is out of date, or the RDUB kept changing.
            BoxMaxSizeTooLowError: New max_size is smaller than bytes already uploaded.
        """
        try:
            await self._file_upload_box_client.resize_file_upload_box(
                box_id=box.file_upload_box_id,
                version=box.file_upload_box_version,
                max_size=updated_box.max_size,
            )
        except FileBoxClientPort.FUBVersionError as version_err:
            log.error(
                "Can't resize FUB %s for RDUB %s because the FUB version is out of"
                " date.",
                box.file_upload_box_id,
                box.id,
                extra={
                    "box_id": box.id,
                    "file_upload_box_id": box.file_upload_box_id,
                    "file_upload_box_version": box.file_upload_box_version,
                },
            )
            raise self.BoxVersionError(
                f"File Upload Box {box.file_upload_box_id} version is out of date."
            ) from version_err
        except FileBoxClientPort.FUBMaxSizeTooLowError as size_err:
            log.info(
                "Can't resize FUB %s for RDUB %s because the new max_size is smaller"
                + " than the bytes already uploaded.",
                box.file_upload_box_id,
                box.id,
                extra={
                    "box_id": box.id,
                    "file_upload_box_id": box.file_upload_box_id,
                    "max_size": updated_box.max_size,
                },
            )
            raise self.BoxMaxSizeTooLowError(str(size_err)) from size_err

        # The resize is applied in the owning service. If writing fails completely,
        #  the operation should be retried from the front end
        await self._persist_rdub_update(
            box=box, updated_box=updated_box, remote_committed=True
        )
        await self._audit_repository.log_box_updated(box=updated_box, user_id=user_id)

    async def _apply_state_update(
        self,
        *,
        box: ResearchDataUploadBox,
        updated_box: ResearchDataUploadBox,
        user_id: UUID,
        force: bool = False,
    ) -> None:
        """Validate the state transition, dispatch _handle_state_change, persist, and
        audit.

        The owning service is called first and the local write only happens once it
        confirms. The local write retries on a lost race instead of failing.

        Only `state` is written locally. `file_upload_box_state` and
        `file_upload_box_version` mirror UCS and arrive through the FileUploadBox
        outbox event; writing our own guess for either is what used to let a slow
        request revert a newer one.

        Raises:
            StateChangeError: The requested transition is not in
                VALID_STATE_TRANSITIONS.
            BoxVersionError: The FUB version is out of date, or the RDUB kept changing.
            ArchivalPrereqsError: Archival prerequisites not met.
        """
        self._check_state_change_is_valid(
            old_state=box.state, new_state=updated_box.state
        )
        try:
            await self._handle_state_change(
                old_box=box, updated_box=updated_box, force=force
            )
        except FileBoxClientPort.FUBStatsUnavailableError:
            # The owning service recomputes the box stats after applying the state
            # change, so the change itself went through and must be kept. Only the
            # stats lag behind, and they reach us via the outbox event.
            log.warning(
                "Changed the state of FUB %s for RDUB %s, but its stats are stale in"
                + " the owning service.",
                box.file_upload_box_id,
                box.id,
                extra={
                    "box_id": box.id,
                    "file_upload_box_id": box.file_upload_box_id,
                },
            )

        # The state change is applied in the owning service, and if writing to the DB
        #  fails completely, the request should be retried.
        await self._persist_rdub_update(
            box=box, updated_box=updated_box, remote_committed=True
        )
        if updated_box.state == "archived":
            await self._update_priority_list(box_id=box.id, user_id=user_id)
        await self._audit_repository.log_box_updated(box=updated_box, user_id=user_id)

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
        # TODO: Should we block access to archived boxes, or let that be handled IRL?
        # Verify the upload box exists
        await self._box_dao.get_by_id(box_id)

        # Grant access via Claims Repository Service (errors handled by access client)
        grant_id = await self._access_client.grant_upload_access(
            user_id=user_id,
            iva_id=iva_id,
            box_id=box_id,
            valid_from=valid_from,
            valid_until=valid_until,
        )
        await self._audit_repository.log_access_granted(
            box_id=box_id, grantor_id=granting_user_id, grantee_id=user_id
        )
        log.info(
            "Access grant operation successful for user %s and box %s", user_id, box_id
        )
        return grant_id

    async def revoke_upload_access_grant(self, grant_id: UUID4) -> None:
        """Revoke a user's access to an upload box.

        Raises:
            GrantNotFoundError: if the grant wasn't found in the access API.
            AccessAPIError: if there's a problem communicating with the access API.
        """
        try:
            await self._access_client.revoke_upload_access(grant_id=grant_id)
        except AccessClientPort.GrantNotFoundError as err:
            raise self.GrantNotFoundError(grant_id=grant_id) from err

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
        grants = await self._access_client.get_upload_access_grants(
            user_id=user_id,
            iva_id=iva_id,
            box_id=box_id,
            valid=valid,
        )

        grants_with_info: list[GrantWithBoxInfo] = []
        for grant in grants:
            try:
                box = await self._box_dao.get_by_id(grant.box_id)
                grant_with_info = GrantWithBoxInfo(
                    **grant.model_dump(),
                    box_title=box.title,
                    box_description=box.description,
                    box_state=box.state,
                    box_version=box.version,
                )
                grants_with_info.append(grant_with_info)
            except ResourceNotFoundError:
                log.warning(
                    "Access grant %s has a box ID (%s) that doesn't exist in RS.",
                    grant.id,
                    grant.box_id,
                    extra={
                        "grant_id": grant.id,
                        "user_id": user_id,
                        "iva_id": iva_id,
                        "box_id": box_id,
                        "valid": valid,
                    },
                )
                continue

        # Sort grants for predictability
        return sorted(
            grants_with_info,
            key=lambda x: (
                -x.valid_until.timestamp(),  # DESC valid_until, rest is ASC
                x.user_id,
                x.iva_id,
                x.box_id,
                x.id,
            ),
        )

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

        Sorting by accession is handled here instead, since accessions are stored in
        this service and unknown to the file box service. In that case every upload of
        the box is fetched, sorted, and paginated locally, which is more expensive than
        the delegated path - hence it is only done when the sort order requires it.

        `with_checksums` determines whether the per-part checksum lists
        (`encrypted_parts_md5` and `encrypted_parts_sha256`) are populated or null.

        Raises:
            BoxNotFoundError: If the box doesn't exist.
            BoxAccessError: If the user doesn't have access to the box.
            OperationError: If there's a problem querying the file box service.
            AccessAPIError: If there's a problem querying the access api
        """
        # Verify access
        upload_box = await self.get_research_data_upload_box(
            box_id=box_id, auth_context=auth_context
        )

        # The file box service cannot sort by accession, so such a sort is applied here
        local_sort = (
            sort
            if sort and any(spec.removeprefix("-") == "accession" for spec in sort)
            else None
        )

        if local_sort:
            # Sorting by accession requires knowing the accession of every upload
            file_uploads = await self._file_upload_box_client.get_all_file_uploads(
                box_id=upload_box.file_upload_box_id,
                with_checksums=with_checksums,
            )
            total = len(file_uploads)
        else:
            # Get the requested page of file uploads from the file box service
            (
                file_uploads,
                total,
            ) = await self._file_upload_box_client.get_file_upload_list(
                box_id=upload_box.file_upload_box_id,
                skip=skip,
                limit=limit,
                sort=sort,
                with_checksums=with_checksums,
            )

        # Get accessions from database and attach them to the file uploads
        accession_map = await self._file_controller.get_accessions_by_file_ids(
            file_ids={f.id for f in file_uploads}
        )
        for file_upload in file_uploads:
            if file_upload.id in accession_map:
                file_upload.accession = accession_map[file_upload.id]

        if local_sort:
            # Only now that the accessions are attached can the page be determined
            _sort_file_uploads(file_uploads, local_sort)
            end = None if limit is None else skip + limit
            file_uploads = file_uploads[skip:end]

        return BoxUploadsPage(items=file_uploads, total_count=total)

    async def upsert_file_upload_box(self, file_upload_box: FileUploadBox) -> None:
        """Handle FileUploadBox update events from file box service.

        Updates the corresponding ResearchDataUploadBox with latest file count and size.

        Other methods can update the same document (e.g. change description), so each
        attempt is guarded on the version it reads and retried against a fresh copy.

        Raises:
            BoxUpdateConflictError: If the RDUB kept changing underneath.
        """
        async for attempt in race_condition_retries(
            description=(
                f"apply the FileUploadBox {file_upload_box.id} update to its RDUB"
            ),
            error_on_failure=lambda: self.BoxUpdateConflictError(
                f"Gave up applying the FileUploadBox {file_upload_box.id} update to"
                f" its RDUB after {MAX_UPSERT_ATTEMPTS} attempts."
            ),
            max_tries=MAX_UPSERT_ATTEMPTS,
            logger=log,
        ):
            with attempt:
                try:
                    current = await self._box_dao.find_one(
                        filter_={"file_upload_box_id": file_upload_box.id}
                    )
                except NoHitsFoundError:
                    # This might happen during initial creation - ignore
                    log.info(
                        "Did not find a matching ResearchDataUploadBox for inbound"
                        + " FileUploadBox with ID %s. Try again later, if it was recently created.",
                        file_upload_box.id,
                    )
                    return

                # Get the fields that matter (ID and storage alias don't change)
                new_values = {
                    "file_upload_box_version": file_upload_box.version,
                    "file_upload_box_state": file_upload_box.state,
                    "file_count": file_upload_box.file_count,
                    "size": file_upload_box.size,
                    "max_size": file_upload_box.max_size,
                    "storage_alias": file_upload_box.storage_alias,
                }
                updated_model = current.model_copy(update=new_values)

                # Conditionally update data
                if updated_model == current:
                    return

                updated_model.version += 1
                await self._box_dao.update(
                    updated_model,
                    precondition={
                        "version": current.version,
                        "file_upload_box_version": current.file_upload_box_version,
                    },
                )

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
        # Check that the user has access to this box (if nonexistent, show unauthorized)
        is_ds = is_data_steward(auth_context)
        user_id = UUID(auth_context.id)
        has_access = (
            True
            if is_ds
            else (
                await self._access_client.check_box_access(
                    box_id=box_id, user_id=user_id
                )
            )
        )

        if not has_access:
            log.info(
                "User ID %s does not have access to ResearchDataUploadBox with"
                + " ID %s OR it does not exist.",
                user_id,
                box_id,
            )
            raise self.BoxAccessError("Unauthorized")

        # Return the box if it exists
        try:
            return await self._box_dao.get_by_id(box_id)
        except ResourceNotFoundError as err:
            error = self.BoxNotFoundError(box_id=box_id)
            log.info(error)
            raise error from err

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
        if skip is not None and skip < 0:
            log.warning(
                "Received invalid arg %i for skip parameter, setting to None", skip
            )
            skip = None

        if limit is not None and limit < 0:
            log.warning(
                "Received invalid arg %i for limit parameter, setting to None", limit
            )
            limit = None

        filter_: dict[str, Any] = {"state": state} if state is not None else {}
        if not is_data_steward(auth_context):
            # Regular users can only see boxes they have access to. A grant may
            # reference a box that has since been deleted, which the filter skips.
            accessible_box_ids = await self._access_client.get_accessible_upload_boxes(
                user_id=UUID(auth_context.id)
            )
            filter_["id"] = {"$in": accessible_box_ids}

        # "-state" sorts the open boxes first, then the locked and the archived ones.
        # The data portal pages the list itself for now, so asks without skip or limit.
        find_result = self._box_dao.find_all(
            filter_=filter_,
            skip=skip,
            limit=limit or None,  # 0 means no limit, like None
            sort=["-state", "-last_changed", "id"],
        )
        boxes = await find_result.to_list()
        # Only a page needs the extra count query; the whole list is its own count
        count = await find_result.total_count() if skip or limit else len(boxes)

        return BoxRetrievalResults(count=count, boxes=boxes)

    async def get_file_state_counts(
        self, *, box_ids: Collection[UUID4] | None = None
    ) -> dict[UUID4, FileStateCounts]:
        """Get the number of file uploads per state for the open and locked research
        data upload boxes, keyed by the box ID.

        If `box_ids` is given, only the boxes among them are counted, else all of them.
        All states are included, also `init`, `failed` and `cancelled`, which do not
        count toward a box's `file_count`. Boxes without file uploads and states
        without file uploads are absent from the result. Archived boxes are absent
        too: archiving a box archives all its files, so their counts follow from the
        `file_count`, and nobody can upload again what failed or was deleted.

        Raises:
            OperationError: If there's a problem querying the file box service.
        """
        # A box with a file_count of 0 may still hold failed or deleted file uploads
        filter_: dict[str, Any] = {"state": {"$in": ["open", "locked"]}}
        if box_ids is not None:
            filter_["id"] = {"$in": list(box_ids)}
        box_ids_by_file_upload_box_id = {
            box.file_upload_box_id: box.id
            async for box in self._box_dao.find_all(filter_=filter_)
        }
        if not box_ids_by_file_upload_box_id:
            return {}

        counts = await self._file_upload_box_client.get_file_state_counts(
            box_ids=list(box_ids_by_file_upload_box_id)
        )
        return {
            box_ids_by_file_upload_box_id[file_upload_box_id]: box_counts
            for file_upload_box_id, box_counts in counts.items()
            if file_upload_box_id in box_ids_by_file_upload_box_id
        }

    async def get_storage_overview(self) -> list[HubStorageSummary]:
        """Aggregate upload box storage statistics per data hub (storage alias)."""
        summaries: dict[str, HubStorageSummary] = {}
        async for box in self._box_dao.find_all(filter_={}):
            summary = summaries.get(box.storage_alias)
            if summary is None:
                summaries[box.storage_alias] = HubStorageSummary(
                    storage_alias=box.storage_alias,
                    total_size=box.size,
                    file_count=box.file_count,
                    box_count=1,
                )
            else:
                summary.total_size += box.size
                summary.file_count += box.file_count
                summary.box_count += 1
        return [summaries[alias] for alias in sorted(summaries)]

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
        box = await self.get_research_data_upload_box(
            box_id=box_id, auth_context=auth_context
        )
        extra: dict[str, Any] = {"box_id": box_id, "file_id": file_id}

        if box.state == "locked":
            error = self.BoxStateError(
                operation="initiate FileUpload deletion", state="locked"
            )
            log.info(error, extra=extra)
            raise error

        try:
            await self._file_upload_box_client.delete_file_upload(
                box_id=box.file_upload_box_id, file_id=file_id
            )
        except FileBoxClientPort.FUBStatsUnavailableError:
            # The owning service updates the box stats after the deletion, so the file
            # is gone and this must not be reported as a failure. Retrying would only
            # get a 404 for a file that no longer exists. The stats reach us later
            # through the FileUploadBox outbox event.
            log.warning(
                "Deleted FileUpload %s from FUB %s, but its stats are stale in the"
                + " owning service.",
                file_id,
                box.file_upload_box_id,
                extra=extra,
            )
        except FileBoxClientPort.FUBStateError as err:
            # error text is more specific here to differentiate the two errors
            error = self.BoxStateError(
                operation=f"delete FileUpload {file_id}", state="locked"
            )
            log.error(error, extra=extra)
            raise error from err

    async def _get_box_for_requeue(self, *, box_id: UUID4) -> ResearchDataUploadBox:
        """Fetch the RDUB for a requeue and make sure it's not archived.

        Raises:
            BoxNotFoundError: If the box doesn't exist.
            BoxStateError: If the box is archived.
        """
        try:
            box = await self._box_dao.get_by_id(box_id)
        except ResourceNotFoundError as err:
            box_not_found_error = self.BoxNotFoundError(box_id=box_id)
            log.info(box_not_found_error)
            raise box_not_found_error from err

        if box.state == "archived":
            box_state_error = self.BoxStateError(
                operation="requeue file uploads", state="archived"
            )
            log.info(box_state_error, extra={"box_id": box_id})
            raise box_state_error

        return box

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
        box = await self._get_box_for_requeue(box_id=box_id)
        extra: dict[str, Any] = {"box_id": box_id, "file_id": file_id}

        try:
            await self._file_upload_box_client.requeue_single_file_upload(
                box_id=box.file_upload_box_id, file_id=file_id
            )
        except FileBoxClientPort.FileUploadNotFoundError as err:
            file_not_found_error = self.FileUploadNotFoundError(file_id=file_id)
            log.info(file_not_found_error, extra=extra)
            raise file_not_found_error from err
        except FileBoxClientPort.FileUploadStateError as err:
            file_upload_state_error = self.FileUploadStateError(str(err))
            log.info(file_upload_state_error, extra=extra)
            raise file_upload_state_error from err
        except FileBoxClientPort.RequeueError as err:
            requeue_error = self.RequeueError(str(err))
            log.info(requeue_error, extra=extra)
            raise requeue_error from err
        except FileBoxClientPort.FUBStateError as err:
            # The file box service only outright refuses a requeue for archived boxes,
            #  so the RDUB and FUB states are out of sync if this is reached.
            box_state_error = self.BoxStateError(
                operation=f"requeue FileUpload {file_id}", state="archived"
            )
            log.error(box_state_error, extra=extra)
            raise box_state_error from err

        await self._audit_repository.log_file_requeued(
            file_id=file_id, user_id=data_steward_id
        )
        log.info("Requeued FileUpload %s in box %s.", file_id, box_id)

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
        box = await self._get_box_for_requeue(box_id=box_id)

        try:
            results = await self._file_upload_box_client.requeue_all_box_uploads(
                box_id=box.file_upload_box_id
            )
        except FileBoxClientPort.FUBStateError as err:
            # The file box service only refuses a requeue for archived boxes, so the
            #  RDUB and FUB states are out of sync if this is reached.
            error = self.BoxStateError(
                operation="requeue file uploads", state="archived"
            )
            log.error(error, extra={"box_id": box_id})
            raise error from err

        if results.requeued:
            await self._audit_repository.log_whole_box_requeued(
                box_id=box_id, user_id=data_steward_id, file_ids=results.requeued
            )
        log.info(
            "Requeued %i file upload(s) in box %s, skipping %i.",
            len(results.requeued),
            box_id,
            len(results.skipped),
        )
        return results

    async def _revoke_all_grants_for_box(self, *, box_id: UUID4) -> None:
        """Revoke every currently-valid upload-access grant for a box.

        Tolerates grants that are already gone (GrantNotFoundError) so the enclosing
        deletion stays idempotent across retries.
        """
        grants = await self._access_client.get_upload_access_grants(
            box_id=box_id, valid=True
        )
        for grant in grants:
            try:
                await self._access_client.revoke_upload_access(grant_id=grant.id)
                log.info("Revoked upload-access grant %s for box %s.", grant.id, box_id)
            except AccessClientPort.GrantNotFoundError:
                log.info(
                    "Upload-access grant %s for box %s not found - considering it"
                    + " already deleted.",
                    grant.id,
                    box_id,
                )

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
        accession mappings are deleted. Then the FileUploadBox and associated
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
        # Verify the RDUB exists
        try:
            box = await self._box_dao.get_by_id(box_id)
        except ResourceNotFoundError as err:
            error = self.BoxNotFoundError(box_id=box_id)
            log.info(error)
            raise error from err

        # Verify the RDUB version. The FUB version is checked separately by the owning
        #  service when the FUB is deleted.
        if box.version != version:
            log.info(
                "Can't delete RDUB %s because the request is outdated.",
                box_id,
                extra={
                    "box_id": box_id,
                    "current_version": box.version,
                    "requested_version": version,
                },
            )
            raise self.BoxVersionError(f"Research Data Upload Box {box_id} has changed")

        # Make sure the RDUB isn't already 'archived'
        if box.state == "archived":
            log.info("Can't delete RDUB %s because it is archived.", box_id)
            raise self.BoxStateError(operation="delete the box", state="archived")

        # Get a list of the FileUploads tied to this box
        fub_id = box.file_upload_box_id
        files = await self._file_upload_box_client.get_all_file_uploads(
            box_id=fub_id, missing_box_ok=True
        )

        # Delete accession mappings for the box's files. Must happen before the FUB
        # is deleted, since afterwards the file list is gone.
        await self._file_controller.delete_mappings_for_file_ids(
            file_ids={f.id for f in files}
        )

        # Delete the FileUploadBox
        try:
            await self._file_upload_box_client.delete_file_upload_box(
                box_id=fub_id, version=box.file_upload_box_version
            )
        except FileBoxClientPort.FUBVersionError as version_err:
            log.error(
                "Can't delete RDUB %s because the associated FileUploadBox version has"
                + " changed.",
                box_id,
                extra={
                    "box_id": box_id,
                    "file_upload_box_id": fub_id,
                    "request_file_upload_box_version": box.file_upload_box_version,
                },
            )
            raise self.BoxVersionError(
                f"File Upload Box {fub_id} version is out of date."
            ) from version_err

        # Revoke all upload-access grants
        await self._revoke_all_grants_for_box(box_id=box_id)

        # Delete the local RDUB and publish the audit record.
        try:
            await self._box_dao.delete(box_id)
        except ResourceNotFoundError as err:
            error = self.BoxNotFoundError(box_id=box_id)
            log.info(error)
            raise error from err
        else:
            await self._update_priority_list(box_id=box_id, user_id=user_id)
            await self._audit_repository.log_box_deleted(box=box, user_id=user_id)
            log.info("Deleted RDUB %s and its FileUploadBox %s.", box_id, fub_id)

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

        Finally, publish the mappings as events and update the RDUB version.

        Raises:
            BoxNotFoundError: If the box doesn't exist
            BoxVersionError: If the requested ResearchDataUploadBox version is outdated
            AccessionMapError: If
            - the box is already archived, or
            - the accession map includes a file ID that doesn't exist in the box, or
            - any files are specified more than once, or
            - any files in the box are left unmapped.
        """
        # Make sure the box exists
        try:
            box = await self._box_dao.get_by_id(box_id)
        except ResourceNotFoundError as err:
            error = self.BoxNotFoundError(box_id=box_id)
            log.info(error)
            raise error from err

        # Make sure requested box version is current
        if box_version != box.version:
            log.info(
                "Accession Map update request specified version %i for RDUB %s, but"
                + " the current version is %i.",
                box_version,
                box_id,
                box.version,
            )
            raise self.BoxVersionError("Research Data Upload Box has changed.")

        # Don't allow changes to archived boxes
        if box.state == "archived":
            log.info(
                "Cannot update accessions for RDUB %s because it is already archived.",
                box_id,
                extra={"box_id": box_id},
            )
            raise self.AccessionMapError(
                "Data already archived - accessions cannot be modified.",
                error_type="archived",
            )

        # Make sure all file IDs are only specified once
        duplicate_file_ids = [
            str(file_id)
            for file_id, count in Counter(accession_map.values()).items()
            if count > 1
        ]
        if duplicate_file_ids:
            log.info(
                "Duplicate file IDs in accession map for box %s.",
                box_id,
                extra={
                    "rdub_id": box_id,
                    "fub_id": box.file_upload_box_id,
                    "duplicate_file_ids": duplicate_file_ids,
                },
            )
            raise self.AccessionMapError(
                f"Detected {len(duplicate_file_ids)} file ID(s) specified more than"
                " once.",
                error_type="duplicate_file_ids",
                affected_file_ids=duplicate_file_ids,
            )

        # Get files list from File Box API
        files = await self._file_upload_box_client.get_all_file_uploads(
            box_id=box.file_upload_box_id
        )

        requested_file_ids = set(accession_map.values())

        # Make sure all specified file IDs are active uploads in the box.
        file_ids_in_box = {
            f.id for f in files if f.state not in ("cancelled", "failed")
        }

        if invalid_ids := (requested_file_ids - file_ids_in_box):
            log.info(
                "Accession map for box %s included unknown file IDs.",
                box_id,
                extra={
                    "rdub_id": box_id,
                    "fub_id": box.file_upload_box_id,
                    "unknown_file_ids": invalid_ids,
                },
            )
            raise self.AccessionMapError(
                "Invalid accession map. These file IDs are not in the box:"
                + f" {', '.join(map(str, invalid_ids))}.",
                error_type="unknown_file_ids",
                affected_file_ids=[str(fid) for fid in invalid_ids],
            )

        # Make sure all active files in the box are included in the mapping
        if unmapped_ids := (file_ids_in_box - requested_file_ids):
            log.warning(
                "Accession map for box %s included unmapped file IDs.",
                box_id,
                extra={
                    "rdub_id": box_id,
                    "fub_id": box.file_upload_box_id,
                    "unmapped_file_ids": unmapped_ids,
                },
            )
            raise self.AccessionMapError(
                "Invalid accession map. These file IDs still need to be mapped:"
                f" {', '.join(map(str, unmapped_ids))}.",
                error_type="unmapped_file_ids",
                affected_file_ids=[str(fid) for fid in unmapped_ids],
            )

        # Submit the accession map via the file controller
        try:
            await self._file_controller.map_accessions_to_file_ids(
                study_id=study_id, file_id_map=accession_map
            )
        except FileControllerPort.UnknownAccessionError as err:
            accessions = ", ".join(err.unknown_accessions)
            log.warning(
                "Accession map for box %s included unregistered accessions.",
                box_id,
                extra={
                    "rdub_id": box_id,
                    "fub_id": box.file_upload_box_id,
                    "unknown_accessions": err.unknown_accessions,
                },
            )
            raise self.AccessionMapError(
                f"The following accessions are not registered yet: {accessions}",
                error_type="unknown_accessions",
                unknown_accessions=err.unknown_accessions,
            ) from err
        except FileControllerPort.ConflictingAccessionError as err:
            accessions = ", ".join(err.conflicting_accessions)
            log.warning(
                "Accession map for box %s conflicted with existing mappings.",
                box_id,
                extra={
                    "rdub_id": box_id,
                    "fub_id": box.file_upload_box_id,
                    "conflicting_accessions": err.conflicting_accessions,
                },
            )
            raise self.AccessionMapError(
                "The following accessions already have immutable mappings:"
                f" {accessions}",
                error_type="accession_conflict",
                conflicting_accessions=err.conflicting_accessions,
            ) from err

        # Bump the RDUB version number. The accessions are already committed, so a
        # concurrent edit here must not turn a mapping that worked into a conflict.
        updated_box = box.model_copy(update={"version": box.version + 1})
        await self._persist_rdub_update(
            box=box, updated_box=updated_box, remote_committed=True
        )
