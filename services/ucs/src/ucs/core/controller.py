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

"""Implements the UploadController class to manage file uploads"""

import asyncio
import contextlib
import logging
from collections.abc import Collection
from datetime import timedelta
from math import ceil
from typing import Any
from uuid import uuid4

from pydantic import UUID4

from ghga_event_schemas.pydantic_ import (
    FileInternallyRegistered,
    FileUploadState,
    InterrogationFailure,
    InterrogationSuccess,
)
from ghga_service_commons.utils.utc_dates import UTCDatetime
from hexkit.correlation import new_correlation_id, set_correlation_id
from hexkit.protocols.dao import (
    DaoError,
    MultipleHitsFoundError,
    NoHitsFoundError,
    PreconditionFailedError,
    UniqueConstraintViolationError,
    race_condition_retries,
)
from hexkit.utils import now_utc_ms_prec
from ucs.config import Config
from ucs.constants import (
    BOX_STATS_RETRY_SECONDS,
    MAX_PART_COUNT,
    MAX_PART_SIZE,
    MIN_PART_SIZE,
)
from ucs.core.models import (
    BoxRequeueResult,
    FileUpload,
    FileUploadBasics,
    FileUploadBox,
    ObjectMetadata,
    UploadActivity,
)
from ucs.ports.inbound.controller import UploadControllerPort
from ucs.ports.outbound.dao import (
    BoxStatsAggregatorPort,
    BoxStatsClaim,
    BoxStatsQueuePort,
    FileUploadBoxDao,
    FileUploadDao,
    ResourceNotFoundError,
    UploadActivityDao,
)
from ucs.ports.outbound.storage import S3ClientPort

log = logging.getLogger(__name__)


class UploadController(UploadControllerPort):
    """A class for managing file uploads"""

    def __init__(  # noqa: PLR0913
        self,
        *,
        config: Config,
        file_upload_box_dao: FileUploadBoxDao,
        file_upload_dao: FileUploadDao,
        upload_activity_dao: UploadActivityDao,
        box_stats_aggregator: BoxStatsAggregatorPort,
        box_stats_queue: BoxStatsQueuePort,
        s3_client: S3ClientPort,
    ):
        self._config = config
        self._file_upload_box_dao = file_upload_box_dao
        self._file_upload_dao = file_upload_dao
        self._upload_activity_dao = upload_activity_dao
        self._box_stats_aggregator = box_stats_aggregator
        self._box_stats_queue = box_stats_queue
        self._s3_client = s3_client
        # Wakes this process's box stats worker as soon as a box is marked
        self._box_stats_marked = asyncio.Event()

    async def create_file_upload_box(
        self, *, storage_alias: str, max_size: int
    ) -> UUID4:
        """Create a new FileUploadBox with the given S3 storage alias.
        Returns the UUID4 id of the created FileUploadBox.

        Raises:
        - `UnknownStorageAliasError` if the storage alias is not known.
        """
        if storage_alias not in self._config.object_storages:
            raise self.UnknownStorageAliasError(storage_alias=storage_alias)

        box = FileUploadBox(
            id=uuid4(),
            version=0,
            state="open",
            file_count=0,
            size=0,
            max_size=max_size,
            storage_alias=storage_alias,
        )
        await self._file_upload_box_dao.insert(box)
        log.debug(
            "Inserted FileUploadBox %s", box.id, extra={"storage_alias": storage_alias}
        )
        return box.id

    async def _get_box(
        self, *, box_id: UUID4, require_unlocked: bool, version: int | None = None
    ) -> FileUploadBox:
        """Retrieve a FileUploadBox by ID, optionally requiring the box to be unlocked ("open")
        and/or have a specific version number.

        Raises:
        - `BoxNotFoundError` if the box does not exist
        - `BoxStateError` if `require_unlocked` is True and the box is locked or archived.
        - `BoxVersionError` if `version` is set and the fetched box's version doesn't match.
        """
        # Verify that the box exists
        try:
            box = await self._file_upload_box_dao.get_by_id(box_id)
        except ResourceNotFoundError as err:
            error: Exception = self.BoxNotFoundError(box_id=box_id)
            log.info(error)
            raise error from err

        # Verify that the box is not locked or archived
        if require_unlocked and box.state != "open":
            error = self.BoxStateError(box_id=box_id, box_state=box.state)
            log.info(error)
            raise error

        if version is not None and box.version != version:
            error = self.BoxVersionError(box_id=box_id)
            log.info(error, extra={"box_id": box_id, "version": version})
            raise error

        return box

    async def get_box_file_info(
        self,
        *,
        box_id: UUID4,
        skip: int = 0,
        limit: int | None = None,
        sort: list[str] | None = None,
        with_checksums: bool = False,
    ) -> tuple[list[FileUpload], int]:
        """Return a page of FileUploads for a FileUploadBox.

        The `sort` parameter is a list of FileUpload field names defining the sort
        order, where a "-" prefix indicates descending order. Field names are
        assumed to be validated by the caller. If `sort` is None, results are
        sorted by alias in ascending order. If `sort` does not reference the alias
        field, alias (ascending) is appended as a tiebreaker so the resulting
        order is stable.

        The flag `with_checksums` determines whether the part checksum lists
        (`encrypted_parts_md5` and `encrypted_parts_sha256`) are populated.

        Raises:
        - `PaginationError` if skip and/or limit are invalid.
        - `BoxNotFoundError` if the FileUploadBox isn't found in the DB.
        """
        if sort is None:
            sort = ["alias"]
        elif all(spec.removeprefix("-") != "alias" for spec in sort):
            sort = [*sort, "alias"]

        _ = await self._get_box(box_id=box_id, require_unlocked=False)

        try:
            find_result = self._file_upload_dao.find_all(
                filter_={"box_id": box_id},
                skip=skip,
                limit=limit,
                sort=sort,
            )
        except ValueError as err:
            raise self.PaginationError() from err

        if with_checksums:
            file_uploads = await find_result.to_list()
        else:
            file_uploads = [
                x.model_copy(
                    update={"encrypted_parts_md5": None, "encrypted_parts_sha256": None}
                )
                async for x in find_result
            ]
        total_count = await find_result.total_count()
        return file_uploads, total_count

    async def get_file_state_counts(
        self, *, box_ids: Collection[UUID4]
    ) -> dict[UUID4, dict[FileUploadState, int]]:
        """Return the number of FileUploads per state for each of the given
        FileUploadBoxes.

        All states are included, also `init`, `failed` and `cancelled`, which do not
        count toward a box's `file_count`. Boxes without FileUploads are absent from
        the result, as are states without FileUploads.
        """
        return await self._box_stats_aggregator.compute_file_state_counts(
            box_ids=box_ids
        )

    async def _calc_box_stats(self, *, box_id: UUID4) -> tuple[int, int]:
        """Compute a box's (file_count, total_decrypted_size) via the aggregator,
        translating any datastore error into a `BoxStatsError`.

        Raises:
        - `BoxStatsError` if there's a problem calculating box size and file count.
        """
        try:
            return await self._box_stats_aggregator.compute_box_stats(box_id=box_id)
        except Exception as err:
            log.error(
                "Box stats computation failed with the following error: %s",
                err,
                extra={"box_id": box_id},
            )
            raise self.BoxStatsError(box_id=box_id) from err

    async def _update_box_stats(self, *, box_id: UUID4) -> None:
        """Update FileUploadBox stats (file count & size) in an idempotent manner,
        counting only files that are finished uploading.

        Re-fetches the box to get the latest state and verifies the version is still
        current before applying any changes.

        Only the worker holding the box's claim calls this, so a conflicting write comes
        from another change of the box, such as a steward's, and is tried again at once.

        Raises:
        - `BoxNotFoundError` if the box no longer exists.
        - `BoxStatsError` if there's a problem calculating box size and file count,
          or if the database can't be updated due to a race condition.
        """
        async for attempt in race_condition_retries(
            description=f"update stats for box {box_id}",
            error_on_failure=lambda: self.BoxStatsError(box_id=box_id),
            logger=log,
            interval=0,
            jitter=0,
        ):
            with attempt:
                box = await self._get_box(box_id=box_id, require_unlocked=False)
                file_count, total_size = await self._calc_box_stats(box_id=box_id)

                # Since every update triggers an event, only update if data differs
                if file_count == box.file_count and total_size == box.size:
                    return

                updated_box = box.model_copy(
                    update={
                        "version": box.version + 1,
                        "file_count": file_count,
                        "size": total_size,
                    }
                )

                # Try to update the box stats
                await self._file_upload_box_dao.update(
                    updated_box,
                    precondition={
                        "version": box.version,
                        "file_count": box.file_count,
                        "size": box.size,
                    },
                )

    async def _mark_box_stats(self, *, box_id: UUID4) -> None:
        """Queue the box for a stats refresh by the box stats worker.

        Raises:
        - `BoxStatsError` if the box can't be queued.
        """
        try:
            await self._box_stats_queue.queue(box_id=box_id)
        except Exception as err:
            log.error(
                "Queuing a stats refresh failed with the following error: %s",
                err,
                extra={"box_id": box_id},
            )
            raise self.BoxStatsError(box_id=box_id) from err
        self._box_stats_marked.set()

    async def refresh_marked_box_stats(self, *, wait_seconds: float = 0) -> int:
        """Refresh the stats of every queued box that no other worker holds.

        Returns the number of boxes claimed.
        """
        claimed = 0
        while claim := await self._box_stats_queue.claim():
            claimed += 1
            await self._refresh_claimed_box_stats(
                claim=claim, wait_seconds=wait_seconds
            )
        return claimed

    async def _refresh_claimed_box_stats(
        self, *, claim: BoxStatsClaim, wait_seconds: float
    ) -> None:
        """Refresh a claimed box and release it."""
        box_id = claim.box_id
        async with set_correlation_id(claim.correlation_id or new_correlation_id()):
            try:
                await self._update_box_stats(box_id=box_id)
            except self.BoxNotFoundError:
                log.info("Box %s was removed before its stats refresh.", box_id)
            except Exception:
                log.warning(
                    "Refreshing box stats failed, retrying later.",
                    extra={"box_id": box_id},
                )
                await self._box_stats_queue.postpone(
                    box_id=box_id, seconds=BOX_STATS_RETRY_SECONDS
                )
                return
            try:
                await self._box_stats_queue.release(
                    claim=claim, wait_seconds=wait_seconds
                )
            except BoxStatsQueuePort.ClaimLostError:
                # The stats just written may be older than the other worker's
                log.info("Lost the claim on box %s, queuing it again.", box_id)
                await self._box_stats_queue.queue(box_id=box_id)

    async def run_box_stats_worker(
        self, *, poll_timeout_seconds: float, wait_seconds: float
    ) -> None:
        """Refresh queued box stats

        The worker runs `wait_seconds` after this process marks a box, and every
        `poll_timeout_seconds` for boxes marked by other processes or left by a failure.
        """
        while True:
            try:
                await self.refresh_marked_box_stats(wait_seconds=wait_seconds)
            except Exception:
                log.exception("Refreshing queued box stats failed.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._box_stats_marked.wait(), poll_timeout_seconds
                )
                # Let further marks come in, so that one refresh counts them all
                await asyncio.sleep(wait_seconds)
            # The refresh after this clear picks up every mark made before it
            self._box_stats_marked.clear()

    async def mark_all_box_stats(self) -> None:
        """Queue every open or locked box for a stats refresh.

        This repairs stats left stale by a crash between a file's change and the mark
        of its box, when the client did not repeat the request.
        """
        box_ids = [
            box.id
            async for box in self._file_upload_box_dao.find_all(
                filter_={"state": {"$in": ["open", "locked"]}}
            )
        ]
        await self._box_stats_queue.queue_all(box_ids=box_ids)
        log.info("Queued %i boxes for a stats refresh.", len(box_ids))

    async def update_box_max_size(
        self, *, box_id: UUID4, version: int, max_size: int
    ) -> None:
        """Update the max_size of an existing FileUploadBox.

        Raises:
        - `BoxNotFoundError` if the FileUploadBox isn't found in the DB.
        - `BoxVersionError` if the supplied version doesn't match the current version.
        - `BoxMaxSizeTooLowError` if the new max_size is smaller than what has
            already been uploaded.
        - `BoxStatsError` if the box's files can't be counted.
        """
        box = await self._get_box(
            box_id=box_id, require_unlocked=False, version=version
        )

        # The stored size may be stale until the next refresh, so count the files
        _, current_size = await self._calc_box_stats(box_id=box_id)
        if max_size < current_size:
            size_too_low_error = self.BoxMaxSizeTooLowError(
                box_id=box_id, max_size=max_size, current_size=current_size
            )
            log.info(size_too_low_error, extra={"box_id": box_id, "max_size": max_size})
            raise size_too_low_error

        updated_box = box.model_copy(
            update={"version": box.version + 1, "max_size": max_size}
        )

        # Attempt the update
        try:
            await self._file_upload_box_dao.update(
                updated_box, precondition={"version": box.version}
            )
            log.info("Updated max_size for box %s to %s.", box_id, max_size)
        except PreconditionFailedError as err:
            box_version_error = self.BoxVersionError(box_id=box_id)
            log.info(box_version_error, extra={"box_id": box_id, "max_size": max_size})
            raise box_version_error from err

    async def unlock_file_upload_box(self, *, box_id: UUID4, version: int) -> None:
        """Unlock an existing FileUploadBox.

        Raises:
        - `BoxNotFoundError` if the FileUploadBox isn't found in the DB.
        - `BoxVersionError` if the supplied version doesn't match the current version.
        - `BoxStateError` if the box is archived and cannot be unlocked.
        - `BoxStatsError` if the box can't be queued for a stats refresh.
        """
        box = await self._get_box(
            box_id=box_id, require_unlocked=False, version=version
        )

        if box.state == "locked":
            try:
                updated_box = box.model_copy(
                    update={"version": box.version + 1, "state": "open"}
                )
                await self._file_upload_box_dao.update(
                    updated_box, precondition={"version": box.version}
                )
                log.info("Unlocked box with ID %s", box_id)
            except PreconditionFailedError as err:
                box_version_error = self.BoxVersionError(box_id=box_id)
                log.info(box_version_error)
                raise box_version_error from err
        elif box.state == "archived":
            log.info("Can't unlock box %s because it's already archived.", box_id)
            raise self.BoxStateError(box_id=box_id, box_state=box.state)
        else:
            log.info("Box with ID %s is already unlocked", box_id)

        # In both success cases (unlock and already-unlocked), recompute box stats
        await self._mark_box_stats(box_id=box_id)

    async def lock_file_upload_box(
        self, *, box_id: UUID4, version: int, force: bool = False
    ) -> None:
        """Lock an existing FileUploadBox.

        If `force` is set to True, the box will be locked even if there
        are ongoing uploads, files in the 'failed_interrogation' state, or uploads
        that failed or were deleted.

        Raises:
        - `BoxNotFoundError` if the FileUploadBox isn't found in the DB.
        - `BoxVersionError` if the supplied version doesn't match the current version.
        - `IncompleteOrFailedError` if force=False and there are files still uploading
          or that failed interrogation, or uploads that failed or were deleted.
        - `BoxStatsError` if the box can't be queued for a stats refresh.
        """
        # Do initial version check to avoid expensive file inspection if request
        #  is outdated from the get-go
        box = await self._get_box(
            box_id=box_id, require_unlocked=False, version=version
        )

        # Return early if nothing to do
        if box.state != "open":
            # This goes for archived boxes too
            log.info("Box with ID %s is already locked.", box_id)
            # Recompute the stats anyway
            await self._mark_box_stats(box_id=box_id)
            return

        # Look for ongoing uploads, files that failed interrogation, and uploads that
        #  failed or were deleted. A new upload under the same alias replaces the
        #  latter, so each one that is left stands for a file missing from the box.
        if not force:
            blocking_files_cursor = self._file_upload_dao.find_all(
                filter_={
                    "box_id": box_id,
                    "state": {
                        "$in": ["init", "failed_interrogation", "failed", "cancelled"]
                    },
                },
                sort=["alias"],
            )
            incomplete_uploads = []
            need_attention = []
            not_uploaded = []
            async for file in blocking_files_cursor:
                if file.state == "init":
                    incomplete_uploads.append((file.id, file.alias))  # already sorted
                elif file.state == "failed_interrogation":
                    need_attention.append((file.id, file.alias))
                else:
                    not_uploaded.append((file.id, file.alias))

            # If there are any such files and force is set to false, raise an error
            if incomplete_uploads or need_attention or not_uploaded:
                incomplete_error = self.IncompleteOrFailedError(
                    box_id=box_id,
                    incomplete_uploads=incomplete_uploads,
                    need_attention=need_attention,
                    not_uploaded=not_uploaded,
                )
                log.info(
                    incomplete_error,
                    extra={
                        "box_id": box_id,
                        "incomplete_uploads": str(incomplete_uploads),
                        "need_attention": str(need_attention),
                        "not_uploaded": str(not_uploaded),
                    },
                )
                raise incomplete_error

        # Lock the box first, update stats later.
        updated_box = box.model_copy(
            update={"version": box.version + 1, "state": "locked"}
        )
        try:
            await self._file_upload_box_dao.update(
                updated_box, precondition={"version": box.version}
            )
            log.info("Locked box with ID %s.", box_id)
        except PreconditionFailedError as err:
            box_version_error = self.BoxVersionError(box_id=box_id)
            log.info(box_version_error)
            raise box_version_error from err

        # Recompute the stats
        await self._mark_box_stats(box_id=box_id)

    async def archive_file_upload_box(self, *, box_id: UUID4, version: int) -> None:
        """Archive an existing FileUploadBox.

        Raises:
        - `BoxNotFoundError` if the FileUploadBox isn't found in the DB.
        - `BoxVersionError` if the supplied version doesn't match the current version.
        - `BoxStateError` if the box is open.
        - `IncompleteOrFailedError` if the FileUploadBox has incomplete or
          'failed_interrogation' FileUploads.
        - `FileArchivalError` if there's a problem archiving a given FileUpload.
        - `BoxStatsError` if the box can't be queued for a stats refresh.
        """
        box = await self._get_box(
            box_id=box_id, require_unlocked=False, version=version
        )

        # Exit early if already archived, or raise error if unlocked
        if box.state == "archived":
            log.info("Box with ID %s is already archived", box_id)
            # Check/update box stats anyway, just in case something got stuck
            await self._mark_box_stats(box_id=box_id)
            return
        if box.state == "open":
            log.info("Can't unlock box %s because it's still open.", box_id)
            raise self.BoxStateError(box_id=box_id, box_state=box.state)

        # Scan for incomplete files (including 'inbox') and failed_interrogation files
        blocking_files_cursor = self._file_upload_dao.find_all(
            filter_={
                "box_id": box_id,
                "state": {"$in": ["init", "inbox", "failed_interrogation"]},
            },
            sort=["alias"],
        )
        incomplete_uploads = []
        need_attention = []
        async for file in blocking_files_cursor:
            if file.state in ("init", "inbox"):
                incomplete_uploads.append((file.id, file.alias))  # already sorted
            else:
                need_attention.append((file.id, file.alias))

        # If there are incomplete/failed files, raise an error
        if incomplete_uploads or need_attention:
            error = self.IncompleteOrFailedError(
                box_id=box_id,
                incomplete_uploads=incomplete_uploads,
                need_attention=need_attention,
            )
            log.info(
                error,
                extra={
                    "box_id": box_id,
                    "incomplete_uploads": str(incomplete_uploads),
                    "need_attention": str(need_attention),
                },
            )
            raise error

        # Verify that all files are in state 'interrogated' or 'awaiting_archival'.
        # We include the latter in case an early crash occurred after partial update
        files_cursor = self._file_upload_dao.find_all(
            filter_={
                "box_id": box_id,
                "state": {"$in": ["interrogated", "awaiting_archival"]},
            }
        )
        async for file in files_cursor:
            # Check certain FileUpload fields one last time
            if (
                not file.encrypted_parts_md5
                or not file.encrypted_parts_sha256
                or len(file.encrypted_parts_md5) != len(file.encrypted_parts_sha256)
            ):
                raise self.FileArchivalError(
                    f"File part checksums appear corrupted for file {file.id}."
                )
            if file.failure_reason:
                raise self.FileArchivalError(
                    f"The 'failure_reason' for file {file.id} is unexpectedly filled out."
                )
            file.state = "awaiting_archival"
            file.state_updated = now_utc_ms_prec()
            await self._file_upload_dao.update(file)

        # Update the box last
        updated_box = box.model_copy(
            update={"version": box.version + 1, "state": "archived"}
        )
        try:
            await self._file_upload_box_dao.update(
                updated_box, precondition={"version": box.version}
            )
            log.info("Archived box with ID %s.", box_id)
        except PreconditionFailedError as err:
            box_version_error = self.BoxVersionError(box_id=box_id)
            log.info(box_version_error)
            raise box_version_error from err

        # Update box stats since this is the last chance to do so
        await self._mark_box_stats(box_id=box_id)

    async def remove_file_upload_box(
        self, *, box_id: UUID4, version: int | None = None
    ) -> None:
        """Remove a FileUploadBox and delete all associated FileUploads.

        If `version` is provided, it must match the box's current version.
        The box is locked before its FileUploads are swept so no new uploads
        can be initiated mid-deletion.

        Files in 'init' state have their S3 multipart upload aborted.
        Files in 'inbox' or 'failed_interrogation' state have their S3 object deleted.
        Files in other states require no S3 interaction.
        Files in 'awaiting_archival' or 'archived' state cause a FileUploadStateError
        (invariant violation: these states require the box to be archived).

        All FileUpload documents belonging to the box are hard-deleted, emitting
        'deleted' outbox events.

        Raises:
        - `BoxNotFoundError` if the box does not exist.
        - `BoxVersionError` if a version is supplied and doesn't match the current one.
        - `BoxStateError` if the box is archived.
        - `FileUploadStateError` if any FileUpload is in 'awaiting_archival' or 'archived' state.
        - `UnknownStorageAliasError` if the storage alias is not known.
        - `UploadAbortError` if there's an error aborting an in-progress multipart upload.
        """
        # Get the box
        box = await self._get_box(
            box_id=box_id, require_unlocked=False, version=version
        )

        # Raise an error if the box is archived
        if box.state == "archived":
            box_state_error = self.BoxStateError(box_id=box_id, box_state=box.state)
            log.info(box_state_error)
            raise box_state_error

        # Lock the box so no new uploads can be initiated while sweeping
        if box.state == "open":
            updated_box = box.model_copy(
                update={"version": box.version + 1, "state": "locked"}
            )
            try:
                await self._file_upload_box_dao.update(
                    updated_box, precondition={"version": box.version}
                )
                log.info("Locked FileUploadBox %s before deleting files.", box_id)
            except PreconditionFailedError as err:
                raise self.BoxVersionError(box_id=box_id) from err

        # Before deleting anything, make sure there aren't any FileUploads in an
        #  unexpected state. Raising an error here leaves the box in the locked state,
        #  which should be fine because it doesn't prevent a subsequent deletion attempt
        files_with_wrong_state = [
            x
            async for x in self._file_upload_dao.find_all(
                filter_={
                    "box_id": box_id,
                    "state": {"$in": ["awaiting_archival", "archived"]},
                }
            )
        ]

        if files_with_wrong_state:
            first_bad_file = files_with_wrong_state[0]
            fus_error = self.FileUploadStateError(
                file_id=first_bad_file.id,
                details=(
                    f"FileUpload {first_bad_file.id} is in the '{first_bad_file.state}',"
                    + " state which should only be reachable when the box is archived."
                    + " This indicates a data inconsistency."
                ),
            )
            log.error(
                fus_error,
                extra={
                    "box_id": box_id,
                    "files_with_wrong_state": [f.id for f in files_with_wrong_state],
                },
            )
            raise fus_error

        # Delete the FileUploads
        await self._delete_box_file_uploads(box_id=box_id)

        # Finally, delete the box itself
        await self._file_upload_box_dao.delete(box_id)
        log.info("Deleted FileUploadBox %s.", box_id)

    async def _delete_box_file_uploads(self, *, box_id: UUID4) -> None:
        """Hard-delete all FileUploads belonging to a box after S3 cleanup.

        Sweeps until clean: initiation requests in flight before the box was locked
        may still insert FileUploads after a pass completes; the lock guarantees the
        loop terminates because no new initiations can begin.

        Raises:
        - `UnknownStorageAliasError` if a storage alias is not known.
        - `UploadAbortError` if there's an error aborting an in-progress multipart upload.
        """
        while True:
            file_uploads = [
                upload
                async for upload in self._file_upload_dao.find_all(
                    filter_={"box_id": box_id}
                )
            ]
            if not file_uploads:
                log.info("Deleted all FileUploads for FileUploadBox %s.", box_id)
                break

            log.debug("Deleting all FileUploads for FileUploadBox %s.", box_id)
            for file_upload in file_uploads:
                if file_upload.state in ("inbox", "failed_interrogation"):
                    await self._remove_completed_file_upload(file_upload=file_upload)
                elif file_upload.state == "init":
                    await self._remove_incomplete_file_upload(file_upload=file_upload)

                with contextlib.suppress(ResourceNotFoundError):
                    await self._upload_activity_dao.delete(file_upload.id)
                await self._file_upload_dao.delete(file_upload.id)

    async def initiate_file_upload(  # noqa: C901, PLR0912, PLR0913, PLR0915
        self,
        *,
        box_id: UUID4,
        alias: str,
        decrypted_size: int,
        encrypted_size: int,
        part_size: int,
        overwrite: bool = False,
    ) -> tuple[UUID4, str]:
        """Initialize a new multipart upload.

        Returns the file ID and storage alias as a 2-tuple.

        If `overwrite` is True and an active FileUpload (in 'init', 'inbox', or
        'failed_interrogation' state) already exists for this alias, it will be
        cancelled/aborted before the new upload is created. Uploads in 'interrogated',
        'awaiting_archival', or 'archived' state cannot be overwritten and will still
        raise `FileUploadAlreadyExists`.

        Raises:
        - `BoxNotFoundError` if the box does not exist.
        - `BoxStateError` if the box exists but is locked.
        - `BoxMaxSizeExceededError` if adding the file would exceed the box's size limit.
        - `TooManyOpenUploadsError` if the box is already at the concurrent upload limit.
        - `FileUploadAlreadyExists` if there's already a FileUpload for this alias that
            cannot be overwritten.
        - `UnknownStorageAliasError` if the storage alias is not known.
        - `UploadAlreadyInProgressError` if an upload is already in progress.
        - `PartSizeError` if the specified part size would results in more
            parts than S3 allows, or is smaller or larger than what S3 allows.
        - `BucketMissingError` if the configured bucket does not exist in S3.
        - `S3OperationError` if S3 returns any other unexpected error.
        - `BoxStatsError` if the box's files can't be counted.
        """
        extra: dict[str, Any] = {"box_id": box_id, "alias": alias}
        # Get the box and resolve S3 storage details
        box = await self._get_box(box_id=box_id, require_unlocked=True)
        # The stored size may be stale until the next refresh, so count the files
        _, current_size = await self._calc_box_stats(box_id=box_id)
        storage_alias = box.storage_alias
        try:
            bucket_id = self._s3_client.get_bucket_id_for_alias(
                storage_alias=storage_alias
            )
        except S3ClientPort.UnknownStorageAliasError as err:
            raise self.UnknownStorageAliasError(storage_alias=storage_alias) from err
        extra["storage_alias"] = storage_alias
        extra["bucket_id"] = bucket_id

        # If overwrite is requested, find any active upload for this alias that must be
        #  removed. 'init', 'inbox', and 'failed_interrogation' uploads need explicit
        #  cancellation here. 'failed' and 'cancelled' uploads are overwritten
        #  automatically by _insert_file_upload(). Removal waits until the checks
        #  below pass so a rejected request leaves the existing upload intact.
        upload_to_replace: FileUpload | None = None
        if overwrite:
            try:
                existing_upload = await self._file_upload_dao.find_one(
                    filter_={"box_id": box_id, "alias": alias}
                )
            except NoHitsFoundError:
                existing_upload = None

            if existing_upload and existing_upload.state in (
                "init",
                "inbox",
                "failed_interrogation",
            ):
                upload_to_replace = existing_upload

        # Get both box size + in-progress size and the number of in-progress files
        in_progress_count = 0
        async for upload in self._file_upload_dao.find_all(
            filter_={"box_id": box.id, "state": "init"}
        ):
            current_size += upload.decrypted_size
            in_progress_count += 1

        # Don't count the upload being replaced against the box limits
        if upload_to_replace:
            current_size -= upload_to_replace.decrypted_size
            if upload_to_replace.state == "init":
                in_progress_count -= 1

        # Ensure that another upload is allowed at the moment
        max_concurrent = self._config.max_concurrent_uploads_per_box
        if in_progress_count >= max_concurrent:
            error: Exception = self.TooManyOpenUploadsError(
                box_id=box.id, max_concurrent=max_concurrent
            )
            log.info(error, extra=extra)  # intentionally set to INFO
            raise error

        # Ensure file size doesn't exceed box limit
        if current_size + decrypted_size > box.max_size:
            error = self.BoxMaxSizeExceededError(
                box_id=box.id, max_size=box.max_size, current_size=current_size
            )
            log.info(error, extra=extra)
            raise error

        # Ensure part size is okay - verify size & implied part count. Min and Max part
        #  size are enforced by the pydantic model at ingress, but double-checked here
        if (
            not (MIN_PART_SIZE <= part_size <= MAX_PART_SIZE)
            or ceil(encrypted_size / part_size) > MAX_PART_COUNT
        ):
            raise self.PartSizeError(file_alias=alias, part_size=part_size)

        # All checks passed, so it's now safe to remove the upload being replaced
        if upload_to_replace:
            await self.remove_file_upload(
                box_id=box_id, file_id=upload_to_replace.id, require_unlocked=True
            )

        file_id = uuid4()
        object_id = uuid4()
        initiated = now_utc_ms_prec()

        file_upload_basics = FileUploadBasics(
            id=file_id,
            box_id=box.id,
            alias=alias,
            storage_alias=storage_alias,
            bucket_id=bucket_id,
            object_id=object_id,
            decrypted_size=decrypted_size,
            encrypted_size=encrypted_size,
            part_size=part_size,
        )

        # Initiate a new multipart file upload on S3
        try:
            s3_upload_id = await self._s3_client.init_multipart_upload(
                file_upload_basics=file_upload_basics
            )
        except S3ClientPort.UnknownStorageAliasError as err:
            raise self.UnknownStorageAliasError(storage_alias=storage_alias) from err
        except S3ClientPort.OrphanedMultipartUploadError as err:
            #  Each upload uses a freshly generated object_id, so a collision is
            #  extremely unlikely. The most likely cause is a crash between a previous
            #  S3 init and the subsequent DB insert. We can't assign S3 upload IDs, so
            #  that data isn't recoverable programmatically — manual intervention is
            #  needed to cancel the orphaned upload.
            log.critical(str(err), extra=extra)
            raise self.UploadAlreadyInProgressError(
                file_id=file_id, bucket_id=bucket_id
            ) from err
        except S3ClientPort.BucketNotFoundError as err:
            raise self.BucketMissingError(bucket_id=bucket_id) from err
        except S3ClientPort.S3OperationError as err:
            raise self.S3OperationError(details=str(err)) from err

        # Build and insert the complete FileUpload record
        file_upload = FileUpload(
            id=file_id,
            box_id=box.id,
            alias=alias,
            state="init",
            state_updated=now_utc_ms_prec(),
            storage_alias=storage_alias,
            bucket_id=bucket_id,
            object_id=object_id,
            decrypted_size=decrypted_size,
            encrypted_size=encrypted_size,
            part_size=part_size,
            s3_upload_id=s3_upload_id,
            initiated=initiated,
        )

        # Extensive recovery/error handling occurs here:
        await self._insert_file_upload(box=box, file_upload=file_upload)

        # Create upload activity entry (overwrite if one unexpectedly exists)
        await self._upload_activity_dao.upsert(
            UploadActivity(file_id=file_id, last_activity=now_utc_ms_prec())
        )

        log.info(
            "FileUpload %s created for alias %s with S3 multipart upload ID %s.",
            file_id,
            alias,
            s3_upload_id,
            extra=extra,
        )
        return file_id, storage_alias

    async def _insert_file_upload(
        self,
        *,
        box: FileUploadBox,
        file_upload: FileUpload,
    ) -> None:
        """Insert a new FileUpload, replacing a failed/cancelled one if needed.

        If a unique constraint violation occurs, the existing upload is retrieved and
        replaced when it is in a failed or cancelled state.
        If any other error occurs, the upload is marked 'failed' so a subsequent retry
        can replace it, and the error is re-raised. The associated S3 multipart upload
        is left for the cleanup job to handle.

        Raises `FileUploadAlreadyExists` if an active FileUpload already exists for
        this alias and box_id (and is not failed or cancelled).
        """
        box_id = box.id
        alias = file_upload.alias

        try:
            await self._file_upload_dao.insert(file_upload)
        except UniqueConstraintViolationError as err:
            # If there's already a FileUpload in the box with this alias, retrieve it
            logging_extras = {  # only for logging
                "box_id": box.id,
                "file_alias": file_upload.alias,
                "new_file_upload_id": file_upload.id,
            }
            try:
                existing_upload = await self._file_upload_dao.find_one(
                    filter_={"box_id": box_id, "alias": alias}
                )
            except (NoHitsFoundError, MultipleHitsFoundError) as find_err:
                # If we don't get any hits, something weird is going on. This isn't a
                #  typical error to handle, so raise a RuntimeError
                qty = "no" if isinstance(find_err, NoHitsFoundError) else "multiple"
                msg = (
                    "Encountered an error indicating this FileUploadBox already"
                    + f" has a FileUpload for the alias {alias}, but got {qty} results"
                    + " when trying to retrieve the existing FileUpload."
                )
                log.error(msg)
                raise RuntimeError(msg) from err
            except Exception as other_err:
                # If another error occurs during find_one, log it too
                msg = (
                    "Encountered an error indicating this FileUploadBox already"
                    + f" has a FileUpload for the alias {alias}, but received the"
                    + f" following error while trying to investigate: {other_err}"
                )
                log.error(msg, extra=logging_extras)
                raise RuntimeError(msg) from other_err

            # If retrieval succeeds, evaluate and attempt to replace the file upload
            logging_extras["old_file_upload_id"] = existing_upload.id
            logging_extras["old_state"] = existing_upload.state
            replaced = await self._try_to_replace_upload(
                existing_upload=existing_upload,
                new_upload=file_upload,
                logging_extras=logging_extras,
            )

            # This means that the existing file is still "good" and needs explicit
            #  cancellation/removal before a new upload can be started for this alias.
            if not replaced:
                error = self.FileUploadAlreadyExists(alias=alias)
                log.info(error, extra=logging_extras)  # intentionally set to INFO
                raise error from None  # don't need Unique* error in the trace
        except Exception as err:
            # This branch handles all other errors that *don't* signify an existing file
            # If, e.g. kafka raises an error, delete the FileUpload so user can retry.
            # To avoid more potential failure points, let active S3 upload linger until
            #  the cleanup job takes care of it.
            extra = {"box_id": file_upload.box_id, "file_alias": file_upload.alias}
            log.error(
                "Encountered an error while inserting FileUpload %s; it will be marked"
                + " as 'failed'. Error: %s",
                file_upload.id,
                err,
                extra=extra,
            )

            file_upload.state = "failed"
            file_upload.state_updated = now_utc_ms_prec()
            file_upload.failure_reason = "Internal error during upload initiation"
            # If Kafka is the problem, this will also error but not until after the update
            try:
                # In case first write didn't actually land, use upsert
                await self._file_upload_dao.upsert(file_upload)
            except Exception as mark_failed_err:
                # TODO: Update this section once Hexkit has defined errors for Kafka
                if isinstance(mark_failed_err, DaoError):
                    # Database errors should be raised, not suppressed
                    log.error(
                        "While marking FileUpload %s as 'failed', encountered another"
                        + " database error: %s",
                        file_upload.id,
                        mark_failed_err,
                        extra=extra,
                    )
                    raise mark_failed_err
                log.warning(
                    "While marking FileUpload %s as 'failed', encountered another error."
                    + " If it's from Kafka, this is fine - just fix Kafka and run"
                    + " the publish-all job. If it's not related to Kafka at all,"
                    + " then this warrants further investigation. Error: %s",
                    file_upload.id,
                    mark_failed_err,
                )

            # This is INFO level because it's normal procedure for cleanup.
            log.info(
                "Marked FileUpload %s as 'failed' due to error during initiation.",
                file_upload.id,
                extra=extra,
            )
            # Re-raise the exception
            raise

    async def _try_to_replace_upload(
        self,
        existing_upload: FileUpload,
        new_upload: FileUpload,
        logging_extras: dict[str, Any],
    ) -> bool:
        """Try to replace an existing FileUpload for a given box and alias.

        If successful, this method will delete the old FileUpload and insert the new one.
        This does result in an outbox deletion event for the old FileUpload.

        The old FileUpload is deleted, rather than re-used, to avoid complications with
        downstream state management. Also, we can't have two FileUpload docs with the
        same box ID and alias because it will violate the index.

        Returns a boolean indicating whether replacement was successful.
        """
        # Examine the existing FileUpload - it has to be either failed or cancelled to
        #  be replaced with the new submission. If not, we have to raise an error.
        #  The user (or a DS) must first stop/remove the upload before it can be
        #  replaced with a new one.
        if existing_upload.state not in ("failed", "cancelled"):
            return False

        log.info(
            "Replacing %s FileUpload %s for alias '%s' with new upload %s",
            existing_upload.state,
            existing_upload.id,
            new_upload.alias,
            new_upload.id,
            extra=logging_extras,
        )
        await self._file_upload_dao.delete(existing_upload.id)
        await self._file_upload_dao.insert(new_upload)
        return True

    async def get_part_upload_url(
        self, *, box_id: UUID4, file_id: UUID4, part_no: int
    ) -> str:
        """
        Create and return a pre-signed URL to upload the bytes for the file part with
        the given number of the upload with the given file ID.

        Raises:
        - `FileUploadNotFound` if the FileUpload is not found or belongs to another box.
        - `UnknownStorageAliasError` if the storage alias is not known.
        - `UploadSessionNotFoundError` if the upload session can't be found.
        """
        # Get the FileUpload, making sure it belongs to this box
        file_upload = await self._get_box_file_upload(box_id=box_id, file_id=file_id)

        # S3 is not asked whether the multipart upload exists, reject outright for incompatible states
        if file_upload.state != "init":
            session_error = self.UploadSessionNotFoundError(
                bucket_id=file_upload.bucket_id, s3_upload_id=file_upload.s3_upload_id
            )
            log.info(
                session_error,
                extra={
                    "file_id": file_id,
                    "part_no": part_no,
                    "state": file_upload.state,
                },
            )
            raise session_error

        try:
            return await self._s3_client.get_part_upload_url(
                file_upload=file_upload, part_no=part_no
            )
        except S3ClientPort.UnknownStorageAliasError as err:
            raise self.UnknownStorageAliasError(
                storage_alias=file_upload.storage_alias
            ) from err
        except S3ClientPort.BucketNotFoundError as err:
            raise self.BucketMissingError(bucket_id=file_upload.bucket_id) from err
        except S3ClientPort.S3OperationError as err:
            raise self.S3OperationError(details=str(err)) from err

    async def refresh_upload_activity(self, *, file_id: UUID4) -> None:
        """Update the activity timestamp for an in-progress upload.

        Exceptions are caught and logged so uploads aren't interrupted for something
        that is only needed for cleanup.
        """
        try:
            await self._upload_activity_dao.upsert(
                UploadActivity(file_id=file_id, last_activity=now_utc_ms_prec())
            )
        except Exception:
            log.exception(
                "Failed to refresh activity entry for file %s.", file_id, exc_info=True
            )

    async def complete_file_upload(  # noqa: PLR0913
        self,
        *,
        box_id: UUID4,
        file_id: UUID4,
        unencrypted_checksum: str,
        encrypted_checksum: str,
        encrypted_parts_md5: list[str],
        encrypted_parts_sha256: list[str],
    ) -> None:
        """Instruct S3 to complete a multipart upload and compares the remote checksum
        with the value provided for `encrypted_checksum`. The `unencrypted_checksum`
        is stored in the database.

        If either of the object size or checksum verification steps fail, the object
        will be removed from the S3 inbox bucket.

        Raises:
        - `FileUploadNotFound` if the FileUpload isn't found or belongs to another box.
        - `BoxNotFoundError` if the FileUploadBox isn't found.
        - `UnknownStorageAliasError` if the storage alias is not known.
        - `UploadCompletionError` if there's an error while telling S3 to complete the upload.
        - `UploadSizeMismatchError` if the object size doesn't match the declared encrypted_size.
        - `ChecksumMismatchError` if the checksums don't match.
        - `BoxStatsError` if the box can't be queued for a stats refresh.
        """
        extra: dict[str, Any] = {"box_id": box_id, "file_id": file_id}  # just 4 logging

        # The stats refresh runs later and can't report a missing box, so check here
        _ = await self._get_box(box_id=box_id, require_unlocked=False)

        # Get the FileUpload from the DB, making sure it belongs to this box
        file_upload = await self._get_box_file_upload(box_id=box_id, file_id=file_id)

        if file_upload.state in ("cancelled", "failed", "failed_interrogation"):
            error = self.FileUploadStateError(
                file_id=file_id,
                details=f"Cannot complete a FileUpload in the '{file_upload.state}' state.",
            )
            log.info(error, extra=extra)
            raise error

        # Exit early if the FileUpload is complete (already in the inbox or archived).
        #  The stats are still updated because a previous call may have completed the
        #  upload but failed to update them.
        if file_upload.state != "init":
            log.info("FileUpload with ID %s already complete.", file_id)
            await self._mark_box_stats(box_id=box_id)
            return

        try:
            await self._s3_client.complete_multipart_upload(file_upload=file_upload)
        except S3ClientPort.UnknownStorageAliasError as err:
            raise self.UnknownStorageAliasError(
                storage_alias=file_upload.storage_alias
            ) from err
        except S3ClientPort.S3UploadCompletionError as err:
            raise self.UploadCompletionError(
                file_id=file_id,
                s3_upload_id=file_upload.s3_upload_id,
                bucket_id=file_upload.bucket_id,
            ) from err
        except S3ClientPort.BucketNotFoundError as err:
            raise self.BucketMissingError(bucket_id=file_upload.bucket_id) from err
        except S3ClientPort.S3OperationError as err:
            raise self.S3OperationError(details=str(err)) from err

        # One S3 request for both the etag and the size
        object_metadata = await self._get_object_metadata(file_upload=file_upload)

        # Verify that the md5 checksum calculated by the connector matches the S3 etag
        await self._compare_checksums(
            file_upload=file_upload,
            actual_checksum=object_metadata.etag,
            expected_checksum=encrypted_checksum,
        )

        # Verify that the actual object size matches the declared encrypted_size
        await self._verify_object_size(
            file_upload=file_upload, actual_size=object_metadata.size
        )

        # Update local collections now that S3 upload is successfully completed
        file_upload.state = "inbox"
        file_upload.decrypted_sha256 = unencrypted_checksum
        file_upload.encrypted_parts_md5 = encrypted_parts_md5
        file_upload.encrypted_parts_sha256 = encrypted_parts_sha256
        file_upload.state_updated = now_utc_ms_prec()
        file_upload.completed = now_utc_ms_prec()
        await self._file_upload_dao.update(file_upload)

        # Delete the upload activity entry now that the upload is in the inbox
        try:
            await self._upload_activity_dao.delete(file_id)
        except ResourceNotFoundError:
            log.warning(
                "Activity entry not found when completing upload for file %s.", file_id
            )

        # Update the FileUploadBox with new size and file count
        await self._mark_box_stats(box_id=box_id)
        log.info("DB data updated for upload completion of file %s", file_id)

    async def _get_object_metadata(self, *, file_upload: FileUpload) -> ObjectMetadata:
        """Fetch the ETag and size of the uploaded object with a single S3 request."""
        object_id = file_upload.object_id
        try:
            return await self._s3_client.get_object_metadata(file_upload=file_upload)
        except S3ClientPort.UnknownStorageAliasError as err:
            raise self.UnknownStorageAliasError(
                storage_alias=file_upload.storage_alias
            ) from err
        except S3ClientPort.BucketNotFoundError as err:
            raise self.BucketMissingError(bucket_id=file_upload.bucket_id) from err
        except S3ClientPort.S3ObjectNotFoundError as err:
            raise self.S3ObjectMissingError(
                bucket_id=file_upload.bucket_id, object_id=object_id
            ) from err
        except S3ClientPort.S3OperationError as err:
            raise self.S3OperationError(details=str(err)) from err

    async def _verify_object_size(
        self, *, file_upload: FileUpload, actual_size: int
    ) -> None:
        """Verify that the S3 object size matches the declared encrypted_size.

        If the sizes don't match, marks the FileUpload as failed and raises
        UploadSizeMismatchError after deleting the object from S3.
        """
        file_id = file_upload.id
        object_id = file_upload.object_id

        if actual_size != file_upload.encrypted_size:
            # Delete S3 data first
            await self._remove_completed_file_upload(file_upload=file_upload)
            file_upload.state = "failed"
            file_upload.state_updated = now_utc_ms_prec()
            file_upload.failure_reason = "Actual object size didn't match expected size"
            await self._file_upload_dao.update(file_upload)
            error = self.UploadSizeMismatchError(file_id=file_id)
            log.info(
                error,
                extra={
                    "bucket_id": file_upload.bucket_id,
                    "file_id": file_id,
                    "object_id": object_id,
                    "expected_size": file_upload.encrypted_size,
                    "actual_size": actual_size,
                },
            )
            raise error

    async def _compare_checksums(
        self,
        file_upload: FileUpload,
        actual_checksum: str,
        expected_checksum: str,
    ) -> None:
        """Verify that the S3-calculated object ETag (MD5) matches the submitted MD5
        checksum of the encrypted file content. This is effectively an integrity check
        for the file upload itself.

        If the checksums don't match, this function marks the FileUpload as failed and
        raises a ChecksumMismatchError after deleting the object from S3.
        """
        file_id = file_upload.id
        object_id = file_upload.object_id

        if actual_checksum != expected_checksum:
            # Delete S3 data first
            await self._remove_completed_file_upload(file_upload=file_upload)
            # Mark upload as failed, then raise an error
            file_upload.state = "failed"
            file_upload.state_updated = now_utc_ms_prec()
            file_upload.failure_reason = "Upload integrity checksum mismatch"
            await self._file_upload_dao.update(file_upload)
            log.info("Marked FileUpload %s as 'failed'.", file_id)
            error = self.ChecksumMismatchError(file_id=file_id)
            extra = {
                "bucket_id": file_upload.bucket_id,
                "file_id": file_id,
                "object_id": object_id,
                "expected_checksum": expected_checksum,
                "actual_checksum": actual_checksum,
            }
            log.info(error, extra=extra)
            raise error

    async def _get_box_file_upload(
        self, *, box_id: UUID4, file_id: UUID4
    ) -> FileUpload:
        """Retrieve a FileUpload by ID and make sure it belongs to the given box.

        A FileUpload in another box is reported as not found, so a caller cannot
        learn about or act on files outside the box it is authorized for.

        Raises:
        - `FileUploadNotFound` if the FileUpload does not exist or belongs to another
          box.
        """
        # Fetch the FileUpload
        try:
            file_upload = await self._file_upload_dao.get_by_id(file_id)
        except ResourceNotFoundError as err:
            error = self.FileUploadNotFound(file_id=file_id)
            log.info(error, extra={"box_id": box_id, "file_id": file_id})
            raise error from err

        # Treat a FileUpload in another box as missing
        if file_upload.box_id != box_id:
            log.warning(
                "FileUpload %s was requested through a box it does not belong to.",
                file_id,
                extra={
                    "file_id": file_id,
                    "given_box_id": box_id,
                    "actual_box_id": file_upload.box_id,
                },
            )
            raise self.FileUploadNotFound(file_id=file_id)

        return file_upload

    async def remove_file_upload(
        self, *, box_id: UUID4, file_id: UUID4, require_unlocked: bool
    ) -> None:
        """Remove a file upload and cancel the ongoing upload if applicable.

        If `require_unlocked` is True, the box must be unlocked to complete the operation.

        Raises:
        - `BoxNotFoundError` if the box does not exist.
        - `BoxStateError` if `require_unlocked` is True and the box isn't open.
        - `FileUploadNotFound` if the FileUpload does not exist or belongs to another
          box.
        - `UnknownStorageAliasError` if the storage alias is not known.
        - `UploadAbortError` if there's an error instructing S3 to abort the upload.
        - `BucketMissingError` if the configured bucket does not exist in S3.
        - `S3OperationError` if S3 returns any other unexpected error.
        - `BoxStatsError` if the box can't be queued for a stats refresh.
        """
        # Make sure box exists and is unlocked (unless overridden)
        _ = await self._get_box(box_id=box_id, require_unlocked=require_unlocked)

        # Retrieve the FileUpload, making sure it belongs to this box
        file_upload = await self._get_box_file_upload(box_id=box_id, file_id=file_id)

        # Remove the file from S3 only if it's still in the inbox state OR if
        #  it failed interrogation. After that point, the bucket ID and object
        #  ID will refer to another bucket for which UCS has no write access.
        if file_upload.state in ("inbox", "failed_interrogation"):
            await self._remove_completed_file_upload(file_upload=file_upload)
        # Abort the upload if it still hasn't completed
        elif file_upload.state == "init":
            await self._remove_incomplete_file_upload(file_upload=file_upload)

        # Update the file_upload to 'cancelled'
        file_upload.state = "cancelled"
        file_upload.state_updated = now_utc_ms_prec()
        await self._file_upload_dao.update(file_upload)

        # Delete the upload activity entry
        with contextlib.suppress(ResourceNotFoundError):
            await self._upload_activity_dao.delete(file_id)

        await self._mark_box_stats(box_id=box_id)
        log.info("File %s deleted from box %s", file_id, box_id)

    async def _remove_completed_file_upload(self, *, file_upload: FileUpload) -> None:
        """Delete a completely uploaded file from S3 or abort any stale multipart.

        Does not delete any data from the DB and does not update box stats.

        Raises:
        - `UnknownStorageAliasError` if the storage alias is not known.
        - `UploadAbortError` if there's an error instructing S3 to abort the upload.
          If this occurs, developer intervention might be required.
        - `BucketMissingError` if the configured bucket does not exist in S3.
        - `S3OperationError` if S3 returns any other unexpected error.
        """
        try:
            await self._s3_client.delete_inbox_file(file_upload=file_upload)
        except S3ClientPort.UnknownStorageAliasError as err:
            raise self.UnknownStorageAliasError(
                storage_alias=file_upload.storage_alias
            ) from err
        except S3ClientPort.S3UploadAbortError as err:
            raise self.UploadAbortError(
                file_id=file_upload.id,
                s3_upload_id=file_upload.s3_upload_id,
                bucket_id=file_upload.bucket_id,
            ) from err
        except S3ClientPort.BucketNotFoundError as err:
            raise self.BucketMissingError(bucket_id=file_upload.bucket_id) from err
        except S3ClientPort.S3OperationError as err:
            raise self.S3OperationError(details=str(err)) from err

    async def _remove_incomplete_file_upload(self, *, file_upload: FileUpload) -> None:
        """Abort an incomplete S3 multipart upload.

        Does not delete any data from the DB and does not update box stats.

        Raises:
        - `UnknownStorageAliasError` if the storage alias is not known.
        - `UploadAbortError` if there's an error instructing S3 to abort the upload.
        - `BucketMissingError` if the configured bucket does not exist in S3.
        - `S3OperationError` if S3 returns any other unexpected error.
        """
        try:
            await self._s3_client.abort_multipart_upload(
                storage_alias=file_upload.storage_alias,
                object_id=str(file_upload.object_id),
                s3_upload_id=file_upload.s3_upload_id,
                file_id=file_upload.id,
            )
        except S3ClientPort.UnknownStorageAliasError as err:
            raise self.UnknownStorageAliasError(
                storage_alias=file_upload.storage_alias
            ) from err
        except S3ClientPort.S3UploadAbortError as err:
            raise self.UploadAbortError(
                file_id=file_upload.id,
                s3_upload_id=file_upload.s3_upload_id,
                bucket_id=file_upload.bucket_id,
            ) from err
        except S3ClientPort.BucketNotFoundError as err:
            raise self.BucketMissingError(bucket_id=file_upload.bucket_id) from err
        except S3ClientPort.S3OperationError as err:
            raise self.S3OperationError(details=str(err)) from err

    async def requeue_single_file_upload(
        self,
        *,
        box_id: UUID4,
        file_id: UUID4,
    ) -> None:
        """Requeue a FileUpload that has failed interrogation.

        Raises:
        - `BoxNotFoundError` if the FileUploadBox isn't found.
        - `BoxStateError` if the box exists but is archived.
        - `FileUploadNotFound` if the FileUpload isn't found or belongs to another box.
        - `FileUploadStateError` if the FileUpload isn't in the `failed_interrogation` state.
        - `S3ObjectMissingError` if the object is unexpectedly missing from the inbox
          bucket.
        """
        # Verify that the box exists and isn't archived (locked is fine)
        box = await self._get_box(box_id=box_id, require_unlocked=False)
        if box.state == "archived":
            raise self.BoxStateError(box_id=box_id, box_state="archived")

        # Get the FileUpload, making sure it belongs to this box
        file_upload = await self._get_box_file_upload(box_id=box_id, file_id=file_id)

        # Make sure the state is failed_interrogation
        if file_upload.state != "failed_interrogation":
            raise self.FileUploadStateError(
                file_id=file_upload.id,
                details="Only 'failed_interrogation' FileUploads can be requeued.",
            )

        # Requeue it
        try:
            await self._requeue_file_upload(file_upload=file_upload)
        except PreconditionFailedError as err:
            raise self.FileUploadStateError(
                file_id=file_upload.id,
                details="Only 'failed_interrogation' FileUploads can be requeued.",
            ) from err

    async def requeue_all_box_uploads(self, *, box_id: UUID4) -> BoxRequeueResult:
        """Requeue all 'failed_interrogation' FileUploads in the given FileUploadBox.

        Returns an instance of BoxRequeueResult containing the IDs of files that
        were requeued and the ones that couldn't be requeued due to an error.

        Raises:
        - `BoxNotFoundError` if the FileUploadBox isn't found.
        - `BoxStateError` if the box exists but is archived.
        """
        # Verify that the box exists and isn't archived
        box = await self._get_box(box_id=box_id, require_unlocked=False)
        if box.state == "archived":
            raise self.BoxStateError(box_id=box_id, box_state="archived")

        # Get all FileUploads for this box that failed interrogation
        potential_uploads = self._file_upload_dao.find_all(
            filter_={"box_id": box_id, "state": "failed_interrogation"},
            sort=["alias"],
        )

        # Requeue those files
        requeued: list[UUID4] = []
        skipped: list[UUID4] = []
        async for file_upload in potential_uploads:
            try:
                await self._requeue_file_upload(file_upload=file_upload)
            except self.S3ObjectMissingError, PreconditionFailedError:
                skipped.append(file_upload.id)
            else:
                requeued.append(file_upload.id)

        # Return details about which files were requeued or not
        return BoxRequeueResult(requeued=requeued, skipped=skipped)

    async def _requeue_file_upload(self, *, file_upload: FileUpload) -> None:
        """Requeue a FileUpload.

        Does not modify the original argument and assumes the state has been validated.
        Verifies that the object exists in the inbox.

        Raises:
        - `PreconditionFailedError` if the FileUpload left the 'failed_interrogation'
          state after the caller validated it.
        """
        # Make sure the object still exists in the inbox and hasn't been deleted already
        #  Error handling is done inside _get_object_metadata
        _ = await self._get_object_metadata(file_upload=file_upload)

        # Now that validation is done/passed, actually do the reset:
        upload_copy = file_upload.model_copy()
        upload_copy.failure_reason = ""
        upload_copy.state = "inbox"
        upload_copy.state_updated = now_utc_ms_prec()
        # The state the caller validated is only guaranteed to still hold if the update
        # asserts it: every update publishes an event, so a second requeue slipping in
        # between would interrogate the same file twice.
        await self._file_upload_dao.update(
            upload_copy, precondition={"state": "failed_interrogation"}
        )

    async def process_interrogation_success(
        self, *, report: InterrogationSuccess
    ) -> None:
        """Update a FileUpload with the information from a corresponding successful
        interrogation report and remove it from the inbox bucket.

        Raises:
        - `FileUploadNotFound` if the FileUpload isn't found.
        - `UnknownStorageAliasError` if the storage alias is not known.
        - `UploadAbortError` if there's an error instructing S3 to abort the upload.
        """
        file_id = report.file_id
        try:
            old_file_upload = await self._file_upload_dao.get_by_id(file_id)
        except ResourceNotFoundError as err:
            error = self.FileUploadNotFound(file_id=file_id)
            log.error(error, extra={"file_id": file_id})
            raise error from err

        match old_file_upload.state:
            case "init":
                log.warning(
                    "Ignoring interrogation report for FileUpload %s since it is still"
                    + " in the 'init' state.",
                    file_id,
                )
                return
            case "inbox":
                if report.interrogated_at < old_file_upload.state_updated:
                    log.warning(
                        "Ignoring stale interrogation report for FileUpload %s",
                        file_id,
                    )
                    return
                # Update the FileUpload's parameters using the InterrogationReport
                await self._remove_completed_file_upload(file_upload=old_file_upload)
                updated_file_upload = old_file_upload.model_copy(deep=True)
                updated_file_upload.state = "interrogated"
                updated_file_upload.state_updated = now_utc_ms_prec()
                updated_file_upload.secret_id = report.secret_id
                updated_file_upload.encrypted_parts_md5 = report.encrypted_parts_md5
                updated_file_upload.encrypted_parts_sha256 = (
                    report.encrypted_parts_sha256
                )
                updated_file_upload.bucket_id = report.bucket_id
                updated_file_upload.object_id = report.object_id
                updated_file_upload.encrypted_size = report.encrypted_size
                log.debug(
                    "Marking FileUpload %s as '%s'", file_id, updated_file_upload.state
                )

                try:
                    await self._file_upload_dao.update(
                        updated_file_upload,
                        precondition={
                            "state": "inbox",
                            "state_updated": old_file_upload.state_updated,
                        },
                    )
                except PreconditionFailedError:
                    log.error(
                        "FileUpload %s changed while its interrogation report was"
                        + " being processed. The report was dropped, but its inbox"
                        + " object has already been removed.",
                        file_id,
                    )
            case _:
                log.info(
                    "FileUpload %s was already marked as '%s', so it's likely"
                    + " this interrogation report has been processed already.",
                    file_id,
                    old_file_upload.state,
                )

    async def process_interrogation_failure(
        self, *, report: InterrogationFailure
    ) -> None:
        """Update a FileUpload state to 'failed_interrogation'.

        The associated S3 object is not deleted.

        Raises:
        - `FileUploadNotFound` if the FileUpload isn't found.
        """
        file_id = report.file_id
        try:
            file_upload = await self._file_upload_dao.get_by_id(file_id)
        except ResourceNotFoundError as err:
            error = self.FileUploadNotFound(file_id=file_id)
            log.error(error, extra={"file_id": file_id})
            raise error from err

        match file_upload.state:
            case "init":
                log.warning(
                    "Ignoring interrogation failure report for FileUpload %s since it"
                    + " is still in the 'init' state.",
                    file_id,
                )
                return
            case "inbox":
                if report.interrogated_at < file_upload.state_updated:
                    log.info(
                        "Ignoring stale interrogation failure report for FileUpload %s",
                        file_id,
                    )
                    return
                state_updated_when_read = file_upload.state_updated
                file_upload.state = "failed_interrogation"
                file_upload.state_updated = now_utc_ms_prec()
                file_upload.failure_reason = report.reason
                log.debug("Marking FileUpload %s as '%s'", file_id, file_upload.state)

                try:
                    await self._file_upload_dao.update(
                        file_upload,
                        precondition={
                            "state": "inbox",
                            "state_updated": state_updated_when_read,
                        },
                    )
                except PreconditionFailedError:
                    log.info(
                        "Ignoring interrogation failure report for FileUpload %s"
                        + " because the file changed while it was being processed.",
                        file_id,
                    )
            case _:
                log.info(
                    "FileUpload %s was already marked as '%s', so it's likely"
                    + " this interrogation failure report has been processed already.",
                    file_id,
                    file_upload.state,
                )

    async def process_internal_file_registration(
        self, *, registration_metadata: FileInternallyRegistered
    ) -> None:
        """Update a FileUpload state to 'archived' and verify other data.

        Raises:
        - `FileUploadNotFound` if the FileUpload isn't found.
        - `FileUploadStateError` if the FileUpload's details aren't what's expected.
        """
        file_id = registration_metadata.file_id
        try:
            file_upload = await self._file_upload_dao.get_by_id(file_id)
        except ResourceNotFoundError as err:
            error: Exception = self.FileUploadNotFound(file_id=file_id)
            log.error(error, extra={"file_id": file_id})
            raise error from err

        if file_upload.state == "archived":
            log.info("FileUpload %s is already marked 'archived', returning.", file_id)
            return

        if file_upload.state != "awaiting_archival":
            details = f"FileUpload state was {file_upload.state}, but expected 'awaiting_archival'."
            error = self.FileUploadStateError(file_id=file_id, details=details)
            log.error(error)
            raise error

        # Update the state and state_updated fields
        file_upload.state = "archived"
        file_upload.state_updated = now_utc_ms_prec()

        for field in [
            "decrypted_sha256",
            "encrypted_parts_md5",
            "encrypted_parts_sha256",
            "storage_alias",
            "secret_id",
            "decrypted_size",
            "encrypted_size",
        ]:
            if getattr(file_upload, field) != getattr(registration_metadata, field):
                details = f"The value for {field} doesn't match the event data."
                error = self.FileUploadStateError(file_id=file_id, details=details)
                log.error(error)
                raise error

        await self._file_upload_dao.update(file_upload)
        log.info("Processed internal file registration for %s.", file_id)

    async def process_file_deletion_requested(self, *, file_id: UUID4) -> None:
        """Process a deletion request for the given FileUpload ID.

        This will remove the object from the inbox, if it exists.
        FileUpload objects in the database are updated to the `cancelled` state
        but not deleted.

        If no FileUpload with the given ID exists, merely logs a warning and returns.
        """
        try:
            file_upload = await self._file_upload_dao.get_by_id(file_id)
        except ResourceNotFoundError:
            log.warning(
                "Cannot process deletion request for file ID %s. No such FileUpload found.",
                file_id,
                extra={"file_id": file_id},
            )
            return

        if file_upload.state in ("cancelled", "failed"):
            log.info(
                "FileUpload %s is already marked '%s', further action presumed unnecessary.",
                file_id,
                file_upload.state,
            )
            return

        # This will result in a second FileUpload fetch, but alternative is to
        #  replicate removal logic here
        await self.remove_file_upload(
            box_id=file_upload.box_id, file_id=file_id, require_unlocked=False
        )

    async def cleanup_stale_uploads(self, *, ignore_safeguards: bool = False) -> None:
        """Abort stale in-progress multipart uploads and mark their FileUpload records
        as 'cancelled'. Also aborts any orphaned S3 multipart uploads and deletes any
        orphaned inbox objects that have no corresponding FileUpload record.

        An upload is considered stale if its last-activity timestamp is older than
        `config.multipart_upload_ttl_hours` hours. If no activity entry exists,
        falls back to comparing the FileUpload's `initiated` timestamp.

        Orphaned objects younger than `config.orphaned_object_min_age_hours` are kept.
        Orphans are left alone for a storage alias if the FileUpload collection is
        empty or the orphaned object count exceeds `config.max_orphaned_objects`,
        unless `ignore_safeguards` is True.
        """
        now = now_utc_ms_prec()
        cutoff = now - timedelta(hours=self._config.multipart_upload_ttl_hours)
        orphaned_object_cutoff = now - timedelta(
            hours=self._config.orphaned_object_min_age_hours
        )
        # Checked once for all aliases. A stale result only blocks more, since an
        #  upload that starts during the job can only make the collection non-empty.
        db_is_empty = not [
            upload
            async for upload in self._file_upload_dao.find_all(filter_={}, limit=1)
        ]
        for storage_alias in self._config.object_storages:
            await self._cleanup_stale_uploads_for_alias(
                storage_alias=storage_alias,
                cutoff=cutoff,
                orphaned_object_cutoff=orphaned_object_cutoff,
                db_is_empty=db_is_empty,
                ignore_safeguards=ignore_safeguards,
            )

    async def _cleanup_stale_uploads_for_alias(
        self,
        *,
        storage_alias: str,
        cutoff: UTCDatetime,
        orphaned_object_cutoff: UTCDatetime,
        db_is_empty: bool,
        ignore_safeguards: bool,
    ) -> None:
        """Run stale upload cleanup for a single storage alias.

        This aborts ongoing uploads that are too old or not tied to any FileUpload.
        Orphaned objects last modified before `orphaned_object_cutoff` are also
        deleted. Orphans are left alone if `db_is_empty` is True, the objects in the
        bucket can't be listed, or there are more orphaned objects than
        `config.max_orphaned_objects`, unless `ignore_safeguards` is True.
        """
        # S3 is listed before the database is read. An object only exists once its
        #  upload is complete, and its FileUpload was inserted before that, so objects
        #  from uploads that start while the job runs are not mistaken for orphans.
        try:
            active_s3_uploads = await self._s3_client.list_all_multipart_uploads(
                storage_alias=storage_alias
            )
        except S3ClientPort.UnknownStorageAliasError:
            log.error(
                "Unknown storage alias '%s' during stale upload cleanup. Skipping it.",
                storage_alias,
            )
            return
        except Exception:
            # Assume S3 connection issues are persistent here and skip the alias
            log.warning(
                "Skipping stale upload cleanup for alias '%s': failed to list S3"
                + " multipart uploads.",
                storage_alias,
                exc_info=True,
            )
            return

        # If listing objects fails, the object step is skipped but the rest still runs
        object_ids_in_bucket: set[str] | None = None
        try:
            object_ids_in_bucket = await self._s3_client.list_object_ids(
                storage_alias=storage_alias
            )
        except Exception:
            # Treat all unhandled exceptions as potentially transient here and just log
            log.warning(
                "Could not clean up orphaned objects for alias '%s'.",
                storage_alias,
                exc_info=True,
            )

        # Stream the FileUploads for this storage alias that still have data in the
        #  inbox bucket ('init', 'inbox', or 'failed_interrogation'). Only their object
        #  IDs are kept, except for ongoing uploads, for which we need the full object
        #  in order to pass to the relevant core method. Goal is less mem usage.
        known_object_ids: set[str] = set()
        ongoing_uploads: list[FileUpload] = []
        async for upload in self._file_upload_dao.find_all(
            filter_={
                "storage_alias": storage_alias,
                "state": {"$in": ["init", "inbox", "failed_interrogation"]},
            }
        ):
            known_object_ids.add(str(upload.object_id))
            if upload.state == "init":
                ongoing_uploads.append(upload)

        # Determine which of the ongoing uploads have been dormant since the cutoff time
        stale_uploads = await self._find_stale_uploads(
            ongoing_uploads=ongoing_uploads, cutoff=cutoff
        )

        # Cancel each of the stale uploads that have FileUpload entries in the DB
        for upload in stale_uploads:
            await self._cancel_stale_file_upload(
                upload=upload, storage_alias=storage_alias
            )

        # Orphaned S3 uploads have no FileUpload with data in the inbox bucket. Not
        #  just 'init' FileUploads count, because an upload that completes after S3 was
        #  listed is already 'inbox' here.
        orphaned_s3_uploads = {
            s3_upload_id: object_id
            for s3_upload_id, object_id in active_s3_uploads.items()
            if object_id not in known_object_ids
        }

        orphaned_object_ids = (
            object_ids_in_bucket - known_object_ids
            if object_ids_in_bucket is not None
            else set()
        )

        if not self._safeguards_allow_orphan_removal(
            storage_alias=storage_alias,
            orphaned_s3_upload_count=len(orphaned_s3_uploads),
            orphaned_object_count=len(orphaned_object_ids),
            objects_listed=object_ids_in_bucket is not None,
            db_is_empty=db_is_empty,
            ignore_safeguards=ignore_safeguards,
        ):
            return

        await self._abort_orphaned_s3_uploads(
            storage_alias=storage_alias, orphaned_s3_uploads=orphaned_s3_uploads
        )

        if object_ids_in_bucket is None:
            return
        try:
            await self._s3_client.delete_orphaned_objects(
                storage_alias=storage_alias,
                object_ids=orphaned_object_ids,
                cutoff=orphaned_object_cutoff,
            )
        except Exception:
            # Treat all unhandled exceptions as potentially transient here and just log
            log.warning(
                "Could not clean up orphaned objects for alias '%s'.",
                storage_alias,
                exc_info=True,
            )

    async def _find_stale_uploads(
        self,
        *,
        ongoing_uploads: list[FileUpload],
        cutoff: UTCDatetime,
    ) -> list[FileUpload]:
        """Return uploads from ongoing_uploads whose last activity is older than cutoff.

        Falls back to the upload's `initiated` timestamp when no activity entry exists.
        """
        stale_uploads: list[FileUpload] = []
        filter_ = {"file_id": {"$in": [file.id for file in ongoing_uploads]}}
        activities = {
            activity.file_id: activity.last_activity
            async for activity in self._upload_activity_dao.find_all(filter_=filter_)
        }

        for upload in ongoing_uploads:
            try:
                if activities[upload.id] <= cutoff:
                    stale_uploads.append(upload)
            except KeyError:
                log.debug(
                    "FileUpload %s did not have a matching upload activity entry, so"
                    + " the initiated date of %s was referenced instead.",
                    upload.id,
                    upload.initiated.isoformat(),
                    extra={"cutoff": cutoff},
                )
                if upload.initiated <= cutoff:
                    stale_uploads.append(upload)
        return stale_uploads

    def _safeguards_allow_orphan_removal(  # noqa: PLR0913
        self,
        *,
        storage_alias: str,
        orphaned_s3_upload_count: int,
        orphaned_object_count: int,
        objects_listed: bool,
        db_is_empty: bool,
        ignore_safeguards: bool,
    ) -> bool:
        """Return whether orphans may be removed for the alias, and log why not.

        An empty FileUpload collection, or more orphaned objects than
        `config.max_orphaned_objects`, suggests the database does not belong to the
        bucket. If the objects could not be listed, their count is unknown. Each of
        these blocks removal unless `ignore_safeguards` is True.
        """
        max_objects = self._config.max_orphaned_objects
        if db_is_empty and (orphaned_s3_upload_count or orphaned_object_count):
            violation = "the FileUpload collection is empty"
        elif not objects_listed and orphaned_s3_upload_count:
            violation = "the objects in the bucket could not be listed"
        elif orphaned_object_count > max_objects:
            violation = (
                f"{orphaned_object_count} orphaned objects exceed the limit of"
                + f" {max_objects}"
            )
        else:
            return True

        if ignore_safeguards:
            log.warning(
                "Ignoring cleanup safeguards for alias '%s': %s.",
                storage_alias,
                violation,
            )
            return True

        log.error(
            "Left %i orphaned multipart upload(s) and %i orphaned object(s) for alias"
            + " '%s' untouched because %s. Verify that they are really orphaned, then"
            + " run `ucs cleanup --no-run-forever --ignore-safeguards` to remove them.",
            orphaned_s3_upload_count,
            orphaned_object_count,
            storage_alias,
            violation,
        )
        return False

    async def _cancel_stale_file_upload(
        self, *, upload: FileUpload, storage_alias: str
    ) -> None:
        """Abort the S3 multipart upload and mark the FileUpload as 'cancelled'.

        S3 errors are logged instead of raised so cleanup can continue with the
        remaining stale uploads. Anything left behind is picked up by the next round.
        """
        try:
            await self._remove_incomplete_file_upload(file_upload=upload)
        except Exception:
            log.warning(
                "Failed to abort S3 upload for stale file %s in alias '%s'.",
                upload.id,
                storage_alias,
                exc_info=True,
            )

        # Update FileUpload as cancelled regardless of whether S3 upload was aborted -
        #  the next round of cleanup will catch it
        upload.state = "cancelled"
        upload.state_updated = now_utc_ms_prec()
        await self._file_upload_dao.update(upload)
        with contextlib.suppress(ResourceNotFoundError):
            await self._upload_activity_dao.delete(upload.id)
        log.info("Cleaned up stale upload %s (alias '%s')", upload.id, storage_alias)

    async def _abort_orphaned_s3_uploads(
        self,
        *,
        storage_alias: str,
        orphaned_s3_uploads: dict[str, str],
    ) -> None:
        """Abort S3 multipart uploads that have no corresponding FileUpload record.

        Errors are logged instead of raised so cleanup can continue with the remaining
        orphaned uploads. Anything left behind is picked up by the next cleanup round.
        """
        for s3_upload_id, object_id in orphaned_s3_uploads.items():
            try:
                await self._s3_client.abort_multipart_upload(
                    storage_alias=storage_alias,
                    object_id=object_id,
                    s3_upload_id=s3_upload_id,
                )
            except Exception:
                log.warning(
                    "Failed to abort orphaned S3 upload %s (object %s) for alias '%s'.",
                    s3_upload_id,
                    object_id,
                    storage_alias,
                    exc_info=True,
                )
