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

"""MongoDB adapter for aggregating FileUploadBox statistics."""

import contextlib
from collections.abc import Collection
from datetime import timedelta
from uuid import uuid4

from pydantic import UUID4
from pymongo import AsyncMongoClient, ReturnDocument, UpdateOne

from ghga_event_schemas.pydantic_ import FileUploadState
from hexkit.correlation import CorrelationIdContextError, get_correlation_id
from hexkit.utils import now_utc_ms_prec
from ucs.constants import COUNTED_UPLOAD_STATES
from ucs.ports.outbound.dao import (
    BoxStatsAggregatorPort,
    BoxStatsClaim,
    BoxStatsQueuePort,
)


class MongoDbBoxStatsAggregator(BoxStatsAggregatorPort):
    """Computes box stats with a server-side MongoDB aggregation.

    This bypasses the hexkit DAO deliberately: the DAO would deserialize each matching
    FileUpload document (including its large per-part checksum lists) into a Pydantic
    model just to read `decrypted_size`. The aggregation instead sums the values inside
    MongoDB and returns only the resulting numbers.
    """

    def __init__(self, *, client: AsyncMongoClient, db_name: str, collection_name: str):
        self._collection = client[db_name][collection_name]

    async def compute_box_stats(self, *, box_id: UUID4) -> tuple[int, int]:
        """Return `(file_count, total_decrypted_size)` for the counted FileUploads in
        the box. Returns `(0, 0)` when the box has no counted files.
        """
        pipeline: list[dict] = [
            {
                "$match": {
                    "box_id": box_id,
                    "state": {"$in": list(COUNTED_UPLOAD_STATES)},
                }
            },
            {
                "$group": {
                    "_id": None,
                    "file_count": {"$sum": 1},
                    "size": {"$sum": "$decrypted_size"},
                }
            },
        ]
        cursor = await self._collection.aggregate(pipeline)
        async for group in cursor:
            return group["file_count"], group["size"]
        return 0, 0

    async def compute_file_state_counts(
        self, *, box_ids: Collection[UUID4]
    ) -> dict[UUID4, dict[FileUploadState, int]]:
        """Return the number of FileUploads per state for each of the given boxes.

        All states are counted, also those not in `COUNTED_UPLOAD_STATES`. Boxes
        without FileUploads and states without FileUploads are absent.
        """
        # Matching on box_id and grouping by box_id and state only lets MongoDB serve
        #  the whole aggregation from the (box_id, state, decrypted_size) index
        pipeline: list[dict] = [
            {"$match": {"box_id": {"$in": list(box_ids)}}},
            {
                "$group": {
                    "_id": {"box_id": "$box_id", "state": "$state"},
                    "count": {"$sum": 1},
                }
            },
        ]
        counts: dict[UUID4, dict[FileUploadState, int]] = {}
        cursor = await self._collection.aggregate(pipeline)
        async for group in cursor:
            key = group["_id"]
            counts.setdefault(key["box_id"], {})[key["state"]] = group["count"]
        return counts


class MongoDbBoxStatsQueue(BoxStatsQueuePort):
    """Keeps one document per queued box: its mark count and who holds its claim.

    This bypasses the hexkit DAO because marking has to be one atomic increment, which
    the DAO does not offer, and claiming has to be one atomic find-and-update.
    """

    def __init__(
        self,
        *,
        client: AsyncMongoClient,
        db_name: str,
        collection_name: str,
        claim_seconds: float,
    ):
        self._collection = client[db_name][collection_name]
        self._claim_duration = timedelta(seconds=claim_seconds)
        self._owner = uuid4()

    @staticmethod
    def _update() -> dict:
        update: dict = {"$inc": {"seq": 1}}
        # The refresh runs under the correlation ID of the request that marked last
        with contextlib.suppress(CorrelationIdContextError):
            update["$set"] = {"correlation_id": get_correlation_id()}
        return update

    async def queue(self, *, box_id: UUID4) -> None:
        """Queue the box for a stats refresh, under the current correlation ID."""
        await self._collection.update_one({"_id": box_id}, self._update(), upsert=True)

    async def queue_all(self, *, box_ids: Collection[UUID4]) -> None:
        """Queue several boxes for a stats refresh."""
        if box_ids:
            await self._collection.bulk_write(
                [
                    UpdateOne({"_id": box_id}, self._update(), upsert=True)
                    for box_id in box_ids
                ],
                ordered=False,
            )

    async def claim(self) -> BoxStatsClaim | None:
        """Claim a queued box that no other worker holds."""
        now = now_utc_ms_prec()
        document = await self._collection.find_one_and_update(
            # A box that was never claimed has no `claimed_until`, which matches None
            {"$or": [{"claimed_until": None}, {"claimed_until": {"$lte": now}}]},
            {
                "$set": {
                    "claimed_until": now + self._claim_duration,
                    "owner": self._owner,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if document is None:
            return None
        return BoxStatsClaim(
            box_id=document["_id"],
            seq=document["seq"],
            correlation_id=document.get("correlation_id"),
        )

    async def release(self, *, claim: BoxStatsClaim, wait_seconds: float) -> None:
        """Remove a claimed box from the queue, unless it was queued again."""
        deleted = await self._collection.delete_one(
            {"_id": claim.box_id, "seq": claim.seq, "owner": self._owner}
        )
        if deleted.deleted_count:
            return
        # Queued again since the claim. Extend the claim for another refresh
        if not await self._hold(box_id=claim.box_id, seconds=wait_seconds):
            raise self.ClaimLostError(box_id=claim.box_id)

    async def postpone(self, *, box_id: UUID4, seconds: float) -> None:
        """Keep a claimed box queued, extending the claim."""
        await self._hold(box_id=box_id, seconds=seconds)

    async def _hold(self, *, box_id: UUID4, seconds: float) -> bool:
        """Postpone the box if this worker still holds it; return whether it does."""
        result = await self._collection.update_one(
            {"_id": box_id, "owner": self._owner},
            {"$set": {"claimed_until": now_utc_ms_prec() + timedelta(seconds=seconds)}},
        )
        return bool(result.matched_count)
