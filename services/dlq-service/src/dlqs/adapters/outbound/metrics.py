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
from ghga_service_commons.metrics import GaugeReading
from hexkit.providers.mongodb import MongoDbConfig
from hexkit.providers.mongodb.provider import ConfiguredMongoClient


@asynccontextmanager
async def dead_letter_counter(
    *, config: MongoDbConfig
) -> AsyncGenerator[Callable[[], Awaitable[list[GaugeReading]]]]:
    """Yield a function that counts the stored events per service, topic and type.

    Only stored events are counted, so a series goes absent rather than to 0 once its
    last event is resolved.
    """
    async with ConfiguredMongoClient(config=config) as client:
        collection = client[config.db_name][DLQ_EVENTS_COLLECTION]

        async def count() -> list[GaugeReading]:
            # A DLQ holds the events one service failed to process from one topic;
            # the type tells an alert what kind of event failed
            per_type = [
                {
                    "$group": {
                        "_id": {
                            "service": "$dlq_info.service",
                            "topic": "$topic",
                            "type": "$type_",
                        },
                        "n": {"$sum": 1},
                    }
                }
            ]
            readings = []
            async for group in await collection.aggregate(per_type):
                # The service name is the Kafka consumer group, so service and topic
                # follow OpenTelemetry's messaging conventions, which have no type
                attributes = {
                    "messaging.consumer.group.name": group["_id"]["service"],
                    "messaging.destination.name": group["_id"]["topic"],
                }
                # MongoDB leaves a missing type out of the key
                if event_type := group["_id"].get("type"):
                    attributes["ghga.event.type"] = event_type
                readings.append(GaugeReading(value=group["n"], attributes=attributes))
            return readings

        yield count
