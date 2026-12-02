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

"""Tests for reading the metric values from MongoDB"""

from collections import Counter

import pytest

from dlqs.adapters.outbound.dao import DLQ_EVENTS_COLLECTION
from dlqs.adapters.outbound.metrics import dead_letter_counter
from hexkit.providers.mongodb.provider import dto_to_document
from hexkit.providers.mongodb.testutils import MongoDbFixture
from tests.fixtures import utils
from tests.fixtures.prepop import ReferenceEventsDict

pytestmark = pytest.mark.asyncio()


async def test_count_dead_letters(
    mongodb: MongoDbFixture, prepopped_events: ReferenceEventsDict
):
    """Every stored event is counted once, per service, topic and type."""
    expected = Counter(
        (service, topic, event.type_)
        for service, topics in prepopped_events.items()
        for topic, events in topics.items()
        for event in events
    )
    async with dead_letter_counter(config=mongodb.config) as count:
        readings = await count()
    counted = {
        (
            reading.attributes["messaging.consumer.group.name"],
            reading.attributes["messaging.destination.name"],
            reading.attributes["ghga.event.type"],
        ): reading.value
        for reading in readings
    }
    assert len(readings) == len(expected)
    assert counted == expected


@pytest.mark.parametrize("type_", ["", None])
async def test_count_dead_letters_without_type(
    mongodb: MongoDbFixture, type_: str | None
):
    """An event without a type is reported without the type attribute."""
    event = utils.dlq_to_db(utils.notifications_event(user_no=0))
    document = dto_to_document(event, id_field="dlq_id")
    if type_ is None:
        del document["type_"]
    else:
        document["type_"] = type_
    mongodb.client[mongodb.config.db_name][DLQ_EVENTS_COLLECTION].insert_one(document)

    async with dead_letter_counter(config=mongodb.config) as count:
        (reading,) = await count()
    assert reading.value == 1
    assert "ghga.event.type" not in reading.attributes
    assert reading.attributes["messaging.destination.name"] == event.topic


async def test_count_dead_letters_empty(mongodb: MongoDbFixture):
    """An empty DLQ reports no readings."""
    async with dead_letter_counter(config=mongodb.config) as count:
        assert await count() == []
