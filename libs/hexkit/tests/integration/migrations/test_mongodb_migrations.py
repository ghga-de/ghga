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
"""Tests for database migrations"""

import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pymongo
import pytest
from pydantic import BaseModel
from pymongo import IndexModel, MongoClient
from pymongo.collection import Collection

from hexkit.providers.mongodb import MongoDbConfig
from hexkit.providers.mongodb.migrations import (
    DbDowngradedError,
    DbVersionMismatchError,
    MigrationConfig,
    MigrationDefinition,
    MigrationManager,
    MigrationMap,
    MigrationStepError,
    Reversible,
    check_db_version,
)
from hexkit.providers.mongodb.migrations._manager import MigrationTimeoutError
from hexkit.providers.mongodb.provider import ConfiguredMongoClient
from hexkit.providers.mongodb.testutils import (
    MongoDbFixture,
    mongodb_container_fixture,  # noqa: F401
    mongodb_fixture,  # noqa: F401
)

pytestmark = pytest.mark.asyncio()

TEST_COLL_NAME = "testCollection"


class DummyObject(BaseModel):
    """A dummy object that can be used to fill a test DB."""

    title: str
    length: int


async def add_title_prefix(doc):
    """Change function that prefixes title fields with 'Title: '"""
    id_field = "title" if "title" in doc else "_id"
    doc[id_field] = "Title: " + doc[id_field]
    return doc


async def remove_title_prefix(doc):
    """Change function that reverses `add_title_prefix`"""
    id_field = "title" if "title" in doc else "_id"
    doc[id_field] = doc[id_field].removeprefix("Title: ")
    return doc


async def increment_length(doc):
    """Change function that increments the length field"""
    doc["length"] += 1
    return doc


async def decrement_length(doc):
    """Change function that reverses `increment_length`"""
    doc["length"] -= 1
    return doc


async def dummy_change_function(doc):
    """Does nothing"""
    return doc


class V2BasicMigration(MigrationDefinition):
    """Basic migration with minimal functionality and which doesn't copy indexes"""

    version = 2

    async def apply(self):
        """Forward migration function"""
        await self.migrate_docs_in_collection(
            coll_name=TEST_COLL_NAME,
            change_function=add_title_prefix,
            batch_size=10,
        )
        await self.stage_new_collections(TEST_COLL_NAME)
        await self.drop_old_collections(enforce_indexes=False)


class V2TitleMigration(V2BasicMigration, Reversible):
    """Reversible migration that prefixes titles"""

    async def unapply(self):
        """Backward migration function"""
        async with self.auto_finalize(TEST_COLL_NAME):
            await self.migrate_docs_in_collection(
                coll_name=TEST_COLL_NAME, change_function=remove_title_prefix
            )


class V3LengthMigration(MigrationDefinition, Reversible):
    """Reversible migration that increments lengths"""

    version = 3

    async def apply(self):
        """Forward migration function"""
        async with self.auto_finalize(TEST_COLL_NAME):
            await self.migrate_docs_in_collection(
                coll_name=TEST_COLL_NAME, change_function=increment_length
            )

    async def unapply(self):
        """Backward migration function"""
        async with self.auto_finalize(TEST_COLL_NAME):
            await self.migrate_docs_in_collection(
                coll_name=TEST_COLL_NAME, change_function=decrement_length
            )


async def run_db_migrations(
    config: MigrationConfig, target_version: int, migration_map: MigrationMap
):
    """Test function that will run the migrations specified"""
    async with MigrationManager(
        config=config,
        target_version=target_version,
        migration_map=migration_map,
    ) as mm:
        await mm.migrate_or_wait()


def make_migration_config(
    config: MongoDbConfig,
    db_version_collection: str = "versioningTests",
    migration_wait_sec: int = 1,
    migration_max_wait_sec: int = 1,
) -> MigrationConfig:
    """Create an instance of MigrationConfig from kwargs and MongoDbConfig instance"""
    return MigrationConfig(
        mongo_dsn=config.mongo_dsn,
        db_name=config.db_name,
        mongo_timeout=config.mongo_timeout,
        db_version_collection=db_version_collection,
        migration_wait_sec=migration_wait_sec,
        migration_max_wait_sec=migration_max_wait_sec,
    )


def get_version_collection(client: MongoClient, config: MigrationConfig) -> Collection:
    """Get an instance of the db version collection.

    This returns the synchronous pymongo collection because it is accessed
    through the synchronous pymongo client from the fixture.
    """
    return client[config.db_name][config.db_version_collection]


def assert_not_versioned(version_coll):
    """Boilerplate check to ensure the DB doesn't have versioning initialized"""
    versions = version_coll.find().to_list()
    assert not versions


async def test_normal_migration(mongodb: MongoDbFixture):
    """Run a basic migration and check for the results."""
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    db = client[config.db_name]
    collection = db[TEST_COLL_NAME]

    # Create test data
    doc1 = {"_id": "item1", "length": 100}
    doc2 = {"_id": "item2", "length": 101}
    doc3 = {"_id": "item3", "length": 102}

    # Insert test data and then update the test data with anticipated migration changes
    for doc in [doc1, doc2, doc3]:
        collection.insert_one(doc)
        doc["_id"] = f"Title: {doc['_id']}"

    # Run the migration
    migration_map = {2: V2BasicMigration}
    await run_db_migrations(config, 2, migration_map)

    # Verify the changes have been made
    docs = collection.find().sort("length", pymongo.ASCENDING).to_list()
    assert docs == [doc1, doc2, doc3]


async def test_v1_init(mongodb: MongoDbFixture):
    """Test that v1 setup is done right.

    At the start, verify that there is versioning collection (or that it's empty).
    Then run the migrations.
    Then check that the collection has been created and has one entry.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    version_coll = get_version_collection(client, config)
    assert_not_versioned(version_coll)

    # run the migration to set up the versioned DB
    now = datetime.now(tz=UTC)
    await run_db_migrations(config=config, target_version=1, migration_map={})

    # Inspect the results
    versions = version_coll.find().to_list()
    assert len(versions) == 1
    verdoc = versions[0]
    assert verdoc["version"] == 1
    completed = verdoc["completed"].astimezone(UTC)
    assert completed - now < timedelta(seconds=3)
    assert not verdoc["backward"]
    assert isinstance(verdoc["total_duration_ms"], int)


async def test_drop_or_rename_nonexistent_collection(mongodb: MongoDbFixture):
    """Run migrations on a DB with no data in it.

    The migrations should still complete and log the new DB version.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    version_coll = get_version_collection(client, config)
    assert_not_versioned(version_coll)

    migration_map = {2: V2BasicMigration}

    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    versions = version_coll.find().to_list()
    assert len(versions) == 2


@pytest.mark.parametrize(
    "indexes",
    [
        [],
        [IndexModel([("title", pymongo.ASCENDING)], name="byTitle")],
        [
            IndexModel([("title", pymongo.ASCENDING)], name="byTitle"),
            IndexModel([("length", pymongo.DESCENDING)], unique=True, name="length"),
        ],
        [
            IndexModel(
                [("title", pymongo.ASCENDING), ("length", pymongo.DESCENDING)],
                unique=True,
                name="compound",
            ),
        ],
    ],
)
async def test_copy_indexes(mongodb: MongoDbFixture, indexes: list[IndexModel]):
    """Test the copy_indexes function"""
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    version_coll = get_version_collection(client, config)
    assert_not_versioned(version_coll)

    # Insert some test data
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one(DummyObject(title="doc1", length=100).model_dump())
    collection.insert_one(DummyObject(title="doc2", length=200).model_dump())
    collection.insert_one(DummyObject(title="doc3", length=50).model_dump())

    # Create a way to comfortably check created and copied indexes against expected vals
    expected_indexes = []
    for index in indexes:
        doc = index.document
        expected = {}
        expected["name"] = doc["name"]
        expected["key"] = list(doc["key"].items())
        expected["options"] = {k: v for k, v in doc.items() if k not in ["name", "key"]}
        expected_indexes.append(expected)

    # Create an index (or indexes) on the collection
    if indexes:
        collection.create_indexes(indexes)

    # Verify created index info
    index_info = collection.index_information()
    created_indexes = list(index_info.items())[1:]
    assert len(created_indexes) == len(indexes)
    for expected, (created_name, created_index) in zip(
        expected_indexes, created_indexes, strict=True
    ):
        assert created_name == expected["name"]
        assert created_index.pop("key") == expected["key"]
        for expected_option, expected_value in expected["options"].items():
            assert created_index[expected_option] == expected_value

    class V2MigrationWithIndexing(MigrationDefinition):
        """Dummy migration set up to copy indexes"""

        version = 2

        async def apply(self):
            await self.migrate_docs_in_collection(
                coll_name=TEST_COLL_NAME,
                change_function=dummy_change_function,
            )
            await self.stage_new_collections(TEST_COLL_NAME)
            await self.auto_copy_indexes(coll_names=TEST_COLL_NAME)

    migration_map = {2: V2MigrationWithIndexing}
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    # Repeat comparison to confirm the indexes were copied to the new collection
    index_info = collection.index_information()
    copied_indexes = list(index_info.items())[1:]
    assert len(copied_indexes) == len(indexes)
    for expected, (copied_name, copied_index) in zip(
        expected_indexes, copied_indexes, strict=True
    ):
        assert copied_name == expected["name"]
        assert copied_index.pop("key") == expected["key"]
        for expected_option, expected_value in expected["options"].items():
            assert copied_index[expected_option] == expected_value


async def test_migration_without_copied_index(mongodb: MongoDbFixture):
    """Verify that when a custom index DOES exist but we don't copy it, it doesn't
    appear on the new collection.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    version_coll = get_version_collection(client, config)
    assert_not_versioned(version_coll)

    # Insert test data
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one(DummyObject(title="doc1", length=100).model_dump())

    collection.create_index([("title", pymongo.ASCENDING)], name="byTitle")

    # Create the migration class (same as previous test, minus indexing)
    migration_map = {2: V2BasicMigration}
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    index_info = collection.index_information()
    assert "byTitle" not in index_info
    assert len(index_info) == 1  # just the ID index


async def test_stage_unstage(mongodb: MongoDbFixture):
    """Stage and immediately unstage a collection with collection name collisions."""
    config = make_migration_config(mongodb.config)
    async with ConfiguredMongoClient(config=config) as client:
        db = client.get_database(config.db_name)
        coll_name = "coll1"
        collection = db[coll_name]
        # Insert a dummy doc so our migration has something to do
        await collection.insert_one({"field": "test"})

        async def change_function(doc):
            """Dummy change function for running `migration_docs_in_collection`"""
            return doc

        class TestMig(MigrationDefinition):
            version = 2

            async def apply(self):
                await self.migrate_docs_in_collection(
                    coll_name=coll_name,
                    change_function=change_function,
                )
                # Create tmp_v2_old_coll1 for name collision upon staging 'coll1'
                # The correct behavior is to drop the collection upon rename if it exists
                temp_coll = client[config.db_name][f"tmp_v2_old_{coll_name}"]
                await temp_coll.insert_one({"some": "document"})
                await self.stage_collection(coll_name)

                # Create tmp_v2_new_coll1 for name collision upon unstaging 'coll1'
                temp_coll = client[config.db_name][f"tmp_v2_new_{coll_name}"]
                await temp_coll.insert_one({"some": "document"})
                await self.unstage_collection(coll_name)

        migdef = TestMig(db=db, is_final_migration=False, unapplying=False)
        await migdef.apply()


async def test_unapply_not_defined(mongodb: MongoDbFixture):
    """Verify that an error is raised when triggering a backward migration
    on a migration definition that doesn't have `unapply()` defined.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one(DummyObject(title="doc1", length=100).model_dump())

    migration_map = {2: V2BasicMigration}

    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    # Check that we're now set to version 2 in the DB
    version_collection = get_version_collection(client=client, config=config)
    version_docs = version_collection.find().to_list()
    assert len(version_docs) == 2
    assert version_docs[-1]["version"] == 2
    assert not version_docs[-1]["backward"]

    # Now run migrations with v1 as the target, in order to go backward and trigger error
    with pytest.raises(
        RuntimeError,
        match="Planning to unapply migration v2, but it doesn't subclass `Reversible`!",
    ):
        await run_db_migrations(
            config=config, target_version=1, migration_map=migration_map
        )


async def test_successful_unapply(mongodb: MongoDbFixture):
    """Verify that it's possible to unapply/perform reverse migrations"""
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one(DummyObject(title="doc1", length=100).model_dump())

    class V2ReversibleMigration(V2BasicMigration, Reversible):
        """Reversible version of the basic migration class"""

        async def unapply(self):
            async with self.auto_finalize(TEST_COLL_NAME, copy_indexes=False):
                await self.migrate_docs_in_collection(
                    coll_name=TEST_COLL_NAME,
                    change_function=dummy_change_function,
                )

    migration_map = {2: V2ReversibleMigration}

    # Run initial application (init + v2)
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    # Run to unapply
    await run_db_migrations(
        config=config, target_version=1, migration_map=migration_map
    )

    # Verify that a 3rd record is inserted, reflecting the reversion from v2 to v1
    version_collection = get_version_collection(client=client, config=config)
    version_docs = version_collection.find().to_list()
    assert len(version_docs) == 3
    assert version_docs[-1]["version"] == 1
    assert version_docs[-1]["backward"]


async def test_batch_processing(mongodb: MongoDbFixture):
    """Verify that all documents are migrated when the collection is larger than
    the batch size.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]

    # insert a quantity of docs that will require a final insert_many() call.
    #  using 35 because the batch size on our migration is 10 (so 3.5 batches)
    quantity = 35
    for _ in range(quantity):
        collection.insert_one(DummyObject(title="doc1", length=100).model_dump())

    migration_map = {2: V2BasicMigration}

    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )
    new_collection = client[config.db_name][TEST_COLL_NAME]
    assert new_collection.count_documents(filter={}) == quantity


async def test_migration_idempotence(mongodb: MongoDbFixture):
    """Test that nothing changes when running db version check multiple times"""
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one(DummyObject(title="doc1", length=100).model_dump())

    migration_map = {2: V2BasicMigration}

    # Run the migration once
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    # Make sure the change function was applied (title field val now begins w/ "Title: ")
    docs = collection.find().to_list()
    assert len(docs) == 1
    assert docs[0]["title"] == "Title: doc1"

    class CaptureDummy(MigrationDefinition):
        """Class to capture migration calls"""

        version = 2
        apply = AsyncMock()

    dummy_map = {2: CaptureDummy}

    # run the migration again but with a dummy to capture execution
    await run_db_migrations(config=config, target_version=2, migration_map=dummy_map)

    CaptureDummy.apply.assert_not_called()

    # Make sure the change function was now run again (title field unchanged)
    docs = collection.find().to_list()
    assert len(docs) == 1
    assert docs[0]["title"] == "Title: doc1"

    # Check the version records (should only be 2, not 3)
    version_coll = get_version_collection(client, config)
    versions = version_coll.find().sort("completed", 1).to_list()
    assert len(versions) == 2
    assert versions[0]["version"] == 1
    assert versions[1]["version"] == 2


async def test_waiting(mongodb: MongoDbFixture):
    """Test that migrate_or_wait() waits the configured amount of time."""
    config = make_migration_config(mongodb.config)
    assert config.migration_max_wait_sec
    assert 0 < config.migration_max_wait_sec < 5
    async with MigrationManager(
        config=config, target_version=1, migration_map={}
    ) as mm:
        mm._migrate_db = AsyncMock()
        mm._migrate_db.return_value = False  # force it to wait

        start_time = time.perf_counter()
        with pytest.raises(MigrationTimeoutError):
            await mm.migrate_or_wait()
        elapsed = time.perf_counter() - start_time
        assert elapsed > config.migration_max_wait_sec


@pytest.mark.parametrize("copy_indexes", [True, False])
async def test_enforcing_index_copy(mongodb: MongoDbFixture, copy_indexes: bool):
    """Test the behavior of `drop_old_collections()` when `enforce_indexes` is True."""
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one(DummyObject(title="doc1", length=100).model_dump())

    class V2EnforceIndexes(MigrationDefinition):
        """Migration that enforces index copying before dropping collections."""

        version = 2

        async def apply(self):
            """Apply the migration"""
            if copy_indexes:
                await self.auto_copy_indexes(coll_names=TEST_COLL_NAME)
            with pytest.raises(RuntimeError) if not copy_indexes else nullcontext():
                await self.drop_old_collections(enforce_indexes=True)

    migration_map = {2: V2EnforceIndexes}

    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )


@pytest.mark.parametrize("error", [True, False], ids=["WithError", "NoError"])
async def test_auto_finalize(mongodb: MongoDbFixture, error: bool):
    """Ensure that `.auto_finalize()` works as expected.

    Specifically, test that it stages changes and drops temporary collections,
    and that it attempts cleanup when an error occurs.
    """
    coll_names = ["books", "movies"]
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    db = client[config.db_name]

    # Insert some test data into two different collections
    book_collection = db["books"]
    movie_collection = db["movies"]
    book1 = {"_id": "The Handmaid's Tale", "length": 311}
    book2 = {"_id": "The Origins of Totalitarianism", "length": 477}
    book_collection.insert_one(book1)
    book_collection.insert_one(book2)
    movie1 = {"_id": "Don't Look Up", "length": 138}
    movie2 = {"_id": "Idiocracy", "length": 84}
    movie_collection.insert_one(movie1)
    movie_collection.insert_one(movie2)

    class AutoFinalizeTester(MigrationDefinition):
        """A migration class that contains test logic"""

        version = 2

        async def apply(self):
            """Test logic for `.auto_finalize()`"""
            async with self.auto_finalize(coll_names=coll_names, copy_indexes=False):
                # Migrate books collection
                await self.migrate_docs_in_collection(
                    coll_name="books",
                    change_function=add_title_prefix,
                    validation_model=DummyObject,
                    id_field="title",
                    force_validate=True,
                )
                # Migrate movies collection
                await self.migrate_docs_in_collection(
                    coll_name="movies",
                    change_function=add_title_prefix,
                    validation_model=DummyObject,
                    id_field="title",
                    force_validate=True,
                )
                if error:
                    raise RuntimeError("Intentionally crashing migration")

    migration_map = {2: AutoFinalizeTester}

    with pytest.raises(RuntimeError) if error else nullcontext():
        await run_db_migrations(
            config=config, target_version=2, migration_map=migration_map
        )

    # Verify that the tmp collections are gone and the changes are reflected in the
    #  permanent collection
    assert "tmp_v2_new_books" not in db.list_collection_names()
    assert "tmp_v2_new_movies" not in db.list_collection_names()
    assert "tmp_v2_old_books" not in db.list_collection_names()
    assert "tmp_v2_old_movies" not in db.list_collection_names()

    final_books_collection = db["books"]
    final_books = final_books_collection.find().to_list()
    assert len(final_books) == 2
    book_changes_applied = final_books[0]["_id"].startswith("Title: ")
    assert book_changes_applied != error

    final_movies_collection = db["movies"]
    final_movies = final_movies_collection.find().to_list()
    assert len(final_movies) == 2
    movies_changes_applied = final_movies[0]["_id"].startswith("Title: ")
    assert movies_changes_applied != error


async def test_version_in_backwards_migration_error(
    mongodb: MongoDbFixture, caplog: pytest.LogCaptureFixture
):
    """Check the MigrationStepError generated when a backwards migration fails"""
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one(DummyObject(title="doc1", length=100).model_dump())

    class ErrorMigration(V2BasicMigration, Reversible):
        """Reversible version of the basic migration class"""

        async def unapply(self):
            raise RuntimeError("Test")

    migration_map = {2: ErrorMigration}

    # Run initial application (init + v2)
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    # Run to unapply and generate MigrationStepError
    msg = "Unable to unapply DB version 2 (ErrorMigration)"
    with pytest.raises(MigrationStepError) as err:
        await run_db_migrations(
            config=config, target_version=1, migration_map=migration_map
        )
    assert err.value.args[0] == msg

    # The log carries the migration's own exception, not just the step that failed
    [record] = [r for r in caplog.records if r.getMessage() == msg]
    assert record.exc_info and isinstance(record.exc_info[1], RuntimeError)


@pytest.mark.parametrize("stale_versions", [[], [1]], ids=["uninitialized", "v1"])
async def test_stale_version_read(mongodb: MongoDbFixture, stale_versions: list[int]):
    """Check that an instance acting on records read before another instance
    migrated neither records a stale version nor migrates the data again.
    """
    config = make_migration_config(mongodb.config, migration_max_wait_sec=5)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one({"_id": "item1", "length": 100})
    migration_map = {2: V2BasicMigration}
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )
    version_coll = get_version_collection(client, config)
    records = version_coll.find().to_list()
    assert [record["version"] for record in records] == [1, 2]

    # The first read returns what a concurrent instance saw before the migration
    get_version_docs = MigrationManager._get_version_docs
    reads = 0

    async def stale_get_version_docs(self):
        nonlocal reads
        reads += 1
        docs = await get_version_docs(self)
        if reads == 1:
            return [doc for doc in docs if doc["version"] in stale_versions]
        return docs

    sleep = AsyncMock()
    with (
        patch.object(MigrationManager, "_get_version_docs", stale_get_version_docs),
        patch("hexkit.providers.mongodb.migrations._manager.sleep", sleep),
    ):
        await run_db_migrations(
            config=config, target_version=2, migration_map=migration_map
        )

    # The instance finds the migrated records on its first pass, without waiting
    sleep.assert_not_awaited()
    assert version_coll.find().to_list() == records
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 100}]


async def test_check_db_version_up_to_date(mongodb: MongoDbFixture):
    """Ensure check_db_version doesn't raise when the DB is already at the target version."""
    config = make_migration_config(mongodb.config)
    migration_map = {2: V2BasicMigration}
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    await check_db_version(config=config, target_version=2)


async def test_check_db_version_mismatch(mongodb: MongoDbFixture):
    """Ensure that check_db_version raises DbVersionMismatchError when versions differ.

    Covers both an uninitialized DB (no version records at all) and a DB that has
    been migrated but not to the version the caller expects.
    """
    config = make_migration_config(mongodb.config)

    # No migrations have been run yet, so the recorded version is effectively 0
    with pytest.raises(DbVersionMismatchError, match="Run the migrations"):
        await check_db_version(config=config, target_version=2)

    # Run a migration to get the DB to version 2
    migration_map = {2: V2BasicMigration}
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    # Make sure we get an error if DB is behind
    with pytest.raises(DbVersionMismatchError, match="Run the migrations") as error:
        await check_db_version(config=config, target_version=3)
    assert (error.value.db_version, error.value.target_version) == (2, 3)

    # Make sure we also get an error if the DB is ahead
    with pytest.raises(DbVersionMismatchError, match="newer release"):
        await check_db_version(config=config, target_version=1)


async def test_retry_after_failed_run(mongodb: MongoDbFixture):
    """Check that a run of V2 and V3 that fails in V3 records version 2,
    so that the retry only runs V3.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    version_coll = get_version_collection(client, config)
    collection.insert_one({"_id": "item1", "length": 100})

    class V3FailingMigration(V3LengthMigration):
        """V3 migration that fails before changing anything"""

        async def apply(self):
            raise RuntimeError("Intentionally failing V3")

    # Run V2 and V3, with V3 failing
    with pytest.raises(MigrationStepError, match="Unable to apply DB version 3"):
        await run_db_migrations(
            config=config,
            target_version=3,
            migration_map={2: V2TitleMigration, 3: V3FailingMigration},
        )

    # V2's change is kept and recorded, so the DB is at version 2
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 100}]
    await check_db_version(config=config, target_version=2)

    # Retry the run with a working V3
    await run_db_migrations(
        config=config,
        target_version=3,
        migration_map={2: V2TitleMigration, 3: V3LengthMigration},
    )

    # The title prefix isn't doubled, so V2 didn't run again, and V3's change is there
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 101}]
    records = version_coll.find().to_list()
    assert [(record["version"], record["backward"]) for record in records] == [
        (1, False),
        (2, False),
        (3, False),
    ]


async def test_retry_after_failed_backward_run(mongodb: MongoDbFixture):
    """Check that a run from 3 down to 1 that fails in V2 records version 2,
    so that the retry only unapplies V2.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    version_coll = get_version_collection(client, config)
    collection.insert_one({"_id": "item1", "length": 100})
    migration_map: MigrationMap = {2: V2TitleMigration, 3: V3LengthMigration}

    class V2FailingMigration(V2TitleMigration):
        """V2 migration that fails before changing anything"""

        async def unapply(self):
            raise RuntimeError("Intentionally failing V2")

    # Migrate up to version 3
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )

    # Run down to version 1, with V2 failing
    with pytest.raises(MigrationStepError, match="Unable to unapply DB version 2"):
        await run_db_migrations(
            config=config,
            target_version=1,
            migration_map={2: V2FailingMigration, 3: V3LengthMigration},
        )

    # V3's change is undone and recorded, so the DB is at version 2
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 100}]
    await check_db_version(config=config, target_version=2)

    # Retry the run with a working V2
    await run_db_migrations(
        config=config, target_version=1, migration_map=migration_map
    )

    # The length isn't decremented twice, so V3 wasn't unapplied again
    assert collection.find().to_list() == [{"_id": "item1", "length": 100}]

    # Unapplying V3 recorded version 2, and unapplying V2 recorded version 1
    records = version_coll.find().to_list()
    assert [(record["version"], record["backward"]) for record in records] == [
        (1, False),
        (2, False),
        (3, False),
        (2, True),
        (1, True),
    ]


@pytest.mark.parametrize(
    "same_completed", [False, True], ids=["DistinctTimes", "SameTime"]
)
async def test_forward_and_backward_runs(mongodb: MongoDbFixture, same_completed: bool):
    """Apply V2 and V3 in one run, then unapply both in another, and check that each
    migration is recorded and the DB version is right after each run.

    With `same_completed`, all records of a run get the same `completed`, as when
    MongoDB stores the timestamps of a fast run as the same millisecond.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    version_coll = get_version_collection(client, config)
    collection.insert_one({"_id": "item1", "length": 100})
    migration_map: MigrationMap = {2: V2TitleMigration, 3: V3LengthMigration}

    def freeze_clock(timestamp: datetime):
        """Patch the manager's clock to `timestamp` for one run, if requested"""
        if not same_completed:
            return nullcontext()
        return patch(
            "hexkit.providers.mongodb.migrations._manager.now_as_utc",
            return_value=timestamp,
        )

    # Run forward from an unversioned DB to version 3
    with freeze_clock(datetime(2026, 1, 1, tzinfo=UTC)):
        await run_db_migrations(
            config=config, target_version=3, migration_map=migration_map
        )

    # Both migrations are applied and the DB is at version 3
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 101}]
    await check_db_version(config=config, target_version=3)

    # Run backward to version 1, a second later
    with freeze_clock(datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC)):
        await run_db_migrations(
            config=config, target_version=1, migration_map=migration_map
        )

    # Both migrations are unapplied and the DB is at version 1
    assert collection.find().to_list() == [{"_id": "item1", "length": 100}]
    await check_db_version(config=config, target_version=1)

    # Each migration has its own record: unapplying V<n> records version n - 1
    records = version_coll.find().to_list()
    assert [(record["version"], record["backward"]) for record in records] == [
        (1, False),
        (2, False),
        (3, False),
        (2, True),
        (1, True),
    ]


def get_downgrade_flags(client: MongoClient, config: MigrationConfig) -> list[dict]:
    """Get the documents in the downgrade flag collection."""
    collection_name = f"{config.db_version_collection}Downgrade"
    return client[config.db_name][collection_name].find().to_list()


async def test_downgrade_flag_until_old_release_starts(mongodb: MongoDbFixture):
    """Check that a newer release doesn't migrate a downgraded DB back up until the
    release whose DB version matches the downgrade has started.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one({"_id": "item1", "length": 100})
    migration_map: MigrationMap = {2: V2TitleMigration, 3: V3LengthMigration}

    # Migrate up to version 3, then down to 2
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )

    # The downgrade set the flag
    [flag] = get_downgrade_flags(client, config)
    assert flag["version"] == 2

    # The newer release refuses to migrate up, and changes nothing
    with pytest.raises(DbDowngradedError, match="downgraded to version 2") as error:
        await run_db_migrations(
            config=config, target_version=3, migration_map=migration_map
        )
    assert (
        error.value.downgrade_version,
        error.value.db_version,
        error.value.target_version,
    ) == (2, 2, 3)
    assert "Start a release with database version 2" in str(error.value)
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 100}]
    await check_db_version(config=config, target_version=2)

    # Running the downgrade again with the newer release keeps the flag
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )
    assert len(get_downgrade_flags(client, config)) == 1

    # The old release starts, which clears the flag
    await run_db_migrations(
        config=config, target_version=2, migration_map={2: V2TitleMigration}
    )
    assert get_downgrade_flags(client, config) == []

    # The newer release now migrates up
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 101}]
    await check_db_version(config=config, target_version=3)


async def test_old_release_clears_flag_after_stale_read(mongodb: MongoDbFixture):
    """Check that the old release clears the flag when it read the records before
    the downgrade finished, and finds the DB at its version only inside the lock.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one({"_id": "item1", "length": 100})
    migration_map: MigrationMap = {2: V2TitleMigration, 3: V3LengthMigration}

    # Migrate up to version 3, then down to 2, which sets the flag
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )
    await run_db_migrations(
        config=config, target_version=2, migration_map=migration_map
    )
    assert len(get_downgrade_flags(client, config)) == 1

    # The first read returns the records from before the downgrade
    get_version_docs = MigrationManager._get_version_docs
    reads = 0

    async def stale_get_version_docs(self):
        nonlocal reads
        reads += 1
        docs = await get_version_docs(self)
        if reads == 1:
            return [doc for doc in docs if not doc["backward"]]
        return docs

    # The old release starts and reads the stale records
    with patch.object(MigrationManager, "_get_version_docs", stale_get_version_docs):
        await run_db_migrations(
            config=config, target_version=2, migration_map={2: V2TitleMigration}
        )

    # It found version 2 inside the lock and cleared the flag
    assert reads == 2
    assert get_downgrade_flags(client, config) == []


async def test_failed_downgrade_is_flagged_until_retried(mongodb: MongoDbFixture):
    """Check that a downgrade that fails partway still blocks migrating up, and
    that only the release at the target version clears the flag after a retry.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one({"_id": "item1", "length": 100})

    class V2FailingMigration(V2TitleMigration):
        """V2 migration that fails to unapply"""

        async def unapply(self):
            raise RuntimeError("Intentionally failing V2")

    migration_map: MigrationMap = {2: V2FailingMigration, 3: V3LengthMigration}

    # Migrate up to version 3, then down to 1, with V2 failing
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )
    with pytest.raises(MigrationStepError, match="Unable to unapply DB version 2"):
        await run_db_migrations(
            config=config, target_version=1, migration_map=migration_map
        )

    # V3 was unapplied, so the DB is at version 2, and the flag names the target
    await check_db_version(config=config, target_version=2)
    [flag] = get_downgrade_flags(client, config)
    assert flag["version"] == 1

    # The newer release refuses to migrate up, and says to rerun the downgrade
    with pytest.raises(DbDowngradedError, match="downgrade to version 1") as error:
        await run_db_migrations(
            config=config, target_version=3, migration_map=migration_map
        )
    assert "the database is at version 2" in str(error.value)
    assert "Rerun the downgrade" in str(error.value)
    assert "Start a release" not in str(error.value)
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 100}]

    # The release at version 2 starts, which keeps the flag for version 1
    await run_db_migrations(
        config=config, target_version=2, migration_map={2: V2TitleMigration}
    )
    assert len(get_downgrade_flags(client, config)) == 1

    # The downgrade is retried with a working V2 and reaches version 1
    migration_map = {2: V2TitleMigration, 3: V3LengthMigration}
    await run_db_migrations(
        config=config, target_version=1, migration_map=migration_map
    )
    await check_db_version(config=config, target_version=1)
    assert len(get_downgrade_flags(client, config)) == 1

    # The newer release now says to start the release at version 1
    with pytest.raises(DbDowngradedError, match="downgraded to version 1") as error:
        await run_db_migrations(
            config=config, target_version=3, migration_map=migration_map
        )
    assert "Start a release with database version 1" in str(error.value)

    # The release at version 1 starts, which clears the flag
    await run_db_migrations(config=config, target_version=1, migration_map={})
    assert get_downgrade_flags(client, config) == []

    # The newer release now migrates up
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 101}]


async def test_downgrade_failing_in_first_step_is_flagged(mongodb: MongoDbFixture):
    """Check that a downgrade whose first step fails changes nothing but the flag."""
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one({"_id": "item1", "length": 100})

    class V3FailingMigration(V3LengthMigration):
        """V3 migration that fails to unapply"""

        async def unapply(self):
            raise RuntimeError("Intentionally failing V3")

    migration_map: MigrationMap = {2: V2TitleMigration, 3: V3FailingMigration}

    # Migrate up to version 3, then try to go down to 2, with V3 failing
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )
    with pytest.raises(MigrationStepError, match="Unable to unapply DB version 3"):
        await run_db_migrations(
            config=config, target_version=2, migration_map=migration_map
        )

    # Nothing was unapplied, but the flag is set
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 101}]
    await check_db_version(config=config, target_version=3)
    [flag] = get_downgrade_flags(client, config)
    assert flag["version"] == 2

    # The newer release still starts at version 3, and keeps the flag
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )
    assert len(get_downgrade_flags(client, config)) == 1


async def test_irreversible_downgrade_sets_no_flag(mongodb: MongoDbFixture):
    """Check that a downgrade across a migration that can't be unapplied fails before
    any migration runs, and doesn't set the flag.
    """
    config = make_migration_config(mongodb.config)
    client = mongodb.client
    collection = client[config.db_name][TEST_COLL_NAME]
    collection.insert_one({"_id": "item1", "length": 100})

    # V2 can't be unapplied
    migration_map: MigrationMap = {2: V2BasicMigration, 3: V3LengthMigration}

    # Migrate up to version 3, then try to go down to 1
    await run_db_migrations(
        config=config, target_version=3, migration_map=migration_map
    )
    with pytest.raises(RuntimeError, match="doesn't subclass `Reversible`"):
        await run_db_migrations(
            config=config, target_version=1, migration_map=migration_map
        )

    # Not even V3 was unapplied, and there is no flag
    assert collection.find().to_list() == [{"_id": "Title: item1", "length": 101}]
    await check_db_version(config=config, target_version=3)
    assert get_downgrade_flags(client, config) == []
