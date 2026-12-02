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
"""Module for batch processing related code"""

from collections.abc import AsyncGenerator
from pathlib import Path
from time import perf_counter, sleep

from ghga_connector import exceptions
from ghga_connector.config import Config, get_download_api_url
from ghga_connector.core import CLIMessageDisplay, utils
from ghga_connector.core.api_calls import is_service_healthy

from .api_calls import DownloadClient
from .structs import FileInfo, RetryResponse, completed_file_name, is_plain_file_name


class CliIoHandler:
    """Asks the user on the command line and handles the answer"""

    def get_input(self, *, message: str) -> str:
        """Simple user input handling."""
        return input(message)

    def handle_response(self, *, response: str):
        """Handle response from get_input."""
        if not (response.lower() == "yes" or response.lower() == "y"):
            raise exceptions.AbortBatchProcessError()


class FileStager:
    """Utility class to deal with file staging in batch processing."""

    def __init__(
        self,
        *,
        wanted_files: dict[str, str],
        output_dir: Path,
        download_client: DownloadClient,
        config: Config,
        overwrite: bool = False,
    ):
        """Initialize the FileStager."""
        self._io_handler = CliIoHandler()
        self._output_dir = output_dir
        self._file_ids_with_extensions = self._select_files(
            wanted_files, overwrite=overwrite
        )
        self._download_api_url = get_download_api_url()
        if not is_service_healthy(self._download_api_url):
            raise exceptions.ApiNotReachableError(api_url=self._download_api_url)
        self._download_client = download_client
        self._max_wait_time = config.max_wait_time
        self._started_waiting = now = perf_counter()

        # Successfully staged files info -- in the beginning, consider all file as
        #  staged with a retry time of 0
        self._staged_files: list[FileInfo] = []

        # Files that are currently being staged with retry times:
        self._unstaged_retry_times = dict.fromkeys(self._file_ids_with_extensions, now)
        # Files that could not be staged because they cannot be found:
        self._missing_files: list[str] = []
        self._ignore_failed = False

    def _select_files(
        self, wanted_files: dict[str, str], *, overwrite: bool
    ) -> dict[str, str]:
        """Return the files to stage, telling the user which ones are left out and why.

        A file whose name is not a plain file name is never downloaded. A file already
        in the output directory is downloaded again only with `overwrite`, so that it
        is not staged for nothing.
        """
        selected: dict[str, str] = {}
        unsafe: list[str] = []
        existing: list[str] = []
        for file_id, file_extension in wanted_files.items():
            name = completed_file_name(file_id, file_extension)
            if not is_plain_file_name(name):
                unsafe.append(repr(name))
                continue
            if (self._output_dir / name).exists():
                existing.append(name)
                if not overwrite:
                    continue
            selected[file_id] = file_extension

        if unsafe:
            CLIMessageDisplay.failure(
                f"Not downloading {len(unsafe)} file(s) whose names are not plain"
                + f" file names: {utils.summarize_names(unsafe)}"
            )
        if existing and overwrite:
            CLIMessageDisplay.display(
                f"Replacing {len(existing)} file(s) already in '{self._output_dir}':"
                + f" {utils.summarize_names(existing)}"
            )
        elif existing:
            CLIMessageDisplay.display(
                f"Skipping {len(existing)} file(s) already in '{self._output_dir}':"
                + f" {utils.summarize_names(existing)}. Run the command again with"
                + " --overwrite to download them again."
            )
        return selected

    async def get_staged_files(self) -> list[FileInfo]:
        """Get files that are already staged.

        Returns a list of `FileInfo` instances.
        These values contain the download URLs and file sizes.
        The dict should be cleared after these files have been downloaded.
        """
        CLIMessageDisplay.display("Updating list of staged files...")
        staging_items = list(self._unstaged_retry_times.items())
        for file_id, retry_time in staging_items:
            if perf_counter() >= retry_time:
                await self._check_file_is_in_download_bucket(file_id=file_id)
            if len(self._staged_files) > 0:
                self._started_waiting = perf_counter()  # reset wait timer
                break
        if not self._staged_files and not self._handle_failures():
            sleep(1)
        self._check_timeout()
        return self._staged_files

    @property
    def finished(self) -> bool:
        """Check whether work is finished, i.e. no staged or unstaged files remain."""
        return not (self._staged_files or self._unstaged_retry_times)

    async def _check_file_is_in_download_bucket(self, file_id: str) -> None:
        """Check whether a file with the given file_id is staged to the Download bucket
        in object storage.

        The method returns nothing, but adapts the internal state accordingly.
        Particularly, files that cannot be found are added to missing_files.

        Raises:
            BadResponseCodeError: If files cannot be staged for reasons other than above.
            NoS3AccessMethodError: If the DRS object for the file doesn't have an S3 access method.
        """
        try:
            response = await self._download_client.get_drs_object(file_id)
        except exceptions.FileNotRegisteredError:
            # The Download API returned a 404, meaning it doesn't recognize the file id
            self._missing_files.append(file_id)
            return

        if isinstance(response, RetryResponse):
            # The file is not staged to the download bucket yet.
            # Invalidate the cached "still staging" response so the next request
            #  actually goes out to DCS
            self._download_client.get_drs_object.cache_invalidate(file_id)
            self._unstaged_retry_times[file_id] = perf_counter() + response.retry_after
            CLIMessageDisplay.display(f"File {file_id} is (still) being staged.")
            return

        # File is staged and ready for download - add FileInfo instance to dict.
        #  Also, response is a DRS object -- get file size from it
        file_size = response["size"]
        del self._unstaged_retry_times[file_id]
        self._staged_files.append(
            FileInfo(
                file_id=file_id,
                file_extension=self._file_ids_with_extensions[file_id],
                file_size=file_size,
                output_dir=self._output_dir,
            )
        )
        CLIMessageDisplay.display(f"File {file_id} is ready for download.")

    def _check_timeout(self):
        """Check whether we have waited too long for the files to be staged.

        In that cases, a MaxWaitTimeExceededError is raised.
        """
        if perf_counter() - self._started_waiting >= self._max_wait_time:
            raise exceptions.MaxWaitTimeExceededError(max_wait_time=self._max_wait_time)

    def _handle_failures(self) -> bool:
        """Handle failed downloads and either abort or proceed based on user input.

        Returns whether there was user interaction.
        Raises an error if the user chose to abort the download.
        """
        if not self._missing_files or self._ignore_failed:
            return False
        missing = ", ".join(self._missing_files)
        message = f"No download exists for the following file IDs: {missing}"
        CLIMessageDisplay.failure(message)
        if self.finished:
            return False
        unknown_ids_present = (
            "Some of the provided file IDs cannot be downloaded."
            + "\nDo you want to proceed ?\n[Yes][No]\n"
        )
        response = self._io_handler.get_input(message=unknown_ids_present)
        self._io_handler.handle_response(response=response)
        CLIMessageDisplay.display("Downloading remaining files")
        self._started_waiting = perf_counter()  # reset the timer
        self._missing_files = []  # reset list of missing files
        return True

    async def manage_file_downloads(self) -> AsyncGenerator[FileInfo]:
        """Yield each staged file for download, then move it to its final name."""
        while not self.finished:
            staged_files = await self.get_staged_files()
            for file_info in staged_files:
                yield file_info
                file_info.path_during_download.replace(file_info.path_once_complete)
                CLIMessageDisplay.success(
                    f"File with id '{file_info.file_id}' has been successfully downloaded."
                )
            staged_files.clear()
