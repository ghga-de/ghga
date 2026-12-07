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
"""Counts the files registered in permanent storage, for the file count gauge."""

from pymongo import AsyncMongoClient

from ghga_service_commons.metrics import GaugeReading
from ifrs.adapters.outbound.dao import FILE_METADATA_COLLECTION

__all__ = ["count_registered_files"]

# Counted in MongoDB, so only one small document per bucket reaches the service
_COUNT_PER_BUCKET = [
    {
        "$group": {
            "_id": {"storage_alias": "$storage_alias", "bucket_id": "$bucket_id"},
            "count": {"$sum": 1},
        }
    }
]


async def count_registered_files(
    *, client: AsyncMongoClient, db_name: str
) -> list[GaugeReading]:
    """Return the number of registered files per storage alias and bucket.

    A bucket without registered files gets no reading.
    """
    collection = client[db_name][FILE_METADATA_COLLECTION]
    cursor = await collection.aggregate(_COUNT_PER_BUCKET)
    return [
        GaugeReading(value=group["count"], attributes=group["_id"])
        async for group in cursor
    ]
