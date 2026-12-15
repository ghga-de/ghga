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

"""Test how the CLI picks the key paths"""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from ghga_connector.cli import cli
from ghga_connector.constants import DEFAULT_PRIVATE_KEY_PATH, DEFAULT_PUBLIC_KEY_PATH

runner = CliRunner()


@pytest.fixture(name="received_key_paths")
def patch_async_download(monkeypatch) -> dict[str, Path]:
    """Replace the download with a stub that records the key paths it receives"""
    received_key_paths: dict[str, Path] = {}

    async def record_key_paths(*, my_public_key_path, my_private_key_path, **_):
        received_key_paths["public"] = my_public_key_path
        received_key_paths["private"] = my_private_key_path

    monkeypatch.setattr("ghga_connector.cli.async_download", record_key_paths)
    return received_key_paths


def test_key_paths_default_to_crypt4gh_keygen_paths(
    tmp_path: Path, received_key_paths: dict[str, Path]
):
    """Without key options, the key paths are the crypt4gh-keygen defaults"""
    # Run the download command without key options
    result = runner.invoke(cli, ["download", "--output-dir", str(tmp_path)])

    # The default paths reach the download unchanged
    assert result.exit_code == 0, result.output
    assert received_key_paths == {
        "public": Path(DEFAULT_PUBLIC_KEY_PATH),
        "private": Path(DEFAULT_PRIVATE_KEY_PATH),
    }


def test_key_path_options_override_defaults(
    tmp_path: Path, received_key_paths: dict[str, Path]
):
    """Key path options replace the default key paths"""
    # Run the download command with both key options
    result = runner.invoke(
        cli,
        [
            "download",
            "--output-dir",
            str(tmp_path),
            "--my-public-key-path",
            str(tmp_path / "option.pub"),
            "--my-private-key-path",
            str(tmp_path / "option.sec"),
        ],
    )

    # The option paths reach the download
    assert result.exit_code == 0, result.output
    assert received_key_paths == {
        "public": tmp_path / "option.pub",
        "private": tmp_path / "option.sec",
    }
