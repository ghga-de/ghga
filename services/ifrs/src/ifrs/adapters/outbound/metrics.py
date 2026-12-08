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
from ifrs.adapters.outbound.dao import FILE_METADATA_COLLECTION


@asynccontextmanager
async def registered_file_counter(
    *, config: MongoDbConfig
) -> AsyncGenerator[Callable[[], Awaitable[list[GaugeReading]]]]:
    """Yield a function that counts the registered files per storage alias and bucket.

    Only registered files are counted, so a bucket without files reports nothing
    rather than 0.
    """
    async with ConfiguredMongoClient(config=config) as client:
        collection = client[config.db_name][FILE_METADATA_COLLECTION]

        async def count() -> list[GaugeReading]:
            per_bucket = [
                {
                    "$group": {
                        "_id": {"alias": "$storage_alias", "bucket": "$bucket_id"},
                        "n": {"$sum": 1},
                    }
                }
            ]
            readings = []
            # The hint makes MongoDB count from the index of get_file_dao, which
            # holds both fields, so it reads no document
            async for group in await collection.aggregate(
                per_bucket, hint={"storage_alias": 1, "bucket_id": 1}
            ):
                # The bucket follows OpenTelemetry's S3 convention, which has no
                # storage alias
                attributes = {
                    "ghga.storage_alias": group["_id"]["alias"],
                    "aws.s3.bucket": group["_id"]["bucket"],
                }
                readings.append(GaugeReading(value=group["n"], attributes=attributes))
            return readings

        yield count
