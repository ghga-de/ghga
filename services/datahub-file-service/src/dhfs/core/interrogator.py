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

"""Core logic for file re-encryption and interrogation"""

import asyncio
import contextvars
import functools
import io
import logging
import os
from collections.abc import AsyncGenerator, Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from math import ceil
from typing import Any, cast
from uuid import UUID, uuid4

import crypt4gh.header
import crypt4gh.lib
from crypt4gh.keys import get_private_key
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from pydantic import UUID4, SecretBytes

from dhfs.adapters.outbound.http import ConnectionFailedError
from dhfs.config import Config
from dhfs.constants import (
    ENCRYPTION_SECRET_LENGTH,
    LEASE_RENEWAL_INTERVAL_SECONDS,
    NONCE_LENGTH,
    SEGMENT_OVERHEAD,
    TAG_LENGTH,
)
from dhfs.core.checksums import Checksums
from dhfs.core.models import FileUpload, InterrogationReport, PartRange
from dhfs.core.timings import PartTimings
from dhfs.ports.outbound.central import CentralClientPort
from dhfs.ports.outbound.interrogator import InterrogatorPort
from dhfs.ports.outbound.s3 import S3ClientPort
from hexkit.utils import now_utc_ms_prec

log = logging.getLogger(__name__)

# Buffer types the crypto helpers accept. They read through a memoryview, so any
#  contiguous bytes-like object works and no conversion is needed at the call site.
type ByteBuffer = bytes | bytearray | memoryview

# Crypto and hashing run off the loop: a part's decrypt/re-encrypt/verify chain has no
#  `await` in it and would block S3 ops. Two workers benchmarked best.
CRYPTO_THREAD_COUNT = 2


@dataclass(frozen=True)
class _PartContext:
    """Everything the per-part helpers need besides the buffers and secrets."""

    file_upload: FileUpload
    part_range: PartRange
    part_no: int
    new_object_id: str
    timings: PartTimings

    @property
    def file_id(self) -> UUID4:
        """The ID of the file this part belongs to."""
        return self.file_upload.id

    @property
    def log_extra(self) -> dict:
        """Structured logging fields identifying this part."""
        return {
            "file_id": self.file_upload.id,
            "inbox_object_id": str(self.file_upload.object_id),
            "reencrypted_object_id": self.new_object_id,
            "file_part_number": self.part_no,
            "content_range": f"{self.part_range.start}-{self.part_range.stop}",
        }


@dataclass(frozen=True)
class _ReencryptedFile:
    """What the success report needs from a finished re-encryption."""

    object_id: UUID4
    secret: SecretBytes
    checksums: Checksums
    timings: PartTimings


def _flatten_exception_group(error: BaseException) -> list[BaseException]:
    """Flatten a (possibly nested) ExceptionGroup into a list of leaf exceptions."""
    if isinstance(error, BaseExceptionGroup):
        return [
            leaf
            for child in error.exceptions
            for leaf in _flatten_exception_group(child)
        ]
    return [error]


def _translate_s3_error(
    error: S3ClientPort.S3Error,
) -> InterrogatorPort.CriticalError | InterrogatorPort.InconclusiveError:
    """Map an S3 error onto the interrogation error of matching severity."""
    if isinstance(error, S3ClientPort.CriticalS3Error):
        return InterrogatorPort.CriticalError(error)
    return InterrogatorPort.InconclusiveError(error)


def _most_significant_error(group: BaseExceptionGroup) -> BaseException:
    """Pick the error to surface when several parts fail concurrently.

    A CriticalError has to stop the interrogation and a ConclusiveError has to fail
    the file outright, so neither may be masked by an InconclusiveError that would
    merely schedule a retry.

    An error of none of those types is wrapped as an InconclusiveError rather than
    surfaced raw, which would escape every handler and end the round, so DHFS would
    wait a full poll interval before claiming the next file.
    This matches how the crypto stages already treat a failure they do not recognise:
    DHFS cannot say the file is bad, only that this attempt did not conclude, so the
    file is retried on the next run.
    """
    errors = _flatten_exception_group(group)
    for error_type in (
        InterrogatorPort.CriticalError,
        InterrogatorPort.ConclusiveError,
        InterrogatorPort.InconclusiveError,
    ):
        for error in errors:
            if isinstance(error, error_type):
                return error

    return InterrogatorPort.InconclusiveError(errors[0])


@contextmanager
def _collapsing_error_groups() -> Generator[None]:
    """Reduce a TaskGroup's ExceptionGroup to the single error worth surfacing.

    Only `ExceptionGroup` is caught, never `BaseExceptionGroup`. A group carrying a
    `CancelledError` - or a `KeyboardInterrupt`, or a `SystemExit` - propagates
    untouched, so a concurrent retryable failure can never mask a shutdown signal by
    outranking it.
    """
    try:
        yield
    except ExceptionGroup as group:
        raise _most_significant_error(group) from group


class Interrogator(InterrogatorPort):
    """Inspects and re-encrypts newly uploaded files"""

    def __init__(
        self,
        *,
        config: Config,
        central_client: CentralClientPort,
        s3_client: S3ClientPort,
    ):
        """Initialize the Interrogator"""
        self._storage_alias = config.storage_alias
        self._interrogation_bucket_id = config.interrogation_bucket_id
        self._central_client = central_client
        passphrase = config.data_hub_crypt4gh_private_key_passphrase
        self._data_hub_private_key = SecretBytes(
            get_private_key(
                config.data_hub_crypt4gh_private_key_path,
                lambda: passphrase.get_secret_value() if passphrase else None,
            )
        )
        self._s3_client = s3_client
        self._max_concurrent_parts = config.max_concurrent_parts
        self._crypto_executor = ThreadPoolExecutor(
            max_workers=CRYPTO_THREAD_COUNT, thread_name_prefix="dhfs-crypto"
        )

    def close(self) -> None:
        """Shut the crypto thread pool down. Safe to call more than once."""
        self._crypto_executor.shutdown(wait=False)

    async def _run_crypto(self, func: Callable[..., Any], /, *args, **kwargs) -> Any:
        """Run a blocking crypto/hashing call on the dedicated pool.

        Mirrors `asyncio.to_thread`, including the context propagation, but targets
        `_crypto_executor`. A private pool is what caps crypto at CRYPTO_THREAD_COUNT
        GIL-competing threads while leaving the loop's default executor - which
        hexkit's S3 provider uses for its boto3 presigns - free to run alongside it.
        """
        loop = asyncio.get_running_loop()
        context = contextvars.copy_context()
        return await loop.run_in_executor(
            self._crypto_executor, functools.partial(context.run, func, *args, **kwargs)
        )

    async def interrogate_new_files(self) -> bool:
        """Claim the next waiting file from the GHGA Central API and re-encrypt it.

        This method handles InterrogationError exceptions by reporting failures to the
        Central API. CantCompleteError exceptions propagate up to the caller.

        Returns `True` if a file was claimed, and `False` if there wasn't any file
        waiting or the claim attempt failed.

        Raises:
        - CantCompleteError if an error prevents interrogation from completing (e.g., network issues, S3 unavailable).
        """
        file = await self._claim_file()
        if file is None:
            return False

        # A CriticalError is left uncaught, so that it stops DHFS (intentionally)
        try:
            await self._check_file_is_in_inbox(file=file)
            await self.interrogate_file(file)
        except self.ConclusiveError as err:
            reason = getattr(err, "reason", None) or "Unexpected error"
            # Errors in .report_failure() are logged without re-raising, because
            #  the solution to the error is simply to move on to the next file
            if not await self.report_failure(file_id=file.id, reason=reason):
                # Without a report, the file is only freed by a release
                await self._release_file(file_id=file.id)
        except self.InconclusiveError as err:
            # This includes a refused renewal, after which the work was cancelled
            log.warning(
                "File %s: Unable to conclusively process file - will retry later. Reason: %s",
                file.id,
                err,
            )
            await self._release_file(file_id=file.id)
        return True

    async def _release_file(self, *, file_id: UUID4) -> None:
        """Hand the file back, so it can be claimed again after a backoff.

        Errors are logged but not raised, so they neither replace the error that
        ended the work on the file nor stop DHFS. The file then waits out its lease.
        """
        try:
            await self._central_client.release_file(file_id=file_id)
        except Exception as err:
            log.warning(
                "File %s: Unable to release the file - it can be claimed again once"
                + " its lease expires. Reason: %s",
                file_id,
                err,
            )

    async def _check_file_is_in_inbox(self, *, file: FileUpload) -> None:
        """Verify that the file exists in the inbox before processing it.

        Raises:
        - InconclusiveError if the file is absent, or if S3 could not answer.
        - CriticalError if S3 reports a problem that stops DHFS.
        """
        try:
            is_in_inbox = await self._s3_client.get_is_file_in_inbox(file=file)
        except S3ClientPort.S3Error as err:
            raise _translate_s3_error(err) from err

        if not is_in_inbox:
            raise self.InconclusiveError(
                f"The file {file.id}, under object ID {file.object_id} was not"
                + " found in the inbox"
            )

    async def _claim_file(self) -> FileUpload | None:
        """Claim the next waiting file.

        Returns None if no file is waiting, or if the claim failed for a reason that
        simply calls for trying again on the next run.

        Raises:
        - CriticalError if the Central API rejects this version of DHFS.
        """
        try:
            return await self._central_client.claim_file()
        except CentralClientPort.UpgradeRequiredError as err:
            raise self.CriticalError(err) from err
        except ConnectionFailedError as err:
            log.error("Unable to reach the GHGA Central API (%s).", str(err))
        except CentralClientPort.CentralAPIError as err:
            log.error("The GHGA Central API returned an error response: %s", err)
        except CentralClientPort.ResponseFormatError as err:
            log.error(
                "The GHGA Central API returned an unrecognized response format: %s", err
            )
        return None

    async def _fetch_original_secret(self, *, file_upload: FileUpload) -> SecretBytes:
        """Fetch the original file encryption secret.

        Raises:
        - InconclusiveError if the file doesn't exist in the inbox or if the download
            request fails.
        - FileEnvelopeDecryptionError if the Crypt4GH envelope cannot be decrypted or
            if the secrets list returned by Crypt4GH is not 1 element long.
        """
        try:
            envelope = await self._s3_client.fetch_file_content_range(
                bucket_id=file_upload.bucket_id,
                object_id=str(file_upload.object_id),
                start=0,
                stop=file_upload.offset,
            )
        except S3ClientPort.S3Error as err:
            raise _translate_s3_error(err) from err

        try:
            return self._extract_secret(envelope=envelope)
        except ValueError as err:
            # Failed to decrypt envelope - interrogation failed - no cleanup needed
            raise self.FileEnvelopeDecryptionError() from err

    def _extract_secret(self, *, envelope: bytes) -> SecretBytes:
        """Extract file encryption/decryption secret from envelope.

        Raises:
        - ValueError if the envelope cannot be decrypted with the data hub's private
            key or if the secrets list returned by Crypt4GH is not 1 element long.
        """
        envelope_stream = io.BytesIO(envelope)
        keys = [(0, self._data_hub_private_key.get_secret_value(), None)]
        session_keys, _ = crypt4gh.header.deconstruct(
            infile=envelope_stream, keys=keys, sender_pubkey=None
        )
        if (count := len(session_keys)) != 1:
            raise ValueError(f"Expected session key count to be 1, not {count}")

        # crypt4gh v1.8.6 returns session key as bytearray instead of bytes
        return SecretBytes(bytes(session_keys[0]))

    def _decrypt_part(
        self, *, encrypted_part: ByteBuffer, secret: SecretBytes
    ) -> bytearray:
        """Decrypt an encrypted file part with the given key.

        The output buffer is sized up front: each segment sheds SEGMENT_OVERHEAD bytes.

        Raises DecryptionError if decryption fails or if the input is not framed the
        way that sizing assumes.
        """
        part_size = len(encrypted_part)
        segments = ceil(part_size / crypt4gh.lib.CIPHER_SEGMENT_SIZE)

        try:
            # Sizing happens inside the try so that a malformed part fails as a
            #  DecryptionError like any other bad input, rather than escaping as a
            #  bare ValueError that the caller would misread as merely retryable.
            plaintext_size = part_size - SEGMENT_OVERHEAD * segments
            if plaintext_size < 0:
                raise ValueError(
                    f"A part of {part_size} bytes is too short to carry a Crypt4GH"
                    + " nonce and authentication tag"
                )
            buffer = bytearray(plaintext_size)
            source = memoryview(encrypted_part)
            target = memoryview(buffer)
            cipher = ChaCha20Poly1305(secret.get_secret_value())
            for segment in range(segments):
                read_position = segment * crypt4gh.lib.CIPHER_SEGMENT_SIZE
                nonce_end = read_position + NONCE_LENGTH
                segment_end = min(
                    read_position + crypt4gh.lib.CIPHER_SEGMENT_SIZE, part_size
                )
                write_position = segment * crypt4gh.lib.SEGMENT_SIZE
                plaintext_end = write_position + segment_end - nonce_end - TAG_LENGTH
                # Views in and out, so no segment is copied. decrypt_into rejects an
                #  output view of the wrong length, which is what guarantees the
                #  segments fill the buffer exactly instead of leaving trailing zeros.
                cipher.decrypt_into(
                    source[read_position:nonce_end],
                    source[nonce_end:segment_end],
                    None,
                    target[write_position:plaintext_end],
                )
            return buffer
        except Exception as err:
            # We do a catch-all here on purpose - decryption can raise several error types
            raise self.DecryptionError() from err

    def _reencrypt_part(
        self, *, decrypted_part: ByteBuffer, new_secret: SecretBytes
    ) -> bytearray:
        """Re-encrypt a decrypted file part using a new secret.

        Each segment is encrypted from a view of the input straight into the output
        buffer, which is returned as it is.

        May raise exceptions from cryptography if re-encryption fails.
        """
        part_size = len(decrypted_part)
        segments = ceil(part_size / crypt4gh.lib.SEGMENT_SIZE)
        buffer = bytearray(part_size + SEGMENT_OVERHEAD * segments)
        cipher = ChaCha20Poly1305(new_secret.get_secret_value())
        nonces = os.urandom(NONCE_LENGTH * segments)

        source = memoryview(decrypted_part)
        target = memoryview(buffer)
        for segment in range(segments):
            read_position = segment * crypt4gh.lib.SEGMENT_SIZE
            chunk = source[read_position : read_position + crypt4gh.lib.SEGMENT_SIZE]
            write_position = segment * crypt4gh.lib.CIPHER_SEGMENT_SIZE
            nonce_end = write_position + NONCE_LENGTH
            nonce = target[write_position:nonce_end]
            nonce[:] = nonces[segment * NONCE_LENGTH : (segment + 1) * NONCE_LENGTH]
            cipher.encrypt_into(
                nonce,
                chunk,
                None,
                target[nonce_end : nonce_end + len(chunk) + TAG_LENGTH],
            )

        return buffer

    async def _download_part(self, ctx: _PartContext) -> bytes:
        """Download a single encrypted part, translating S3 errors."""
        file_upload = ctx.file_upload
        try:
            with ctx.timings.measure_stage("download"):
                return await self._s3_client.fetch_file_content_range(
                    bucket_id=file_upload.bucket_id,
                    object_id=str(file_upload.object_id),
                    start=ctx.part_range.start,
                    stop=ctx.part_range.stop,
                )
        except S3ClientPort.S3Error as err:
            log.warning(
                "File %s: Failed to download part number %i.",
                ctx.file_id,
                ctx.part_no,
                extra=ctx.log_extra,
            )
            raise _translate_s3_error(err) from err

    async def _upload_part(
        self, ctx: _PartContext, *, upload_id: str, part_md5: bytes, part: bytearray
    ) -> None:
        """Upload a single re-encrypted part, translating S3 errors."""
        try:
            with ctx.timings.measure_stage("upload"):
                await self._s3_client.upload_file_part(
                    upload_id=upload_id,
                    object_id=ctx.new_object_id,
                    part_no=ctx.part_no,
                    part_md5=part_md5,
                    part=part,
                )
        except S3ClientPort.S3Error as err:
            raise _translate_s3_error(err) from err
        log.debug(
            "File %s: Uploaded S3 part %i.",
            ctx.file_id,
            ctx.part_no,
            extra=ctx.log_extra,
        )

    async def _crypto_stage(
        self,
        ctx: _PartContext,
        *,
        stage: str,
        failure_message: str,
        func: Callable[..., Any],
        propagate: tuple[type[BaseException], ...] = (),
        **kwargs,
    ) -> Any:
        """Run one crypto stage on the pool, timing it and normalising its failures.

        Errors matching `propagate` keep their severity; anything else becomes an
        InconclusiveError, so an unrecognised failure schedules a retry.
        """
        try:
            with ctx.timings.measure_stage(stage):
                return await self._run_crypto(func, **kwargs)
        except Exception as err:
            log.warning(failure_message, ctx.file_id, extra=ctx.log_extra)
            if propagate and isinstance(err, propagate):
                raise
            raise self.InconclusiveError(err) from err

    async def _decrypt_stage(
        self, ctx: _PartContext, *, encrypted_part: ByteBuffer, secret: SecretBytes
    ) -> bytearray:
        """Decrypt a part on the crypto pool, keeping the loop free for S3.

        A part that will not decrypt is the source file's problem, so it fails the file.
        """
        return await self._crypto_stage(
            ctx,
            stage="decrypt",
            failure_message="File %s: Failed to decrypt a file part.",
            func=self._decrypt_part,
            propagate=(self.InconclusiveError, self.ConclusiveError),
            encrypted_part=encrypted_part,
            secret=secret,
        )

    async def _reencrypt_stage(
        self, ctx: _PartContext, *, decrypted_part: ByteBuffer, secret: SecretBytes
    ) -> bytearray:
        """Re-encrypt a part under the new secret, on the crypto pool."""
        return await self._crypto_stage(
            ctx,
            stage="reencrypt",
            failure_message="File %s: Failed to re-encrypt a file part.",
            func=self._reencrypt_part,
            decrypted_part=decrypted_part,
            new_secret=secret,
        )

    async def _verify_part(
        self, ctx: _PartContext, *, reencrypted_part: ByteBuffer, secret: SecretBytes
    ) -> bytearray:
        """Decrypt a re-encrypted part again to prove the round-trip was lossless.

        This pass is what makes the re-encryption self-checking, so its output - not
        the original plaintext - is what feeds the whole-file checksum. Unlike the
        first decrypt, a failure here is ours and merely earns a retry.
        """
        return await self._crypto_stage(
            ctx,
            stage="verify",
            failure_message="File %s: A file part seems incorrectly re-encrypted.",
            func=self._decrypt_part,
            encrypted_part=reencrypted_part,
            secret=secret,
        )

    async def _prepare_part(
        self, ctx: _PartContext, *, old_secret: SecretBytes, new_secret: SecretBytes
    ) -> tuple[bytearray, tuple[bytes, bytes]]:
        """Produce the bytes to upload for one part, plus their (md5, sha256) digests.

        Each `del` drops a buffer the moment the next stage stops needing it, holding
        peak memory to the three parts per slot that `max_concurrent_parts` documents.
        """
        encrypted_part = await self._download_part(ctx)
        decrypted_part = await self._decrypt_stage(
            ctx, encrypted_part=encrypted_part, secret=old_secret
        )
        del encrypted_part

        reencrypted_part = await self._reencrypt_stage(
            ctx, decrypted_part=decrypted_part, secret=new_secret
        )
        del decrypted_part

        # Digesting a part blocks for tens of milliseconds, so it goes to the pool.
        part_digests = await self._crypto_stage(
            ctx,
            stage="digest",
            failure_message="File %s: Failed to digest a re-encrypted file part.",
            func=Checksums.digest_encrypted_part,
            part=reencrypted_part,
        )
        return reencrypted_part, part_digests

    async def _process_file_parts(
        self,
        *,
        file_upload: FileUpload,
        new_object_id: str,
        upload_id: str,
        old_secret: SecretBytes,
        new_secret: SecretBytes,
    ) -> tuple[Checksums, PartTimings]:
        """Perform the decrypt/re-encrypt/decrypt/upload cycle on each file part.

        `max_concurrent_parts` workers draw part ranges from a shared iterator; the
        stages within a part run in order. Only one file is in flight at a time, so
        that pool is this file's whole budget - memory, live tasks and S3 transfers.

        Returns the `Checksums` object containing the checksums calculated during
        the file processing, and the `PartTimings` of the parts phase. All error translation is done
        here, but all S3 cleanup is handled from the calling function,
        `interrogate_file()`.

        Raises:
        - DecryptionError if a file part cannot be decrypted.
        - InconclusiveError if a part cannot be downloaded, re-encrypted or uploaded.
        - CriticalError if S3 reports a problem that stops DHFS.
        """
        checksums = Checksums()
        file_id = file_upload.id
        part_ranges = list(file_upload.calc_encrypted_part_ranges())

        # The whole-file sha256 is order-dependent, so each part waits for its
        #  predecessor to be folded in before folding itself in and releasing the next.
        hashed: list[asyncio.Event] = [asyncio.Event() for _ in part_ranges]

        timings = PartTimings()

        async def _handle_part(
            index: int, part_range: PartRange
        ) -> tuple[bytes, bytes]:
            """Process one part, returning its (md5, sha256) digests."""
            part_no = index + 1

            log.debug("File %s: Processing part %s.", file_id, part_no)
            ctx = _PartContext(
                file_upload=file_upload,
                part_range=part_range,
                part_no=part_no,
                new_object_id=new_object_id,
                timings=timings,
            )

            reencrypted_part, part_digests = await self._prepare_part(
                ctx, old_secret=old_secret, new_secret=new_secret
            )
            verified_part = await self._verify_part(
                ctx, reencrypted_part=reencrypted_part, secret=new_secret
            )

            # Parts are dealt from `pending` in index order and a worker holds one
            #  at a time, so a predecessor is always either already folded or in
            #  flight in another worker. That is what keeps this wait deadlock-free:
            #  it can only ever wait on a part that is progressing.
            if index:
                await hashed[index - 1].wait()
            with timings.measure_stage("fold"):
                await self._run_crypto(checksums.update_unencrypted, verified_part)
            hashed[index].set()
            del verified_part

            part_md5, _ = part_digests
            await self._upload_part(
                ctx, upload_id=upload_id, part_md5=part_md5, part=reencrypted_part
            )
            return part_digests

        # The worker count *is* the budget: it bounds live tasks, parts in flight and
        #  peak memory, with no coroutine per part up front. A semaphore would be inert.
        pending = enumerate(part_ranges)
        digests: list[tuple[bytes, bytes] | None] = [None] * len(part_ranges)
        worker_count = min(self._max_concurrent_parts, len(part_ranges))

        async def _part_worker() -> None:
            """Take and process part ranges until the shared iterator runs out."""
            while True:
                try:
                    index, part_range = next(pending)
                except StopIteration:
                    return
                digests[index] = await _handle_part(index, part_range)

        with timings.measure_wall_time(), _collapsing_error_groups():
            async with asyncio.TaskGroup() as task_group:
                for _ in range(worker_count):
                    task_group.create_task(_part_worker())

        # The group only exits cleanly once every part is done, so there are no holes.
        checksums.set_encrypted_parts(cast(list[tuple[bytes, bytes]], digests))

        self._log_part_metrics(
            file_upload=file_upload,
            part_count=len(part_ranges),
            timings=timings,
        )
        return checksums, timings

    def _log_part_metrics(
        self,
        *,
        file_upload: FileUpload,
        part_count: int,
        timings: PartTimings,
    ) -> None:
        """Log throughput metrics for a completed file."""
        size_mib = file_upload.decrypted_size / (1024**2)

        def _throughput(elapsed: float) -> int:
            return round(size_mib / elapsed) if elapsed > 0 else 0

        metrics: dict[str, float | int] = {
            "part_count": part_count,
            "max_concurrent_parts": self._max_concurrent_parts,
        }
        for stage, elapsed in timings.stages.items():
            metrics[f"{stage}_s"] = round(elapsed, 3)
            metrics[f"{stage}_mib_per_s"] = _throughput(elapsed)

        # Stage times overlap across parts, so only wall time is the real duration.
        metrics["stage_total_s"] = round(timings.stage_total, 3)
        metrics["total_s"] = timings.wall_time_seconds
        metrics["total_mib_per_s"] = _throughput(timings.wall_time)

        log.info(
            "File %s: Re-encryption process complete. See log details for metrics.",
            file_upload.id,
            extra=metrics,
        )

    async def interrogate_file(self, file_upload: FileUpload) -> bool:
        """Inspect and re-encrypt a newly uploaded file, renewing its lease meanwhile.

        Returns whether the Central API accepted the success report.

        Raises:
        - FileEnvelopeDecryptionError if the Crypt4GH envelope cannot be decrypted.
        - DecryptionError if a file part cannot be decrypted.
        - ChecksumMismatchError if checksums don't match expected values.
        - InconclusiveError if the Central API refuses to renew the lease, or if an
            error prevents interrogation from completing.
        - CriticalError if DHFS should stop, e.g. because the Central API rejects
            this version of DHFS.
        """
        async with self._renewing_lease(file_id=file_upload.id):
            reencrypted_file = await self._reencrypt_file(file_upload=file_upload)

        # Issue report to Central API containing new encryption secret and checksums
        log.debug(
            "File %s: S3 ETag check passed - submitting success report.",
            file_upload.id,
        )
        return await self.report_success(
            file_id=file_upload.id,
            bucket_id=self._interrogation_bucket_id,
            object_id=reencrypted_file.object_id,
            secret=reencrypted_file.secret,
            encrypted_parts_md5=reencrypted_file.checksums.encrypted_md5,
            encrypted_parts_sha256=reencrypted_file.checksums.encrypted_sha256,
            encrypted_size=file_upload.encrypted_size - file_upload.offset,
            wall_time_seconds=reencrypted_file.timings.wall_time_seconds,
            stage_seconds=reencrypted_file.timings.stage_seconds,
        )

    @asynccontextmanager
    async def _renewing_lease(self, *, file_id: UUID4) -> AsyncGenerator[None]:
        """Renew the lease on the file in the background while the block runs.

        A refused renewal cancels the block, triggers cleanup, and then surfaces
        the error for the refused renewal.

        Raises:
        - InconclusiveError if the Central API refuses to renew the lease.
        - CriticalError if the Central API rejects this version of DHFS.
        """
        with _collapsing_error_groups():
            async with asyncio.TaskGroup() as task_group:
                renewal = task_group.create_task(
                    self._renew_lease_periodically(file_id=file_id)
                )
                try:
                    yield
                finally:
                    renewal.cancel()

    async def _renew_lease_periodically(self, *, file_id: UUID4) -> None:
        """Renew the lease on the file every `LEASE_RENEWAL_INTERVAL_SECONDS`, until
        cancelled.

        Raises:
        - InconclusiveError if the Central API refuses to renew the lease.
        - CriticalError if the Central API rejects this version of DHFS.
        """
        while True:
            await asyncio.sleep(LEASE_RENEWAL_INTERVAL_SECONDS)
            try:
                await self._central_client.renew_lease(file_id=file_id)
            except CentralClientPort.RenewalRefusedError as err:
                # Another instance may hold the file now, so the work has to stop
                raise self.InconclusiveError(err) from err
            except CentralClientPort.UpgradeRequiredError as err:
                raise self.CriticalError(err) from err
            except Exception as err:
                # The lease outlasts several failed renewals, so the work goes on
                log.warning(
                    "File %s: Unable to renew the lease - will try again in %i"
                    + " seconds. Reason: %s",
                    file_id,
                    LEASE_RENEWAL_INTERVAL_SECONDS,
                    err,
                )

    def _get_new_object_id(self, *, file_upload: FileUpload) -> str:
        """Return the ID to write the re-encrypted object under.

        That is the ID FIS issued with the claim. A FIS that predates issuing IDs
        sends none, and then a random one is drawn.
        """
        extra = {
            "file_id": file_upload.id,
            "inbox_object_id": file_upload.object_id,
        }
        if file_upload.reencrypted_object_id is not None:
            new_object_id = str(file_upload.reencrypted_object_id)
            log.debug(
                "File %s: Using the issued object ID %s.",
                file_upload.id,
                new_object_id,
                extra={**extra, "reencrypted_object_id": new_object_id},
            )
            return new_object_id

        new_object_id = str(uuid4())
        log.warning(
            "File %s: The claim response carries no re-encrypted object ID, so"
            + " %s was generated. FIS doesn't know this object until it receives"
            + " the success report.",
            file_upload.id,
            new_object_id,
            extra={**extra, "reencrypted_object_id": new_object_id},
        )
        return new_object_id

    async def _reencrypt_file(self, *, file_upload: FileUpload) -> _ReencryptedFile:
        """Re-encrypt a newly uploaded file into the interrogation bucket.

        Returns the basic information required for the successful InterrogationReport,
        including the encryption secret, object ID, timings, and checksums.

        Raises:
        - FileEnvelopeDecryptionError if the Crypt4GH envelope cannot be decrypted.
        - DecryptionError if a file part cannot be decrypted.
        - ChecksumMismatchError if checksums don't match expected values.
        - InconclusiveError if an error prevents interrogation from completing.
        - CriticalError if an S3 error should stop DHFS.
        """
        # Extract the file encryption secret and content offset
        log.debug(
            "File %s: Fetching original symmetric encryption secret from file envelope.",
            file_upload.id,
        )
        # Error handling performed inside ._fetch_original_secret()
        old_secret = await self._fetch_original_secret(file_upload=file_upload)

        new_object_id = self._get_new_object_id(file_upload=file_upload)

        # Initiate multipart upload
        try:
            upload_id = await self._s3_client.init_interrogation_bucket_upload(
                object_id=new_object_id
            )
            log.info(
                "File %s: Created multipart upload.",
                file_upload.id,
                extra={"reencrypted_object_id": new_object_id, "upload_id": upload_id},
            )
        except S3ClientPort.S3Error as err:
            raise _translate_s3_error(err) from err

        # Generate new file encryption secret
        new_secret = SecretBytes(os.urandom(ENCRYPTION_SECRET_LENGTH))
        log.debug("File %s: Generated new encryption secret.", file_upload.id)

        # Every exit from here has to abort an incomplete upload because orphaned MPU
        #  cleanup is not currently safe with multiple DHFS instances.
        upload_completed = False
        try:
            # Re-encrypt and upload file parts, obtaining the checksums for the decrypted
            #  and re-encrypted content
            log.info(
                "File %s: Starting decryption/re-encryption process.",
                file_upload.id,
            )
            # Error translation handled inside ._process_file_parts()
            checksums, timings = await self._process_file_parts(
                file_upload=file_upload,
                new_object_id=new_object_id,
                upload_id=upload_id,
                old_secret=old_secret,
                new_secret=new_secret,
            )

            # Compare final decrypted content checksum with the user-reported value
            if checksums.unencrypted_sha256.hexdigest() != file_upload.decrypted_sha256:
                log.warning(
                    "File %s: Unable to re-encrypt: sha256 checksum of decrypted"
                    + " content doesn't match user-reported value.",
                    file_upload.id,
                )
                raise self.DecryptedChecksumMismatchError()

            # Complete upload
            log.debug(
                "File %s: Checksums match - completing multipart upload.",
                file_upload.id,
                extra={"file_id": file_upload.id, "upload_id": upload_id},
            )
            try:
                etag_of_reencrypted_obj = await self._s3_client.complete_upload(
                    upload_id=upload_id,
                    object_id=new_object_id,
                    part_count=len(checksums.encrypted_md5),
                )
                log.debug(
                    "File %s: Multipart upload %s for object ID %s completed.",
                    file_upload.id,
                    upload_id,
                    new_object_id,
                )
            except S3ClientPort.CriticalS3Error as err:
                raise self.CriticalError(err) from err
            except S3ClientPort.S3Error as err:
                raise self.InconclusiveError(err) from err

            upload_completed = True
        finally:
            if not upload_completed:
                await self._clean_up_upload(
                    upload_id=upload_id, object_id=new_object_id, file_id=file_upload.id
                )

        # Check integrity of final object in S3
        if checksums.encrypted_checksum_for_s3() != etag_of_reencrypted_obj:
            log.warning(
                "File %s: The S3 ETag (MD5 checksum) doesn't match the locally calculated value.",
                file_upload.id,
                extra={
                    "file_id": file_upload.id,
                    "inbox_object_id": file_upload.object_id,
                    "reencrypted_object_id": new_object_id,
                },
            )
            try:
                await self._s3_client.remove_file(object_id=new_object_id)
            except Exception as exc:
                # Don't re-raise this error because we'll raise a different error below
                log.error(
                    "File %s: Cleanup failed: %s",
                    file_upload.id,
                    exc,
                    extra={
                        "file_id": file_upload.id,
                        "reencrypted_object_id": new_object_id,
                    },
                )
            else:
                log.info(
                    "File %s: Removed object from the '%s' bucket - cleanup complete.",
                    file_upload.id,
                    self._interrogation_bucket_id,
                    extra={
                        "file_id": file_upload.id,
                        "reencrypted_object_id": new_object_id,
                    },
                )

            # This is a problem on our end:
            raise self.InconclusiveError(
                "Encrypted content checksum did not match the expected value. This"
                + " indicates that the data S3 received from DHFS is not what DHFS"
                + " intended to send. This will likely be resolved simply by letting"
                + " DHFS try to process the file again. Nothing else needs to be done."
            )

        return _ReencryptedFile(
            object_id=UUID(new_object_id),
            secret=new_secret,
            checksums=checksums,
            timings=timings,
        )

    async def _clean_up_upload(self, *, upload_id: str, object_id: str, file_id: UUID4):
        """Abort the upload and log but otherwise suppress any errors.

        This method is only called as part of a cleanup process, so there is an
        error already being handled outside of this method. That is why the S3Error
        is only logged.
        """
        try:
            await self._s3_client.abort_upload(upload_id=upload_id, object_id=object_id)
        except S3ClientPort.S3Error as abort_err:
            # Log error but don't raise in order to preserve original error
            log.error(abort_err)
        else:
            log.info(
                "File %s: Aborted upload as part of cleanup (if upload existed).",
                file_id,
                extra={"file_id": file_id, "upload_id": upload_id},
            )

    async def report_success(  # noqa: PLR0913
        self,
        *,
        file_id: UUID4,
        bucket_id: str,
        object_id: UUID4,
        secret: SecretBytes,
        encrypted_parts_md5: list[bytes],
        encrypted_parts_sha256: list[bytes],
        encrypted_size: int,
        wall_time_seconds: float | None = None,
        stage_seconds: dict[str, float] | None = None,
    ) -> bool:
        """Submit an InterrogationReport for a successful interrogation, and return
        whether the Central API accepted it.

        Submission errors are logged but not raised; the re-encrypted file is
        left in the interrogation bucket regardless of outcome so that it is not
        re-processed with a different secret on the next invocation.
        """
        report = InterrogationReport(
            file_id=file_id,
            storage_alias=self._storage_alias,
            bucket_id=bucket_id,
            object_id=object_id,
            interrogated_at=now_utc_ms_prec(),
            passed=True,
            secret=secret,
            encrypted_parts_md5=[h.hex() for h in encrypted_parts_md5],
            encrypted_parts_sha256=[h.hex() for h in encrypted_parts_sha256],
            encrypted_size=encrypted_size,
            wall_time_seconds=wall_time_seconds,
            stage_seconds=stage_seconds,
        )
        try:
            await self._central_client.submit_interrogation_report(report=report)
            return True
        except ConnectionFailedError as err:
            raise InterrogatorPort.InconclusiveError(
                "Unable to reach the GHGA Central API.",
            ) from err
        except CentralClientPort.UpgradeRequiredError as err:
            raise InterrogatorPort.CriticalError(err) from err
        # Unlike ConnectionFailedError (report definitely not delivered), these
        # errors require a completed HTTP round-trip, so Central may have processed
        # the report despite returning an error. Raising an InconclusiveError
        # would re-interrogate the file with a different secret (bad), so we log and let
        # the natural retry cycle handle it.
        except CentralClientPort.CentralAPIError as err:
            log.error(
                "File %s: The GHGA Central API returned an error response while"
                + " submitting the file processing report."
                + " DHFS will try re-processing this file later.",
                file_id,
                extra={"err_msg": str(err)},
            )
        except Exception as err:
            # Same reasoning as CentralAPIError above.
            log.error(
                "File %s: Failed to submit file processing report to GHGA Central."
                + " DHFS will try re-processing this file later.",
                file_id,
                extra={"err_msg": str(err)},
            )
        return False

    async def report_failure(self, *, file_id: UUID4, reason: str) -> bool:
        """Submit an InterrogationReport for an unsuccessful interrogation, and return
        whether the Central API accepted it.

        Submission errors are logged but not raised, so that the round ends
        normally and DHFS goes on to claim the next file. The caller releases the
        file when the report did not reach the Central API.
        """
        report = InterrogationReport(
            file_id=file_id,
            storage_alias=self._storage_alias,
            interrogated_at=now_utc_ms_prec(),
            passed=False,
            reason=reason,
        )
        try:
            await self._central_client.submit_interrogation_report(report=report)
            return True
        except CentralClientPort.UpgradeRequiredError as err:
            raise InterrogatorPort.CriticalError(err) from err
        except ConnectionFailedError as err:
            log.error(
                "File %s: Unable to reach the GHGA Central API while submitting the"
                + " file processing report. The file will be released, so it can be"
                + " processed again after a backoff.",
                file_id,
                extra={"err_msg": str(err)},
            )
        except CentralClientPort.CentralAPIError as err:
            log.error(
                "File %s: The GHGA Central API returned an error response while"
                + " submitting the file processing report. The file will be released,"
                + " so it can be processed again after a backoff.",
                file_id,
                extra={"err_msg": str(err)},
            )
        except Exception as err:
            # This is logged without re-raising, because the solution is simply
            #  to move on to the next file.
            log.error(
                "File %s: Failed to submit file processing report to GHGA Central."
                + " The file will be released, so it can be processed again after a"
                + " backoff.",
                file_id,
                extra={"err_msg": str(err)},
            )
        return False
