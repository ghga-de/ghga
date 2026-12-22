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

"""Join the functionality of all fixtures for API-level integration testing."""

__all__ = ["JointFixture", "joint_fixture"]

import math
import time
from collections.abc import AsyncGenerator, Collection
from dataclasses import dataclass, field

import httpx2
import pytest
import pytest_asyncio
from jwcrypto.jwk import JWK
from pydantic import UUID4

from ghga_event_schemas.pydantic_ import FileUploadState
from ghga_service_commons.api.testing import AsyncTestClient
from ghga_service_commons.auth.ghga import AuthConfig
from ghga_service_commons.utils.jwt_helpers import generate_jwk
from ghga_service_commons.utils.multinode_storage import (
    ObjectStorages,
    S3ObjectStorageNodeConfig,
    S3ObjectStoragesConfig,
)
from hexkit.providers.akafka import KafkaEventSubscriber
from hexkit.providers.akafka.testutils import KafkaFixture
from hexkit.providers.mongodb.testutils import MongoDbFixture
from hexkit.providers.s3.testutils import S3Fixture
from hexkit.providers.testing.dao import BaseInMemDao, new_mock_dao_class
from hexkit.providers.testing.objstorage import InMemObjectStorage
from tests_ucs.fixtures import ConfigFixture
from tests_ucs.fixtures.config import get_config
from tests_ucs.fixtures.in_mem_obj_storage import InMemS3ObjectStorages
from tests_ucs.fixtures.utils import TEST_MAX_BOX_SIZE
from ucs.adapters.outbound.file_uploads import CHECKSUM_FIELDS
from ucs.adapters.outbound.s3 import S3Client
from ucs.config import Config
from ucs.constants import COUNTED_UPLOAD_STATES
from ucs.core import models
from ucs.core.controller import UploadController
from ucs.core.models import FileUpload, FileUploadBox, UploadActivity
from ucs.inject import prepare_core, prepare_event_subscriber, prepare_rest_app
from ucs.ports.inbound.controller import UploadControllerPort
from ucs.ports.outbound.dao import (
    BoxStatsAggregatorPort,
    BoxStatsClaim,
    BoxStatsQueuePort,
    FileUploadDao,
    FileUploadListerPort,
)
from ucs.ports.outbound.storage import S3ClientPort


class InMemBoxStatsAggregator(BoxStatsAggregatorPort):
    """In-memory box stats aggregator for unit tests.

    Mirrors the MongoDB aggregation by scanning the in-memory FileUpload DAO, so the
    controller's stat logic can be exercised without a real database.
    """

    def __init__(self, *, file_upload_dao: FileUploadDao):
        self._file_upload_dao = file_upload_dao

    async def compute_box_stats(self, *, box_id: UUID4) -> tuple[int, int]:
        file_count = 0
        total_size = 0
        async for file_upload in self._file_upload_dao.find_all(
            filter_={"box_id": box_id, "state": {"$in": list(COUNTED_UPLOAD_STATES)}}
        ):
            file_count += 1
            total_size += file_upload.decrypted_size
        return file_count, total_size

    async def compute_file_state_counts(
        self, *, box_ids: Collection[UUID4]
    ) -> dict[UUID4, dict[FileUploadState, int]]:
        counts: dict[UUID4, dict[FileUploadState, int]] = {}
        async for file_upload in self._file_upload_dao.find_all(
            filter_={"box_id": {"$in": list(box_ids)}}
        ):
            box_counts = counts.setdefault(file_upload.box_id, {})
            box_counts[file_upload.state] = box_counts.get(file_upload.state, 0) + 1
        return counts


class InMemFileUploadLister(FileUploadListerPort):
    """In-memory FileUpload lister for unit tests, which reads the in-memory DAO."""

    def __init__(self, *, file_upload_dao: FileUploadDao):
        self._file_upload_dao = file_upload_dao

    async def list_box_uploads(
        self,
        *,
        box_id: UUID4,
        skip: int,
        limit: int | None,
        sort: list[str],
        with_checksums: bool,
    ) -> tuple[list[FileUpload], int]:
        find_result = self._file_upload_dao.find_all(
            filter_={"box_id": box_id}, skip=skip, limit=limit, sort=sort
        )
        update = {} if with_checksums else dict.fromkeys(CHECKSUM_FIELDS)
        file_uploads = [x.model_copy(update=update) async for x in find_result]
        return file_uploads, await find_result.total_count()


@dataclass
class _QueueEntry:
    seq: int = 0
    # Infinite while claimed, as the claims of this queue never run out
    claimable_at: float = 0.0


@dataclass
class InMemBoxStatsQueue(BoxStatsQueuePort):
    """In-memory box stats queue for unit tests, whose claims never run out."""

    entries: dict[UUID4, _QueueEntry] = field(default_factory=dict)

    async def queue(self, *, box_id: UUID4) -> None:
        self.entries.setdefault(box_id, _QueueEntry()).seq += 1

    async def queue_all(self, *, box_ids: Collection[UUID4]) -> None:
        for box_id in box_ids:
            await self.queue(box_id=box_id)

    async def claim(self) -> BoxStatsClaim | None:
        for box_id, entry in self.entries.items():
            if entry.claimable_at <= time.monotonic():
                entry.claimable_at = math.inf
                return BoxStatsClaim(box_id=box_id, seq=entry.seq, correlation_id=None)
        return None

    async def release(self, *, claim: BoxStatsClaim, wait_seconds: float) -> None:
        if self.entries[claim.box_id].seq == claim.seq:
            del self.entries[claim.box_id]
        else:
            await self.postpone(box_id=claim.box_id, seconds=wait_seconds)

    async def postpone(self, *, box_id: UUID4, seconds: float) -> None:
        self.entries[box_id].claimable_at = time.monotonic() + seconds


@dataclass
class JointFixture:
    """Returned by the `joint_fixture`."""

    config: Config
    upload_controller: UploadControllerPort
    rest_client: httpx2.AsyncClient
    mongodb: MongoDbFixture
    event_subscriber: KafkaEventSubscriber
    kafka: KafkaFixture
    s3: S3Fixture
    bucket_id: str
    wps_jwk: JWK
    rs_jwk: JWK


@pytest_asyncio.fixture(scope="function")
async def joint_fixture(
    mongodb: MongoDbFixture,
    kafka: KafkaFixture,
    s3: S3Fixture,
) -> AsyncGenerator[JointFixture]:
    """A fixture that embeds all other fixtures for API-level integration testing."""
    wps_jwk = generate_jwk()
    wps_auth_key = wps_jwk.export(private_key=False)
    rs_jwk = generate_jwk()
    rs_auth_key = rs_jwk.export(private_key=False)
    wps_cfg = AuthConfig(auth_key=wps_auth_key, auth_check_claims={})
    rs_cfg = AuthConfig(auth_key=rs_auth_key, auth_check_claims={})

    bucket_id = "test-inbox"
    node_config = S3ObjectStorageNodeConfig(bucket=bucket_id, credentials=s3.config)
    object_storages_config = S3ObjectStoragesConfig(
        object_storages={"test": node_config}
    )

    # merge configs from different sources with the default one:
    config = get_config(
        sources=[mongodb.config, kafka.config, object_storages_config],
        wps_auth_config=wps_cfg,
        rs_auth_config=rs_cfg,
    )

    await s3.populate_buckets([bucket_id])

    # Assemble joint fixture with config injection
    async with (
        prepare_core(config=config) as upload_controller,
        prepare_rest_app(config=config, core_override=upload_controller) as app,
        prepare_event_subscriber(
            config=config, core_override=upload_controller
        ) as event_subscriber,
        AsyncTestClient(app=app) as rest_client,
    ):
        yield JointFixture(
            config=config,
            upload_controller=upload_controller,
            rest_client=rest_client,
            mongodb=mongodb,
            kafka=kafka,
            event_subscriber=event_subscriber,
            s3=s3,
            bucket_id=bucket_id,
            wps_jwk=wps_jwk,
            rs_jwk=rs_jwk,
        )


@dataclass
class JointRig:
    """Test fixture containing all components needed for controller testing."""

    config: Config
    file_upload_box_dao: BaseInMemDao[models.FileUploadBox]
    file_upload_dao: BaseInMemDao[models.FileUpload]
    upload_activity_dao: BaseInMemDao[UploadActivity]
    object_storages: ObjectStorages
    controller: UploadController
    s3_client: S3ClientPort
    box_stats_queue: InMemBoxStatsQueue

    async def refresh_box_stats(self) -> None:
        """Run the box stats worker once, as it runs after each mark in production."""
        await self.controller.refresh_marked_box_stats()

    async def create_default_box(self) -> UUID4:
        """Create a box for the "test" storage alias with `max_size=TEST_MAX_BOX_SIZE`"""
        return await self.controller.create_file_upload_box(
            storage_alias="test", max_size=TEST_MAX_BOX_SIZE
        )


InMemFileUploadBoxDao = new_mock_dao_class(dto_model=FileUploadBox, id_field="id")
InMemFileUploadDao = new_mock_dao_class(dto_model=FileUpload, id_field="id")
InMemUploadActivityDao = new_mock_dao_class(
    dto_model=UploadActivity, id_field="file_id"
)


@pytest.fixture()
def patch_s3_calls(monkeypatch):
    """Mocks the object storage provider with an InMemObjectStorage object"""
    pass
    monkeypatch.setattr(
        f"{InMemS3ObjectStorages.__module__}.S3ObjectStorage", InMemObjectStorage
    )


@pytest.fixture()
def rig(config: ConfigFixture, patch_s3_calls) -> JointRig:
    """Return a joint fixture with in-memory dependency mocks"""
    _config = config.config
    file_upload_box_dao = InMemFileUploadBoxDao()
    file_upload_dao = InMemFileUploadDao()
    object_storages = InMemS3ObjectStorages(config=_config)
    upload_activity_dao = InMemUploadActivityDao()
    s3_client = S3Client(config=_config, object_storages=object_storages)

    # Patch get_object_metadata to report the encrypted_size stored in the FileUpload
    # record for the given object_id. This lets controller tests pass the size check
    # without needing to know what value InMemObjectStorage would otherwise return.
    _, storage = object_storages.for_alias("test")

    async def mock_get_object_metadata(*, bucket_id: str, object_id: str) -> dict:
        size = 1024  # The value that the InMem fixture otherwise returns
        for doc in file_upload_dao.resources.values():
            resource = file_upload_dao._deserialize(doc)
            if str(resource.object_id) == object_id:
                size = resource.encrypted_size
                break
        return {"ETag": f"etag_for_{object_id}", "ContentLength": size}

    storage.get_object_metadata = mock_get_object_metadata

    box_stats_aggregator = InMemBoxStatsAggregator(file_upload_dao=file_upload_dao)
    box_stats_queue = InMemBoxStatsQueue()
    file_upload_lister = InMemFileUploadLister(file_upload_dao=file_upload_dao)

    controller = UploadController(
        config=(_config),
        file_upload_box_dao=(file_upload_box_dao),
        file_upload_dao=(file_upload_dao),
        upload_activity_dao=upload_activity_dao,
        box_stats_aggregator=box_stats_aggregator,
        box_stats_queue=box_stats_queue,
        file_upload_lister=file_upload_lister,
        s3_client=s3_client,
    )

    return JointRig(
        config=_config,
        file_upload_box_dao=file_upload_box_dao,
        file_upload_dao=file_upload_dao,
        upload_activity_dao=upload_activity_dao,
        object_storages=object_storages,
        controller=controller,
        s3_client=s3_client,
        box_stats_queue=box_stats_queue,
    )
