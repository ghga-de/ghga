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
#
"""Test-suite-wide fixture declaration."""

from uuid import UUID

import pytest_asyncio

from ghga_event_schemas import pydantic_ as event_schemas
from hexkit.protocols.dao import ResourceNotFoundError
from hexkit.providers.akafka.testutils import (  # noqa: F401
    kafka_container_fixture,
    kafka_fixture,
)
from hexkit.providers.mongodb.testutils import (  # noqa: F401
    MongoDbFixture,
    mongodb_container_fixture,
    mongodb_fixture,
)
from nos.adapters.outbound.dao import get_user_dao
from tests.fixtures.joint import (  # noqa: F401
    JointFixture,
    config_overrides_fixture,
    joint_fixture,
)

TEST_USER_ID = UUID("dcc8c67d-78a1-4395-8e84-6e9a57de4a12")
TEST_USER = event_schemas.User(
    user_id=TEST_USER_ID,
    name="test user",
    title=event_schemas.AcademicTitle.DR,
    email="user@test.abc",
)


@pytest_asyncio.fixture(autouse=True)
async def insert_test_data(mongodb: MongoDbFixture):
    """Fixture that inserts TEST_USER into the database and deletes it after the tests
    are done.
    """
    user_dao = await get_user_dao(dao_factory=mongodb.dao_factory)
    await user_dao.insert(TEST_USER)
    yield
    try:
        await user_dao.delete(TEST_USER.user_id)
    except ResourceNotFoundError:
        pass
