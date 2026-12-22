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

"""DAO translators for accessing the database."""

# for convenience: forward errors that may be thrown by DAO instances:
from abc import ABC, abstractmethod
from collections.abc import Collection
from typing import NamedTuple

from pydantic import UUID4

from ghga_event_schemas.pydantic_ import FileUploadState
from hexkit.protocols.dao import Dao, ResourceAlreadyExistsError, ResourceNotFoundError
from hexkit.protocols.daopub import DaoPublisher
from ucs.core import models
from ucs.core.models import FileUploadBox, UploadActivity

__all__ = [
    "BoxStatsAggregatorPort",
    "BoxStatsClaim",
    "BoxStatsQueuePort",
    "FileUploadBoxDao",
    "FileUploadDao",
    "FileUploadListerPort",
    "ResourceAlreadyExistsError",
    "ResourceNotFoundError",
    "UploadActivityDao",
    "UploadDaoPublisherFactoryPort",
]

FileUploadBoxDao = DaoPublisher[FileUploadBox]
FileUploadDao = DaoPublisher[models.FileUpload]
UploadActivityDao = Dao[UploadActivity]


class BoxStatsAggregatorPort(ABC):
    """Port for computing FileUploadBox statistics directly from the datastore.

    Implementations compute the stats server-side to avoid loading and deserializing
    full FileUpload documents.
    """

    @abstractmethod
    async def compute_box_stats(self, *, box_id: UUID4) -> tuple[int, int]:
        """Return a `(file_count, total_decrypted_size)` tuple aggregated over the
        FileUploads in the given box that count toward its stats (i.e. the states in
        `COUNTED_UPLOAD_STATES`).
        """

    @abstractmethod
    async def compute_file_state_counts(
        self, *, box_ids: Collection[UUID4]
    ) -> dict[UUID4, dict[FileUploadState, int]]:
        """Return the number of FileUploads per state for each of the given boxes.

        All states are counted, also those not in `COUNTED_UPLOAD_STATES`. Boxes
        without FileUploads and states without FileUploads are absent.
        """


class BoxStatsClaim(NamedTuple):
    """A box claimed for a stats refresh."""

    box_id: UUID4
    # How often the box was queued, to tell whether it was queued again
    seq: int
    # From the request that queued the box last, if it had one
    correlation_id: UUID4 | None


class BoxStatsQueuePort(ABC):
    """Port for the queue of boxes whose stats need refreshing.

    A request that changes which files a box counts only queues the box, which is one
    atomic write that never conflicts with another. A worker claims a queued box,
    refreshes its stats and releases it. Queuing the box again in the meantime keeps
    it queued, so the refresh that runs last counts every change.
    """

    class ClaimLostError(RuntimeError):
        """Raised when another worker took over a claimed box after its claim ran out."""

        def __init__(self, *, box_id: UUID4):
            super().__init__(f"The claim on the stats of box {box_id} ran out.")

    @abstractmethod
    async def queue(self, *, box_id: UUID4) -> None:
        """Queue the box for a stats refresh, under the current correlation ID."""

    @abstractmethod
    async def claim(self) -> BoxStatsClaim | None:
        """Claim a queued box that no other worker holds, or return None when no box
        is free.

        The claim runs out, so a stalled or crashed worker can't hold a box forever.
        """

    @abstractmethod
    async def release(self, *, claim: BoxStatsClaim, wait_seconds: float) -> None:
        """Remove a claimed box from the queue, unless it was queued again.

        A box queued again since the claim's `seq` stays queued, and the claim is
        extended by `wait_seconds` for another refresh.

        Raises:
            ClaimLostError: when the claim ran out and another worker holds the box.
        """

    @abstractmethod
    async def postpone(self, *, box_id: UUID4, seconds: float) -> None:
        """Keep a claimed box queued, extending the claim."""

    @abstractmethod
    async def queue_all(self, *, box_ids: Collection[UUID4]) -> None:
        """Queue several boxes for a stats refresh."""


class FileUploadListerPort(ABC):
    """Port for listing a box's FileUploads, reading part checksums only when asked."""

    @abstractmethod
    async def list_box_uploads(
        self,
        *,
        box_id: UUID4,
        skip: int,
        limit: int | None,
        sort: list[str],
        with_checksums: bool,
    ) -> tuple[list[models.FileUpload], int]:
        """Return a page of the box's FileUploads, and how many the box holds.

        `sort` lists FileUpload field names, a "-" prefix meaning descending order.
        Without `with_checksums`, the returned `encrypted_parts_md5` and
        `encrypted_parts_sha256` are None.
        """


class UploadDaoPublisherFactoryPort(ABC):
    """Port that provides a factory for file upload-related data access objects.

    These objects will also publish changes according to the outbox pattern.
    """

    @abstractmethod
    async def get_file_upload_box_dao(self) -> DaoPublisher[FileUploadBox]:
        """Construct an outbox DAO for FileUploadBox objects"""

    @abstractmethod
    async def get_file_upload_dao(self) -> DaoPublisher[models.FileUpload]:
        """Construct an outbox DAO for FileUpload objects"""
