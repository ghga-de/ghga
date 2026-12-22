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

"""Module hosting the dependency injection container."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext, suppress

from fastapi import FastAPI

from ghga_service_commons.metrics import refresh_gauge
from ghga_service_commons.utils.multinode_storage import S3ObjectStorages
from hexkit.providers.akafka import KafkaEventPublisher, KafkaEventSubscriber
from hexkit.providers.mongodb import ConfiguredMongoClient, MongoDbDaoFactory
from hexkit.providers.mongokafka.provider import MongoKafkaDaoPublisherFactory
from ucs.adapters.inbound.event_sub import EventSubTranslator
from ucs.adapters.inbound.fastapi_ import dummies
from ucs.adapters.inbound.fastapi_.configure import get_configured_app
from ucs.adapters.inbound.fastapi_.http_authorization import (
    JWTAuthContextProviderBundle,
)
from ucs.adapters.outbound.box_stats import (
    MongoDbBoxStatsAggregator,
    MongoDbBoxStatsQueue,
)
from ucs.adapters.outbound.dao import UploadDaoPublisherFactory, get_upload_activity_dao
from ucs.adapters.outbound.file_uploads import MongoDbFileUploadLister
from ucs.adapters.outbound.metrics import file_upload_counter
from ucs.adapters.outbound.s3 import S3Client
from ucs.config import Config
from ucs.constants import (
    BOX_STATS_CLAIM_SECONDS,
    BOX_STATS_POLL_SECONDS,
    BOX_STATS_QUEUE_COLLECTION,
    BOX_STATS_WAIT_SECONDS,
    FILE_UPLOADS_COLLECTION,
)
from ucs.core.controller import UploadController
from ucs.ports.inbound.controller import UploadControllerPort


@asynccontextmanager
async def prepare_outbox_publisher(
    *, config: Config
) -> AsyncGenerator[UploadDaoPublisherFactory]:
    """Prepare an outbox publisher (to be used by main module)"""
    async with MongoKafkaDaoPublisherFactory.construct(
        config=config
    ) as dao_pub_factory:
        yield UploadDaoPublisherFactory(
            config=config, dao_publisher_factory=dao_pub_factory
        )


@asynccontextmanager
async def prepare_core(
    *,
    config: Config,
) -> AsyncGenerator[UploadControllerPort]:
    """Constructs and initializes all core components and their outbound dependencies."""
    object_storages = S3ObjectStorages(config=config)
    s3_client = S3Client(config=config, object_storages=object_storages)

    async with (
        MongoKafkaDaoPublisherFactory.construct(config=config) as dao_pub_factory,
        MongoDbDaoFactory.construct(config=config) as dao_factory,
        ConfiguredMongoClient(config=config) as mongo_client,
    ):
        upload_dao_factory = UploadDaoPublisherFactory(
            config=config, dao_publisher_factory=dao_pub_factory
        )
        file_upload_box_dao = await upload_dao_factory.get_file_upload_box_dao()
        file_upload_dao = await upload_dao_factory.get_file_upload_dao()
        upload_activity_dao = await get_upload_activity_dao(dao_factory=dao_factory)
        box_stats_aggregator = MongoDbBoxStatsAggregator(
            client=mongo_client,
            db_name=config.db_name,
            collection_name=FILE_UPLOADS_COLLECTION,
        )
        box_stats_queue = MongoDbBoxStatsQueue(
            client=mongo_client,
            db_name=config.db_name,
            collection_name=BOX_STATS_QUEUE_COLLECTION,
            claim_seconds=BOX_STATS_CLAIM_SECONDS,
        )
        file_upload_lister = MongoDbFileUploadLister(
            client=mongo_client,
            db_name=config.db_name,
            collection_name=FILE_UPLOADS_COLLECTION,
        )

        controller = UploadController(
            config=config,
            file_upload_box_dao=file_upload_box_dao,
            file_upload_dao=file_upload_dao,
            upload_activity_dao=upload_activity_dao,
            box_stats_aggregator=box_stats_aggregator,
            box_stats_queue=box_stats_queue,
            file_upload_lister=file_upload_lister,
            s3_client=s3_client,
        )
        yield controller


@asynccontextmanager
async def run_box_stats_worker(
    *, controller: UploadControllerPort
) -> AsyncGenerator[None]:
    """Refresh queued box stats in the background."""
    worker = asyncio.create_task(
        controller.run_box_stats_worker(
            poll_timeout_seconds=BOX_STATS_POLL_SECONDS,
            wait_seconds=BOX_STATS_WAIT_SECONDS,
        )
    )
    try:
        yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


def prepare_core_with_override(
    *,
    config: Config,
    core_override: UploadControllerPort | None = None,
):
    """Resolve the prepare_core context manager based on config and override (if any)."""
    return nullcontext(core_override) if core_override else prepare_core(config=config)


@asynccontextmanager
async def prepare_rest_app(
    *,
    config: Config,
    core_override: UploadControllerPort | None = None,
) -> AsyncGenerator[FastAPI]:
    """Construct and initialize a REST API app along with all its dependencies.
    By default, the core dependencies are automatically prepared but you can also
    provide them using the core_override parameter.
    """
    app = get_configured_app(config=config)

    async with (
        prepare_core_with_override(
            config=config, core_override=core_override
        ) as upload_controller,
    ):
        auth_provider_bundle = JWTAuthContextProviderBundle(config=config)
        app.dependency_overrides[dummies.auth_provider_bundle] = lambda: (
            auth_provider_bundle
        )
        app.dependency_overrides[dummies.upload_controller_port] = lambda: (
            upload_controller
        )
        yield app


@asynccontextmanager
async def report_file_uploads(*, config: Config) -> AsyncGenerator[None]:
    """Report the FileUploads per state as the gauge `ucs.file_uploads`."""
    async with (
        file_upload_counter(config=config) as count,
        refresh_gauge(
            name="ucs.file_uploads",
            description="FileUploads stored by the upload controller.",
            unit="{file}",
            read=count,
        ),
    ):
        yield


@asynccontextmanager
async def prepare_event_subscriber(
    *,
    config: Config,
    core_override: UploadControllerPort | None = None,
) -> AsyncGenerator[KafkaEventSubscriber]:
    """Construct and initialize an event subscriber with all its dependencies.
    By default, the core dependencies are automatically prepared but you can also
    provide them using the core_override parameter.
    """
    async with prepare_core_with_override(
        config=config, core_override=core_override
    ) as controller:
        event_sub_translator = EventSubTranslator(
            config=config,
            upload_controller=controller,
        )

        async with (
            report_file_uploads(config=config)
            if config.enable_opentelemetry and config.enable_otel_metrics
            else nullcontext(),
            KafkaEventPublisher.construct(config=config) as dlq_publisher,
            KafkaEventSubscriber.construct(
                config=config,
                translator=event_sub_translator,
                dlq_publisher=dlq_publisher,
            ) as event_subscriber,
        ):
            yield event_subscriber
