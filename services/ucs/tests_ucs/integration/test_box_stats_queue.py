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

"""Tests for the box stats queue and its worker against a real MongoDB."""

import asyncio
import random
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from pydantic import UUID4

from hexkit.correlation import get_correlation_id, set_correlation_id
from hexkit.providers.mongodb import ConfiguredMongoClient
from tests_ucs.fixtures import utils
from tests_ucs.fixtures.joint import JointFixture
from ucs.adapters.outbound.box_stats import MongoDbBoxStatsQueue
from ucs.constants import BOX_STATS_QUEUE_COLLECTION
from ucs.core.controller import UploadController
from ucs.core.models import FileUpload

pytestmark = pytest.mark.asyncio()


@pytest.fixture
def controller(joint_fixture: JointFixture) -> UploadController:
    """The fixture's controller, as the class whose internals the tests reach into."""
    controller = joint_fixture.upload_controller
    assert isinstance(controller, UploadController)
    return controller


@asynccontextmanager
async def make_queue(
    joint_fixture: JointFixture, *, claim_seconds: float = 30
) -> AsyncIterator[MongoDbBoxStatsQueue]:
    """Yield a queue with its own worker identity, as in another process."""
    async with ConfiguredMongoClient(config=joint_fixture.config) as client:
        yield MongoDbBoxStatsQueue(
            client=client,
            db_name=joint_fixture.config.db_name,
            collection_name=BOX_STATS_QUEUE_COLLECTION,
            claim_seconds=claim_seconds,
        )


def make_controller(
    controller: UploadController, queue: MongoDbBoxStatsQueue
) -> UploadController:
    """Return a controller sharing the given one's DAOs but using the given queue."""
    return UploadController(
        config=controller._config,
        file_upload_box_dao=controller._file_upload_box_dao,
        file_upload_dao=controller._file_upload_dao,
        upload_activity_dao=controller._upload_activity_dao,
        box_stats_aggregator=controller._box_stats_aggregator,
        box_stats_queue=queue,
        file_upload_lister=controller._file_upload_lister,
        s3_client=controller._s3_client,
    )


async def test_concurrent_marks_count_every_one(joint_fixture: JointFixture):
    """Marks of one box at the same time neither fail nor get lost."""
    box_id = uuid4()
    async with make_queue(joint_fixture) as queue:
        await asyncio.gather(*(queue.queue(box_id=box_id) for _ in range(50)))
        claim = await queue.claim()
    assert claim is not None
    assert (claim.box_id, claim.seq) == (box_id, 50)


async def test_claim_runs_out(joint_fixture: JointFixture):
    """Another worker takes over a claim that ran out, so the first can't release it."""
    box_id = uuid4()
    async with (
        make_queue(joint_fixture, claim_seconds=0.05) as stalled,
        make_queue(joint_fixture) as other,
    ):
        await stalled.queue(box_id=box_id)
        stalled_claim = await stalled.claim()
        assert stalled_claim is not None
        assert await other.claim() is None
        await asyncio.sleep(0.1)

        other_claim = await other.claim()
        assert other_claim is not None
        with pytest.raises(MongoDbBoxStatsQueue.ClaimLostError):
            await stalled.release(claim=stalled_claim, wait_seconds=0)
        await other.release(claim=other_claim, wait_seconds=0)
        assert await other.claim() is None


async def test_refresh_runs_under_the_marking_correlation_id(
    controller: UploadController,
):
    """The stats refresh carries the correlation ID of the request that marked."""
    box_id = await _new_box(controller)
    correlation_id = uuid4()
    async with set_correlation_id(correlation_id):
        await controller._mark_box_stats(box_id=box_id)

    seen: list[UUID4] = []
    update_box_stats = controller._update_box_stats

    async def record(*, box_id: UUID4) -> None:
        seen.append(get_correlation_id())
        await update_box_stats(box_id=box_id)

    controller._update_box_stats = record
    assert await controller.refresh_marked_box_stats() == 1
    assert seen == [correlation_id]


async def _new_box(controller: UploadController) -> UUID4:
    """Create a box under a correlation ID of its own, as a request does."""
    async with set_correlation_id(uuid4()):
        return await controller.create_file_upload_box(
            storage_alias="test", max_size=utils.TEST_MAX_BOX_SIZE
        )


async def _box_with_two_files(
    controller: UploadController,
) -> tuple[UUID4, FileUpload, FileUpload]:
    """Create a box holding one counted file and one still uploading, both of
    `DECRYPTED_SIZE`, with its stats refreshed.
    """
    box_id = await _new_box(controller)
    async with set_correlation_id(uuid4()):
        counted = utils.make_file_upload(state="inbox")
        uploading = utils.make_file_upload(state="init")
        for alias, upload in (("counted", counted), ("uploading", uploading)):
            upload.box_id = box_id
            upload.alias = alias
            await controller._file_upload_dao.insert(upload)
        await controller._mark_box_stats(box_id=box_id)
    await controller.refresh_marked_box_stats()
    box = await controller._file_upload_box_dao.get_by_id(box_id)
    assert (box.file_count, box.size) == (1, utils.DECRYPTED_SIZE)
    return box_id, counted, uploading


async def _set_state(
    controller: UploadController, upload: FileUpload, state: str
) -> None:
    """Change a file's state and mark its box, as a request does."""
    async with set_correlation_id(uuid4()):
        upload.state = state
        await controller._file_upload_dao.update(upload)
        await controller._mark_box_stats(box_id=upload.box_id)


async def test_change_during_a_refresh_is_counted(controller: UploadController):
    """A file that changes between a refresh's count and its write keeps its box
    queued, and the refresh after the wait counts it.
    """
    box_id, counted, uploading = await _box_with_two_files(controller)
    await _set_state(controller, counted, "cancelled")

    calc_box_stats = controller._calc_box_stats
    changed = False

    async def count_then_change(*, box_id: UUID4) -> tuple[int, int]:
        nonlocal changed
        stats = await calc_box_stats(box_id=box_id)
        if not changed:
            changed = True
            await _set_state(controller, uploading, "inbox")
        return stats

    with patch.object(controller, "_calc_box_stats", count_then_change):
        assert await controller.refresh_marked_box_stats(wait_seconds=0.1) == 1
    box = await controller._file_upload_box_dao.get_by_id(box_id)
    assert (box.file_count, box.size) == (0, 0)  # counted before the change

    # The box is not claimable during the wait
    assert await controller.refresh_marked_box_stats() == 0
    await asyncio.sleep(0.15)
    assert await controller.refresh_marked_box_stats() == 1

    box = await controller._file_upload_box_dao.get_by_id(box_id)
    assert (box.file_count, box.size) == (1, utils.DECRYPTED_SIZE)
    assert not await controller._box_stats_queue.claim()


async def test_marks_during_the_wait_share_one_refresh(
    joint_fixture: JointFixture, controller: UploadController
):
    """Marks made while the worker waits after the first one share one refresh."""
    box_id = await _new_box(controller)

    async with make_queue(joint_fixture) as queue:
        worker = make_controller(controller, queue)
        update_box_stats = AsyncMock(wraps=worker._update_box_stats)
        worker._update_box_stats = update_box_stats
        task = asyncio.create_task(
            worker.run_box_stats_worker(poll_timeout_seconds=5, wait_seconds=0.2)
        )
        try:
            async with set_correlation_id(uuid4()):
                for _ in range(5):
                    await worker._mark_box_stats(box_id=box_id)
                    await asyncio.sleep(0.02)
            await asyncio.sleep(0.4)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert await queue.claim() is None

    assert update_box_stats.await_count == 1


async def test_stalled_worker_queues_the_box_again(
    joint_fixture: JointFixture, controller: UploadController
):
    """A worker that stalls past its claim may write stats older than those of the
    worker that took over; it then queues the box again, and the stats end up right.

    The second worker finds the stats unchanged and writes nothing, so the version
    check of the stalled worker's write passes.
    """
    box_id, _, uploading = await _box_with_two_files(controller)

    async with (
        make_queue(joint_fixture, claim_seconds=0.05) as stalling_queue,
        make_queue(joint_fixture) as other_queue,
    ):
        stalling = make_controller(controller, stalling_queue)
        other = make_controller(controller, other_queue)
        await _set_state(stalling, uploading, "inbox")

        calc_box_stats = stalling._calc_box_stats
        written: list[int] = []

        async def count_then_stall(*, box_id: UUID4) -> tuple[int, int]:
            stats = await calc_box_stats(box_id=box_id)
            if not written:
                # The file is deleted again while this worker stalls past its claim
                await _set_state(other, uploading, "cancelled")
                await asyncio.sleep(0.1)
                assert await other.refresh_marked_box_stats() == 1
            written.append(stats[0])
            return stats

        with patch.object(stalling, "_calc_box_stats", count_then_stall):
            # The second claim is the box queued again after the lost claim
            assert await stalling.refresh_marked_box_stats() == 2

    # The stalled worker first wrote its older count of two files
    assert written == [2, 1]
    box = await controller._file_upload_box_dao.get_by_id(box_id)
    assert (box.file_count, box.size) == (1, utils.DECRYPTED_SIZE)


async def test_racing_changes_end_with_true_stats(
    joint_fixture: JointFixture, controller: UploadController
):
    """Two workers in different processes refresh while files of the same size are
    deleted and completed at the same time, and the stats end up right.

    A smoke test of the whole loop; the two tests before it cover the cases that
    would leave wrong stats behind.
    """
    file_upload_dao = controller._file_upload_dao
    box_id = await _new_box(controller)

    # Half of the files are counted, half are still uploading, all of the same size
    async with set_correlation_id(uuid4()):
        uploads: list[FileUpload] = []
        for index in range(40):
            upload = utils.make_file_upload(state="inbox" if index % 2 else "init")
            upload.box_id = box_id
            upload.alias = f"file_{index}"
            await file_upload_dao.insert(upload)
            uploads.append(upload)

    async def change(upload: FileUpload, worker: UploadController) -> None:
        """Flip one file between counted and not counted, then mark its box."""
        await asyncio.sleep(random.uniform(0, 0.02))
        state = "cancelled" if upload.state == "inbox" else "inbox"
        await _set_state(worker, upload, state)

    async with (
        make_queue(joint_fixture) as queue_a,
        make_queue(joint_fixture) as queue_b,
    ):
        workers = [make_controller(controller, queue) for queue in (queue_a, queue_b)]
        tasks = [
            asyncio.create_task(
                worker.run_box_stats_worker(
                    poll_timeout_seconds=0.01, wait_seconds=0.01
                )
            )
            for worker in workers
        ]
        try:
            for _ in range(5):
                await asyncio.gather(
                    *(change(upload, random.choice(workers)) for upload in uploads)
                )
            # Let the workers finish what is queued
            for _ in range(200):
                await asyncio.sleep(0.02)
                if not await queue_a._collection.count_documents({}):
                    break
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    box = await controller._file_upload_box_dao.get_by_id(box_id)
    truth = await controller._box_stats_aggregator.compute_box_stats(box_id=box_id)
    assert (box.file_count, box.size) == truth
