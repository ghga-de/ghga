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

"""Unit tests for the Uploader class"""

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import AsyncMock, MagicMock, call, patch

import httpx2
import pytest

from ghga_connector import exceptions
from ghga_connector.constants import (
    MAX_RETRIES,
    MAX_UPLOAD_BACKOFF_SEC,
    UPLOAD_RETRY_BACKOFF_SEC,
)
from ghga_connector.core.crypt.checksums import Checksums, md5_hex, sha256_hex
from ghga_connector.core.crypt.encryption import FileProcessor
from ghga_connector.core.progress_bar import BatchUploadProgress
from ghga_connector.core.tasks import TaskHandler
from ghga_connector.core.uploading.uploader import FairSlots, Uploader
from tests.fixtures.utils import (
    TEST_FILE_ID,
    TEST_STORAGE_ALIAS2,
    make_file_info_for_upload,
)

pytestmark = pytest.mark.asyncio

FILE_ID = TEST_FILE_ID
FILE_ALIAS = "test-file"


def make_dummy_file_processor(part_count: int) -> FileProcessor:
    """Create a FileProcessor with fixed data for the given part count"""
    for i in range(part_count):
        yield (i + 1, bytearray(b"somebytes"))


def make_mock_encryptor(
    parts: list[tuple[int, bytearray]] | None = None,
) -> MagicMock:
    """Create a mock encryptor with empty checksums and an optional part iterator.

    The uploader records each part's hashes in the checksums as the part uploads.
    """
    encryptor = MagicMock()
    encryptor.checksums = Checksums()
    if parts is not None:
        encryptor.process_file.return_value = iter(parts)
    return encryptor


def make_uploader(
    path: Path,
    upload_client: AsyncMock | None = None,
    part_slots: int = 3,
) -> Uploader:
    """Create an Uploader instance wired up with mock dependencies for unit testing."""
    if upload_client is None:
        upload_client = AsyncMock()
    file_info = make_file_info_for_upload(
        path=path, alias=FILE_ALIAS, decrypted_size=1000
    )
    return Uploader(
        upload_client=upload_client,
        file_info=file_info,
        part_slots=asyncio.Semaphore(part_slots),
        progress=MagicMock(),
    )


async def test_new_progress_bar_uses_display_name():
    """The progress bar label uses display_name when given, else the file alias."""
    with NamedTemporaryFile() as f:
        file_info = make_file_info_for_upload(
            path=Path(f.name), alias=FILE_ALIAS, decrypted_size=1000
        )

        # Default: the bar falls back to the file alias.
        default = Uploader(
            upload_client=AsyncMock(),
            file_info=file_info,
            part_slots=asyncio.Semaphore(1),
            progress=BatchUploadProgress(),
        )
        assert default.new_progress_bar()._file_name == FILE_ALIAS

        # An explicit display_name is used for the bar; the API alias is untouched.
        custom = Uploader(
            upload_client=AsyncMock(),
            file_info=file_info,
            part_slots=asyncio.Semaphore(1),
            progress=BatchUploadProgress(),
            display_name="short … name",
        )
        assert custom.new_progress_bar()._file_name == "short … name"
        assert custom._file_alias == FILE_ALIAS


async def test_initiate_file_upload_returns_file_id():
    """Make sure initiate_file_upload returns the file ID provided by the upload client."""
    with NamedTemporaryFile() as f:
        upload_client = AsyncMock()
        upload_client.create_file_upload.return_value = FILE_ID, TEST_STORAGE_ALIAS2
        uploader = make_uploader(Path(f.name), upload_client=upload_client)
        file_info = uploader._file_info

        result = await uploader.initiate_file_upload()

        assert result == (FILE_ID, TEST_STORAGE_ALIAS2)
        upload_client.create_file_upload.assert_called_once_with(
            file_alias=FILE_ALIAS,
            decrypted_size=file_info.decrypted_size,
            encrypted_size=file_info.encrypted_size,
            part_size=file_info.part_size,
            overwrite=False,
        )


async def test_initiate_file_upload_forwards_overwrite():
    """Test that the Uploader class correctly sets 'overwrite' in call to create_file_upload."""
    with NamedTemporaryFile() as f:
        upload_client = AsyncMock()
        upload_client.create_file_upload.return_value = FILE_ID, TEST_STORAGE_ALIAS2
        file_info = make_file_info_for_upload(
            path=Path(f.name), alias=FILE_ALIAS, decrypted_size=1000
        )
        uploader = Uploader(
            upload_client=upload_client,
            file_info=file_info,
            part_slots=asyncio.Semaphore(1),
            progress=MagicMock(),
            overwrite=True,
        )

        await uploader.initiate_file_upload()

        assert upload_client.create_file_upload.call_args.kwargs["overwrite"] is True


async def test_initiate_file_upload_wraps_exception():
    """Make sure initiate_file_upload() wraps client exceptions as CreateFileUploadError."""
    with NamedTemporaryFile() as f:
        upload_client = AsyncMock()
        upload_client.create_file_upload.side_effect = RuntimeError("network error")
        uploader = make_uploader(Path(f.name), upload_client=upload_client)

        with pytest.raises(exceptions.CreateFileUploadError):
            await uploader.initiate_file_upload()


async def test_delete_file_delegates_to_client():
    """Make sure delete_file() calls UploadClient.delete_file()."""
    with NamedTemporaryFile() as f:
        upload_client = AsyncMock()
        uploader = make_uploader(Path(f.name), upload_client=upload_client)
        uploader._file_id = FILE_ID

        await uploader.delete_file()

        # Verify that delete_file() was called with the right args
        upload_client.delete_file.assert_called_once_with(
            file_id=FILE_ID, file_alias=FILE_ALIAS
        )


async def test_delete_file_wraps_exception():
    """Make sure delete_file() wraps client exceptions as DeleteFileUploadError."""
    with NamedTemporaryFile() as f:
        upload_client = AsyncMock()
        upload_client.delete_file.side_effect = RuntimeError("not found")
        uploader = make_uploader(Path(f.name), upload_client=upload_client)
        uploader._file_id = FILE_ID

        with pytest.raises(exceptions.DeleteFileUploadError):
            await uploader.delete_file()


async def test_upload_file_part_wraps_generic_exception():
    """Make sure _upload_file_part wraps any non-CancelledError exception as UploadFileError."""
    with NamedTemporaryFile() as f:
        upload_client = AsyncMock()
        upload_client.upload_file_part.side_effect = RuntimeError("S3 error")
        uploader = make_uploader(Path(f.name), upload_client=upload_client)
        uploader._file_id = FILE_ID
        uploader._progress_bar = MagicMock()
        file_processor = make_dummy_file_processor(part_count=1)
        with pytest.raises(exceptions.UploadFileError):
            await uploader._upload_file_part(
                file_processor, ThreadPoolExecutor(max_workers=1)
            )


async def test_upload_file_part_wraps_exception_with_blank_message(caplog):
    """Make sure _upload_file_part handles exceptions with empty messages correctly."""
    upload_client = AsyncMock()
    upload_client.upload_file_part.side_effect = httpx2.ReadError("")
    file_processor = make_dummy_file_processor(part_count=1)

    with NamedTemporaryFile() as f:
        uploader = make_uploader(Path(f.name), upload_client=upload_client)
        uploader._file_id = FILE_ID
        uploader._progress_bar = MagicMock()

        task_handler = TaskHandler()
        task_handler.schedule(
            uploader._upload_file_part(
                file_processor, ThreadPoolExecutor(max_workers=1)
            )
        )
        with caplog.at_level(logging.ERROR, logger="asyncio"):
            with pytest.raises(exceptions.UploadFileError):
                await task_handler.gather()
            await asyncio.sleep(0)  # let the finalize done-callback run and log

        assert (
            "an exception of type 'httpx2.ReadError' was raised without a message"
            in caplog.text
        )


async def test_upload_file_part_reraises_cancelled_error():
    """Make sure _upload_file_part re-raises CancelledError without wrapping it as UploadFileError."""
    with NamedTemporaryFile() as f:
        upload_client = AsyncMock()
        upload_client.upload_file_part.side_effect = asyncio.CancelledError()
        uploader = make_uploader(Path(f.name), upload_client=upload_client)
        uploader._file_id = FILE_ID
        uploader._progress_bar = MagicMock()
        file_processor = make_dummy_file_processor(part_count=1)
        with pytest.raises(asyncio.CancelledError):
            await uploader._upload_file_part(
                file_processor, ThreadPoolExecutor(max_workers=1)
            )


async def test_upload_file_calls_complete_after_all_parts():
    """Make sure upload_file calls complete_file_upload after successfully uploading all parts."""
    with NamedTemporaryFile() as f:
        f.write(b"x" * 100)
        f.flush()

        upload_client = AsyncMock()
        mock_file_info = make_file_info_for_upload(path=Path(f.name), alias=FILE_ALIAS)

        uploader = Uploader(
            upload_client=upload_client,
            file_info=mock_file_info,
            part_slots=asyncio.Semaphore(1),
            progress=MagicMock(),
        )
        uploader._file_id = FILE_ID
        uploader.new_progress_bar = MagicMock(return_value=MagicMock())
        encryptor = make_mock_encryptor(parts=[(1, bytearray(b"encrypted"))])
        await uploader.upload_file(encryptor=encryptor)
        upload_client.complete_file_upload.assert_called_once()


async def test_upload_file_complete_error_raises_complete_file_upload_error():
    """Test the upload_file method to make sure any errors occurring in the
    complete_file_upload() call are re-raised as CompleteFileUploadError.
    """
    with NamedTemporaryFile() as f:
        f.write(b"x" * 100)
        f.flush()

        upload_client = AsyncMock()
        upload_client.complete_file_upload.side_effect = RuntimeError("server error")
        mock_file_info = make_file_info_for_upload(path=Path(f.name), alias=FILE_ALIAS)

        uploader = Uploader(
            upload_client=upload_client,
            file_info=mock_file_info,
            part_slots=asyncio.Semaphore(1),
            progress=MagicMock(),
        )
        uploader._file_id = FILE_ID
        uploader.new_progress_bar = MagicMock(return_value=MagicMock())

        with pytest.raises(exceptions.CompleteFileUploadError):
            encryptor = make_mock_encryptor(parts=[(1, bytearray(b"encrypted"))])
            await uploader.upload_file(encryptor=encryptor)


async def test_initiate_file_upload_retries_on_429_with_increasing_backoff():
    """Test that initiate_file_upload() can return/finish correctly if the nth attempt
    is successful.
    """
    with NamedTemporaryFile() as f:
        # Use a mock UploadClient that errors on the first two calls but succeeds on #3.
        upload_client = AsyncMock()
        upload_client.create_file_upload.side_effect = [
            exceptions.TooManyRequestsError(),
            exceptions.TooManyRequestsError(),
            (FILE_ID, TEST_STORAGE_ALIAS2),
        ]
        uploader = make_uploader(Path(f.name), upload_client=upload_client)

        # Patch the sleep method so we don't actually wait
        with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            result = await uploader.initiate_file_upload()

        # The eventual success must be returned unchanged to the caller.
        assert result == (FILE_ID, TEST_STORAGE_ALIAS2)

        # Should have slept twice (two retries)
        assert mock_sleep.await_count == 2

        # Examine/confirm the sleep args were correct
        assert mock_sleep.call_args_list == [
            call(min(UPLOAD_RETRY_BACKOFF_SEC * (2**0), MAX_UPLOAD_BACKOFF_SEC)),
            call(min(UPLOAD_RETRY_BACKOFF_SEC * (2**1), MAX_UPLOAD_BACKOFF_SEC)),
        ]


async def test_initiate_file_upload_raises_after_exhausted_429_retries():
    """When create_file_upload raises TooManyRequestsError, initiate_file_upload
    should sleep MAX_RETRIES times then re-raise the error as CreateFileUploadError
    after retrying MAX_RETRIES times.
    """
    with NamedTemporaryFile() as f:
        # Use a mock UploadClient set to raise TooManyRequestsError
        upload_client = AsyncMock()
        upload_client.create_file_upload.side_effect = exceptions.TooManyRequestsError()
        uploader = make_uploader(Path(f.name), upload_client=upload_client)

        # Patch sleep() so we don't actually wait (and we can check the args later)
        with (
            patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
            pytest.raises(exceptions.CreateFileUploadError) as exc_info,
        ):
            await uploader.initiate_file_upload()

        # Verify that the TooManyRequestsError was raised from the TooManyRequestsErr
        assert isinstance(exc_info.value.__cause__, exceptions.TooManyRequestsError)

        # Verify that we did the correct number of retries
        assert upload_client.create_file_upload.call_count == MAX_RETRIES + 1

        # One sleep per retry
        assert mock_sleep.await_count == MAX_RETRIES

        # Confirm the sleep duration for each retry
        expected_sleep_calls = [
            call(min(UPLOAD_RETRY_BACKOFF_SEC * (2**n), MAX_UPLOAD_BACKOFF_SEC))
            for n in range(MAX_RETRIES)
        ]
        assert mock_sleep.call_args_list == expected_sleep_calls


async def test_upload_file_part_holds_a_part_slot():
    """Make sure each part holds one of the uploader's part slots while it uploads."""
    held: list[int] = []
    upload_client = AsyncMock()
    with NamedTemporaryFile() as f:
        uploader, pool = make_prefetch_uploader(Path(f.name), upload_client)
        slots = uploader._part_slots
        assert isinstance(slots, asyncio.Semaphore)

        async def upload_file_part(**kwargs):
            held.append(slots._value)

        upload_client.upload_file_part.side_effect = upload_file_part
        await uploader._upload_file_part(make_dummy_file_processor(part_count=1), pool)

    assert held == [2]
    assert slots._value == 3


async def test_upload_file_part_raises_when_processor_is_exhausted():
    """An under-producing file processor is reported instead of failing obscurely.

    `next` is given a default so StopIteration never has to cross the worker thread,
    which means the exhausted case has to be detected explicitly.
    """
    with NamedTemporaryFile() as f:
        uploader = make_uploader(Path(f.name))
        uploader._file_id = FILE_ID
        uploader._progress_bar = MagicMock()

        with pytest.raises(
            exceptions.UploadFileError, match="stopped after an earlier part failed"
        ):
            await uploader._upload_file_part(
                make_dummy_file_processor(part_count=0),
                ThreadPoolExecutor(max_workers=1),
            )


async def test_upload_file_raises_when_processor_yields_a_surplus_part():
    """A processor with more parts than were uploaded is caught after gathering."""
    with NamedTemporaryFile() as f:
        f.write(b"x" * 100)
        f.flush()

        mock_file_info = make_file_info_for_upload(path=Path(f.name), alias=FILE_ALIAS)
        assert mock_file_info.part_count == 1

        uploader = Uploader(
            upload_client=AsyncMock(),
            file_info=mock_file_info,
            part_slots=asyncio.Semaphore(1),
            progress=MagicMock(),
        )
        uploader._file_id = FILE_ID
        uploader.new_progress_bar = MagicMock(return_value=MagicMock())

        # One more part than `part_count` says should exist
        encryptor = make_mock_encryptor(
            parts=[(1, bytearray(b"encrypted")), (2, bytearray(b"surplus"))]
        )
        with pytest.raises(RuntimeError, match="more parts than"):
            await uploader.upload_file(encryptor=encryptor)


def make_parts(numbers: list[int]) -> list[tuple[int, bytearray]]:
    """Make distinct part contents for the given part numbers."""
    return [(number, bytearray(f"part {number}".encode())) for number in numbers]


async def test_upload_file_sends_part_hashes_in_part_order():
    """Parts that finish in reverse order still complete with their hashes in part
    order, and with the ETag of the parts in that order.
    """
    with NamedTemporaryFile() as f:
        file_info = make_file_info_for_upload(
            path=Path(f.name), alias=FILE_ALIAS, decrypted_size=10 * 1024**2
        )
        part_count = file_info.part_count
        assert part_count > 2
        parts = make_parts(list(range(1, part_count + 1)))
        finished: list[int] = []

        async def upload_file_part(*, file_id, content, part_no, url=None):
            """Hold the earlier parts longer, so the last part finishes first."""
            await asyncio.sleep(0.05 * (part_count - part_no))
            finished.append(part_no)

        upload_client = AsyncMock()
        upload_client.upload_file_part.side_effect = upload_file_part
        uploader = Uploader(
            upload_client=upload_client,
            file_info=file_info,
            part_slots=asyncio.Semaphore(part_count),
            progress=MagicMock(),
        )
        uploader._file_id = FILE_ID
        uploader.new_progress_bar = MagicMock(return_value=MagicMock())
        encryptor = make_mock_encryptor(parts=parts)
        await uploader.upload_file(encryptor=encryptor)

    assert finished == list(range(part_count, 0, -1))
    kwargs = upload_client.complete_file_upload.call_args.kwargs
    assert kwargs["encrypted_parts_md5"] == [md5_hex(part) for _, part in parts]
    assert kwargs["encrypted_parts_sha256"] == [sha256_hex(part) for _, part in parts]
    expected = Checksums()
    for number, part in parts:
        expected.set_part(number, md5=md5_hex(part), sha256=sha256_hex(part))
    assert kwargs["encrypted_md5"] == expected.get_encrypted_checksum_for_s3()


async def test_upload_file_gives_each_part_back_once_it_is_sent():
    """Each part goes back to the encryptor, for its buffer to be reused, only after
    its upload and hashes are done.
    """
    with NamedTemporaryFile() as f:
        file_info = make_file_info_for_upload(
            path=Path(f.name), alias=FILE_ALIAS, decrypted_size=10 * 1024**2
        )
        parts = make_parts(list(range(1, file_info.part_count + 1)))
        events: list[tuple[str, int]] = []

        async def upload_file_part(*, file_id, content, part_no, url=None):
            await asyncio.sleep(0.01)
            events.append(("sent", part_no))

        upload_client = AsyncMock()
        upload_client.upload_file_part.side_effect = upload_file_part
        uploader = Uploader(
            upload_client=upload_client,
            file_info=file_info,
            part_slots=asyncio.Semaphore(2),
            progress=MagicMock(),
        )
        uploader._file_id = FILE_ID
        uploader.new_progress_bar = MagicMock(return_value=MagicMock())
        encryptor = make_mock_encryptor(parts=parts)
        numbers = {id(part): number for number, part in parts}
        encryptor.give_back.side_effect = lambda part: events.append(
            ("back", numbers[id(part)])
        )
        await uploader.upload_file(encryptor=encryptor)

    for number, _ in parts:
        assert events.index(("sent", number)) < events.index(("back", number))
    assert encryptor.give_back.call_count == len(parts)


async def test_failed_part_is_not_given_back():
    """A part whose upload failed is not given back, since a hash of it may still
    be running.
    """
    upload_client = AsyncMock()
    upload_client.upload_file_part.side_effect = RuntimeError("S3 error")
    with NamedTemporaryFile() as f:
        uploader, pool = make_prefetch_uploader(Path(f.name), upload_client)
        with pytest.raises(exceptions.UploadFileError):
            await uploader._upload_file_part(
                make_dummy_file_processor(part_count=1), pool
            )

    uploader._encryptor.give_back.assert_not_called()  # type: ignore[attr-defined]


async def test_upload_file_stops_before_complete_when_a_part_hash_is_missing():
    """A part number without hashes stops the upload before the complete call."""
    with NamedTemporaryFile() as f:
        file_info = make_file_info_for_upload(
            path=Path(f.name), alias=FILE_ALIAS, decrypted_size=10 * 1024**2
        )
        part_count = file_info.part_count
        # the last part comes with a number one too high, so its own is missing
        parts = make_parts([*range(1, part_count), part_count + 1])
        upload_client = AsyncMock()
        uploader = Uploader(
            upload_client=upload_client,
            file_info=file_info,
            part_slots=asyncio.Semaphore(part_count),
            progress=MagicMock(),
        )
        uploader._file_id = FILE_ID
        uploader.new_progress_bar = MagicMock(return_value=MagicMock())

        with pytest.raises(RuntimeError, match="do not match"):
            await uploader.upload_file(encryptor=make_mock_encryptor(parts=parts))
    upload_client.complete_file_upload.assert_not_called()


def make_prefetch_uploader(
    path: Path, upload_client: AsyncMock
) -> tuple[Uploader, ThreadPoolExecutor]:
    """Create an uploader ready for `_upload_file_part`, and its encryption worker."""
    uploader = make_uploader(path, upload_client=upload_client)
    uploader._file_id = FILE_ID
    uploader._progress_bar = MagicMock()
    uploader._checksums = Checksums()
    uploader._encryptor = make_mock_encryptor()
    return uploader, ThreadPoolExecutor(max_workers=1)


async def test_upload_file_part_requests_url_during_encryption():
    """The part's URL is requested before its encryption ends, and the PUT uses it."""
    url_requested = threading.Event()

    async def get_part_upload_url(*, file_id, part_no):
        url_requested.set()
        return f"https://s3.invalid/part/{part_no}"

    def file_processor():
        """Produce part 1 only once its URL has been requested."""
        assert url_requested.wait(timeout=5)
        yield 1, bytearray(b"part one")

    upload_client = AsyncMock()
    upload_client.get_part_upload_url.side_effect = get_part_upload_url
    with NamedTemporaryFile() as f:
        uploader, pool = make_prefetch_uploader(Path(f.name), upload_client)
        await uploader._upload_file_part(file_processor(), pool)

    upload_client.upload_file_part.assert_awaited_once_with(
        file_id=FILE_ID,
        content=bytearray(b"part one"),
        part_no=1,
        url="https://s3.invalid/part/1",
    )


async def test_upload_file_part_fetches_url_for_another_part_number():
    """A part whose number differs from the expected one is sent to its own URL, not
    to the one fetched in advance.
    """
    upload_client = AsyncMock()
    upload_client.get_part_upload_url.side_effect = lambda *, file_id, part_no: (
        f"https://s3.invalid/part/{part_no}"
    )
    with NamedTemporaryFile() as f:
        uploader, pool = make_prefetch_uploader(Path(f.name), upload_client)
        processor = iter([(2, bytearray(b"part two"))])
        await uploader._upload_file_part(processor, pool)  # type: ignore[arg-type]

    assert upload_client.get_part_upload_url.call_args_list == [
        call(file_id=FILE_ID, part_no=1),
        call(file_id=FILE_ID, part_no=2),
    ]
    upload_client.upload_file_part.assert_awaited_once_with(
        file_id=FILE_ID,
        content=bytearray(b"part two"),
        part_no=2,
        url="https://s3.invalid/part/2",
    )


async def test_failed_encryption_cancels_url_request():
    """A failed encryption cancels the URL request it started."""
    url_requested = threading.Event()
    url_cancelled = asyncio.Event()

    async def get_part_upload_url(*, file_id, part_no):
        url_requested.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            url_cancelled.set()
            raise
        return "https://s3.invalid/part/1"

    def file_processor():
        """Fail once the URL request is under way."""
        assert url_requested.wait(timeout=5)
        raise OSError("disk gone")
        yield  # a generator that fails on its first step

    upload_client = AsyncMock()
    upload_client.get_part_upload_url.side_effect = get_part_upload_url
    with NamedTemporaryFile() as f:
        uploader, pool = make_prefetch_uploader(Path(f.name), upload_client)
        with pytest.raises(exceptions.UploadFileError, match="disk gone"):
            await uploader._upload_file_part(file_processor(), pool)
        await asyncio.wait_for(url_cancelled.wait(), timeout=5)

    upload_client.upload_file_part.assert_not_called()


async def test_fair_slots_cap_each_file_within_the_budget():
    """A file takes at most its own share of slots, and the budget caps all files."""
    budget = asyncio.Semaphore(3)
    first, second = FairSlots(budget, per_file=2), FairSlots(budget, per_file=2)

    await first.__aenter__()
    await first.__aenter__()
    blocked_by_share = asyncio.create_task(first.__aenter__())
    await second.__aenter__()
    blocked_by_budget = asyncio.create_task(second.__aenter__())
    await asyncio.sleep(0)
    assert not blocked_by_share.done()
    assert not blocked_by_budget.done()

    # A slot freed by the first file goes to the second, whose part waited longer
    await first.__aexit__()
    await asyncio.sleep(0)
    assert blocked_by_budget.done()
    assert not blocked_by_share.done()

    blocked_by_share.cancel()
    await asyncio.gather(blocked_by_share, return_exceptions=True)


async def test_fair_slots_give_the_file_slot_back_when_cancelled():
    """A part cancelled while it waits for the budget gives its file's slot back."""
    budget = asyncio.Semaphore(1)
    other, slots = FairSlots(budget, per_file=1), FairSlots(budget, per_file=1)
    await other.__aenter__()

    waiting = asyncio.create_task(slots.__aenter__())
    await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await other.__aexit__()

    # Both of the file's and the batch's slot are free again
    await asyncio.wait_for(slots.__aenter__(), timeout=1)
    await slots.__aexit__()
    assert budget._value == 1
