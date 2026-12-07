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
async def file_secret_counter(
    *, config: MongoDbConfig
) -> AsyncGenerator[Callable[[], Awaitable[list[GaugeReading]]]]:
    """Yield a function that counts the FileUploads holding a secret ID, per storage
    alias and state.

    Each counted FileUpload refers to one file encryption secret in the EKSS, so the
    sum is the number of secrets the service thinks exist. Only FileUploads with a
    secret ID are counted, so a series goes absent rather than to 0.
    """
    async with ConfiguredMongoClient(config=config) as client:
        collection = client[config.db_name][FILE_UPLOADS_COLLECTION]

        async def count() -> list[GaugeReading]:
            # A deleted FileUpload keeps only its ID and metadata, so it never matches
            per_state: list[dict] = [
                {"$match": {"secret_id": {"$ne": None}}},
                {
                    "$group": {
                        "_id": {"alias": "$storage_alias", "state": "$state"},
                        "n": {"$sum": 1},
                    }
                },
            ]
            readings = []
            async for group in await collection.aggregate(per_state):
                # The state tells the secrets of archived files from those of files
                # that never reached the archive
                attributes = {
                    "ghga.storage_alias": group["_id"]["alias"],
                    "ghga.file_upload.state": group["_id"]["state"],
                }
                readings.append(GaugeReading(value=group["n"], attributes=attributes))
            return readings

        yield count
