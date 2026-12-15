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

"""Describes a class for managing FileUnderInterrogation objects and interpreting
InterrogationReports.
"""

from abc import ABC, abstractmethod

from pydantic import UUID4

from fis.core import models


class InterrogationHandlerPort(ABC):
    """This is the core class that manages `FileUnderInterrogation` and
    `InterrogationReport` objects.
    """

    class FileNotFoundError(RuntimeError):
        """Raised when a file cannot be found in the database"""

        def __init__(self, *, file_id: UUID4):
            msg = f"The file with the ID {file_id} does not exist."
            super().__init__(msg)

    class SecretDepositionError(RuntimeError):
        """Raised when there's a problem depositing a new file encryption secret with
        the EKSS.
        """

        def __init__(self, *, file_id: UUID4, reason: str):
            msg = (
                f"Failed to deposit encryption secret for file with the ID {file_id}."
                + f" Reason: {reason}"
            )
            super().__init__(msg)

    class SecretRejected(SecretDepositionError):
        """Raised when the EKSS rejects the secret, e.g. because it can't decrypt it."""

        def __init__(self, *, file_id: UUID4, cause: str):
            self.cause = cause
            super().__init__(file_id=file_id, reason=f"rejected by the EKSS ({cause})")

    class InterrogationReportConflict(RuntimeError):
        """Raised when a submitted InterrogationReport conflicts with the database state."""

        def __init__(self, *, file_id: UUID4):
            msg = (
                f"File {file_id} has already been interrogated, but the new"
                + " InterrogationReport contradicts what is stored in the database."
            )
            super().__init__(msg)

    class FileClaimError(RuntimeError):
        """Raised when other claims keep winning the race for the next waiting file."""

        def __init__(self, *, storage_alias: str):
            msg = (
                f"Failed to claim a file for storage alias {storage_alias} because"
                + " other claims kept changing the file first."
            )
            super().__init__(msg)

    class FileUpdateError(RuntimeError):
        """Raised when other writes keep changing a file before FIS can update it."""

        def __init__(self, *, file_id: UUID4):
            msg = (
                f"Failed to update file {file_id} because other writes kept changing"
                + " it first."
            )
            super().__init__(msg)

    class RenewalRefusedError(RuntimeError):
        """Raised when the lease of a file can't be renewed, with the reason why."""

        def __init__(self, *, file_id: UUID4, reason: str):
            self.reason = reason
            msg = f"Refused to renew the lease of file {file_id}: {reason}"
            super().__init__(msg)

    @abstractmethod
    async def get_removable_object_ids(
        self, *, storage_alias: str, object_ids: list[UUID4]
    ) -> list[UUID4]:
        """Return the given object IDs that can be removed from the interrogation
        bucket of the Data Hub named by `storage_alias`.

        Object IDs that don't correspond to FileUploads of this Data Hub in the database
        are not considered removable. This prevents timing issues where objects are
        deleted in the gap between when DHFS creates the re-encrypted object and when
        FIS finishes processing the InterrogationReport. It also guards against
        accidental database issues that could cause FIS not to recognize legitimate
        files.

        Raises:
        - RuntimeError if more than one file of the Data Hub has the same object ID.
        """

    @abstractmethod
    async def handle_interrogation_report(
        self, *, storage_alias: str, report: models.InterrogationReportWithSecret
    ):
        """Handle an interrogation report from the Data Hub named by `storage_alias`
        and publish the appropriate event.

        A Data Hub may only report on its own files, so both the file and the report
        must carry its storage alias.

        If the report relays a success, then deposit the secret with EKSS and publish
        an InterrogationSuccess event. Also updates the file in the database with the
        new object ID, bucket ID, and encrypted_size. If the object ledger has no
        record of the object ID yet, as when a DHFS instance drew the ID itself, add
        one first.

        If the report relays a failure, publish an InterrogationFailure event.

        In both cases, set `interrogated=True` and `state_updated` for the
        `FileUnderInterrogation`. On success, set `state="interrogated"`. On failure,
        set `state="failed_interrogation"` and `can_remove=True`.

        Raises:
        - FileNotFoundError if the file doesn't exist, or if the file or the report
          belongs to another storage alias.
        - SecretRejected if the EKSS rejects the secret.
        - SecretDepositionError if there's another problem depositing the secret with EKSS.
        - InterrogationReportConflict if a submitted report contradicts the database.
        """

    @abstractmethod
    async def process_file_upload(self, *, file: models.FileUnderInterrogation) -> None:
        """Process a newly received file upload.

        Make sure we don't already have this file. If we don't, then add it to the DB.
        If we do, see if this information is old or new. If old, ignore it.
        If the received information is newer than what we have, and the state is
        different, *and* the new state represents one of the end states, then update our
        copy.

        We don't track files that are only in the 'init' state, we only track them once
        they reach 'inbox'. The transition from 'inbox' to 'interrogated' or from 'inbox'
        to 'failed_interrogation' is performed by the FIS in
        `.handle_interrogation_report()`. The state 'awaiting_archival' is not of
        interest of the FIS and has no functional difference from 'interrogated' from
        the perspective of the FIS. Therefore, the only states of interest in this
        method are 'cancelled', 'failed', and 'archived'.

        Raises:
        - FileUpdateError if other writes keep changing the file before its missing
          box ID is filled in.
        """

    @abstractmethod
    async def get_files_not_yet_interrogated(
        self, *, storage_alias: str
    ) -> list[models.BaseFileInformation]:
        """Return up to `MAX_FILES_PER_REQUEST` not-yet-interrogated files for a Data
        Hub, highest priority first.
        """

    @abstractmethod
    async def claim_file(
        self, *, storage_alias: str, claimant_id: UUID4
    ) -> models.ClaimedFile | None:
        """Lease the next waiting file of a Data Hub to the caller, with a new object
        ID to write the re-encrypted file under.

        The object ID goes into the object ledger before the lease is written, so FIS
        has a record of every object a DHFS instance may write.

        Files are claimed in this order:
        1. By box priority. All files of the top box go first, then the next box's,
           and so on.
        2. Within a box, files not yet claimed go first. Then come files whose lease
           ran out, earliest first.

        One of the first few files of the top box is picked at random.
        Returns `None` if no file is waiting.

        Raises:
        - FileClaimError if other claims keep changing the chosen file first.
        """

    @abstractmethod
    async def renew_lease(
        self, *, storage_alias: str, file_id: UUID4, claimant_id: UUID4
    ) -> None:
        """Extend the caller's lease on a file to `lease_duration_seconds` from now.

        This works after the lease has run out too, as long as no other claimant has
        claimed the file since. Only `leased_until` changes.

        Raises:
        - FileNotFoundError if the file doesn't exist or belongs to another storage
          alias.
        - RenewalRefusedError if the caller no longer holds the lease, the file is no
          longer waiting for interrogation, or the claim has reached the hold cap.
        - FileUpdateError if other writes keep changing the file first.
        """

    @abstractmethod
    async def release_file(
        self, *, storage_alias: str, file_id: UUID4, claimant_id: UUID4
    ) -> None:
        """Take a file back from the caller, so it can be claimed again after a backoff.

        The backoff is `claim_backoff_base_seconds` after the first claim, doubles with
        each further claim, and stops at `claim_backoff_cap_seconds`. `leased_by` and
        `claimed_at` are cleared, so a late renewal can't turn the backoff back into a
        lease.

        A release from a caller that no longer holds the lease is a no-op. It logs
        a warning unless the file was already released, most often by a retry of the
        same release.

        Raises:
        - FileNotFoundError if the file doesn't exist or belongs to another storage
          alias.
        - FileUpdateError if other writes keep changing the file first.
        """

    @abstractmethod
    async def delete_file(self, *, file_id: UUID4) -> None:
        """Delete a file and its interrogation report (if any) from the database.

        This removes the entries from the database as a result of an upstream
        deletion in UCS. The usual cause for this is the replacement of a failed or
        cancelled FileUpload with a new instance for the same file alias.

        If no matching entry is found, it is assumed that the entry was already deleted.
        """

    @abstractmethod
    async def store_upload_box_priority(
        self, *, priority: models.UploadBoxPriority
    ) -> None:
        """Store the upload box priority list.

        Ignore the list if its version is not higher than the stored one's.
        """

    @abstractmethod
    async def clear_upload_box_priority(self, *, priority_id: str) -> None:
        """Empty the stored upload box priority list, keeping its version.

        Keeping the version stops a replayed older event from restoring the list.
        If no list is stored, do nothing.
        """
