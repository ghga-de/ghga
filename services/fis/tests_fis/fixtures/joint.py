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
"""Bundle test fixtures together"""

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from unittest.mock import AsyncMock

import httpx2
import pytest
import pytest_asyncio

from fis.adapters.outbound.event_pub import EventPubTranslator
from fis.config import Config
from fis.core.interrogation import InterrogationHandler
from fis.core.models import (
    BaseFileInformation,
    FileUnderInterrogation,
    InterrogationReport,
    ObjectLedgerRecord,
    UploadBoxPriority,
)
from fis.inject import prepare_core, prepare_event_subscriber, prepare_rest_app
from fis.ports.inbound.interrogation import InterrogationHandlerPort
from fis.ports.outbound.dao import FileDao, ObjectLedgerDao
from fis.ports.outbound.event_pub import EventPubTranslatorPort
from fis.ports.outbound.interrogation_queue import InterrogationQueuePort
from fis.ports.outbound.secrets import SecretsClientPort
from ghga_service_commons.api.testing import AsyncTestClient
from ghga_service_commons.utils.utc_dates import UTCDatetime
from hexkit.providers.akafka import KafkaEventSubscriber
from hexkit.providers.akafka.testutils import KafkaFixture
from hexkit.providers.mongodb.testutils import MongoDbFixture
from hexkit.providers.testing.dao import BaseInMemDao, new_mock_dao_class
from hexkit.providers.testing.eventpub import InMemEventPublisher, InMemEventStore
from tests_fis.fixtures.config import get_config
from tests_fis.fixtures.ekss_api import EkssApiMock

__all__ = ["JointFixture", "joint_fixture"]

InMemFileDao = new_mock_dao_class(dto_model=FileUnderInterrogation, id_field="id")

InMemInterrogationReportDao = new_mock_dao_class(
    dto_model=InterrogationReport, id_field="file_id"
)

InMemObjectLedgerDao = new_mock_dao_class(
    dto_model=ObjectLedgerRecord, id_field="object_id"
)

InMemUploadBoxPriorityDao = new_mock_dao_class(
    dto_model=UploadBoxPriority, id_field="id"
)


class FakeInterrogationQueue(InterrogationQueuePort):
    """Serves the waiting files of an in-memory file DAO in `id` order.

    The in-memory DAO can't run the aggregation, so this fake ignores the priority
    list. The integration tests cover the ranking against MongoDB.
    """

    def __init__(self, *, file_dao: BaseInMemDao[FileUnderInterrogation]):
        self._file_dao = file_dao

    async def get_waiting_files(
        self, *, storage_alias: str, limit: int
    ) -> list[BaseFileInformation]:
        """Return up to `limit` waiting files of the storage alias in `id` order."""
        files = [
            file
            async for file in self._file_dao.find_all(
                filter_={
                    "storage_alias": storage_alias,
                    "state": "inbox",
                    "interrogated": False,
                }
            )
        ]
        files.sort(key=lambda file: file.id)
        return [BaseFileInformation(**file.model_dump()) for file in files[:limit]]

    async def get_claimable_files(
        self, *, storage_alias: str, claim_time: UTCDatetime, limit: int
    ) -> list[FileUnderInterrogation]:
        """Return up to `limit` unleased waiting files of the storage alias,
        never-claimed first, then by `leased_until` and `state_updated`.
        """
        return [
            file
            async for file in self._file_dao.find_all(
                filter_={
                    "storage_alias": storage_alias,
                    "state": "inbox",
                    "interrogated": False,
                    # The null branch must come first: the in-memory DAO evaluates
                    #  $or lazily, and its $lt raises TypeError on None (GSI-2689)
                    "$or": [
                        {"leased_until": None},
                        {"leased_until": {"$lt": claim_time}},
                    ],
                },
                sort=["leased_until", "state_updated"],
                limit=limit,
            )
        ]


@dataclass
class JointFixture:
    """A test class that holds the main components of the service for testing"""

    config: Config
    kafka: KafkaFixture
    file_dao: FileDao
    object_ledger_dao: ObjectLedgerDao
    interrogation_queue: InterrogationQueuePort
    rest_client: httpx2.AsyncClient
    outbox_consumer: KafkaEventSubscriber
    interrogation_handler: InterrogationHandlerPort
    ekss: EkssApiMock


@pytest_asyncio.fixture
async def joint_fixture(
    kafka: KafkaFixture, mongodb: MongoDbFixture
) -> AsyncGenerator[JointFixture]:
    """Set up fixture with testcontainer config spliced in"""
    config = get_config(sources=[kafka.config, mongodb.config])

    # the EKSS API is served from the mock instead of the network (the retry and
    # rate limiting layers stay in place above it)
    ekss = EkssApiMock(config=config)
    async with (
        prepare_core(
            config=config, http_make_base_transport=lambda _: ekss.as_transport()
        ) as interrogation_handler,
        prepare_rest_app(config=config, core_override=interrogation_handler) as app,
        prepare_event_subscriber(
            config=config, core_override=interrogation_handler
        ) as outbox_consumer,
        AsyncTestClient(app=app) as rest_client,
    ):
        yield JointFixture(
            config=config,
            kafka=kafka,
            file_dao=interrogation_handler._file_dao,  # type: ignore[attr-defined]
            object_ledger_dao=interrogation_handler._object_ledger_dao,  # type: ignore[attr-defined]
            interrogation_queue=interrogation_handler._interrogation_queue,  # type: ignore[attr-defined]
            rest_client=rest_client,
            outbox_consumer=outbox_consumer,
            interrogation_handler=interrogation_handler,
            ekss=ekss,
        )


@dataclass
class JointRig:
    """A smaller version of JointFixture designed for unit testing"""

    config: Config
    # the in-memory type, not the port: the unit tests use the mock DAO's own API
    file_dao: BaseInMemDao[FileUnderInterrogation]
    interrogation_report_dao: BaseInMemDao[InterrogationReport]
    object_ledger_dao: BaseInMemDao[ObjectLedgerRecord]
    upload_box_priority_dao: BaseInMemDao[UploadBoxPriority]
    secrets_client: AsyncMock
    publisher: EventPubTranslatorPort
    event_store: InMemEventStore
    interrogation_handler: InterrogationHandlerPort


@pytest.fixture
def rig(config: Config) -> JointRig:
    """Produce a populated JointRig instance"""
    event_store = InMemEventStore()
    file_dao = InMemFileDao()
    interrogation_report_dao = InMemInterrogationReportDao()
    object_ledger_dao = InMemObjectLedgerDao()
    upload_box_priority_dao = InMemUploadBoxPriorityDao()
    secrets_client = AsyncMock(spec=SecretsClientPort)
    secrets_client.deposit_secret.return_value = "mock-secret-id"
    publisher = EventPubTranslator(
        config=config, provider=InMemEventPublisher(event_store)
    )
    interrogation_handler = InterrogationHandler(
        config=config,
        file_dao=file_dao,
        interrogation_report_dao=interrogation_report_dao,
        object_ledger_dao=object_ledger_dao,
        upload_box_priority_dao=upload_box_priority_dao,
        interrogation_queue=FakeInterrogationQueue(file_dao=file_dao),
        event_publisher=publisher,
        secrets_client=secrets_client,
    )
    return JointRig(
        config=config,
        file_dao=file_dao,
        interrogation_report_dao=interrogation_report_dao,
        object_ledger_dao=object_ledger_dao,
        upload_box_priority_dao=upload_box_priority_dao,
        secrets_client=secrets_client,
        publisher=publisher,
        event_store=event_store,
        interrogation_handler=interrogation_handler,
    )
