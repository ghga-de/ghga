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

"""Sign response bodies and verify them, as the WKVS and the Connector do (ADR-0053).

The signer signs the exact body bytes with an Ed25519 key and sends the signature
and the key ID in two headers. The verifier checks those headers against the body
bytes it received, before it parses them. Keys are passed around as the base64
encoding of their 32 raw bytes.
"""

import base64
import binascii
import hashlib
from collections.abc import Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

__all__ = [
    "KEY_ID_HEADER",
    "SIGNATURE_HEADER",
    "ResponseSignatureError",
    "UnknownSigningKeyError",
    "UntrustedResponseError",
    "decode_private_key",
    "decode_public_key",
    "key_id",
    "sign_body",
    "verify_body",
]

SIGNATURE_HEADER = "WKVS-Signature"
KEY_ID_HEADER = "WKVS-Key-ID"


class ResponseSignatureError(RuntimeError):
    """Raised when a response fails the signature check."""


class UnknownSigningKeyError(ResponseSignatureError):
    """Raised when a response names a key other than the trusted one."""

    def __init__(self, *, key_id: str):
        super().__init__(
            f"The response is signed with the key {key_id}, which is not the"
            + " trusted key."
        )
        self.key_id = key_id


class UntrustedResponseError(ResponseSignatureError):
    """Raised when a response lacks a signature or its signature doesn't verify."""


def _decode_raw_key(encoded_key: str) -> bytes:
    """Decode the base64 encoding of a raw key, raising a ValueError if invalid."""
    try:
        return base64.b64decode(encoded_key, validate=True)
    except binascii.Error as error:
        raise ValueError("The key is not valid base64.") from error


def decode_private_key(encoded_key: str) -> Ed25519PrivateKey:
    """Decode a base64-encoded raw Ed25519 private key.

    Raises:
        ValueError: if the key is not valid base64 or not 32 bytes long.
    """
    return Ed25519PrivateKey.from_private_bytes(_decode_raw_key(encoded_key))


def decode_public_key(encoded_key: str) -> Ed25519PublicKey:
    """Decode a base64-encoded raw Ed25519 public key.

    Raises:
        ValueError: if the key is not valid base64 or not 32 bytes long.
    """
    return Ed25519PublicKey.from_public_bytes(_decode_raw_key(encoded_key))


def key_id(public_key: Ed25519PublicKey) -> str:
    """Return the key ID: the hex SHA-256 hash of the raw public key."""
    return hashlib.sha256(public_key.public_bytes_raw()).hexdigest()


def sign_body(*, body: bytes, private_key: Ed25519PrivateKey) -> dict[str, str]:
    """Sign the body bytes and return the signature and key ID headers.

    The body must be sent exactly as signed, so the caller serializes it first and
    returns these bytes unchanged.
    """
    signature = private_key.sign(body)
    return {
        SIGNATURE_HEADER: base64.b64encode(signature).decode("ascii"),
        KEY_ID_HEADER: key_id(private_key.public_key()),
    }


def verify_body(
    *, body: bytes, headers: Mapping[str, str], trusted_public_key: Ed25519PublicKey
) -> None:
    """Check that the headers carry a valid signature of the body by the trusted key.

    Pass the raw body bytes as received, before any parsing. HTTP client headers
    are matched case-insensitively.

    Raises:
        UntrustedResponseError: if a header is missing, the signature is not valid
            base64, or the signature doesn't verify.
        UnknownSigningKeyError: if the key ID names another key.
    """
    signature_header = headers.get(SIGNATURE_HEADER)
    key_id_header = headers.get(KEY_ID_HEADER)
    if signature_header is None or key_id_header is None:
        missing_header = SIGNATURE_HEADER if signature_header is None else KEY_ID_HEADER
        raise UntrustedResponseError(f"The response lacks the {missing_header} header.")

    if key_id_header != key_id(trusted_public_key):
        raise UnknownSigningKeyError(key_id=key_id_header)

    try:
        signature = base64.b64decode(signature_header, validate=True)
    except binascii.Error as error:
        raise UntrustedResponseError(
            f"The {SIGNATURE_HEADER} header is not valid base64."
        ) from error
    try:
        trusted_public_key.verify(signature, body)
    except InvalidSignature as error:
        raise UntrustedResponseError(
            "The response signature doesn't verify with the trusted key."
        ) from error
