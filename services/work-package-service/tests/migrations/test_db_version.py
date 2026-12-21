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

"""Test that the CLI runs a command only on a database at `DB_VERSION`, and that
`migrate-db` migrates down to a target version.
"""

import pytest
import typer
from typer.main import get_group
from typer.testing import CliRunner

from hexkit.providers.mongodb.migrations import (
    DbDowngradedError,
    DbVersionMismatchError,
    MigrationDefinition,
)
from hexkit.providers.mongodb.testutils import MongoDbFixture
from tests.fixtures import fixture_config  # noqa: F401
from wps import cli as cli_module
from wps import main
from wps.config import Config
from wps.main import DB_VERSION, MIN_TARGET_DB_VERSION, lowest_target_version
from wps.migrations import MIGRATION_MAP, V2Migration

cli = cli_module.cli

# `migrate-db` alone runs on any version, since setting the version is its job
COMMANDS = sorted(set(get_group(cli).commands) - {"migrate-db"})


@pytest.fixture(autouse=True)
def empty_database(
    mongodb: MongoDbFixture, config: Config, monkeypatch: pytest.MonkeyPatch
):
    """Point the CLI at an empty database, as a fresh deployment finds it."""
    mongodb.empty_collections()
    monkeypatch.setattr(cli_module, "Config", lambda: config)
    monkeypatch.setattr(main, "Config", lambda: config)
    monkeypatch.setattr(main, "configure_logging", lambda config: None)


def stub_command(name: str, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace a command with a stub that records its calls, so it does no real work."""
    calls: list[str] = []
    info = next(info for info in cli.registered_commands if info.name == name)
    monkeypatch.setattr(info, "callback", lambda: calls.append(name))
    return calls


@pytest.mark.parametrize("command", COMMANDS)
def test_command_refuses_unmigrated_db(command: str, monkeypatch: pytest.MonkeyPatch):
    """A command does not start when the database is not migrated."""
    calls = stub_command(command, monkeypatch)
    result = CliRunner().invoke(cli, [command])
    assert isinstance(result.exception, DbVersionMismatchError)
    assert not calls


@pytest.mark.parametrize("command", COMMANDS)
def test_command_runs_after_migrate_db(command: str, monkeypatch: pytest.MonkeyPatch):
    """A command starts once `migrate-db` has brought the database to `DB_VERSION`."""
    result = CliRunner().invoke(cli, ["migrate-db"])
    assert result.exit_code == 0, result.output
    calls = stub_command(command, monkeypatch)
    result = CliRunner().invoke(cli, [command])
    assert result.exit_code == 0, result.output
    assert calls == [command]


def test_lowest_target_version():
    """The lowest target version is the highest version that can't be unapplied."""

    class V3IrreversibleMigration(MigrationDefinition):
        """V3 migration that doesn't subclass `Reversible`"""

        version = 3

        async def apply(self):
            pass

    # All wps migrations can be unapplied, so the database can go down to version 1
    assert lowest_target_version(MIGRATION_MAP) == 1

    # An irreversible V3 keeps the database at version 3
    assert lowest_target_version({2: V2Migration, 3: V3IrreversibleMigration}) == 3


@pytest.mark.parametrize(
    "target_db_version", [MIN_TARGET_DB_VERSION - 1, DB_VERSION + 1]
)
def test_migrate_db_refuses_target_out_of_range(
    target_db_version: int, monkeypatch: pytest.MonkeyPatch
):
    """`migrate-db` refuses a target version below `MIN_TARGET_DB_VERSION` or above
    `DB_VERSION`.
    """
    migrate_calls: list[int] = []

    async def record_migrate_db(*, target_version: int) -> None:
        migrate_calls.append(target_version)

    monkeypatch.setattr(cli_module, "migrate_db", record_migrate_db)
    # Outside standalone mode, the CLI raises the usage error instead of printing it
    result = CliRunner().invoke(
        cli,
        ["migrate-db", f"--target-db-version={target_db_version}"],
        standalone_mode=False,
    )
    assert isinstance(result.exception, typer.BadParameter), result.output
    assert result.exception.param and result.exception.param.name == "target_db_version"
    assert not migrate_calls


def test_migrate_db_down_and_back_up(monkeypatch: pytest.MonkeyPatch):
    """`migrate-db --target-db-version` migrates the database down, and the newer
    release migrates it back up once the release at the lower version has started.
    """
    # Migrate to DB_VERSION, then down to 2
    result = CliRunner().invoke(cli, ["migrate-db"])
    assert result.exit_code == 0, result.output
    result = CliRunner().invoke(cli, ["migrate-db", "--target-db-version=2"])
    assert result.exit_code == 0, result.output

    # Every other command refuses to start
    for command in COMMANDS:
        calls = stub_command(command, monkeypatch)
        result = CliRunner().invoke(cli, [command])
        assert isinstance(result.exception, DbVersionMismatchError)
        assert not calls

    # The newer release refuses to migrate back up while the downgrade flag is set
    result = CliRunner().invoke(cli, ["migrate-db"])
    assert isinstance(result.exception, DbDowngradedError)

    # The release at version 2 starts, which clears the flag. The option's default is
    # bound at import, so the old release's DB_VERSION is passed as the target instead.
    with monkeypatch.context() as old_release:
        old_release.setattr(main, "MIGRATION_MAP", {2: V2Migration})
        result = CliRunner().invoke(cli, ["migrate-db", "--target-db-version=2"])
    assert result.exit_code == 0, result.output

    # The newer release migrates back up, and the other commands start again
    result = CliRunner().invoke(cli, ["migrate-db"])
    assert result.exit_code == 0, result.output
    for command in COMMANDS:
        calls = stub_command(command, monkeypatch)
        result = CliRunner().invoke(cli, [command])
        assert result.exit_code == 0, result.output
        assert calls == [command]
