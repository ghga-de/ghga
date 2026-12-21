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

"""In this module object construction and dependency injection is carried out."""

from ghga_service_commons.api import run_server
from hexkit.log import configure_logging
from hexkit.opentelemetry import configure_opentelemetry
from hexkit.providers.mongodb.migrations import MigrationManager, lowest_target_version
from pcs.config import Config
from pcs.inject import get_persistent_publisher, prepare_rest_app
from pcs.migrations import MIGRATION_MAP

DB_VERSION = 2
MIN_TARGET_DB_VERSION = lowest_target_version(MIGRATION_MAP)


# `configure_opentelemetry()` sets up autoinstrumentation and needs to be called before
# any FastAPI and pymongo objects are created for those to be instrumented correctly


async def run_rest_app():
    """Run the HTTP REST API."""
    config = Config()
    configure_logging(config=config)
    configure_opentelemetry(service_name=config.service_name, config=config)

    async with prepare_rest_app(config=config) as app:
        await run_server(app=app, config=config)


async def publish_events(*, all: bool = False):
    """Publish pending events. Set `--all` to (re)publish all events regardless of status."""
    config = Config()
    configure_logging(config=config)
    configure_opentelemetry(service_name=config.service_name, config=config)

    async with get_persistent_publisher(config=config) as persistent_publisher:
        if all:
            await persistent_publisher.republish()
        else:
            await persistent_publisher.publish_pending()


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
