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
"""Functionality to encrypt files in chunks with Crypt4GH before upload."""

import base64
import contextlib
import math
import os
import queue
from collections.abc import Generator
from io import BufferedReader
from typing import Any, cast

import crypt4gh.header
import crypt4gh.lib
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from pydantic import SecretBytes

from ghga_connector import exceptions
from ghga_connector.config import get_crypt4gh_public_key
from ghga_connector.constants import ENVELOPE_SIZE
from ghga_connector.core.crypt.checksums import Checksums

FileProcessor = Generator[tuple[int, bytearray], Any, None]


SEGMENT_SIZE = crypt4gh.lib.SEGMENT_SIZE
NONCE_SIZE = 12
SEGMENT_OVERHEAD = crypt4gh.lib.CIPHER_DIFF
# The plaintext is read 64 segments (4 MiB) at a time, so that reading, hashing and
#  drawing nonces happen once per read rather than once per segment.
READ_BUFFER_SIZE = 64 * SEGMENT_SIZE


def _read_full(file: BufferedReader, buffer: memoryview) -> int:
    """Read into `buffer` until it is full or the file ends, and return the byte count.

    A single `readinto` may return less than asked before the end of the file, which
    would end a segment early.
    """
    filled = 0
    while filled < len(buffer):
        count = file.readinto(buffer[filled:])
        if not count:
            break
        filled += count
    return filled


class Crypt4GHEncryptor:
    """Handles on the fly encryption and checksum calculation"""

    def __init__(
        self,
        part_size: int,
        my_private_key: SecretBytes,
        file_size: int,
        storage_alias: str,
        part_buffers: queue.SimpleQueue[bytearray] | None = None,
    ):
        self._part_size = part_size
        self._my_private_key = my_private_key
        self._file_secret = os.urandom(32)
        self.checksums = Checksums()  # Updated as encryption takes place
        self._ciphertext_size = 0  # Updated as encryption takes place
        num_segments = math.ceil(file_size / SEGMENT_SIZE)

        # Expected ciphertext size is used to verify the final object size
        self.expected_ciphertext_size = (
            file_size + num_segments * SEGMENT_OVERHEAD + ENVELOPE_SIZE
        )

        # Spare part buffers, given back after their upload, for the next parts. The
        #  files of a batch share them, so a buffer is either in flight or spare, and
        #  their number stays within the parts in flight. Filled on the event loop and
        #  emptied on the encryption workers, hence the thread-safe queue.
        self._part_buffers: queue.SimpleQueue[bytearray] = (
            queue.SimpleQueue() if part_buffers is None else part_buffers
        )

        # Decode the Data Hub public key
        self._data_hub_public_key = base64.b64decode(
            get_crypt4gh_public_key(storage_alias)
        )

    def _create_envelope(self) -> bytes:
        """
        Gather file encryption/decryption secret and assemble a crypt4gh envelope using the
        server's private and the client's public key
        """
        keys = [(0, self._my_private_key.get_secret_value(), self._data_hub_public_key)]
        header_content = crypt4gh.header.make_packet_data_enc(0, self._file_secret)
        header_packets = crypt4gh.header.encrypt(header_content, keys)
        header_bytes = crypt4gh.header.serialize(header_packets)
        return header_bytes

    def get_ciphertext_size(self) -> int:
        """Get the size of the entire encrypted object (content + envelope)."""
        return self._ciphertext_size

    def give_back(self, part: bytearray) -> None:
        """Hand back a part's buffer for a later part to reuse.

        Call this only once the part's upload and hashes are done, because a later
        part overwrites the buffer. A last part shorter than the part size is not kept.
        """
        if len(part) == self._part_size:
            self._part_buffers.put(part)

    def _new_part(self) -> bytearray:
        """Return the buffer for the next part, sized to what is left of the file.

        The last part gets its exact size, so no buffer is ever trimmed in place,
        which a reused one with a view still open on it would not allow. A reused
        buffer is overwritten in full before it is yielded.

        A full-size buffer is allocated only once no spare one is left, and a spare
        one of another file's part size is dropped. The last part drops a spare one
        for its own. So the buffers never outnumber the parts in flight.
        """
        left = self.expected_ciphertext_size - self._ciphertext_size
        if 0 < left < self._part_size:
            with contextlib.suppress(queue.Empty):
                self._part_buffers.get_nowait()
            return bytearray(left)
        while True:
            try:
                buffer = self._part_buffers.get_nowait()
            except queue.Empty:
                return bytearray(self._part_size)
            if len(buffer) == self._part_size:
                return buffer

    def _finish_part(self, view: memoryview, size: int) -> bytearray:
        """Release the view on a finished part, and return the part cut to `size`,
        counted toward the ciphertext size.

        The view is the encryptor's only reference to the part, so a part dropped from
        the spare buffers after it was yielded is freed at once. Its hashes are left
        to the upload, so that they do not hold up the encryption.
        """
        part = cast(bytearray, view.obj)
        view.release()
        if size < len(part):
            part = part[:size]
        self._ciphertext_size += len(part)
        return part

    def process_file(self, *, file: BufferedReader) -> FileProcessor:
        """Encrypt the file part by part, yielding each part's number and content.

        The plaintext is read `READ_BUFFER_SIZE` at a time into one reused buffer,
        and each segment is encrypted straight into the current part behind its
        nonce. Only a segment that crosses the end of a part goes through a scratch
        buffer, to be split between that part and the next.
        """
        cipher = ChaCha20Poly1305(self._file_secret)
        plain = memoryview(bytearray(READ_BUFFER_SIZE))
        scratch = memoryview(bytearray(SEGMENT_SIZE + SEGMENT_OVERHEAD))

        view = memoryview(self._new_part())
        envelope = self._create_envelope()
        view[: len(envelope)] = envelope
        pos = len(envelope)
        # S3 part numbers must be sequential, starting at 1
        part_number = 0

        while read := _read_full(file, plain):
            self.checksums.update_decrypted_sha256(plain[:read])
            segment_count = math.ceil(read / SEGMENT_SIZE)
            nonces = os.urandom(NONCE_SIZE * segment_count)
            for index in range(segment_count):
                start = index * SEGMENT_SIZE
                segment = plain[start : min(start + SEGMENT_SIZE, read)]
                size = len(segment) + SEGMENT_OVERHEAD
                nonce = nonces[index * NONCE_SIZE : (index + 1) * NONCE_SIZE]
                if pos == len(view):
                    # The next part is only taken once there is something to put in
                    #  it, so a file that ends with a full part takes no buffer more
                    part_number += 1
                    yield part_number, self._finish_part(view, pos)
                    view = memoryview(self._new_part())
                    pos = 0
                if len(view) - pos >= size:
                    view[pos : pos + NONCE_SIZE] = nonce
                    cipher.encrypt_into(
                        nonce, segment, None, view[pos + NONCE_SIZE : pos + size]
                    )
                    pos += size
                else:
                    # The segment crosses the end of the part: split it
                    scratch[:NONCE_SIZE] = nonce
                    cipher.encrypt_into(nonce, segment, None, scratch[NONCE_SIZE:size])
                    head = len(view) - pos
                    view[pos:] = scratch[:head]
                    part_number += 1
                    yield part_number, self._finish_part(view, len(view))
                    view = memoryview(self._new_part())
                    pos = size - head
                    view[:pos] = scratch[head:size]

        # The last part holds what is left. It is full unless the file is shorter than
        #  announced, which the size check below then reports.
        part_number += 1
        yield part_number, self._finish_part(view, pos)

        # Finally, verify the encrypted size and raise an error if it doesn't match.
        if self._ciphertext_size != self.expected_ciphertext_size:
            raise exceptions.CiphertextSizeMismatch(
                actual_ciphertext_size=self._ciphertext_size,
                expected_ciphertext_size=self.expected_ciphertext_size,
            )
