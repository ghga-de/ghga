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

"""Test the utils.response_signatures module."""

import base64
import hashlib
from collections.abc import Callable

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghga_service_commons.utils.response_signatures import (
    KEY_ID_HEADER,
    SIGNATURE_HEADER,
    UnknownSigningKeyError,
    UntrustedResponseError,
    decode_private_key,
    decode_public_key,
    key_id,
    sign_body,
    verify_body,
)

BODY = b'{"crypt4gh_public_keys": {"HD01": "key"}, "ucs_api_url": "https://ucs"}'


def test_sign_and_verify():
    """A body signed with a private key verifies with its public key."""
    # Sign the body
    private_key = Ed25519PrivateKey.generate()
    headers = sign_body(body=BODY, private_key=private_key)

    # The headers hold a 64-byte signature and the key ID
    assert len(base64.b64decode(headers[SIGNATURE_HEADER])) == 64
    assert headers[KEY_ID_HEADER] == key_id(private_key.public_key())

    # The body verifies with the public key
    verify_body(body=BODY, headers=headers, trusted_public_key=private_key.public_key())


def test_changed_body():
    """A body changed after signing fails verification."""
    # Sign, then swap the Crypt4GH key in the body
    private_key = Ed25519PrivateKey.generate()
    headers = sign_body(body=BODY, private_key=private_key)
    changed_body = BODY.replace(b'"key"', b'"attacker key"')

    # Verification fails on the signature
    with pytest.raises(UntrustedResponseError, match="doesn't verify"):
        verify_body(
            body=changed_body,
            headers=headers,
            trusted_public_key=private_key.public_key(),
        )


@pytest.mark.parametrize("missing_header", [SIGNATURE_HEADER, KEY_ID_HEADER])
def test_missing_header(missing_header: str):
    """A response without the signature or the key ID header is untrusted."""
    # Sign, then drop one header
    private_key = Ed25519PrivateKey.generate()
    headers = sign_body(body=BODY, private_key=private_key)
    del headers[missing_header]

    # The error names the missing header
    with pytest.raises(UntrustedResponseError, match=missing_header):
        verify_body(
            body=BODY, headers=headers, trusted_public_key=private_key.public_key()
        )


def test_other_key():
    """A body signed with another key fails with the key ID it names."""
    # Sign with one key, trust another
    signing_key, trusted_key = (
        Ed25519PrivateKey.generate(),
        Ed25519PrivateKey.generate(),
    )
    headers = sign_body(body=BODY, private_key=signing_key)

    # The error carries the signing key's ID
    with pytest.raises(UnknownSigningKeyError) as error:
        verify_body(
            body=BODY, headers=headers, trusted_public_key=trusted_key.public_key()
        )
    assert error.value.key_id == key_id(signing_key.public_key())


def test_other_key_with_trusted_key_id():
    """A signature from another key fails even when the key ID names the trusted key."""
    # Sign with an attacker key, then claim the trusted key's ID
    attacker_key, trusted_key = (
        Ed25519PrivateKey.generate(),
        Ed25519PrivateKey.generate(),
    )
    headers = sign_body(body=BODY, private_key=attacker_key)
    headers[KEY_ID_HEADER] = key_id(trusted_key.public_key())

    # Verification fails on the signature
    with pytest.raises(UntrustedResponseError, match="doesn't verify"):
        verify_body(
            body=BODY, headers=headers, trusted_public_key=trusted_key.public_key()
        )


def test_signature_not_base64():
    """A signature header that is not valid base64 is untrusted."""
    # Sign, then replace the signature with text that is not base64
    private_key = Ed25519PrivateKey.generate()
    headers = sign_body(body=BODY, private_key=private_key)
    headers[SIGNATURE_HEADER] = "not base64!"

    # Decoding the signature fails
    with pytest.raises(UntrustedResponseError, match="not valid base64"):
        verify_body(
            body=BODY, headers=headers, trusted_public_key=private_key.public_key()
        )


def test_key_id_is_hash_of_raw_public_key():
    """The key ID is the hex SHA-256 hash of the raw public key."""
    public_key = Ed25519PrivateKey.generate().public_key()
    raw_public_key = public_key.public_bytes_raw()
    assert key_id(public_key) == hashlib.sha256(raw_public_key).hexdigest()


def test_decode_keys():
    """Decoding base64-encoded raw keys returns the original keys."""
    # Encode a private key and its public key as base64 of their raw bytes
    private_key = Ed25519PrivateKey.generate()
    raw_private_key = private_key.private_bytes_raw()
    raw_public_key = private_key.public_key().public_bytes_raw()

    # Decoding gives back the same keys
    decoded_private_key = decode_private_key(base64.b64encode(raw_private_key).decode())
    decoded_public_key = decode_public_key(base64.b64encode(raw_public_key).decode())
    assert decoded_private_key.private_bytes_raw() == raw_private_key
    assert decoded_public_key.public_bytes_raw() == raw_public_key


@pytest.mark.parametrize("decode", [decode_private_key, decode_public_key])
@pytest.mark.parametrize(
    "encoded_key",
    ["not base64!", base64.b64encode(b"too short").decode(), ""],
    ids=["not_base64", "wrong_length", "empty"],
)
def test_decode_rejects_invalid_key(decode: Callable[[str], object], encoded_key: str):
    """Decoding rejects text that is not base64 or not a 32-byte key."""
    with pytest.raises(ValueError):
        decode(encoded_key)
