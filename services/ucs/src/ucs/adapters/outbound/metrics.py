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
"""Read the numbers the service reports as metrics straight from MongoDB."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from ghga_service_commons.metrics import GaugeReading
from hexkit.providers.mongodb import MongoDbConfig
from hexkit.providers.mongodb.provider import ConfiguredMongoClient
from ucs.constants import FILE_UPLOADS_COLLECTION


@asynccontextmanager
async def file_upload_counter(
    *, config: MongoDbConfig
) -> AsyncGenerator[Callable[[], Awaitable[list[GaugeReading]]]]:
    """Yield a function that counts the FileUploads per storage alias and state, and
    by whether they hold a secret ID.

    Only stored FileUploads are counted, so a series goes absent rather than to 0 once
    its last FileUpload moves on.
    """
    async with ConfiguredMongoClient(config=config) as client:
        collection = client[config.db_name][FILE_UPLOADS_COLLECTION]

        async def count() -> list[GaugeReading]:
            # A deleted FileUpload keeps only its ID and metadata in the outbox
            # collection, so it has no state; the secret ID refers to a file
            # encryption secret in the EKSS
            per_state: list[dict] = [
                {"$match": {"state": {"$exists": True}}},
                {
                    "$group": {
                        "_id": {
                            "alias": "$storage_alias",
                            "state": "$state",
                            "has_secret": {"$eq": [{"$type": "$secret_id"}, "string"]},
                        },
                        "n": {"$sum": 1},
                    }
                },
            ]
            readings = []
            async for group in await collection.aggregate(per_state):
                attributes = {
                    "ghga.storage_alias": group["_id"]["alias"],
                    "ghga.file_upload.state": group["_id"]["state"],
                    "ghga.file_upload.has_secret": group["_id"]["has_secret"],
                }
                readings.append(GaugeReading(value=group["n"], attributes=attributes))
            return readings

        yield count
