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
"""Contains additional data structures needed by the download code"""

from dataclasses import dataclass
from pathlib import Path

from ghga_connector.constants import C4GH


@dataclass
class RetryResponse:
    """Response to download request if file is not yet staged"""

    retry_after: int


def completed_file_name(file_id: str, file_extension: str) -> str:
    """Return the name a downloaded file has once complete, e.g. 'GHGAF1.bam.c4gh'."""
    return f"{file_id}{file_extension}{C4GH}"


def is_plain_file_name(name: str) -> bool:
    """Tell whether `name` names a file directly inside a directory.

    Download file names are built from the file ID and extension GHGA sends, and the
    extension comes from the name a submitter gave the file. A path separator or an
    absolute path would put the file outside the output directory, and a NUL byte
    cannot be part of a file name.
    """
    return "\0" not in name and Path(name).name == name


@dataclass
class FileInfo:
    """Information about a file to be downloaded"""

    file_id: str
    file_extension: str
    file_size: int
    output_dir: Path

    @property
    def path_during_download(self) -> Path:
        """The file path while the file download is still in progress"""
        # with_suffix() might overwrite existing suffixes, do this instead:
        output_file = self.path_once_complete
        return output_file.parent / (output_file.name + ".part")

    @property
    def path_once_complete(self) -> Path:
        """The file path once the download is complete"""
        return self.output_dir / completed_file_name(self.file_id, self.file_extension)
