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

"""Top-level service functions"""

import asyncio
import logging
from uuid import uuid4

from ghga_service_commons.api import run_server
from hexkit.correlation import set_correlation_id
from hexkit.log import configure_logging
from hexkit.opentelemetry import configure_opentelemetry
from ucs.config import Config
from ucs.inject import (
    prepare_core,
    prepare_event_subscriber,
    prepare_outbox_publisher,
    prepare_rest_app,
    run_box_stats_worker,
)

log = logging.getLogger(__name__)


# `configure_opentelemetry()` sets up autoinstrumentation and needs to be called before
# any FastAPI and pymongo objects are created for those to be instrumented correctly


async def run_rest_app() -> None:
    """Run the HTTP REST API."""
    config = Config()
    configure_logging(config=config)
    configure_opentelemetry(service_name=config.service_name, config=config)

    async with (
        prepare_core(config=config) as controller,
        prepare_rest_app(config=config, core_override=controller) as app,
        run_box_stats_worker(controller=controller),
    ):
        await run_server(app=app, config=config)


async def publish_events(*, all: bool = False) -> None:
    """Publish pending events. Set `--all` to (re)publish all events regardless of status."""
    config = Config()
    configure_logging(config=config)
    configure_opentelemetry(service_name=config.service_name, config=config)

    async with prepare_outbox_publisher(config=config) as persistent_publisher:
        file_upload_box_dao = await persistent_publisher.get_file_upload_box_dao()
        file_upload_dao = await persistent_publisher.get_file_upload_dao()
        if all:
            await file_upload_box_dao.republish()
            await file_upload_dao.republish()
        else:
            await file_upload_box_dao.publish_pending()
            await file_upload_dao.publish_pending()


async def consume_events(run_forever: bool = True):
    """Run an event consumer listening to the specified topics."""
    config = Config()
    configure_logging(config=config)
    configure_opentelemetry(service_name=config.service_name, config=config)

    async with (
        prepare_core(config=config) as controller,
        prepare_event_subscriber(
            config=config, core_override=controller
        ) as event_subscriber,
        run_box_stats_worker(controller=controller),
    ):
        await event_subscriber.run(forever=run_forever)


async def perform_cleanup(
    *, run_forever: bool = True, ignore_safeguards: bool = False
) -> None:
    """Run the periodic stale upload cleanup job.

    `ignore_safeguards` is passed through to `cleanup_stale_uploads`.
    """
    config = Config()
    configure_logging(config=config)
    configure_opentelemetry(service_name=config.service_name, config=config)

    async with prepare_core(config=config) as controller, set_correlation_id(uuid4()):
        is_first_run = True
        while run_forever or is_first_run:
            is_first_run = False
            log.info("Running stale upload cleanup job.")
            await controller.cleanup_stale_uploads(ignore_safeguards=ignore_safeguards)
            await controller.mark_all_box_stats()
            log.info("Stale upload cleanup job complete.")
            if run_forever:
                log.info(
                    "Will run cleanup again in %i minutes.",
                    config.cleanup_interval_minutes,
                )
                await asyncio.sleep(config.cleanup_interval_minutes * 60)
