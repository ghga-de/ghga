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

from dlqs.adapters.outbound.dao import DLQ_EVENTS_COLLECTION
from hexkit.providers.mongodb import MongoDbConfig
from hexkit.providers.mongodb.provider import ConfiguredMongoClient


@asynccontextmanager
async def dead_letter_counter(
    *, config: MongoDbConfig
) -> AsyncGenerator[Callable[[], Awaitable[int]]]:
    """Yield a function that counts the events stored in the DLQ.

    The count is all a gauge needs, so it bypasses the DAO and lets MongoDB count,
    without building DTOs or a cursor.
    """
    async with ConfiguredMongoClient(config=config) as client:
        collection = client[config.db_name][DLQ_EVENTS_COLLECTION]

        async def count() -> int:
            return await collection.count_documents({})

        yield count
