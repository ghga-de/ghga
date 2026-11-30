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

import pytest

from dlqs.adapters.outbound.metrics import dead_letter_counter
from hexkit.providers.mongodb.testutils import MongoDbFixture
from tests.fixtures.prepop import ReferenceEventsDict

pytestmark = pytest.mark.asyncio()


async def test_count_dead_letters(
    mongodb: MongoDbFixture, prepopped_events: ReferenceEventsDict
):
    """Every stored event is counted, across services and topics."""
    expected = sum(
        len(events)
        for topics in prepopped_events.values()
        for events in topics.values()
    )
    assert expected > 0
    async with dead_letter_counter(config=mongodb.config) as count:
        assert await count() == expected


async def test_count_dead_letters_empty(mongodb: MongoDbFixture):
    """An empty DLQ counts zero events."""
    async with dead_letter_counter(config=mongodb.config) as count:
        assert await count() == 0
