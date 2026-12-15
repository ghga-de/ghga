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

"""Test the command line entrypoints."""

from importlib.metadata import entry_points

import pytest

from ghga_validator import __main__


def test_command_names():
    """Test that the command runs as ghga-validator and as its deprecated alias."""
    commands = {
        entry_point.name: entry_point.value
        for entry_point in entry_points(group="console_scripts")
        if entry_point.dist is not None and entry_point.dist.name == "ghga_validator"
    }

    assert commands == {
        "ghga-validator": "ghga_validator.__main__:run",
        "ghga_validator": "ghga_validator.__main__:run_deprecated_alias",
    }


def test_deprecated_alias_warns_and_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """Test that the deprecated alias warns on stderr only and then runs the CLI."""
    calls = []
    monkeypatch.setattr(__main__, "run", lambda: calls.append("run"))

    __main__.run_deprecated_alias()

    captured = capsys.readouterr()
    assert calls == ["run"]
    assert "use 'ghga-validator' instead" in captured.err
    assert captured.out == ""
