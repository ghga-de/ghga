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

"""Unit tests for which files the FileStager downloads and where it puts them"""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ghga_connector.core.downloading.batch_processing import FileStager
from ghga_connector.core.downloading.structs import completed_file_name

MODULE = "ghga_connector.core.downloading.batch_processing"
OLD_CONTENT = b"already downloaded"
NEW_CONTENT = b"downloaded again"


@pytest.fixture
def display() -> Iterator[MagicMock]:
    """Capture the messages the FileStager shows the user."""
    with patch(f"{MODULE}.CLIMessageDisplay") as mock_display:
        yield mock_display


def make_stager(
    output_dir: Path, wanted_files: dict[str, str], *, overwrite: bool = False
) -> tuple[FileStager, MagicMock]:
    """Make a FileStager whose Download API reports every file as staged.

    Returns the stager and its download client.
    """
    download_client = MagicMock()
    download_client.get_drs_object = AsyncMock(return_value={"size": 5})
    with (
        patch(f"{MODULE}.get_download_api_url", return_value="http://download"),
        patch(f"{MODULE}.is_service_healthy", return_value=True),
    ):
        stager = FileStager(
            wanted_files=wanted_files,
            output_dir=output_dir,
            download_client=download_client,
            config=MagicMock(max_wait_time=60),
            overwrite=overwrite,
        )
    return stager, download_client


async def download_all(stager: FileStager) -> list[str]:
    """Run the stager's downloads, writing each file as the Downloader would.

    Returns the IDs of the files downloaded.
    """
    downloaded = []
    async for file_info in stager.manage_file_downloads():
        file_info.path_during_download.write_bytes(NEW_CONTENT)
        downloaded.append(file_info.file_id)
    return downloaded


def shown(mock_display: MagicMock) -> str:
    """Join the messages shown as display or failure."""
    calls = mock_display.display.call_args_list + mock_display.failure.call_args_list
    return " ".join(str(call.args[0]) for call in calls)


@pytest.mark.asyncio
async def test_existing_file_is_skipped_without_overwrite(
    tmp_path: Path, display: MagicMock
):
    """A file already downloaded is neither staged nor replaced without overwrite."""
    existing = tmp_path / "GHGAF1.bam.c4gh"
    existing.write_bytes(OLD_CONTENT)
    stager, download_client = make_stager(
        tmp_path, {"GHGAF1": ".bam", "GHGAF2": ".bam"}
    )

    assert await download_all(stager) == ["GHGAF2"]
    assert existing.read_bytes() == OLD_CONTENT
    download_client.get_drs_object.assert_awaited_once_with("GHGAF2")
    assert "Skipping 1 file(s)" in shown(display)
    assert "--overwrite" in shown(display)


@pytest.mark.asyncio
async def test_existing_file_is_replaced_with_overwrite(
    tmp_path: Path, display: MagicMock
):
    """With overwrite, a file already downloaded is downloaded again and replaced."""
    existing = tmp_path / "GHGAF1.bam.c4gh"
    existing.write_bytes(OLD_CONTENT)
    stager, _ = make_stager(tmp_path, {"GHGAF1": ".bam"}, overwrite=True)

    assert await download_all(stager) == ["GHGAF1"]
    assert existing.read_bytes() == NEW_CONTENT
    assert not (tmp_path / "GHGAF1.bam.c4gh.part").exists()
    assert "Replacing 1 file(s)" in shown(display)


@pytest.mark.asyncio
async def test_extension_with_path_separators_stays_in_output_dir(tmp_path: Path):
    """A file whose extension holds path separators downloads into the output dir."""
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    stager, _ = make_stager(output_dir, {"GHGAF1": "/../../outside"})

    assert await download_all(stager) == ["GHGAF1"]
    assert sorted(tmp_path.rglob("*")) == [
        output_dir,
        output_dir / "GHGAF1_.._.._outside.c4gh",
    ]


@pytest.mark.asyncio
async def test_existing_file_with_replaced_name_is_skipped_without_overwrite(
    tmp_path: Path, display: MagicMock
):
    """The overwrite rule applies to the name the file is saved under."""
    existing = tmp_path / "GHGAF1_.._outside.c4gh"
    existing.write_bytes(OLD_CONTENT)
    stager, download_client = make_stager(tmp_path, {"GHGAF1": "/../outside"})

    assert await download_all(stager) == []
    assert existing.read_bytes() == OLD_CONTENT
    download_client.get_drs_object.assert_not_awaited()
    assert "Skipping 1 file(s)" in shown(display)


@pytest.mark.parametrize(
    "file_extension, expected",
    [
        (".bam", "GHGAF1.bam.c4gh"),
        ("", "GHGAF1.c4gh"),
        ("/../../outside", "GHGAF1_.._.._outside.c4gh"),
        (".\\..\\outside", "GHGAF1._.._outside.c4gh"),
        (".\0.bam", "GHGAF1._.bam.c4gh"),
    ],
)
def test_completed_file_name(file_extension: str, expected: str):
    """Path separators and NUL bytes in the extension are replaced with '_'."""
    assert completed_file_name("GHGAF1", file_extension) == expected
