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

"""Test for the V4 DB migration"""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from ars.migrations import MIGRATION_MAP
from hexkit.providers.mongodb.migrations import (
    MigrationConfig,
    MigrationManager,
    MigrationStepError,
)
from hexkit.providers.mongodb.testutils import MongoDbFixture

pytestmark = pytest.mark.asyncio()


async def run_db_migrations(*, config: MigrationConfig, target_version: int):
    """Migrate the test database to `target_version` with the service's map."""
    async with MigrationManager(
        config=config, target_version=target_version, migration_map=MIGRATION_MAP
    ) as mm:
        await mm.migrate_or_wait()


def make_request(request_text: str) -> dict[str, Any]:
    """Make an access request document as stored at DB version 3."""
    date = datetime(2025, 10, 10, 10, 10, 10, 124000, UTC)
    return {
        "_id": uuid4(),
        "user_id": uuid4(),
        "iva_id": None,
        "dataset_id": "GHGAD12345678901234",
        "email": "test@test.com",
        "request_text": request_text,
        "access_starts": date,
        "access_ends": date,
        "full_user_name": "George McGeorge",
        "request_created": date,
        "status": "pending",
        "status_changed": None,
        "changed_by": None,
        "__metadata__": {
            "correlation_id": uuid4(),
            "published": True,
            "deleted": False,
        },
        "dataset_title": "A dataset",
        "dac_alias": "A DAC",
        "dac_email": "dac@test.com",
        "dataset_description": None,
        "ticket_id": None,
        "internal_note": None,
        "note_to_requester": None,
    }


async def test_v4_migration(mongodb: MongoDbFixture):
    """Test the apply/unapply functions of the V4Migration"""
    migration_config = MigrationConfig(
        mongo_dsn=mongodb.config.mongo_dsn,
        db_name=mongodb.config.db_name,
        db_version_collection="arsDbVersions",
        migration_max_wait_sec=15,
        migration_wait_sec=1,
    )
    db = mongodb.client[mongodb.config.db_name]
    collection = db["accessRequests"]
    collection.delete_many({})

    # Run the earlier migrations first so they don't alter our test data
    await run_db_migrations(config=migration_config, target_version=3)

    requests = [make_request("Access pls"), make_request("")]
    deleted_request = {
        "_id": UUID("c2b02269-4e93-4fb0-ae94-24231198228a"),
        "__metadata__": {
            "correlation_id": UUID("afa2451d-2a58-4c37-af11-9ab9012ba344"),
            "published": True,
            "deleted": True,
        },
    }
    # A request already in the new shape, as a database without a version record has
    already_migrated = make_request("")
    del already_migrated["request_text"]
    already_migrated["note_to_dac"] = "Access pls"
    already_migrated["form"] = {"version": 1}
    collection.insert_many(deepcopy([*requests, deleted_request, already_migrated]))

    expected_migrated = []
    for request in requests:
        migrated = deepcopy(request)
        migrated["note_to_dac"] = migrated.pop("request_text")
        migrated["form"] = None
        expected_migrated.append(migrated)
    expected_migrated.extend([deleted_request, already_migrated])

    await run_db_migrations(config=migration_config, target_version=4)

    def sort_key(doc: dict[str, Any]) -> str:
        return str(doc["_id"])

    migrated_requests = sorted(collection.find({}).to_list(), key=sort_key)
    assert migrated_requests == sorted(expected_migrated, key=sort_key)

    # A request made after the migration may have a form and no note
    new_request = make_request("")
    del new_request["request_text"]
    new_request["note_to_dac"] = None
    new_request["form"] = {"version": 1}
    collection.insert_one(deepcopy(new_request))
    reverted_new_request = deepcopy(new_request)
    del reverted_new_request["note_to_dac"]
    del reverted_new_request["form"]
    reverted_new_request["request_text"] = ""

    await run_db_migrations(config=migration_config, target_version=3)

    reverted_requests = sorted(collection.find({}).to_list(), key=sort_key)
    reverted_already_migrated = deepcopy(already_migrated)
    reverted_already_migrated["request_text"] = reverted_already_migrated.pop(
        "note_to_dac"
    )
    del reverted_already_migrated["form"]
    expected_reverted = [
        *requests,
        deleted_request,
        reverted_already_migrated,
        reverted_new_request,
    ]
    assert reverted_requests == sorted(expected_reverted, key=sort_key)


async def test_v4_migration_rejects_unknown_shape(mongodb: MongoDbFixture):
    """Test that V4 stops at a request with both the old and the new note field."""
    migration_config = MigrationConfig(
        mongo_dsn=mongodb.config.mongo_dsn,
        db_name=mongodb.config.db_name,
        db_version_collection="arsDbVersions",
        migration_max_wait_sec=15,
        migration_wait_sec=1,
    )
    collection = mongodb.client[mongodb.config.db_name]["accessRequests"]
    collection.delete_many({})
    await run_db_migrations(config=migration_config, target_version=3)
    request = make_request("Access pls")
    request["note_to_dac"] = "Access pls"
    collection.insert_one(deepcopy(request))

    with pytest.raises(MigrationStepError):
        await run_db_migrations(config=migration_config, target_version=4)

    assert collection.find().to_list() == [request]
