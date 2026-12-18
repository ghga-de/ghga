#!/usr/bin/env python3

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

"""Quarto pre-render hook: show this package's own version in the navbar badge.

great-docs writes the badge into the navbar title of the generated ``_quarto.yml``
from the latest GitHub Release of the repository named by ``repo:``. In a monorepo
that is whichever component was released last, and its tag carries the component
prefix (``vhexkit/11.0.0``). This hook rewrites the badge from the version declared
in the package's own ``pyproject.toml``, the version the PyPI lane releases from.
Quarto reads the project configuration again after the pre-render scripts ran, so
the rewritten badge is the one rendered.

The release date tooltip is dropped: a declared version is often not tagged yet, so
the date of the latest release would belong to another version.

Registered via ``pre_render:`` in ``great-docs.yml``. Quarto runs it with the build
project directory as CWD and also exposes ``QUARTO_PROJECT_DIR``.

TODO: Drop this once great-docs can be told the version directly (as of 0.18.0 there
is no config key for it).
"""

from __future__ import annotations

import os
import re
import sys
import tomllib
from pathlib import Path

# great-docs renders the badge as a raw HTML span in the navbar title. The span can
# be folded over several lines of the YAML scalar, hence the whitespace tolerance.
BADGE_RE = re.compile(r'<span\s+class="version-badge"[^>]*>[^<]*</span>')


def _project_dir() -> Path:
    env = os.environ.get("QUARTO_PROJECT_DIR")
    return Path(env) if env else Path.cwd()


def _package_pyproject(start: Path) -> Path | None:
    """The first ``pyproject.toml`` above the build directory, the package's own."""
    for directory in start.resolve().parents:
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return None


def main() -> int:
    project_dir = _project_dir()
    pyproject = _package_pyproject(project_dir)
    if pyproject is None:
        print(f"[set_version_badge] no pyproject.toml above {project_dir}; skipping")
        return 0
    quarto_yml = project_dir / "_quarto.yml"
    text = quarto_yml.read_text(encoding="utf-8")

    version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    badge = f'<span class="version-badge">v{version}</span>'
    new_text, count = BADGE_RE.subn(badge, text, count=1)
    if not count:
        print("[set_version_badge] no version badge in _quarto.yml; skipping")
        return 0

    quarto_yml.write_text(new_text, encoding="utf-8")
    print(f"[set_version_badge] set the navbar badge to v{version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
