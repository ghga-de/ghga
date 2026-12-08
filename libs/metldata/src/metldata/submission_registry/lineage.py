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
#

"""The supersede relation between studies, as the submissions declare it.

A submission lists in `supersedes` the studies its study supersedes. A study is
superseded at most once, so its successor is unique, while a successor may supersede
several studies, which is a merge. The functions here only compute; reading the
submissions from the store is the caller's job.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Self

from metldata.accession_registry.accession_registry_utils import is_study_pid
from metldata.submission_registry.identifiers import lookup_study_pid
from metldata.submission_registry.models import SubmissionStatus, SubmissionSummary


class PredecessorError(RuntimeError):
    """Raised when the declared predecessors of a study cannot be superseded by it."""


class DuplicatePredecessorError(PredecessorError):
    """Raised when a study is declared as predecessor more than once."""

    def __init__(self, *, study_pids: Iterable[str]):
        message = f"The studies {sorted(study_pids)} are declared more than once."
        super().__init__(message)


class PredecessorNotFoundError(PredecessorError):
    """Raised when no submission holds a declared predecessor."""

    def __init__(self, *, study_pid: str):
        message = (
            f"No submission holds the study '{study_pid}', so it cannot be superseded."
        )
        super().__init__(message)


class PredecessorNotCompletedError(PredecessorError):
    """Raised when the submission holding a declared predecessor is not completed."""

    def __init__(self, *, study_pid: str, submission_id: str):
        message = (
            f"The submission '{submission_id}' holding the study '{study_pid}' is not"
            + " completed, so the study cannot be superseded."
        )
        super().__init__(message)


class PredecessorAlreadySupersededError(PredecessorError):
    """Raised when a declared predecessor is superseded by another study already."""

    def __init__(self, *, study_pid: str, successor: str):
        message = f"The study '{study_pid}' is already superseded by '{successor}'."
        super().__init__(message)


class InvalidContinuationError(PredecessorError):
    """Raised when the lineage chosen for a merge is not one that can be continued."""

    def __init__(self, *, study_pid: str, continuable: Sequence[str]):
        message = (
            f"The lineage of '{study_pid}' cannot be continued: choose one of the"
            + f" superseded studies with a study PID, {list(continuable)}, or none."
        )
        super().__init__(message)


def continuable_study_pids(predecessors: Sequence[str]) -> list[str]:
    """Return the predecessors whose lineage a successor can continue."""
    return [study_pid for study_pid in predecessors if is_study_pid(study_pid)]


def choose_continued_study_pid(
    *, predecessors: Sequence[str], chosen_study_pid: str | None = None
) -> str | None:
    """Return the predecessor whose lineage the successor continues, or None for a
    new lineage.

    A single predecessor is continued if it has a study PID. For a merge the data
    steward chooses: if `chosen_study_pid` is given, that predecessor is continued;
    if it is not given, the successor gets a new root.

    Raises:
        InvalidContinuationError: If `chosen_study_pid` is not a predecessor with a
            study PID.
    """
    continuable = continuable_study_pids(predecessors)

    if chosen_study_pid is None and len(predecessors) == 1:
        return next(iter(continuable), None)

    if chosen_study_pid is not None and chosen_study_pid not in continuable:
        raise InvalidContinuationError(
            study_pid=chosen_study_pid, continuable=continuable
        )

    return chosen_study_pid


@dataclass(frozen=True)
class Lineage:
    """The studies held by the submissions, and the successor of each superseded one."""

    submissions_by_study: dict[str, SubmissionSummary]
    successor_by_study: dict[str, str]

    @classmethod
    def from_submissions(
        cls, submissions: Iterable[SubmissionSummary], *, study_anchor: str
    ) -> Self:
        """Index the given submissions, pending ones included, so that a study
        superseded by a run that stopped before completing counts as superseded.
        """
        submissions_by_study: dict[str, SubmissionSummary] = {}
        successor_by_study: dict[str, str] = {}

        for submission in submissions:
            study_pid = lookup_study_pid(
                anchor=study_anchor, accession_map=submission.accession_map
            )
            if study_pid is not None:
                submissions_by_study[study_pid] = submission

            # `supersedes` is saved together with the study PID, so the ID only
            # stands in for a submission edited by hand
            for predecessor in submission.supersedes:
                successor_by_study[predecessor] = study_pid or submission.id

        return cls(
            submissions_by_study=submissions_by_study,
            successor_by_study=successor_by_study,
        )

    def check_predecessors(self, predecessors: Sequence[str]) -> None:
        """Check that a new study can supersede the given studies: each is declared
        once, held by a completed submission, and not superseded already.

        Raises:
            DuplicatePredecessorError: If a study is declared more than once.
            PredecessorNotFoundError: If no submission holds a study.
            PredecessorNotCompletedError: If a study's submission is not completed.
            PredecessorAlreadySupersededError: If a study is superseded already.
        """
        duplicates = [pid for pid, count in Counter(predecessors).items() if count > 1]
        if duplicates:
            raise DuplicatePredecessorError(study_pids=duplicates)

        for study_pid in predecessors:
            submission = self.submissions_by_study.get(study_pid)
            if submission is None:
                raise PredecessorNotFoundError(study_pid=study_pid)

            if submission.current_status != SubmissionStatus.COMPLETED:
                raise PredecessorNotCompletedError(
                    study_pid=study_pid, submission_id=submission.id
                )

            successor = self.successor_by_study.get(study_pid)
            if successor is not None:
                raise PredecessorAlreadySupersededError(
                    study_pid=study_pid, successor=successor
                )
