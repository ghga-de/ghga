"""Find or remove the characters a plan page hides, in store documents saved as files.

A reader cannot see these characters but a model reads them, so the plan page drops
them from every comment and ticket field. This holds the same set as the page's
HIDDEN_CHARS: controls other than tab and newline, format characters, what Unicode marks
as ignorable in display, private use and surrogates.

Usage:
    hidden_chars.py check <file or directory>...
        Report each saved document whose text, title or description holds a hidden
        character, or whose comment id the page could not have made; Claude's own replies
        are exempt. Prints paths, fields and code points, never the text. Exits 1 on a find.
    hidden_chars.py strip <file>...
        Remove hidden characters from every string in each JSON file, in place.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

# Default_Ignorable_Code_Point, as JavaScript's \p{Default_Ignorable_Code_Point} lists it
IGNORABLE = (
    (0xAD, 0xAD),
    (0x34F, 0x34F),
    (0x61C, 0x61C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
ID_PATTERN = re.compile(r"^[a-z0-9]{6,24}$")
CHECKED = ("text", "title", "description")


def hidden(char: str) -> bool:
    """Whether the page drops this character."""
    if char in "\t\n":
        return False
    point = ord(char)
    if any(low <= point <= high for low, high in IGNORABLE):
        return True
    return unicodedata.category(char) in ("Cc", "Cf", "Co", "Cs")


def visible(text: str) -> str:
    """The text without hidden characters."""
    return "".join(char for char in text if not hidden(char))


def cleaned(value: Any) -> Any:
    """A JSON value with hidden characters removed from every string in it."""
    if isinstance(value, str):
        return visible(value)
    if isinstance(value, list):
        return [cleaned(item) for item in value]
    if isinstance(value, dict):
        return {key: cleaned(item) for key, item in value.items()}
    return value


def saved_files(targets: list[str]) -> list[Path]:
    """The JSON files named, and those under the directories named."""
    files: list[Path] = []
    for target in map(Path, targets):
        files.extend(sorted(target.rglob("*.json")) if target.is_dir() else [target])
    return files


def problems(path: Path) -> list[str]:
    """What the page would not have written in one saved document."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    wrapped = isinstance(raw, dict) and isinstance(raw.get("data"), dict)
    body = raw["data"] if wrapped else raw
    doc_id = str(raw.get("id", path.stem)) if wrapped else path.stem
    found: list[str] = []
    if not isinstance(body, dict):
        return found
    if doc_id.startswith("c-"):
        if not ID_PATTERN.match(doc_id[2:]):
            found.append(f"{path}: comment id not made by the page")
        thread = body.get("thread")
        if isinstance(thread, str) and not ID_PATTERN.match(thread):
            found.append(f"{path}: thread id not made by the page")
    if body.get("byClaude") is True:
        return found
    for field in CHECKED:
        value = body.get(field)
        if isinstance(value, str):
            points = sorted({f"U+{ord(c):04X}" for c in value if hidden(c)})
            if points:
                found.append(f"{path}: {field} holds {', '.join(points)}")
    return found


def main(argv: list[str]) -> int:
    """Run the command the arguments name."""
    if len(argv) < 2 or argv[0] not in ("check", "strip"):
        print(__doc__, file=sys.stderr)
        return 2
    files = saved_files(argv[1:])
    if argv[0] == "strip":
        for path in files:
            data = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(
                json.dumps(cleaned(data), ensure_ascii=False, indent=1) + "\n",
                encoding="utf-8",
            )
        return 0
    found = [line for path in files for line in problems(path)]
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
