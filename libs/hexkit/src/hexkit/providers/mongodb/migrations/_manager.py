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
"""Tools to run database migrations in services"""

import logging
from asyncio import sleep
from collections.abc import Mapping
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from time import perf_counter, time
from typing import Literal

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from hexkit.providers.mongodb.provider import ConfiguredMongoClient

from ._utils import (
    DbVersionRecord,
    MigrationConfig,
    MigrationDefinition,
    Reversible,
    _fetch_version_docs,
    _get_db_version_from_records,
)

log = logging.getLogger(__name__)

MigrationCls = type[MigrationDefinition]
MigrationMap = Mapping[int, MigrationCls]

# The flag that a downgrade sets lives in a collection of its own, named after the
# version collection. Older hexkit versions read every document in the version
# collection except the lock as a version record, so a flag there would break them.
DOWNGRADE_COLLECTION_SUFFIX = "Downgrade"
DOWNGRADE_FLAG_ID = "downgrade"


def now_as_utc() -> datetime:
    """Return the current timestamp with UTC timezone"""
    return datetime.now().astimezone(tz=UTC)


def duration_in_ms(duration: float) -> int:
    """Returns the duration (seconds) expressed as milliseconds"""
    return int(duration * 1000)


def lowest_target_version(migration_map: MigrationMap) -> int:
    """Get the lowest database version that the migrations in the map can go down to.

    A migration that doesn't subclass `Reversible` can't be unapplied, so the database
    can't go below its version. If every migration is reversible, the database can go
    down to version 1.

    The map must have a migration for every version from 2 up to its highest. A missing
    version isn't counted, so the result can be too low: a target below the missing
    version would be allowed, and the manager would then refuse it with
    `NotImplementedError`.
    """
    return max(
        (
            version
            for version, migration_cls in migration_map.items()
            if not issubclass(migration_cls, Reversible)
        ),
        default=1,
    )


class MigrationStepError(RuntimeError):
    """Raised when a specific migration step fails, e.g. migrating from v4 to v5"""

    def __init__(self, *, migration_class: MigrationCls, backward: bool):
        apply = "unapply" if backward else "apply"
        version = migration_class.version
        name = migration_class.__name__
        msg = f"Unable to {apply} DB version {version} ({name})"
        super().__init__(msg)


class DbLockError(RuntimeError):
    """Raised when the DB lock can't be released or acquired due to an error."""

    def __init__(self, *, op: Literal["acquire", "release"], coll_name: str):
        msg = f"Failed to {op} the lock in collection {coll_name} due to an error."
        super().__init__(msg)


class DbVersioningInitError(RuntimeError):
    """Raised when DB versioning initialization fails due to an error."""

    def __init__(self):
        msg = "DB versioning initialization failed, likely due to a database error."
        super().__init__(msg)


class MigrationTimeoutError(RuntimeError):
    """Raised when running migrations exceed the configured `migration_max_wait_sec`."""

    def __init__(self, *, limit: int):
        msg = f"Timeout occurred - migration duration exceeded {limit} seconds."
        super().__init__(msg)


class DbDowngradedError(RuntimeError):
    """Raised when a release would migrate up a database that was downgraded."""

    def __init__(
        self,
        *,
        downgrade_version: int,
        set_at: datetime,
        db_version: int,
        target_version: int,
        coll_name: str,
    ):
        started = set_at.isoformat(timespec="seconds")
        if db_version == downgrade_version:
            msg = (
                f"The database was downgraded to version {downgrade_version} at"
                + f" {started}, so it won't be migrated to version {target_version}."
                + f" Start a release with database version {downgrade_version} to"
                + " clear the downgrade flag, or delete the flag from the collection"
                + f" {coll_name}."
            )
        else:
            # The downgrade failed partway, so the release at its target can't start
            msg = (
                f"A downgrade to version {downgrade_version} was started at {started},"
                + f" but the database is at version {db_version}, so it won't be"
                + f" migrated to version {target_version}. Rerun the downgrade, or"
                + f" delete the flag from the collection {coll_name}."
            )
        super().__init__(msg)
        self.downgrade_version = downgrade_version
        self.db_version = db_version
        self.target_version = target_version


class MigrationManager:
    """Top-level logic for ensuring the database is updated before running the service.

    The `migrate_or_wait` method must be called before any instance of the service
    begins its main execution loop.

    Version 1 is reserved for the framework as a way to mark when versioning was added.

    Example usage:
    ```
    from my_service.config import Config  # inherits from MongoDbConfig
    from hexkit.providers.mongodb.migrations import MigrationManager
    from my_service.migrations import V2Migration, V3Migration

    DB_VERSION = 2  # the current expected DB version
    MY_MIGRATION_MAP = {2: V2Migration, 3: V3Migration} # etc.

    def migrate_my_service():
        # Called before starting my_service
        config = Config()

        async with MigrationManager(config, DB_VERSION, MY_MIGRATION_MAP) as mm:
            await mm.migrate_or_wait()
    ```
    """

    client: AsyncMongoClient
    db: AsyncDatabase

    def __init__(
        self,
        config: MigrationConfig,
        target_version: int,
        migration_map: MigrationMap,
    ):
        """Instantiate the MigrationManager.

        Args
        - `config`: Config containing db connection str and lock/db versioning collections
        - `target_version`: Which version the db needs to be at for this version of the service
        - `migration_map`: A dict with the MigrationDefinition class for each db version
        """
        if target_version < 1:
            raise ValueError("Expected database version must be 1 or greater")

        self.config = config
        self.target_ver = target_version
        self.migration_map = migration_map
        self._lock_acquired = False
        self._entered = False
        self._backward: bool = False

    async def __aenter__(self):
        """Set up database client and database reference"""
        self.client = ConfiguredMongoClient.get_client(
            config=self.config, client_cls=AsyncMongoClient
        )
        self.db = self.client[self.config.db_name]
        self._entered = True
        return self

    async def __aexit__(self, exc_type_, exc_value, exc_tb):
        """Release DB lock and close/remove database client"""
        await self._release_db_lock()
        await self.client.close()

    async def _get_version_docs(self) -> list[DbVersionRecord]:
        """Gets the DB version information from the database."""
        collection = self.db[self.config.db_version_collection]
        return await _fetch_version_docs(collection)

    @asynccontextmanager
    async def _lock_db(self):
        await self._acquire_db_lock()
        try:
            yield
        finally:
            await self._release_db_lock()

    async def _acquire_db_lock(self) -> None:
        """Try to acquire the lock on the DB and return the result.

        Logs and raises any error that occurs while updating the lock document.
        """
        if self._lock_acquired:
            log.debug("Database lock already acquired")
            return
        coll_name = self.config.db_version_collection
        try:
            version_coll = self.db[coll_name]
            with suppress(DuplicateKeyError):
                await version_coll.insert_one(
                    {
                        "_id": 0,
                        "lock_acquired": True,
                        "acquired_at": now_as_utc(),
                    }
                )
                self._lock_acquired = True
                log.info("Database lock acquired")
        except BaseException as exc:
            error = DbLockError(op="acquire", coll_name=coll_name)
            log.error(error)
            raise error from exc

        if not self._lock_acquired:
            log.debug("Did not acquire DB lock in collection %s", coll_name)

    async def _release_db_lock(self) -> None:
        """Release the DB lock by deleting the lock document.

        Logs and re-raises any errors that occur during the update.
        """
        if not self._lock_acquired:
            log.debug("Database lock already released")
            return
        coll_name = self.config.db_version_collection
        try:
            version_coll = self.db[coll_name]
            await version_coll.find_one_and_delete({"lock_acquired": True})
            self._lock_acquired = False
        except BaseException as exc:
            error = DbLockError(op="release", coll_name=coll_name)
            log.critical(error)
            raise error from exc
        log.info("Database lock released")

    async def _record_migration(self, *, version: int, total_duration_ms: int):
        """Insert a DbVersionRecord with processing information"""
        record = DbVersionRecord(
            version=version,
            completed=now_as_utc(),
            backward=self._backward,
            total_duration_ms=total_duration_ms,
        )
        version_collection = self.db[self.config.db_version_collection]
        await version_collection.insert_one(record)

    @property
    def _downgrade_coll_name(self) -> str:
        return f"{self.config.db_version_collection}{DOWNGRADE_COLLECTION_SUFFIX}"

    async def _set_downgrade_flag(self) -> None:
        """Flag that the DB has been downgraded to the target version.

        This blocks a newer release from migrating the DB back up until a release at
        the target version clears the flag.
        """
        flag = {"version": self.target_ver, "set_at": now_as_utc()}
        await self.db[self._downgrade_coll_name].replace_one(
            {"_id": DOWNGRADE_FLAG_ID}, flag, upsert=True
        )
        log.info("Downgrade flag set for DB version %i", self.target_ver)

    async def _check_downgrade_flag(self, *, db_version: int) -> None:
        """Raise `DbDowngradedError` if the downgrade flag is set."""
        flag = await self.db[self._downgrade_coll_name].find_one(
            {"_id": DOWNGRADE_FLAG_ID}
        )
        if flag is None:
            return
        error = DbDowngradedError(
            downgrade_version=flag["version"],
            set_at=flag["set_at"],
            db_version=db_version,
            target_version=self.target_ver,
            coll_name=self._downgrade_coll_name,
        )
        log.error(error)
        raise error

    async def _clear_downgrade_flag(self) -> None:
        """Clear the downgrade flag if this is the release the DB was downgraded for.

        That release targets the flag's version and has no migration above it. A newer
        release that ran the downgrade has those migrations, so running the downgrade
        again doesn't clear the flag.
        """
        if max(self.migration_map, default=1) > self.target_ver:
            return
        result = await self.db[self._downgrade_coll_name].delete_one(
            {"_id": DOWNGRADE_FLAG_ID, "version": self.target_ver}
        )
        if result.deleted_count:
            log.info("Downgrade flag cleared for DB version %i", self.target_ver)

    async def _initialize_versioning(self) -> bool:
        """Create and acquire the DB lock, then add the versioning collection.

        Returns `True` if versioning is set up once the lock is held, whether by this
        instance or another one, and `False` if the lock could not be acquired.
        """
        init_start = time()
        async with self._lock_db():
            if not self._lock_acquired:
                return False
            # Another instance may have initialized versioning since the caller read
            # the records, so only an empty collection is initialized here
            if not await self._get_version_docs():
                await self._record_migration(
                    version=1,
                    total_duration_ms=duration_in_ms(time() - init_start),
                )
        return True

    def _get_version_sequence(self, *, current_ver: int) -> list[int]:
        """Return an ordered list of the version migrations to apply/unapply"""
        # In forward case, we don't need to apply current ver
        # in backward case, we don't want to unapply the target ver
        step_range = (
            range(current_ver, self.target_ver, -1)
            if self._backward
            else range(current_ver + 1, self.target_ver + 1)
        )
        return list(step_range)

    def _fetch_migration_cls(self, version: int) -> MigrationCls:
        """Return the stored migration for the specified version.

        Raise an error if the class doesn't exist or doesn't implement unapply when needed.
        """
        try:
            migration_cls = self.migration_map[version]
            if self._backward and not issubclass(migration_cls, Reversible):
                raise RuntimeError(
                    f"Planning to unapply migration v{version}, but"
                    + f" it doesn't subclass `{Reversible.__name__}`!"
                )
            return migration_cls
        except KeyError as err:
            migration_type = "backward" if self._backward else "forward"
            raise NotImplementedError(
                f"No {migration_type} migration implemented for version {version}"
            ) from err

    async def _perform_migrations(self, *, current_ver: int):
        """Migrate forward or backward to reach target DB version.

        Each migration is recorded as soon as it finishes, so a run that fails partway
        leaves the recorded version at the last migration that finished.

        Raises `MigrationStepError` if unsuccessful.
        """
        ver_sequence = self._get_version_sequence(current_ver=current_ver)
        migrations = [self._fetch_migration_cls(ver) for ver in ver_sequence]

        # Flag a downgrade before the first step, so a run that fails partway is
        # flagged too. A step that can't be unapplied has raised by now.
        if self._backward:
            await self._set_downgrade_flag()

        # Execute, time & record each migration in order to get to the target DB version
        for migration_cls in migrations:
            # Determine if this is the last migration to apply/unapply
            is_final_migration = migration_cls.version == ver_sequence[-1]
            start = time()
            await self._run_migration(
                migration_cls, is_final_migration=is_final_migration
            )

            # Unapplying V<n> leaves the DB at version n - 1
            reached_version = (
                migration_cls.version - 1 if self._backward else migration_cls.version
            )
            await self._record_migration(
                version=reached_version,
                total_duration_ms=duration_in_ms(time() - start),
            )

    async def _run_migration(
        self, migration_cls: MigrationCls, *, is_final_migration: bool
    ) -> None:
        """Instantiate and apply/unapply a single migration.

        Raises `MigrationStepError` if the migration fails.
        """
        try:
            # instantiate MigrationDefinition
            migration = migration_cls(
                db=self.db,
                unapplying=self._backward,
                is_final_migration=is_final_migration,
            )

            # Call apply/unapply based on migration type
            await migration.unapply() if self._backward else await migration.apply()
        except BaseException as exc:
            error = MigrationStepError(
                migration_class=migration_cls,
                backward=self._backward,
            )
            log.critical(error, exc_info=True)
            raise error from exc

    async def _migrate_db(self) -> bool:
        """Ensure the database is up to date before running the actual app.

        If the database is already up to date, no changes are made. If the database is
        out of date, migration code is executed to make the database current.

        Returns True if migrations are finished or up-to-date and False otherwise.
        """
        version_docs = await self._get_version_docs()
        version = _get_db_version_from_records(version_docs)

        if version == 0:
            try:
                init_complete = await self._initialize_versioning()
            except BaseException as exc:
                error = DbVersioningInitError()
                log.critical(error, exc_info=True)
                raise error from exc
            if not init_complete:
                return False
            # The records are past version 1 if another instance initialized first
            version = _get_db_version_from_records(await self._get_version_docs())

        if version == self.target_ver:
            # DB is up to date, run service. If it was downgraded to this version, this
            # is the release it was downgraded for, so the flag has done its job.
            await self._clear_downgrade_flag()
            return True

        # DB version is not what it should be: acquire lock and migrate
        async with self._lock_db():
            if not self._lock_acquired:
                return False

            # Another instance may have migrated since the records were read above
            version = _get_db_version_from_records(await self._get_version_docs())
            if version == self.target_ver:
                await self._clear_downgrade_flag()
                return True

            if version > self.target_ver:
                self._backward = True
            else:
                # A downgraded DB is not migrated back up while the flag is set
                await self._check_downgrade_flag(db_version=version)

            await self._perform_migrations(current_ver=version)
        return True

    async def migrate_or_wait(self):
        """Try to migrate the database or wait until migrations are completed."""
        if not self._entered:
            raise RuntimeError("MigrationManager must be used as a context manager")

        # need to implement some kind of total time limit, warning logging, etc. later
        start_time = perf_counter()
        limit = self.config.migration_max_wait_sec
        while not await self._migrate_db():
            elapsed = perf_counter() - start_time
            if limit and elapsed > limit:
                raise MigrationTimeoutError(limit=limit)
            await sleep(self.config.migration_wait_sec)
