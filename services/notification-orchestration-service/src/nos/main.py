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
"""Top-level functions for the service"""

from hexkit.log import configure_logging
from hexkit.opentelemetry import configure_opentelemetry
from hexkit.providers.mongodb.migrations import MigrationManager, lowest_target_version
from nos.config import Config
from nos.inject import prepare_event_subscriber
from nos.migrations import MIGRATION_MAP

DB_VERSION = 2
MIN_TARGET_DB_VERSION = lowest_target_version(MIGRATION_MAP)


async def consume_events(run_forever: bool = True):
    """Start consuming events with kafka"""
    config = Config()

    configure_logging(config=config)
    configure_opentelemetry(service_name=config.service_name, config=config)

    async with prepare_event_subscriber(config=config) as event_subscriber:
        await event_subscriber.run(forever=run_forever)


async def migrate_db(*, target_version: int = DB_VERSION) -> None:
    """Run database migrations as a one-off command.

    A `target_version` below `DB_VERSION` migrates the database down.
    """
    config = Config()
    configure_logging(config=config)
    async with MigrationManager(
        config=config, target_version=target_version, migration_map=MIGRATION_MAP
    ) as mm:
        await mm.migrate_or_wait()
