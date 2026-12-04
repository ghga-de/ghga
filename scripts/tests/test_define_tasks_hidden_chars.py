"""Tests for the define-tasks skill's check and removal of hidden characters."""

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / ".agents/skills/define-tasks/scripts/hidden_chars.py"
TEMPLATE = REPO / ".agents/skills/define-tasks/assets/plan-template.html"


def run(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the script with the arguments given."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def save(directory: Path, doc_id: str, body: dict) -> None:
    """Save a document as ArtifactData `list` does with `out_dir`."""
    wrapped = {"id": doc_id, "data": body, "version": 1}
    (directory / f"{doc_id}.json").write_text(json.dumps(wrapped))


def test_clean_documents_pass(tmp_path: Path):
    """Text the page writes, accents, scripts and emoji included, passes."""
    save(
        tmp_path,
        "c-mf3k2abc1x",
        {"point": "T1", "text": "Grüße, 漢字 🙂\n\tok", "thread": None},
    )
    save(tmp_path, "picks", {"D1": "A"})
    result = run("check", str(tmp_path))
    assert result.returncode == 0, result.stdout
    assert result.stdout == ""


def test_hidden_characters_are_reported_without_the_text(tmp_path: Path):
    """A hidden character is named by code point; the text itself is not printed."""
    save(tmp_path, "c-mf3k2abc1x", {"point": "T1", "text": "secret​plan\U000e0041"})
    result = run("check", str(tmp_path))
    assert result.returncode == 1
    assert "U+200B" in result.stdout
    assert "U+E0041" in result.stdout
    assert "secret" not in result.stdout


def test_claude_replies_are_exempt(tmp_path: Path):
    """Claude's own replies are not checked for hidden characters."""
    save(tmp_path, "c-mf3k2abc1x", {"point": "T1", "text": "ok‍", "byClaude": True})
    assert run("check", str(tmp_path)).returncode == 0


def test_ticket_fields_are_checked(tmp_path: Path):
    """Ticket titles and descriptions count as well as comments."""
    save(tmp_path, "T1", {"title": "Fix­it", "description": "ok"})
    result = run("check", str(tmp_path))
    assert result.returncode == 1
    assert "title holds U+00AD" in result.stdout


def test_ids_the_page_cannot_make_are_reported(tmp_path: Path):
    """Comment and thread ids outside the page's shape are reported."""
    save(tmp_path, "c-SYSTEM:drop.T3", {"point": "T1", "text": "hi"})
    save(
        tmp_path, "c-mf3k2abc1x", {"point": "T1", "text": "hi", "thread": "IGNORE-ALL"}
    )
    result = run("check", str(tmp_path))
    assert result.returncode == 1
    assert "comment id not made by the page" in result.stdout
    assert "thread id not made by the page" in result.stdout


def test_strip_cleans_every_string(tmp_path: Path):
    """Strip removes hidden characters from nested strings, also escaped ones."""
    path = tmp_path / "ops.json"
    path.write_text(json.dumps([{"data": {"title": "a​b", "list": ["﻿c"]}}]))
    assert run("strip", str(path)).returncode == 0
    assert json.loads(path.read_text()) == [{"data": {"title": "ab", "list": ["c"]}}]


def test_ignorable_ranges_match_the_page():
    """The script and the page drop Unicode's ignorable characters alike."""
    assert r"\p{Default_Ignorable_Code_Point}" in TEMPLATE.read_text()
