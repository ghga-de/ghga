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

"""Unit tests for the interactive upload box shell."""

import asyncio
import os
import re
import shlex
import signal
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
import typer
from prompt_toolkit.application import create_app_session
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from pydantic import SecretBytes

from ghga_connector.core.uploading import ubox_shell
from ghga_connector.core.uploading.api_calls import UploadClient
from ghga_connector.core.uploading.structs import UploadedFileInfo
from ghga_connector.core.uploading.ubox_shell import (
    UboxCompleter,
    UboxShell,
    _expand_globs,
    _extract_alias,
    _format_listing,
)
from ghga_connector.core.utils import human_readable_size, summarize_names
from ghga_connector.exceptions import (
    BoxStatsUnavailableError,
    ConnectionFailedError,
    FileNotInBoxError,
    RequestFailedError,
    UploadBoxLockedError,
)
from tests.fixtures.config import get_test_config
from tests.fixtures.utils import sigint_net  # noqa: F401


class FakeUploadClient(UploadClient):
    """A stand-in for UploadClient that records interactions.

    Only the methods exercised by the ``ls`` and ``rm`` commands are
    implemented; the upload path is patched out in the tests that need it.
    """

    def __init__(
        self,
        uploads: list[UploadedFileInfo] | None = None,
        errors: dict[str, Exception] | None = None,
        delete_seconds: float = 0,
    ):
        self.uploads = uploads if uploads is not None else []
        self.errors = errors or {}
        self.delete_seconds = delete_seconds
        self.attempted: list[str] = []
        self.deletes_started = asyncio.Event()
        self.deleted: list[tuple] = []

    async def get_box_uploads(self) -> list[UploadedFileInfo]:
        """Return the current box contents."""
        return list(self.uploads)

    async def delete_file(self, *, file_id, file_alias) -> None:
        """Record and drop the file, or raise its alias's entry in ``errors``."""
        self.attempted.append(file_alias)
        self.deletes_started.set()
        if self.delete_seconds:
            await asyncio.sleep(self.delete_seconds)
        if file_alias in self.errors:
            raise self.errors[file_alias]
        self.deleted.append((file_id, file_alias))
        self.uploads = [u for u in self.uploads if u.file_id != file_id]


def _make_info(alias: str, **kwargs) -> UploadedFileInfo:
    return UploadedFileInfo.model_validate(
        {"id": str(uuid4()), "alias": alias, **kwargs}
    )


def test_extract_alias_variants():
    """The --alias option is parsed in both space and equals forms."""
    assert _extract_alias(["--alias", "foo", "a.bam"]) == ("foo", ["a.bam"])
    assert _extract_alias(["--alias=bar", "a.bam"]) == ("bar", ["a.bam"])
    assert _extract_alias(["a.bam", "b.bam"]) == (None, ["a.bam", "b.bam"])


@pytest.mark.parametrize(
    "args",
    [
        ["--alias"],
        ["--alias="],
        ["--alias", "x", "--alias", "y", "path"],
    ],
)
def test_extract_alias_errors(args):
    """Invalid --alias usage raises a ValueError."""
    with pytest.raises(ValueError):
        _extract_alias(args)


def test_expand_globs(tmp_path: Path):
    """Globs are expanded; non-matching tokens pass through unchanged."""
    (tmp_path / "one.bam").write_text("data")
    (tmp_path / "two.bam").write_text("data")

    expanded = _expand_globs([str(tmp_path / "*.bam")])
    assert sorted(Path(p).name for p in expanded) == ["one.bam", "two.bam"]

    # Non-matching token is preserved verbatim for downstream validation
    missing = str(tmp_path / "missing_*.xyz")
    assert _expand_globs([missing]) == [missing]


def test_human_readable_size():
    """Byte counts are rendered compactly."""
    assert human_readable_size(None) == "-"
    assert human_readable_size(512) == "512 B"
    assert human_readable_size(1024) == "1.0 KiB"
    assert human_readable_size(1024**2) == "1.0 MiB"


def test_format_listing_contains_fields():
    """The listing table contains the header and per-file values."""
    info = _make_info("a.bam", decrypted_size=2048, state="inbox")
    rendered = _format_listing([info])
    assert "ALIAS" in rendered
    assert "a.bam" in rendered
    # The raw "inbox" state is shown under its user-facing label.
    assert "re-encrypting..." in rendered
    assert "inbox" not in rendered
    assert str(info.file_id) in rendered


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("init", "uploading..."),
        ("inbox", "re-encrypting..."),
        ("interrogated", "re-encrypted"),
        ("cancelled", "deleted"),
        ("Cancelled", "deleted"),  # case-insensitive
        ("populated", "populated"),  # unmapped states pass through
        (None, "-"),
    ],
)
def test_display_state(state, expected):
    """Raw API states are mapped to user-facing labels."""
    assert ubox_shell._display_state(state) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("init", typer.colors.YELLOW),
        ("inbox", typer.colors.YELLOW),
        ("interrogated", typer.colors.GREEN),
        ("cancelled", typer.colors.RED),
        ("Cancelled", typer.colors.RED),  # case-insensitive
        ("populated", None),  # unmapped states use the default colour
        (None, None),
    ],
)
def test_state_color(state, expected):
    """Raw API states are mapped to display colours."""
    assert ubox_shell._state_color(state) == expected


def test_format_listing_colors_state_and_keeps_alignment():
    """The STATE cell is colourised without disturbing column alignment."""
    rows = [
        _make_info("a.bam", decrypted_size=2048, state="interrogated"),
        _make_info("longer-alias.bam", decrypted_size=2048, state="cancelled"),
    ]
    rendered = _format_listing(rows)

    # The state value is wrapped in the expected colour code.
    assert typer.style("re-encrypted", fg=typer.colors.GREEN) in rendered
    assert typer.style("deleted", fg=typer.colors.RED) in rendered

    # With the ANSI codes stripped, the columns still line up.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", rendered)
    file_id_col = plain.splitlines()[0].index("FILE ID")
    for line in plain.splitlines()[1:]:
        assert line[file_id_col:].lstrip() == line[file_id_col:]


@pytest.mark.asyncio
async def test_do_ls_empty(capsys):
    """The ls command on an empty box reports that it is empty."""
    shell = UboxShell(upload_client=FakeUploadClient(), my_private_key=SecretBytes(b""))
    await shell._do_ls([])
    assert "empty" in capsys.readouterr().out.lower()


@pytest.mark.asyncio
async def test_do_ls_hides_cancelled_by_default(capsys):
    """Cancelled files are omitted from the listing unless requested."""
    client = FakeUploadClient(
        [
            _make_info("active.bam", state="inbox"),
            _make_info("gone.bam", state="cancelled"),
        ]
    )
    shell = UboxShell(upload_client=client, my_private_key=SecretBytes(b""))

    await shell._do_ls([])

    out = capsys.readouterr().out
    assert "active.bam" in out
    assert "gone.bam" not in out


@pytest.mark.asyncio
async def test_do_ls_show_deleted(capsys):
    """The --show-deleted flag includes cancelled files, shown as 'deleted'."""
    client = FakeUploadClient(
        [
            _make_info("active.bam", state="inbox"),
            _make_info("gone.bam", state="cancelled"),
        ]
    )
    shell = UboxShell(upload_client=client, my_private_key=SecretBytes(b""))

    await shell._do_ls(["--show-deleted"])

    out = capsys.readouterr().out
    assert "active.bam" in out
    assert "gone.bam" in out
    assert "deleted" in out


@pytest.mark.asyncio
async def test_do_ls_all_deleted_message(capsys):
    """A box holding only cancelled files reports that, not 'empty'."""
    client = FakeUploadClient([_make_info("gone.bam", state="Cancelled")])
    shell = UboxShell(upload_client=client, my_private_key=SecretBytes(b""))

    await shell._do_ls([])

    out = capsys.readouterr().out.lower()
    assert "deleted" in out
    assert "--show-deleted" in out


@pytest.mark.asyncio
async def test_do_ls_rejects_unknown_flag(capsys):
    """An unrecognised ls argument is rejected with a usage message."""
    client = FakeUploadClient([_make_info("active.bam", state="inbox")])
    shell = UboxShell(upload_client=client, my_private_key=SecretBytes(b""))

    await shell._do_ls(["--nope"])

    assert "usage" in capsys.readouterr().err.lower()


class ConfirmingShell(UboxShell):
    """A shell that answers its confirmation prompt with a fixed answer."""

    def __init__(self, *, upload_client: UploadClient, answer: bool):
        super().__init__(upload_client=upload_client, my_private_key=SecretBytes(b""))
        self.answer = answer
        self.questions: list[str] = []

    async def _confirm(self, question: str) -> bool:
        self.questions.append(question)
        return self.answer


def _rm_shell(
    *infos: UploadedFileInfo,
    answer: bool = True,
    errors: dict[str, Exception] | None = None,
    delete_seconds: float = 0,
) -> tuple[ConfirmingShell, FakeUploadClient]:
    client = FakeUploadClient(list(infos), errors, delete_seconds)
    return ConfirmingShell(upload_client=client, answer=answer), client


# More files than the three deletes `three_in_flight` allows at a time
TWENTY = [f"f{index:02}.bam" for index in range(20)]


@pytest.fixture
def three_in_flight():
    """Allow three deletes in flight at a time."""
    config = get_test_config(max_concurrent_uploads=3)
    with patch("ghga_connector.config.CONFIG", config):
        yield


def _deleted(client: FakeUploadClient) -> list[str]:
    """Return the deleted aliases sorted, as the deletes run concurrently."""
    return sorted(alias for _, alias in client.deleted)


@pytest.mark.parametrize(
    ("alias", "other"),
    [
        ("a.bam", "c.vcf"),
        # As a pattern 's[1].bam' would match 's1.bam', but it names its own file
        ("s[1].bam", "s1.bam"),
    ],
    ids=["plain", "with_wildcards"],
)
@pytest.mark.asyncio
async def test_do_rm_success(alias: str, other: str):
    """An exact alias deletes its own file unasked, wildcards in the alias or not."""
    info, kept = _make_info(alias), _make_info(other)
    shell, client = _rm_shell(info, kept, answer=False)

    await shell._do_rm([alias])

    assert shell.questions == []
    assert client.deleted == [(info.file_id, alias)]
    assert client.uploads == [kept]


@pytest.mark.parametrize(
    ("args", "targets", "unmatched"),
    [
        (["a.bam", "c.vcf"], ["a.bam", "c.vcf"], []),
        (["*.bam"], ["a.bam", "b.bam"], []),
        (["?.vcf"], ["c.vcf"], []),
        (["[ab].bam"], ["a.bam", "b.bam"], []),
        (["[!a]*"], ["b.bam", "c.vcf"], []),
        (["*"], ["a.bam", "b.bam", "c.vcf"], []),
        # Mixed: kept in the order named, each file once.
        (["c.vcf", "*.bam", "a.bam"], ["c.vcf", "a.bam", "b.bam"], []),
        # Matching is case-sensitive, like the aliases.
        (["*.BAM", "c.vcf"], ["c.vcf"], ["*.BAM"]),
        (["missing.bam", "a.bam", "*.txt"], ["a.bam"], ["missing.bam", "*.txt"]),
    ],
)
def test_resolve_rm_targets(args: list[str], targets: list[str], unmatched: list[str]):
    """Aliases and patterns resolve to the files they name, in the order named."""
    uploads = [_make_info("b.bam"), _make_info("a.bam"), _make_info("c.vcf")]

    resolved = ubox_shell._resolve_rm_targets(args, uploads)

    assert [upload.alias for upload in resolved.files] == targets
    assert resolved.unmatched == unmatched


def test_resolve_rm_targets_deleted_files():
    """A pattern skips deleted files; an exact alias of one is already deleted."""
    uploads = [
        _make_info("a.bam", state="inbox"),
        _make_info("gone.bam", state="cancelled"),
    ]

    resolved = ubox_shell._resolve_rm_targets(["*.bam"], uploads)
    assert [upload.alias for upload in resolved.files] == ["a.bam"]
    assert resolved.already_deleted == []

    resolved = ubox_shell._resolve_rm_targets(["gone.bam"], uploads)
    assert resolved.files == []
    assert resolved.unmatched == []
    assert resolved.already_deleted == ["gone.bam"]


@pytest.mark.asyncio
async def test_do_rm_without_args(capsys):
    """The rm command without an argument prints its usage and deletes nothing."""
    shell, client = _rm_shell(_make_info("a.bam"))

    await shell._do_rm([])

    assert client.deleted == []
    assert "usage" in capsys.readouterr().err.lower()


@pytest.mark.parametrize(
    ("aliases", "args"),
    [
        # 's[1].bam' is no alias here, so it is a pattern that matches 's1.bam'
        (["s1.bam"], ["s[1].bam"]),
        (["a.bam", "b.bam"], ["a.bam", "b.bam"]),
    ],
    ids=["one_pattern_match", "several_aliases"],
)
@pytest.mark.asyncio
async def test_do_rm_asks_and_declining_deletes_nothing(
    capsys, aliases: list[str], args: list[str]
):
    """A single pattern match or several files are listed and asked about, and
    declining deletes nothing.
    """
    shell, client = _rm_shell(*map(_make_info, aliases), answer=False)

    await shell._do_rm(args)

    count = len(aliases)
    assert shell.questions == [f"Delete {count} file(s)?"]
    out = capsys.readouterr().out
    listing = "".join(f"  {alias}\n" for alias in aliases)
    assert f"This deletes {count} file(s):\n{listing}" in out
    assert "Nothing was deleted." in out
    assert client.deleted == []


@pytest.mark.asyncio
async def test_do_rm_already_deleted_sends_no_request(capsys):
    """An exact alias of a deleted file is reported and not deleted again, and the
    file named beside it is deleted only after confirmation.
    """
    shell, client = _rm_shell(
        _make_info("gone.bam", state="cancelled"), _make_info("a.bam")
    )

    await shell._do_rm(["gone.bam", "a.bam"])

    assert _deleted(client) == ["a.bam"]
    assert len(shell.questions) == 1
    captured = capsys.readouterr()
    assert "'gone.bam' is already deleted." in captured.out
    assert captured.err == ""


@pytest.mark.asyncio
async def test_do_rm_lists_files_and_deletes_after_confirmation(capsys):
    """Several files are listed one per line, then deleted once confirmed."""
    shell, client = _rm_shell(
        _make_info("b.bam"), _make_info("a.bam"), _make_info("c.vcf")
    )

    await shell._do_rm(["c.vcf", "*.bam"])

    assert shell.questions == ["Delete 3 file(s)?"]
    out = capsys.readouterr().out
    assert "This deletes 3 file(s):\n  c.vcf\n  a.bam\n  b.bam\n" in out
    assert _deleted(client) == ["a.bam", "b.bam", "c.vcf"]


@pytest.mark.asyncio
async def test_do_rm_reports_unmatched_and_deletes_the_rest(capsys):
    """Arguments that match nothing are reported; the others are deleted once
    confirmed.
    """
    shell, client = _rm_shell(_make_info("a.bam"))

    await shell._do_rm(["missing.bam", "a.bam", "*.vcf"])

    assert shell.questions == ["Delete 1 file(s)?"]
    assert _deleted(client) == ["a.bam"]
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "No file with alias 'missing.bam' was found in the upload box.",
        "No file in the upload box matches '*.vcf'.",
    ]
    assert "Deleted 'a.bam'" in captured.out


@pytest.mark.parametrize(
    "first_word_deleted", [False, True], ids=["matches_nothing", "names_a_deleted_file"]
)
@pytest.mark.asyncio
async def test_do_rm_asks_for_an_alias_with_a_space_typed_without_quotes(
    capsys, first_word_deleted: bool
):
    """Typed without quotes, an alias with a space splits in two, and the file its
    last word names is asked about, not deleted.
    """
    infos = [_make_info("old sample.bam"), _make_info("sample.bam")]
    if first_word_deleted:
        infos.append(_make_info("old", state="cancelled"))
    shell, client = _rm_shell(*infos, answer=False)

    await shell._handle_line("rm old sample.bam")

    assert shell.questions == ["Delete 1 file(s)?"]
    assert client.deleted == []
    assert "This deletes 1 file(s):\n  sample.bam\n" in capsys.readouterr().out


_LOCKED = UploadBoxLockedError(work_package_id=uuid4())


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (_LOCKED, str(_LOCKED)),
        (
            ConnectionFailedError(url="https://example.org/ucs", reason="unreachable"),
            "Could not connect to the server. Reason: unreachable",
        ),
    ],
    ids=["locked", "no_connection"],
)
@pytest.mark.usefixtures("three_in_flight")
@pytest.mark.asyncio
async def test_do_rm_stops_after_a_box_wide_error(
    capsys, error: Exception, reason: str
):
    """After a box-wide error the deletes not yet sent are skipped, and every file is
    listed once under that error.
    """
    shell, client = _rm_shell(
        *map(_make_info, TWENTY),
        errors=dict.fromkeys(TWENTY, error),
        delete_seconds=0.01,
    )

    await shell._do_rm(["*.bam"])

    assert client.attempted == TWENTY[:3]
    assert client.deleted == []
    assert capsys.readouterr().err.splitlines() == [
        f"Could not delete 20 file(s): {summarize_names(TWENTY)}",
        f"  {reason}",
    ]


@pytest.mark.usefixtures("three_in_flight")
@pytest.mark.asyncio
async def test_ctrl_c_during_rm_returns_to_the_prompt(
    capsys,
    sigint_net,  # noqa: F811
):
    """Ctrl+C during a batch rm lets the deletes already sent finish, sends no more,
    lists the files left out and keeps the shell running.
    """
    shell, client = _rm_shell(*map(_make_info, TWENTY), delete_seconds=0.2)

    line = asyncio.create_task(shell._handle_line("rm *.bam"))
    await asyncio.wait_for(client.deletes_started.wait(), timeout=5)
    os.kill(os.getpid(), signal.SIGINT)
    assert await asyncio.wait_for(line, timeout=5) is True

    assert client.attempted == TWENTY[:3]
    assert _deleted(client) == TWENTY[:3]
    captured = capsys.readouterr()
    assert captured.out.count("Deleted '") == 3
    assert captured.err.splitlines() == [
        f"Could not delete 17 file(s): {summarize_names(TWENTY[3:])}",
        "  Not sent, as Ctrl+C stopped the deletes.",
    ]
    assert line.cancelling() == 0
    assert sigint_net == []


@pytest.mark.parametrize("line", ["rm *.bam", "ls"])
@pytest.mark.asyncio
async def test_ctrl_c_during_the_listing_returns_to_the_prompt(
    capsys,
    line: str,
    sigint_net,  # noqa: F811
):
    """Ctrl+C while rm or ls lists the box stops the command and keeps the shell
    running.
    """

    class SlowListing(FakeUploadClient):
        listing = asyncio.Event()

        async def get_box_uploads(self):
            self.listing.set()
            await asyncio.sleep(5)
            return await super().get_box_uploads()

    client = SlowListing([_make_info("a.bam"), _make_info("b.bam")])
    shell = ConfirmingShell(upload_client=client, answer=True)

    task = asyncio.create_task(shell._handle_line(line))
    await asyncio.wait_for(client.listing.wait(), timeout=5)
    os.kill(os.getpid(), signal.SIGINT)
    assert await asyncio.wait_for(task, timeout=2) is True

    assert client.attempted == []
    assert shell.questions == []
    if line.startswith("rm"):
        assert "Nothing was deleted." in capsys.readouterr().out
    assert task.cancelling() == 0
    assert sigint_net == []


@pytest.mark.usefixtures("three_in_flight")
@pytest.mark.asyncio
async def test_do_rm_bounds_deletes_in_flight():
    """Deletes overlap, but no more are in flight than max_concurrent_uploads."""

    class CountingClient(FakeUploadClient):
        in_flight = peak = 0

        async def delete_file(self, *, file_id, file_alias):
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            await asyncio.sleep(0)
            self.in_flight -= 1
            await super().delete_file(file_id=file_id, file_alias=file_alias)

    client = CountingClient([_make_info(f"{i}.bam") for i in range(7)])
    shell = ConfirmingShell(upload_client=client, answer=True)

    await shell._do_rm(["*.bam"])

    assert len(client.deleted) == 7
    assert client.peak == 3


@pytest.mark.asyncio
async def test_do_rm_failures_do_not_stop_the_batch(capsys):
    """Failures leave the other deletes running and are listed once, by reason."""
    names = ("a.bam", "b.bam", "c.bam", "d.bam")
    errors: dict[str, Exception] = {
        "a.bam": FileNotInBoxError(file_alias="a.bam"),
        "b.bam": RuntimeError("box is locked"),
        "d.bam": RuntimeError("box is locked"),
    }
    shell, client = _rm_shell(*map(_make_info, names), errors=errors)

    await shell._do_rm(["*.bam"])

    assert _deleted(client) == ["c.bam"]
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "Could not delete 1 file(s): a.bam",
        "  Not found in the upload box.",
        "Could not delete 2 file(s): b.bam, d.bam",
        "  box is locked",
    ]
    assert "Deleted 'c.bam'" in captured.out
    assert "Deleted 'a.bam'" not in captured.out


@pytest.mark.asyncio
async def test_do_rm_stale_box_stats_warn_once(capsys):
    """Files deleted with stale box stats count as deleted, with one warning."""
    names = ("a.bam", "b.bam", "c.bam")
    errors: dict[str, Exception] = {
        name: BoxStatsUnavailableError(file_alias=name) for name in names[:2]
    }
    shell, _ = _rm_shell(*map(_make_info, names), errors=errors)

    await shell._do_rm(["*.bam"])

    captured = capsys.readouterr()
    for name in names:
        assert f"Deleted '{name}' from the upload box." in captured.out
    assert captured.err.count("size and file count could not be updated") == 1
    assert "Could not delete" not in captured.err


@pytest.mark.parametrize(
    ("make_error", "reason"),
    [
        (
            lambda alias: FileNotInBoxError(file_alias=alias),
            "Not found in the upload box.",
        ),
        (
            lambda alias: ConnectionFailedError(
                url=f"https://upload.example/{alias}", reason="Connection refused"
            ),
            "Could not connect to the server. Reason: Connection refused",
        ),
        (
            lambda alias: RequestFailedError(url=f"https://upload.example/{alias}"),
            "A request to the server failed.",
        ),
        (
            lambda alias: RequestFailedError(
                url=f"https://upload.example/{alias}", reason="timed out"
            ),
            "A request to the server failed. Reason: timed out",
        ),
        (lambda alias: RuntimeError(" box is locked "), "box is locked"),
    ],
)
def test_failure_reason(make_error: Callable[[str], Exception], reason: str):
    """Errors that name their file are worded the same for every file."""
    assert ubox_shell._failure_reason(make_error("a.bam")) == reason
    assert ubox_shell._failure_reason(make_error("b.bam")) == reason


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("y\r", True),
        ("YES\r", True),
        ("n\r", False),
        ("\r", False),  # the default is no
        ("yeah\r", False),
        ("\x04", False),  # Ctrl+D
        ("\x03", False),  # Ctrl+C
    ],
)
@pytest.mark.asyncio
async def test_confirm(keys: str, expected: bool):
    """Only 'y' or 'yes' confirms; anything else, Ctrl+D and Ctrl+C decline."""
    shell = UboxShell(upload_client=FakeUploadClient(), my_private_key=SecretBytes(b""))
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=DummyOutput()),
    ):
        pipe_input.send_text(keys)
        assert await shell._confirm("Delete?") is expected


@pytest.mark.asyncio
async def test_do_upload_glob(monkeypatch, tmp_path: Path):
    """The upload command with a glob uploads each match using its file name."""
    for name in ("one.bam", "two.bam"):
        (tmp_path / name).write_text("plaintext content")

    captured: list[list[tuple[str, str]]] = []

    async def fake_upload_files_from_list(
        *,
        upload_client,
        file_info_list,
        my_private_key,
        max_concurrent_uploads,
        max_concurrent_files,
        free_box_advice,
    ):
        assert "`rm ALIAS`" in free_box_advice
        captured.append([(fi.alias, Path(fi.path).name) for fi in file_info_list])

    monkeypatch.setattr(
        ubox_shell, "upload_files_from_list", fake_upload_files_from_list
    )

    shell = UboxShell(
        upload_client=FakeUploadClient(), my_private_key=SecretBytes(b"key")
    )
    await shell._do_upload([str(tmp_path / "*.bam")])

    assert len(captured) == 1
    assert sorted(captured[0]) == [("one.bam", "one.bam"), ("two.bam", "two.bam")]


@pytest.mark.asyncio
async def test_do_upload_with_alias(monkeypatch, tmp_path: Path):
    """The upload command with --alias uploads a single file under that alias."""
    target = tmp_path / "data.bam"
    target.write_text("plaintext content")

    captured: list[list[tuple[str, str]]] = []

    async def fake_upload_files_from_list(
        *,
        upload_client,
        file_info_list,
        my_private_key,
        max_concurrent_uploads,
        max_concurrent_files,
        free_box_advice,
    ):
        assert "`rm ALIAS`" in free_box_advice
        captured.append([(fi.alias, Path(fi.path).name) for fi in file_info_list])

    monkeypatch.setattr(
        ubox_shell, "upload_files_from_list", fake_upload_files_from_list
    )

    shell = UboxShell(
        upload_client=FakeUploadClient(), my_private_key=SecretBytes(b"key")
    )
    await shell._do_upload(["--alias", "custom", str(target)])

    assert captured == [[("custom", "data.bam")]]


@pytest.mark.asyncio
async def test_do_upload_alias_rejects_multiple(monkeypatch, tmp_path: Path, capsys):
    """The upload command with --alias and multiple matched files is rejected."""
    for name in ("one.bam", "two.bam"):
        (tmp_path / name).write_text("plaintext content")

    async def fail_if_called(**kwargs):  # pragma: no cover - must not run
        raise AssertionError("upload should not be attempted")

    monkeypatch.setattr(ubox_shell, "upload_files_from_list", fail_if_called)

    shell = UboxShell(
        upload_client=FakeUploadClient(), my_private_key=SecretBytes(b"key")
    )
    await shell._do_upload(["--alias", "custom", str(tmp_path / "*.bam")])

    assert "exactly one" in capsys.readouterr().err


async def _complete(completer: UboxCompleter, text: str) -> list[str]:
    """Collect the completion texts the completer yields for the given input."""
    document = Document(text, cursor_position=len(text))
    return [
        completion.text
        async for completion in completer.get_completions_async(document, None)
    ]


@pytest.mark.asyncio
async def test_complete_command_names():
    """The first word completes against the known command names."""
    completer = UboxCompleter(upload_client=FakeUploadClient())

    assert set(await _complete(completer, "")) == {
        "upload",
        "ls",
        "rm",
        "help",
        "exit",
        "quit",
    }
    assert await _complete(completer, "r") == ["rm"]
    assert sorted(await _complete(completer, "e")) == ["exit"]


@pytest.mark.asyncio
async def test_complete_ls_flag():
    """The ls command completes --show-deleted, but only once."""
    completer = UboxCompleter(upload_client=FakeUploadClient())

    assert await _complete(completer, "ls ") == ["--show-deleted"]
    assert await _complete(completer, "ls --s") == ["--show-deleted"]
    # Already present, so it is not offered again.
    assert await _complete(completer, "ls --show-deleted ") == []


@pytest.mark.asyncio
async def test_complete_rm_remote_aliases():
    """The rm command completes against box aliases, prefix-filtered."""
    client = FakeUploadClient([_make_info("alpha.vcf"), _make_info("beta.bam")])
    completer = UboxCompleter(upload_client=client)

    assert sorted(await _complete(completer, "rm ")) == ["alpha.vcf", "beta.bam"]
    assert await _complete(completer, "rm al") == ["alpha.vcf"]
    # Only the first argument is completed.
    assert await _complete(completer, "rm alpha.vcf ") == []


@pytest.mark.asyncio
async def test_complete_rm_quotes_an_alias_with_a_space():
    """An alias with a space completes quoted, so rm deletes only that file, unasked."""
    shell, client = _rm_shell(
        _make_info("old sample.bam"), _make_info("sample.bam"), answer=False
    )
    completer = UboxCompleter(upload_client=client)

    (completion,) = await _complete(completer, "rm old")
    assert completion == "'old sample.bam'"

    await shell._handle_line(f"rm {completion}")

    assert shell.questions == []
    assert _deleted(client) == ["old sample.bam"]


@pytest.mark.asyncio
async def test_complete_rm_keeps_a_space_in_a_quoted_prefix():
    """While a quote is open, its space belongs to the alias being completed."""
    client = FakeUploadClient(
        [_make_info("old sample.bam"), _make_info("old scan.bam")]
    )
    completer = UboxCompleter(upload_client=client)

    assert sorted(await _complete(completer, "rm 'old s")) == [
        "'old sample.bam'",
        "'old scan.bam'",
    ]
    assert await _complete(completer, "rm 'old sa") == ["'old sample.bam'"]
    assert await _complete(completer, 'rm "old sc') == ["'old scan.bam'"]


@pytest.mark.asyncio
async def test_complete_a_quote_inside_other_quotes(tmp_path: Path, monkeypatch):
    """A quote inside the other kind of quotes is text, so it neither opens a word for
    rm nor hides the paths after a closed argument for upload.
    """
    client = FakeUploadClient([_make_info("it's x.bam")])
    completer = UboxCompleter(upload_client=client)
    (tmp_path / "it's.bam").touch()
    monkeypatch.chdir(tmp_path)

    assert await _complete(completer, "rm \"it's") == [shlex.quote("it's x.bam")]
    assert await _complete(completer, 'upload "it\'s.bam" ') == ["it's.bam"]


@pytest.mark.asyncio
async def test_complete_rm_offers_only_live_files():
    """Deleted files are not offered, as rm would only report them as deleted."""
    client = FakeUploadClient(
        [_make_info("gone.bam", state="cancelled"), _make_info("live.bam")]
    )
    completer = UboxCompleter(upload_client=client)

    assert await _complete(completer, "rm ") == ["live.bam"]


@pytest.mark.asyncio
async def test_complete_upload_local_paths(tmp_path: Path):
    """The upload command completes against local filesystem paths."""
    (tmp_path / "sample1.txt").write_text("data")
    (tmp_path / "sample2.txt").write_text("data")
    completer = UboxCompleter(upload_client=FakeUploadClient())

    completions = await _complete(completer, f"upload {tmp_path}/sam")
    # PathCompleter completes the remainder after the typed prefix.
    assert sorted(completions) == ["ple1.txt", "ple2.txt"]


@pytest.mark.asyncio
async def test_complete_upload_alias_flag():
    """A leading dash on an upload argument completes the --alias flag."""
    completer = UboxCompleter(upload_client=FakeUploadClient())
    assert await _complete(completer, "upload -") == ["--alias"]


@pytest.mark.asyncio
async def test_complete_upload_suppresses_alias_value(tmp_path: Path):
    """No completion is offered for the user-chosen value right after --alias."""
    (tmp_path / "sample.txt").write_text("data")
    completer = UboxCompleter(upload_client=FakeUploadClient())

    # Typing the alias value itself yields nothing...
    assert await _complete(completer, "upload --alias my") == []
    # ...but the following positional argument resumes path completion.
    assert await _complete(completer, f"upload --alias myname {tmp_path}/sam") == [
        "ple.txt"
    ]


@pytest.mark.asyncio
async def test_complete_rm_alias_cache(monkeypatch):
    """Remote aliases are cached within the TTL and refetched once it elapses."""
    calls = 0

    class CountingClient(FakeUploadClient):
        async def get_box_uploads(self):
            nonlocal calls
            calls += 1
            return list(self.uploads)

    client = CountingClient([_make_info("alpha.vcf")])
    completer = UboxCompleter(upload_client=client)

    clock = {"now": 1000.0}
    monkeypatch.setattr(ubox_shell.time, "monotonic", lambda: clock["now"])

    await _complete(completer, "rm ")
    await _complete(completer, "rm a")
    assert calls == 1  # second lookup served from cache

    clock["now"] += ubox_shell._ALIAS_CACHE_TTL + 1
    await _complete(completer, "rm ")
    assert calls == 2  # cache expired, refetched
