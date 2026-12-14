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

"""An interactive shell for managing the contents of a FileUploadBox.

The shell offers ``upload``, ``ls`` and ``rm`` commands that reuse a single
authenticated session, so the access token only has to be entered once.
"""

import asyncio
import fnmatch
import glob
import logging
import shlex
import time
from collections.abc import AsyncIterator, Iterator
from typing import NamedTuple
from uuid import UUID

import typer
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion, PathCompleter
from prompt_toolkit.document import Document
from pydantic import SecretBytes

from ghga_connector.config import get_config
from ghga_connector.core.message_display import CLIMessageDisplay
from ghga_connector.core.uploading.api_calls import UploadClient
from ghga_connector.core.uploading.batch_processing import (
    parse_file_info_for_upload,
    upload_files_from_list,
)
from ghga_connector.core.uploading.structs import FileInfoForUpload, UploadedFileInfo
from ghga_connector.core.utils import human_readable_size, summarize_names
from ghga_connector.exceptions import (
    BoxStatsUnavailableError,
    ConnectionFailedError,
    FileNotInBoxError,
    RequestFailedError,
    extract_reason,
)

log = logging.getLogger(__name__)

HELP_TEXT = """Available commands:
  upload PATH [PATH ...]      Upload one or more files/globs, using each local
                              file name as its alias.
  upload --alias ALIAS PATH   Upload a single file under the given alias.
  ls [--show-deleted]         List the contents of the upload box. Deleted
                              files are hidden unless --show-deleted is given.
  rm ALIAS [ALIAS ...]        Delete files from the upload box. An ALIAS with
                              the wildcards *, ? or [...] deletes every file
                              that 'ls' shows and the pattern matches. Asks
                              before deleting more than one file, or any file
                              a pattern matched.
  help                        Show this help text.
  exit | quit                 Leave the shell (Ctrl+D also works).
"""


COMMANDS = ("upload", "ls", "rm", "help", "exit", "quit")

# How long (seconds) to reuse a cached box listing for remote-alias completion
# before refetching, so repeated Tab presses don't hammer the API.
_ALIAS_CACHE_TTL = 5.0


class UboxCompleter(Completer):
    """Context-aware tab completion for the ubox shell.

    - The first word completes against the available command names.
    - ``upload`` arguments complete against local filesystem paths.
    - ``rm`` completes against the remote aliases currently in the upload box.
    """

    def __init__(self, *, upload_client: UploadClient):
        self._upload_client = upload_client
        self._path_completer = PathCompleter(expanduser=True)
        self._alias_cache: list[str] | None = None
        self._alias_cache_at = 0.0

    def get_completions(self, document: Document, complete_event):
        """Synchronous entry point (unused; completion runs via the async path)."""
        return iter(())

    async def _remote_aliases(self) -> list[str]:
        """Return the box's aliases, using a short-lived cache."""
        now = time.monotonic()
        if self._alias_cache is None or now - self._alias_cache_at > _ALIAS_CACHE_TTL:
            uploads = await self._upload_client.get_box_uploads()
            self._alias_cache = [upload.alias for upload in uploads]
            self._alias_cache_at = now
        return self._alias_cache

    async def get_completions_async(  # type: ignore[override]
        self, document: Document, complete_event
    ) -> AsyncIterator[Completion]:
        """Yield completions appropriate to the command under the cursor."""
        text = document.text_before_cursor
        # Split on whitespace, preserving whether the cursor sits on a fresh word.
        ends_with_space = bool(text) and text[-1].isspace()
        words = text.split()
        if ends_with_space or not words:
            current, preceding = "", words
        else:
            current, preceding = words[-1], words[:-1]

        if not preceding:
            # Completing the command name itself.
            for command in COMMANDS:
                if command.startswith(current):
                    yield Completion(command, start_position=-len(current))
            return

        command = preceding[0].lower()
        if command == "upload":
            for completion in self._complete_upload(preceding, current, complete_event):
                yield completion
        elif command == "rm":
            async for completion in self._complete_rm(preceding, current):
                yield completion
        elif (
            command == "ls"
            and "--show-deleted" not in preceding
            and "--show-deleted".startswith(current)
        ):
            yield Completion("--show-deleted", start_position=-len(current))

    def _complete_upload(
        self, preceding: list[str], current: str, complete_event
    ) -> Iterator[Completion]:
        """Complete ``upload`` arguments: the ``--alias`` flag or local paths."""
        # Don't complete the value that follows --alias; it's user-chosen.
        if preceding[-1] == "--alias":
            return
        if current.startswith("-"):
            if "--alias".startswith(current):
                yield Completion("--alias", start_position=-len(current))
            return
        # Delegate local path completion to prompt_toolkit's PathCompleter.
        sub_document = Document(current, cursor_position=len(current))
        yield from self._path_completer.get_completions(sub_document, complete_event)

    async def _complete_rm(
        self, preceding: list[str], current: str
    ) -> AsyncIterator[Completion]:
        """Complete ``rm`` against the remote aliases in the upload box."""
        # rm takes several aliases, but only the first is completed, so the shell
        # never proposes further files for deletion.
        if len(preceding) > 1:
            return
        for alias in await self._remote_aliases():
            if alias.startswith(current):
                yield Completion(alias, start_position=-len(current))


#: The file state, as reported by the Upload API, that marks a cancelled upload.
_CANCELLED_STATE = "cancelled"

#: The characters that make an ``rm`` argument an fnmatch pattern.
_WILDCARD_CHARS = frozenset("*?[")

#: Maps raw API state values to the labels shown to the user. States not listed
#: here are displayed verbatim. The API vocabulary itself is unchanged.
_STATE_DISPLAY = {
    "init": "uploading...",
    "inbox": "re-encrypting...",
    "interrogated": "re-encrypted",
    "cancelled": "deleted",
}

#: Maps raw API state values to the colour their label is shown in. States not
#: listed here are rendered in the default colour.
_STATE_COLOR = {
    "init": typer.colors.YELLOW,
    "inbox": typer.colors.YELLOW,
    "interrogated": typer.colors.GREEN,
    "cancelled": typer.colors.RED,
}


def _is_cancelled(upload: UploadedFileInfo) -> bool:
    """Return True if the upload is in the cancelled state (case-insensitive)."""
    return (upload.state or "").lower() == _CANCELLED_STATE


def _visible_uploads(uploads: list[UploadedFileInfo]) -> list[UploadedFileInfo]:
    """Return the uploads that 'ls' shows without --show-deleted."""
    return [upload for upload in uploads if not _is_cancelled(upload)]


def _display_state(state: str | None) -> str:
    """Render a raw API state as the user-facing label."""
    if state is None:
        return "-"
    return _STATE_DISPLAY.get(state.lower(), state)


def _state_color(state: str | None) -> str | None:
    """Return the colour for a raw API state, or None for the default colour."""
    if state is None:
        return None
    return _STATE_COLOR.get(state.lower())


class UboxShell:
    """A small REPL for interacting with a single FileUploadBox."""

    PROMPT = "ubox> "

    def __init__(self, *, upload_client: UploadClient, my_private_key: SecretBytes):
        self._upload_client = upload_client
        self._my_private_key = my_private_key

    async def run(self) -> None:
        """Run the interactive read-eval-print loop until the user exits."""
        CLIMessageDisplay.display(
            "Entering upload box shell. Type 'help' for a list of commands and"
            + " 'exit' to leave."
        )
        session: PromptSession[str] = PromptSession(
            completer=UboxCompleter(upload_client=self._upload_client),
            complete_while_typing=False,
        )
        while True:
            try:
                line = await session.prompt_async(self.PROMPT)
            except EOFError:
                # Ctrl+D - print a newline so the next prompt isn't glued to it
                CLIMessageDisplay.display("")
                break
            except KeyboardInterrupt:
                # Ctrl+C on the prompt cancels the current line rather than exiting
                CLIMessageDisplay.display("")
                continue

            if not await self._handle_line(line):
                break

    async def _handle_line(self, line: str) -> bool:
        """Parse and execute a single input line.

        Returns False if the shell should exit, True if it should continue.
        """
        line = line.strip()
        if not line:
            return True

        try:
            tokens = shlex.split(line)
        except ValueError as err:
            CLIMessageDisplay.failure(f"Could not parse input: {err}")
            return True

        command, *args = tokens
        command = command.lower()

        if command in ("exit", "quit"):
            return False
        if command == "help":
            CLIMessageDisplay.display(HELP_TEXT)
            return True

        handler = {
            "upload": self._do_upload,
            "ls": self._do_ls,
            "rm": self._do_rm,
        }.get(command)

        if handler is None:
            CLIMessageDisplay.failure(
                f"Unknown command: '{command}'. Type 'help' for usage."
            )
            return True

        try:
            await handler(args)
        except KeyboardInterrupt:
            # Already handled within long-running operations (e.g. uploads);
            # keep the shell alive.
            pass
        except Exception as err:
            CLIMessageDisplay.failure(str(err))
        return True

    async def _do_upload(self, args: list[str]) -> None:
        """Handle the 'upload' command."""
        if not args:
            CLIMessageDisplay.failure("Usage: upload [--alias ALIAS] PATH [PATH ...]")
            return

        try:
            alias, path_tokens = _extract_alias(args)
        except ValueError as err:
            CLIMessageDisplay.failure(str(err))
            return

        if alias is not None:
            expanded = _expand_globs(path_tokens)
            if len(expanded) != 1:
                CLIMessageDisplay.failure(
                    "The --alias option requires exactly one file path."
                )
                return
            file_info_strings = [f"{alias},{expanded[0]}"]
        else:
            if not path_tokens:
                CLIMessageDisplay.failure("No file path supplied.")
                return
            file_info_strings = _expand_globs(path_tokens)

        try:
            core_file_info = parse_file_info_for_upload(file_info_strings)
        except Exception as err:
            CLIMessageDisplay.failure(str(err))
            return

        config = get_config()
        file_info_list = [
            FileInfoForUpload(core_file_info=cfi, configured_part_size=config.part_size)
            for cfi in core_file_info
        ]
        CLIMessageDisplay.display(f"Uploading {len(file_info_list)} file(s)...")
        await upload_files_from_list(
            upload_client=self._upload_client,
            file_info_list=file_info_list,
            my_private_key=self._my_private_key,
            max_concurrent_uploads=config.max_concurrent_uploads,
            max_concurrent_files=config.max_concurrent_files,
            free_box_advice="remove them with `rm ALIAS`.",
        )

    async def _do_ls(self, args: list[str]) -> None:
        """Handle the 'ls' command."""
        show_deleted = False
        for arg in args:
            if arg == "--show-deleted":
                show_deleted = True
            else:
                CLIMessageDisplay.failure("Usage: ls [--show-deleted]")
                return

        uploads = await self._upload_client.get_box_uploads()
        if not uploads:
            CLIMessageDisplay.display("The upload box is empty.")
            return

        visible = uploads if show_deleted else _visible_uploads(uploads)
        if not visible:
            CLIMessageDisplay.display(
                "All files in the upload box are deleted. Use 'ls"
                + " --show-deleted' to list them."
            )
            return

        CLIMessageDisplay.display(_format_listing(visible))

    async def _do_rm(self, args: list[str]) -> None:
        """Handle the 'rm' command.

        Like a Unix ``rm``, an argument that matches nothing is reported and the
        files the other arguments name are deleted anyway. More than one file, or
        any file a pattern matched, is deleted only after the user confirms the
        list. Files that fail to delete are listed at the end, grouped by reason.
        """
        if not args:
            CLIMessageDisplay.failure("Usage: rm ALIAS [ALIAS ...]")
            return

        # The DELETE endpoint is addressed by file ID, so the aliases have to be
        # resolved against the box listing first.
        uploads = await self._upload_client.get_box_uploads()
        resolved = _resolve_rm_targets(args, uploads)
        for arg in resolved.unmatched:
            if _is_pattern(arg):
                CLIMessageDisplay.failure(f"No file in the upload box matches '{arg}'.")
            else:
                CLIMessageDisplay.failure(str(FileNotInBoxError(file_alias=arg)))
        for alias in resolved.already_deleted:
            CLIMessageDisplay.display(f"'{alias}' is already deleted.")

        files = resolved.files
        # A pattern can match a file the user did not mean: 's[1].bam' matches
        # 's1.bam' once 's[1].bam' itself is gone. So what a pattern matched is
        # confirmed even when it is a single file.
        if len(files) > 1 or resolved.by_pattern:
            listing = "\n".join(f"  {file.alias}" for file in files)
            CLIMessageDisplay.display(f"This deletes {len(files)} file(s):\n{listing}")
            if not await self._confirm(f"Delete {len(files)} file(s)?"):
                CLIMessageDisplay.display("Nothing was deleted.")
                return

        # Each delete makes several requests, which the transport paces in arrival
        # order. Started all at once, every delete would wait behind the first
        # request of all others, and none would finish until near the end; a bound
        # as large as the connection pool keeps them finishing at a steady rate.
        in_flight = asyncio.Semaphore(get_config().max_concurrent_uploads)
        errors = await asyncio.gather(*(self._delete(f, in_flight) for f in files))
        _report_rm_errors(files, errors)

    async def _delete(
        self, target: UploadedFileInfo, in_flight: asyncio.Semaphore
    ) -> Exception | None:
        """Delete one file once ``in_flight`` admits it.

        A success is reported right away. An error is returned rather than raised,
        so the other deletes of a batch go on.
        """
        error: Exception | None = None
        try:
            async with in_flight:
                await self._upload_client.delete_file(
                    file_id=target.file_id, file_alias=target.alias
                )
        except BoxStatsUnavailableError as err:
            # The Upload API deletes the file before it refreshes the box's stats:
            # only the refresh failed.
            error = err
        except Exception as err:
            return err
        CLIMessageDisplay.success(f"Deleted '{target.alias}' from the upload box.")
        return error

    async def _confirm(self, question: str) -> bool:
        """Ask a yes/no question; only 'y' or 'yes' counts as yes."""
        session: PromptSession[str] = PromptSession()
        try:
            answer = await session.prompt_async(f"{question} [y/N] ")
        except (EOFError, KeyboardInterrupt):
            CLIMessageDisplay.display("")
            return False
        return answer.strip().lower() in ("y", "yes")


def _is_pattern(arg: str) -> bool:
    """Return True if the ``rm`` argument holds a wildcard character."""
    return not _WILDCARD_CHARS.isdisjoint(arg)


class _RmTargets(NamedTuple):
    """What the arguments of one ``rm`` command name."""

    files: list[UploadedFileInfo]
    unmatched: list[str]
    already_deleted: list[str]
    by_pattern: bool


def _resolve_rm_targets(args: list[str], uploads: list[UploadedFileInfo]) -> _RmTargets:
    """Resolve ``rm`` arguments to the uploads they name.

    An argument equal to an alias names only that upload, so an alias holding
    ``[`` can still be removed: as a pattern it would not match itself. If that
    upload is deleted already, the argument lands in ``already_deleted`` rather
    than ``files``. Any other argument with a wildcard is matched with
    ``fnmatchcase`` against the uploads that are not deleted, case-sensitively on
    every OS, as aliases are; ``*`` matches ``/`` too.

    ``files`` holds the uploads in the order they were first named, each once,
    ``unmatched`` the arguments that named nothing, and ``by_pattern`` whether a
    pattern matched any file.
    """
    by_alias = {upload.alias: upload for upload in uploads}
    live = sorted(_visible_uploads(uploads), key=lambda upload: upload.alias)
    files: dict[UUID, UploadedFileInfo] = {}
    unmatched: list[str] = []
    already_deleted: list[str] = []
    by_pattern = False
    for arg in args:
        named = by_alias.get(arg)
        if named is not None:
            if _is_cancelled(named):
                already_deleted.append(arg)
                continue
            matches = [named]
        elif _is_pattern(arg):
            matches = [u for u in live if fnmatch.fnmatchcase(u.alias, arg)]
            by_pattern = by_pattern or bool(matches)
        else:
            matches = []
        if not matches:
            unmatched.append(arg)
        for match in matches:
            files.setdefault(match.file_id, match)
    return _RmTargets(list(files.values()), unmatched, already_deleted, by_pattern)


def _report_rm_errors(
    files: list[UploadedFileInfo], errors: list[Exception | None]
) -> None:
    """Print the errors of the deletes of one ``rm`` command, after all have run.

    Grouped by reason, an error that hits the whole box, such as a locked box, shows
    once rather than once per file.
    """
    failed: dict[str, list[str]] = {}
    stale_stats = False
    for file, error in zip(files, errors, strict=True):
        if isinstance(error, BoxStatsUnavailableError):
            stale_stats = True
        elif error is not None:
            failed.setdefault(_failure_reason(error), []).append(file.alias)
    for reason, aliases in failed.items():
        CLIMessageDisplay.failure(
            f"Could not delete {len(aliases)} file(s): {summarize_names(aliases)}"
            + f"\n  {reason}"
        )
    if stale_stats:
        # The box's size counts against its limit when a file upload starts.
        CLIMessageDisplay.failure(
            "The upload box's size and file count could not be updated after the"
            " deletes, so they may still count deleted files. The next completed"
            " upload or delete in the box corrects them."
        )


def _failure_reason(error: Exception) -> str:
    """Word why a delete failed the same way for every file the error hit.

    Failures are grouped by this text, so it leaves out what differs per file: the
    alias a not-found error names and the file's URL in a failed request.
    """
    match error:
        case FileNotInBoxError():
            return "Not found in the upload box."
        case ConnectionFailedError():
            return f"Could not connect to the server. Reason: {error.reason}"
        case RequestFailedError():
            reason = f" Reason: {error.reason}" if error.reason else ""
            return f"A request to the server failed.{reason}"
    return extract_reason(error)


def _extract_alias(args: list[str]) -> tuple[str | None, list[str]]:
    """Split out an optional ``--alias`` value from the argument list.

    Returns a 2-tuple of the alias (or None) and the remaining positional tokens.

    Raises:
        ValueError: If --alias is given without a value or more than once.
    """
    alias: str | None = None
    remaining: list[str] = []
    i = 0
    while i < len(args):
        item = args[i]
        if item == "--alias":
            if alias is not None:
                raise ValueError("The --alias option may only be specified once.")
            if i + 1 >= len(args):
                raise ValueError("The --alias option requires a value.")
            alias = args[i + 1]
            i += 2
        elif item.startswith("--alias="):
            if alias is not None:
                raise ValueError("The --alias option may only be specified once.")
            alias = item.split("=", 1)[1]
            if not alias:
                raise ValueError("The --alias option requires a value.")
            i += 1
        else:
            remaining.append(item)
            i += 1
    return alias, remaining


def _expand_globs(tokens: list[str]) -> list[str]:
    """Expand any glob patterns in the supplied tokens.

    Tokens that do not match any file are passed through unchanged so that the
    downstream path validation can raise a clear "file does not exist" error.
    """
    expanded: list[str] = []
    for token in tokens:
        matches = sorted(glob.glob(token))
        if matches:
            expanded.extend(matches)
        else:
            expanded.append(token)
    return expanded


def _format_listing(uploads: list[UploadedFileInfo]) -> str:
    """Format the box contents as an aligned table."""
    headers = ("ALIAS", "SIZE", "STATE", "FILE ID")
    rows = [
        (
            upload.alias,
            human_readable_size(upload.decrypted_size),
            _display_state(upload.state),
            str(upload.file_id),
        )
        for upload in uploads
    ]

    state_col = headers.index("STATE")
    widths = [
        max(len(headers[col]), *(len(row[col]) for row in rows))
        for col in range(len(headers))
    ]

    def _cell(col: int, value: str, color: str | None) -> str:
        # Pad based on the visible length, then colour only the value so that
        # any embedded ANSI codes don't throw off the column alignment.
        padding = " " * (widths[col] - len(value))
        text = typer.style(value, fg=color) if color else value
        return text + padding

    def _format_row(row: tuple[str, ...], colors: tuple[str | None, ...]) -> str:
        return "  ".join(
            _cell(col, value, colors[col]) for col, value in enumerate(row)
        )

    no_color: tuple[str | None, ...] = (None,) * len(headers)
    lines = [_format_row(headers, no_color)]
    for upload, row in zip(uploads, rows, strict=True):
        colors = tuple(
            _state_color(upload.state) if col == state_col else None
            for col in range(len(headers))
        )
        lines.append(_format_row(row, colors))
    return "\n".join(lines)
