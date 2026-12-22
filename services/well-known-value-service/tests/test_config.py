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

"""Tests for the service config"""

import base64
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.fixtures.config import get_config


@pytest.mark.parametrize(
    "signing_private_key",
    ["not base64!", base64.b64encode(b"too short").decode()],
    ids=["not_base64", "wrong_length"],
)
def test_invalid_signing_key(signing_private_key: str, monkeypatch):
    """The config rejects a signing key that is not a base64 raw Ed25519 key."""
    # Override the test key with an invalid one
    monkeypatch.setenv("WKVS_SIGNING_PRIVATE_KEY", signing_private_key)

    # Loading the config fails without showing the key
    with pytest.raises(ValidationError, match="signing_private_key") as error:
        get_config()
    assert signing_private_key not in str(error.value)


def test_missing_value_error_hides_signing_key(tmp_path: Path):
    """An error about a missing value doesn't show the signing key either."""
    # Write a config with only the signing key, so every other value is missing
    signing_private_key = "P2FXMfnzWlY9s+WWZmkQMLsK2MDHxqpJdUcHYWeP0OU="
    config_yaml = tmp_path / "config.yaml"
    config_yaml.write_text(f"signing_private_key: {signing_private_key}\n")

    # The error for the missing values doesn't show the input, not even shortened
    with pytest.raises(ValidationError, match="dcs_api_url") as error:
        get_config(default_config_yaml=config_yaml)
    assert signing_private_key[-12:] not in str(error.value)
