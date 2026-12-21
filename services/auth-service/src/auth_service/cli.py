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

"""Command line interface of the service"""

import asyncio
import sys
from typing import Annotated

import typer

from ghga_service_commons.utils.utc_dates import assert_tz_is_utc
from hexkit.providers.mongodb.migrations import check_db_version

cli = typer.Typer()


@cli.callback(invoke_without_command=True)
def require_command(ctx: typer.Context):
    """Run the REST APIs or the event consumer, publish events, or migrate the database."""
    # Started without a command, the executable must fail visibly
    # rather than run a service whose migrations may not have run.
    if ctx.invoked_subcommand is None:
        typer.echo(
            "auth-service needs a command."
            " Start the service with `auth-service run-rest` or"
            " `auth-service consume-events`, and run"
            " `auth-service migrate-db` before it, for instance in an init container.\n",
            err=True,
        )
        typer.echo(ctx.get_help(), err=True)
        raise typer.Exit(code=2)
    # Click parses a command's own `--help` only after this callback has run
    if ctx.invoked_subcommand == "migrate-db" or "--help" in sys.argv:
        return
    from auth_service.config import Config  # noqa: PLC0415
    from auth_service.main import DB_VERSION  # noqa: PLC0415

    asyncio.run(check_db_version(config=Config(), target_version=DB_VERSION))


# The callback and the commands import the config and `main` themselves: importing
# either builds the module-level config, whose validation errors would otherwise hide
# the message above.


@cli.command(name="run-rest")
def sync_run_api():
    """Run the HTTP REST APIs set in `provide_apis`."""
    from auth_service.main import run_rest_app  # noqa: PLC0415

    assert_tz_is_utc()
    asyncio.run(run_rest_app())


@cli.command(name="consume-events")
def sync_consume_events(run_forever: bool = True):
    """Run an event consumer listening to the configured topic."""
    from auth_service.main import consume_events  # noqa: PLC0415

    asyncio.run(consume_events(run_forever=run_forever))


@cli.command(name="publish-events")
def sync_publish_events(
    all: Annotated[
        bool,
        typer.Option(help="Set to (re)publish all events regardless of status"),
    ] = False,
):
    """Publish the user changes not yet published as events."""
    from auth_service.main import publish_events  # noqa: PLC0415

    asyncio.run(publish_events(all=all))


@cli.command(name="migrate-db")
def sync_migrate_db(
    target_db_version: Annotated[
        int | None,
        typer.Option(
            help="The database version to migrate to: by default the one this release"
            + " expects, which is also the highest allowed. A lower version migrates the"
            + " database down, as far as the migrations can be reversed.",
        ),
    ] = None,
):
    """Run database migrations."""
    from auth_service.main import (  # noqa: PLC0415
        DB_VERSION,
        MIN_TARGET_DB_VERSION,
        migrate_db,
    )

    # `main` isn't imported before the command runs, so the option checks its range here
    if target_db_version is None:
        target_db_version = DB_VERSION
    if not MIN_TARGET_DB_VERSION <= target_db_version <= DB_VERSION:
        raise typer.BadParameter(
            f"{target_db_version} is not in the range"
            + f" {MIN_TARGET_DB_VERSION}<=x<={DB_VERSION}.",
            param_hint="'--target-db-version'",
        )
    asyncio.run(migrate_db(target_version=target_db_version))
