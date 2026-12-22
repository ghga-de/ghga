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

"""Metadata related CLI"""

import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from ghga_datasteward_kit import metadata, study_pid_reservation
from ghga_datasteward_kit import submit_pending as submit_pending_module
from ghga_datasteward_kit.amendment import amendment, legacy_submission
from ghga_datasteward_kit.amendment.amendment import AccessionChanges
from ghga_datasteward_kit.amendment.exceptions import AmendmentAbortedError
from ghga_transpiler.cli import transpile
from metldata.submission_registry.submission_registry import SubmissionRegistry

cli = typer.Typer(no_args_is_help=True)

cli.command(no_args_is_help=True)(transpile)


@cli.command(no_args_is_help=True)
def submit(
    submission_title: str = typer.Option(..., help="The title of the submission."),
    submission_description: str = typer.Option(
        ..., help="The description of the submission."
    ),
    metadata_path: Path = typer.Option(
        ...,
        help="The path to the metadata JSON file.",
        exists=True,
        dir_okay=False,
        file_okay=True,
        readable=True,
    ),
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
    # Annotated, so that calling the function directly gets None rather than the Option
    replaces: Annotated[
        list[str] | None,
        typer.Option(
            help=(
                "The exact PID of a study the new study supersedes, a study PID or a"
                " legacy accession. Repeat it to merge several studies."
            ),
        ),
    ] = None,
):
    """Submit metadata to local submission registry (no upload takes place).

    With '--replaces', the new study supersedes the named studies, each of which must
    be held by a completed submission and not be superseded already. A single study
    with a study PID is continued: the new study gets its root with the version
    raised by one. For a merge, it asks which lineage to continue, or none, and must
    run in a terminal to be answered.
    """
    logging.basicConfig(level=logging.CRITICAL)
    try:
        metadata.submit_metadata_from_path(
            submission_title=submission_title,
            submission_description=submission_description,
            metadata_path=metadata_path,
            config_path=config_path,
            supersedes=replaces or (),
            choose_merge_lineage=_choose_merge_lineage,
        )
    # refused before the submission is created (nothing written), or created but not
    # completed (left pending, which the message says)
    except (
        SubmissionRegistry.PredecessorError,
        metadata.MergeLineageAbortedError,
        metadata.SubmissionNotCompletedError,
    ) as error:
        message = str(error)
        # metldata names no dskit commands, so the way to finish it is added here
        if isinstance(error, SubmissionRegistry.PredecessorSupersededByPendingError):
            message += " Finish it with 'dskit metadata submit-pending'."
        typer.echo(message)
        raise typer.Abort() from error


def _choose_merge_lineage(continuable: Sequence[str]) -> str | None:
    """Ask which of the merged studies' lineages the new study continues, or none.

    As for `amend`, the question is never answered without a terminal, so that piped
    input cannot answer for a person who never saw the choices.

    Raises:
        MergeLineageAbortedError: when stdin is not a terminal.
    """
    if not sys.stdin.isatty():
        raise metadata.MergeLineageAbortedError(
            "Choosing the lineage of a merge needs a terminal, but stdin is not one."
            " Re-run it interactively."
        )

    new_lineage = len(continuable) + 1
    typer.echo(
        "The new study merges several studies. Which lineage should it continue?"
    )
    for number, study_pid in enumerate(continuable, start=1):
        typer.echo(f"  {number}) {study_pid}")
    typer.echo(f"  {new_lineage}) none, start a new lineage")

    while not 1 <= (answer := typer.prompt("Choose a number", type=int)) <= new_lineage:
        typer.echo(f"Choose a number from 1 to {new_lineage}.")

    return None if answer == new_lineage else continuable[answer - 1]


@cli.command(no_args_is_help=True)
def replace_study(
    old_pid: str = typer.Argument(
        ...,
        help="The exact PID of the superseded study, a study PID or a legacy"
        " accession.",
    ),
    new_pid: str = typer.Argument(
        ...,
        help="The exact PID of the study that supersedes it, a study PID or a legacy"
        " accession.",
    ),
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """Record that a submitted study supersedes another submitted study.

    Both studies must be held by completed submissions. The old study must not be
    superseded already. The new study must not already be an older version of the
    old study: if B supersedes A, A cannot then supersede B.

    Nothing else about the new study changes: its metadata and PIDs stay the same.

    Asks for confirmation first, since no command removes a recorded relation.
    """
    logging.basicConfig(level=logging.CRITICAL)
    if not _confirm_replace_study(old_pid=old_pid, new_pid=new_pid):
        raise typer.Abort()

    try:
        written = metadata.replace_study_from_path(
            predecessor=old_pid, successor=new_pid, config_path=config_path
        )
    # every refusal writes nothing
    except (
        SubmissionRegistry.PredecessorError,
        SubmissionRegistry.UnexpectedChangeError,
    ) as error:
        message = str(error)
        # metldata names no dskit commands, so the way to finish it is added here
        if isinstance(error, SubmissionRegistry.PredecessorSupersededByPendingError):
            message += " Finish it with 'dskit metadata submit-pending'."
        typer.echo(message)
        raise typer.Abort() from error

    if written:
        typer.echo(f"Study {new_pid} now supersedes {old_pid}.")
    else:
        typer.echo(
            f"Warning: Study {new_pid} supersedes {old_pid} already, nothing changed."
        )


def _confirm_replace_study(*, old_pid: str, new_pid: str) -> bool:
    """Ask whether the new study supersedes the old one, since the two PIDs are easy
    to swap and no command removes a recorded relation.

    As for `amend`, the question is never answered without a terminal, so that a piped
    `y` cannot answer for a person who never saw it.
    """
    if not sys.stdin.isatty():
        typer.echo(
            "Replacing a study needs confirmation, but stdin is not a terminal."
            " Re-run it interactively."
        )
        return False

    return typer.confirm(
        f"Study {new_pid} will supersede study {old_pid}. No command reverses this."
        " Continue?",
        default=False,
    )


@cli.command(no_args_is_help=True)
def submit_legacy(
    submission_title: str = typer.Option(..., help="The title of the submission."),
    submission_description: str = typer.Option(
        ..., help="The description of the submission."
    ),
    study_accession: str = typer.Option(
        ...,
        help="The legacy accession pre-assigned to the study: 'GHGAS' and 14 digits.",
    ),
    metadata_path: Path = typer.Option(
        ...,
        help="The path to the metadata JSON file.",
        exists=True,
        dir_okay=False,
        file_okay=True,
        readable=True,
    ),
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """Submit metadata for a study that was promised a legacy accession.

    Use this instead of 'submit' when the study's accession was handed out under the
    legacy scheme before its metadata arrived: the study gets that accession, and every
    other resource gets a new legacy one instead of one derived from a study PID.

    The accession must not be the study accession of a stored submission yet.
    """
    logging.basicConfig(level=logging.CRITICAL)
    submission_id = legacy_submission.submit_legacy_metadata_from_path(
        submission_title=submission_title,
        submission_description=submission_description,
        study_accession=study_accession,
        metadata_path=metadata_path,
        config_path=config_path,
    )
    # only reached once the submission is written and its source event published
    typer.echo(f"Submission {submission_id} submitted.")


@cli.command(no_args_is_help=True)
def reserve_study_pid(
    submission_title: str = typer.Option(
        ..., help="The internal name of the study, until its metadata arrives."
    ),
    submission_description: str | None = typer.Option(
        None, help="An optional description of the reservation."
    ),
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """Reserve a study PID for a study whose metadata has not arrived yet.

    The PID is kept in a new pending submission without content. Hand the PID to the
    submitter, and keep the submission ID: 'submit-pending' needs both once the
    metadata arrives.
    """
    logging.basicConfig(level=logging.CRITICAL)
    submission_id, study_pid = study_pid_reservation.reserve_study_pid_from_path(
        submission_title=submission_title,
        submission_description=submission_description,
        config_path=config_path,
    )
    typer.echo(f"Study PID {study_pid} reserved in submission {submission_id}.")


@cli.command(no_args_is_help=True)
def submit_pending(  # noqa: PLR0913
    submission_id: str = typer.Option(
        ..., help="The ID of the pending submission, as 'reserve-study-pid' printed it."
    ),
    study_pid: str = typer.Option(
        ..., help="The study PID the pending submission holds."
    ),
    submission_title: str = typer.Option(..., help="The title of the submission."),
    submission_description: str = typer.Option(
        ..., help="The description of the submission."
    ),
    metadata_path: Path = typer.Option(
        ...,
        help="The path to the metadata JSON file.",
        exists=True,
        dir_okay=False,
        file_okay=True,
        readable=True,
    ),
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """Submit metadata to a pending submission, such as a reserved study PID, and
    complete it.

    The study keeps the PID the submission holds, and the datasets get PIDs derived
    from it. Both the submission ID and the study PID are asked for, so that a
    mixed-up ID is refused. A submission that is not pending is refused too.

    Before writing, it shows the current title of the submission and asks whether
    the metadata belongs there; it must run in a terminal to be answered.
    """
    logging.basicConfig(level=logging.CRITICAL)

    def confirm(current_title: str) -> bool:
        return _confirm_submit_pending(
            current_title,
            submission_id=submission_id,
            study_pid=study_pid,
            submission_title=submission_title,
            metadata_path=metadata_path,
        )

    try:
        reserved_title = submit_pending_module.submit_pending_metadata_from_path(
            submission_id=submission_id,
            study_pid=study_pid,
            submission_title=submission_title,
            submission_description=submission_description,
            metadata_path=metadata_path,
            config_path=config_path,
            confirm=confirm,
        )
    # the refusals for a mixed-up or already submitted ID, invalid metadata, a
    # lineage whose dataset blocks conflict, and a declined confirmation, all of
    # which write nothing
    except (
        SubmissionRegistry.SubmissionDoesNotExistError,
        SubmissionRegistry.StudyPidMismatchError,
        SubmissionRegistry.StatusError,
        SubmissionRegistry.ValidationError,
        SubmissionRegistry.DatasetBlockConflictError,
        submit_pending_module.SubmitPendingAbortedError,
    ) as error:
        typer.echo(str(error))
        raise typer.Abort() from error
    else:
        # only reached once the submission is completed and its source event published
        typer.echo(f"Submission {submission_id} ('{reserved_title}') submitted.")


@cli.command(no_args_is_help=True)
def list_pending(
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """List the pending submissions, one per line: study PID, submission ID, title.

    A pending submission is a reserved study PID, or a 'submit' or 'submit-pending'
    run that stopped before completing; 'submit-pending' fills or finishes one that
    holds a study PID. One shown with '-' stopped before its metadata was stored
    and cannot be finished.
    """
    logging.basicConfig(level=logging.CRITICAL)
    pending_submissions = submit_pending_module.list_pending_submissions_from_path(
        config_path=config_path
    )
    if not pending_submissions:
        typer.echo("No pending submissions.")
        return

    rows = [(pid or "-", sid, title) for pid, sid, title in pending_submissions]
    width = max(len(pid) for pid, _, _ in rows)
    for pid, submission_id, title in rows:
        typer.echo(f"{pid:<{width}}  {submission_id}  {title}")


def _confirm_submit_pending(
    current_title: str,
    *,
    submission_id: str,
    study_pid: str,
    submission_title: str,
    metadata_path: Path,
) -> bool:
    """Show the submission the metadata is about to fill and ask whether it belongs
    there, since the ID and PID alone cannot tell that the metadata is the right one.

    As for `amend`, the question is never answered without a terminal, so that a piped
    `y` cannot answer for a person who never saw it.
    """
    typer.echo(
        f"Submission {submission_id} with study PID {study_pid} is titled"
        f" '{current_title}'."
    )

    if not sys.stdin.isatty():
        typer.echo(
            "Submitting needs confirmation, but stdin is not a terminal."
            " Re-run it interactively."
        )
        return False

    return typer.confirm(
        f"Submit {metadata_path} to it as '{submission_title}'?", default=False
    )


def _report_and_confirm_amendment(
    changes: AccessionChanges, *, submission_id: str
) -> bool:
    """Show what an amendment would do and, when it is risky, ask whether to apply it.

    There is deliberately no way to skip the question: an amendment that drops
    accessions removes resources from the running system on the next load, so it
    should only ever be applied by someone who has read the report.

    `typer.confirm` reads the answer with `input()` and does not care whether anything
    is attached to stdin, so a piped `y` would answer for a person who never saw the
    report. A risky amendment is therefore refused outright without a terminal.
    """
    typer.echo(
        amendment.format_amendment_report(submission_id=submission_id, changes=changes)
    )

    if not amendment.needs_confirmation(changes=changes):
        return True

    if not sys.stdin.isatty():
        typer.echo(
            "This amendment needs confirmation, but stdin is not a terminal."
            " Re-run it interactively so the report can be read before answering."
        )
        return False

    return typer.confirm("Apply this amendment?", default=False)


@cli.command(no_args_is_help=True)
def amend(
    submission_id: str = typer.Option(
        ...,
        help="The ID of the submission to amend.",
    ),
    metadata_path: Path = typer.Option(
        ...,
        help="The path to the amended version of the metadata JSON file.",
        exists=True,
        dir_okay=False,
        file_okay=True,
        readable=True,
    ),
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """Replace the content of a submission with legacy accessions, keeping them.

    Use this instead of a second 'submit' when a submission accessioned before study
    PIDs gains files: aliases that are already accessioned keep their accession, and
    only new aliases get new legacy ones. A submission with study PIDs is refused.

    The report and the confirmation cover the files only. The other classes keep,
    gain or lose accessions by the same alias matching without a report entry or a
    prompt, and a field changed on an already-accessioned resource is written through.
    Keeping an amendment to added files is a rule for its users, not one this command
    enforces.
    """
    logging.basicConfig(level=logging.CRITICAL)

    def confirm(changes: AccessionChanges) -> bool:
        return _report_and_confirm_amendment(changes, submission_id=submission_id)

    try:
        amendment.amend_metadata_from_path(
            submission_id=submission_id,
            metadata_path=metadata_path,
            config_path=config_path,
            confirm=confirm,
        )
    except AmendmentAbortedError as error:
        typer.echo(str(error))
        raise typer.Abort() from error
    else:
        # only reached once the submission is written and its source event published
        typer.echo(f"Submission {submission_id} amended.")


@cli.command(no_args_is_help=True)
def generate_artifact_models(
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """Run transformation workflow to generate artifact models."""
    logging.basicConfig(level=logging.CRITICAL)
    metadata.generate_artifact_models_from_path(config_path=config_path)


@cli.command(no_args_is_help=True)
def transform(
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """Run transformation workflow on submitted metadata to produce artifacts."""
    logging.basicConfig(level=logging.CRITICAL)
    metadata.transform_metadata_from_path(config_path=config_path)


@cli.command(no_args_is_help=True)
def migrate_accession_store(
    config_path: Path = typer.Option(
        ...,
        help="Path to a config YAML.",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
    ),
):
    """Convert an accession store that is a flat list of accessions into the JSON
    format of study PIDs, once per store. The original is kept as '<store>.bak'.
    """
    metadata.migrate_accession_store_from_path(config_path=config_path)
