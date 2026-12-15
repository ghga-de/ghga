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

"""Tests for the V4 migration, which creates the object ledger"""

from typing import Any
from uuid import uuid4

import pytest

from fis.migrations import MIGRATION_MAP
from hexkit.providers.mongodb.migrations import MigrationConfig, MigrationManager
from hexkit.providers.mongodb.testutils import MongoDbFixture
from hexkit.utils import now_utc_ms_prec
from tests_fis.fixtures.config import get_config

pytestmark = pytest.mark.asyncio


async def run_db_migrations(*, config: MigrationConfig, target_version: int):
    """Migrate the test database to `target_version` with the service's map."""
    async with MigrationManager(
        config=config, target_version=target_version, migration_map=MIGRATION_MAP
    ) as mm:
        await mm.migrate_or_wait()


def make_report(*, storage_alias: str, passed: bool) -> dict[str, Any]:
    """Make a stored interrogation report, as FIS writes it at version 3."""
    report: dict[str, Any] = {
        "_id": uuid4(),
        "storage_alias": storage_alias,
        "interrogated_at": now_utc_ms_prec(),
        "passed": passed,
        "bucket_id": None,
        "object_id": None,
        "encrypted_parts_md5": None,
        "encrypted_parts_sha256": None,
        "encrypted_size": None,
        "reason": None,
        "wall_time_seconds": None,
        "stage_seconds": None,
    }
    if passed:
        report["bucket_id"] = "interrogation"
        report["object_id"] = uuid4()
        report["encrypted_parts_md5"] = ["md5"]
        report["encrypted_parts_sha256"] = ["sha256"]
        report["encrypted_size"] = 1234
    else:
        report["reason"] = "Checksum mismatch"
    return report


async def test_v4_migration(mongodb: MongoDbFixture):
    """Test that the V4 migration records the object of every successful report in
    the object ledger, keeps a record that is already there, and that migrating back
    to version 3 is refused.
    """
    config = get_config(sources=[mongodb.config])
    db = mongodb.client[config.db_name]
    reports_collection = db["reports"]
    ledger_collection = db["objectLedger"]

    # Bring the database to version 3, which has no ledger
    await run_db_migrations(config=config, target_version=3)

    # Store two successful reports and a failed one
    passed_reports = [
        make_report(storage_alias="HUB1", passed=True),
        make_report(storage_alias="HUB2", passed=True),
    ]
    failed_report = make_report(storage_alias="HUB1", passed=False)
    reports_collection.insert_many([*passed_reports, failed_report])
    expected_records = [
        {
            "_id": report["object_id"],
            "file_id": report["_id"],
            "storage_alias": report["storage_alias"],
            "file_upload_deleted": False,
        }
        for report in passed_reports
    ]

    # Leave the first record in place, as an interrupted earlier run would
    ledger_collection.insert_one(expected_records[0])

    # Migrate to version 4
    await run_db_migrations(config=config, target_version=4)

    # The ledger holds one record per successful report, and the reports are untouched
    records = ledger_collection.find().to_list()
    assert sorted(records, key=lambda record: record["storage_alias"]) == (
        expected_records
    )
    assert reports_collection.count_documents({}) == 3

    # Migrating back to version 3 is refused
    with pytest.raises(RuntimeError, match="doesn't subclass `Reversible`"):
        await run_db_migrations(config=config, target_version=3)

    # The refusal leaves the ledger as it was
    assert ledger_collection.count_documents({}) == 2
