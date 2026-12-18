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

from fis.constants import FILES_COLLECTION
from ghga_service_commons.metrics import GaugeReading
from hexkit.providers.mongodb import MongoDbConfig
from hexkit.providers.mongodb.provider import ConfiguredMongoClient


@asynccontextmanager
async def interrogated_file_counter(
    *, config: MongoDbConfig
) -> AsyncGenerator[Callable[[], Awaitable[list[GaugeReading]]]]:
    """Yield a function that counts the files expected in the interrogation bucket,
    per storage alias.

    A file is expected there once it passed interrogation and until it may be
    removed, i.e. after archival. Only expected files are counted, so a series goes
    absent rather than to 0.
    """
    async with ConfiguredMongoClient(config=config) as client:
        collection = client[config.db_name][FILES_COLLECTION]

        async def count() -> list[GaugeReading]:
            # A failed interrogation also sets `interrogated`, but with `can_remove`
            per_alias: list[dict] = [
                {"$match": {"interrogated": True, "can_remove": False}},
                {"$group": {"_id": "$storage_alias", "n": {"$sum": 1}}},
            ]
            readings = []
            # The hint makes MongoDB count from the index of get_file_dao, which
            # holds all three fields, so it reads no document
            hint = {"interrogated": 1, "can_remove": 1, "storage_alias": 1}
            async for group in await collection.aggregate(per_alias, hint=hint):
                attributes = {"ghga.storage_alias": group["_id"]}
                readings.append(GaugeReading(value=group["n"], attributes=attributes))
            return readings

        yield count
