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
    stop_on_sigint,
    upload_files_from_list,
)
from ghga_connector.core.uploading.structs import FileInfoForUpload, UploadedFileInfo
from ghga_connector.core.utils import human_readable_size, summarize_names
from ghga_connector.exceptions import (
    AuthorizationError,
    BoxStatsUnavailableError,
    ConnectionFailedError,
    FileNotInBoxError,
    InvalidBoxError,
    NoWorkPackageAccessError,
    RequestFailedError,
    UploadBoxLockedError,
    extract_reason,
)

log = logging.getLogger(__name__)

# Errors that every delete in the box meets, so a batch rm sends no more deletes
_BOX_WIDE_ERRORS = (
    AuthorizationError,
    ConnectionFailedError,
    InvalidBoxError,
    NoWorkPackageAccessError,
    UploadBoxLockedError,
)


class _RmStop:
    """Why a batch ``rm`` sends no more deletes, or None while it goes on."""

    def __init__(self) -> None:
        self.reason: Exception | None = None


class _StoppedByUser(Exception):
    """Ctrl+C stopped a batch ``rm`` before this file's delete was sent."""


HELP_TEXT = """Available commands:
  upload PATH [PATH ...]      Upload one or more files/globs, using each local
                              file name as its alias.
  upload --alias ALIAS PATH   Upload a single file under the given alias.
  ls [--show-deleted]         List the contents of the upload box. Deleted
                              files are hidden unless --show-deleted is given.
  rm ALIAS [ALIAS ...]        Delete files from the upload box. ALIAS may use
                              the wildcards *, ? and [...]. Asks for confirmation,
                              listing each ALIAS, if more than one is provided or
                              wildcards are used.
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
            self._alias_cache = [u.alias for u in _visible_uploads(uploads)]
            self._alias_cache_at = now
        return self._alias_cache

    async def get_completions_async(  # type: ignore[override]
        self, document: Document, complete_event
    ) -> AsyncIterator[Completion]:
        """Yield completions appropriate to the command under the cursor."""
        current, preceding = _split_before_cursor(document.text_before_cursor)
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
        # Complete only the first argument, never proposing more files to delete.
        if len(preceding) > 1:
            return
        # An opening quote the user typed is replaced along with the rest
        typed = current.lstrip("'\"")
        for alias in await self._remote_aliases():
            if alias.startswith(typed):
                # Quoted, so an alias with a space stays one argument for shlex
                yield Completion(
                    shlex.quote(alias), start_position=-len(current), display=alias
                )


#: The file state, as reported by the Upload API, that marks a cancelled upload.
_CANCELLED_STATE = "cancelled"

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

    async def _box_uploads(self) -> list[UploadedFileInfo] | None:
        """List the box, or return None if Ctrl+C stopped the listing."""
        with stop_on_sigint():
            try:
                return await self._upload_client.get_box_uploads()
            except asyncio.CancelledError:
                return None

    async def _do_ls(self, args: list[str]) -> None:
        """Handle the 'ls' command."""
        show_deleted = False
        for arg in args:
            if arg == "--show-deleted":
                show_deleted = True
            else:
                CLIMessageDisplay.failure("Usage: ls [--show-deleted]")
                return

        uploads = await self._box_uploads()
        if uploads is None:
            return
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
        """Handle the 'rm' command."""
        if not args:
            CLIMessageDisplay.failure("Usage: rm ALIAS [ALIAS ...]")
            return

        # The DELETE endpoint is addressed by file ID, so the aliases have to be
        # resolved against the box listing first.
        uploads = await self._box_uploads()
        if uploads is None:
            CLIMessageDisplay.display("Nothing was deleted.")
            return
        resolved = _resolve_rm_targets(args, uploads)
        for arg in resolved.unmatched:
            if _is_pattern(arg):
                CLIMessageDisplay.failure(f"No file in the upload box matches '{arg}'.")
            else:
                CLIMessageDisplay.failure(str(FileNotInBoxError(file_alias=arg)))
        for alias in resolved.already_deleted:
            CLIMessageDisplay.display(f"'{alias}' is already deleted.")

        files = resolved.files
        if not files:
            return
        # A single pattern match is confirmed too: 's[1].bam' matches 's1.bam' once
        # 's[1].bam' itself is gone.
        if len(files) > 1 or any(arg != files[0].alias for arg in args):
            listing = "\n".join(f"  {file.alias}" for file in files)
            CLIMessageDisplay.display(f"This deletes {len(files)} file(s):\n{listing}")
            if not await self._confirm(f"Delete {len(files)} file(s)?"):
                CLIMessageDisplay.display("Nothing was deleted.")
                return

        # The transport paces requests in arrival order: without a bound, the work order
        # requests of all files would go first, and no delete would finish early.
        in_flight = asyncio.Semaphore(get_config().max_concurrent_uploads)
        stop = _RmStop()
        with stop_on_sigint(notice="Waiting for the deletes already sent…"):
            deletes = [
                asyncio.create_task(self._delete(file, in_flight, stop))
                for file in files
            ]
            try:
                # Unlike gather, wait leaves the deletes running when Ctrl+C cancels
                await asyncio.wait(deletes)
            except asyncio.CancelledError:
                # Let the sent deletes finish, so the report says which files are gone
                stop.reason = stop.reason or _StoppedByUser()
                CLIMessageDisplay.display("Stopping after the deletes already sent…")
                await asyncio.wait(deletes)
        _report_rm_errors(files, [delete.result() for delete in deletes])

    async def _delete(
        self, target: UploadedFileInfo, in_flight: asyncio.Semaphore, stop: _RmStop
    ) -> Exception | None:
        """Delete one file, returning its error rather than raising it.

        Once the batch has stopped, send nothing and return the reason it stopped.
        """
        error: Exception | None = None
        try:
            async with in_flight:
                if stop.reason is not None:
                    return stop.reason
                await self._upload_client.delete_file(
                    file_id=target.file_id, file_alias=target.alias
                )
        except BoxStatsUnavailableError as err:
            # The file is deleted; only refreshing the box stats afterwards failed.
            error = err
        except _BOX_WIDE_ERRORS as err:
            stop.reason = stop.reason or err
            return err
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
    return any(char in "*?[" for char in arg)


class _RmTargets(NamedTuple):
    """What the arguments of one ``rm`` command name."""

    files: list[UploadedFileInfo]
    unmatched: list[str]
    already_deleted: list[str]


def _split_before_cursor(text: str) -> tuple[str, list[str]]:
    """Return the word being typed and the words before it.

    The word being typed is empty when the cursor follows whitespace. A space inside
    quotes belongs to its word, and a quote inside the other kind of quotes is text.
    """
    start: int | None = None  # where the word being typed starts
    quote = ""
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = ""
        elif char.isspace():
            start = None
        else:
            if start is None:
                start = index
            if char in "'\"":
                quote = char
    if start is None:
        return "", text.split()
    return text[start:], text[:start].split()


def _resolve_rm_targets(args: list[str], uploads: list[UploadedFileInfo]) -> _RmTargets:
    """Resolve ``rm`` arguments to the uploads they name, in the order named.

    An argument equal to an alias names only that upload, so an alias holding ``[``
    can still be removed; an upload deleted already goes to ``already_deleted``.
    Other arguments with a wildcard match the live uploads case-sensitively, with
    ``*`` matching ``/`` too.
    """
    by_alias = {upload.alias: upload for upload in uploads}
    live = sorted(_visible_uploads(uploads), key=lambda upload: upload.alias)
    files: dict[UUID, UploadedFileInfo] = {}
    unmatched: list[str] = []
    already_deleted: list[str] = []
    for arg in args:
        named = by_alias.get(arg)
        if named is not None:
            if _is_cancelled(named):
                already_deleted.append(arg)
                continue
            matches = [named]
        else:
            matches = [u for u in live if fnmatch.fnmatchcase(u.alias, arg)]
        if not matches:
            unmatched.append(arg)
        for match in matches:
            files.setdefault(match.file_id, match)
    return _RmTargets(list(files.values()), unmatched, already_deleted)


def _report_rm_errors(
    files: list[UploadedFileInfo], errors: list[Exception | None]
) -> None:
    """Print the failed deletes grouped by reason, so a box-wide error shows once."""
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
    """Say why a delete failed without its alias or URL, so failures group by cause."""
    match error:
        case _StoppedByUser():
            return "Not sent, as Ctrl+C stopped the deletes."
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
