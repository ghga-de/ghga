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
submissions from the store is the caller's job, or is done through the reader the
caller passes.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import NamedTuple, Self

from metldata.accession_registry.accession_registry_utils import is_study_pid
from metldata.submission_registry.identifiers import lookup_study_pid
from metldata.submission_registry.models import SubmissionStatus, SubmissionSummary


class PredecessorError(RuntimeError):
    """Raised when a supersede relation between studies cannot be declared."""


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


class PredecessorSupersededByPendingError(PredecessorAlreadySupersededError):
    """Raised when a declared predecessor is superseded by a study whose submission is
    pending, such as one left by a run that stopped before completing.
    """

    def __init__(self, *, study_pid: str, successor: str, submission_id: str):
        message = (
            f"The study '{study_pid}' is already superseded by '{successor}', held by"
            + f" the pending submission '{submission_id}'."
        )
        # the message differs from the parent's, so its constructor is skipped
        PredecessorError.__init__(self, message)


class InvalidContinuationError(PredecessorError):
    """Raised when the study to continue is not a superseded one with a study PID."""

    def __init__(self, *, study_pid: str, continuable: Sequence[str]):
        message = (
            f"The study '{study_pid}' cannot be continued: it must be one of the"
            + f" superseded studies with a study PID, {list(continuable)}."
        )
        super().__init__(message)


class SuccessorNotFoundError(PredecessorError):
    """Raised when no submission holds the declared successor."""

    def __init__(self, *, study_pid: str):
        message = (
            f"No submission holds the study '{study_pid}', so it cannot supersede"
            + " another study."
        )
        super().__init__(message)


class SuccessorNotCompletedError(PredecessorError):
    """Raised when the submission holding the declared successor is not completed."""

    def __init__(self, *, study_pid: str, submission_id: str):
        message = (
            f"The submission '{submission_id}' holding the study '{study_pid}' is not"
            + " completed, so the study cannot supersede another study."
        )
        super().__init__(message)


class SupersedeCycleError(PredecessorError):
    """Raised when superseding a study would close a cycle of successors."""

    def __init__(self, *, predecessor: str, successor: str):
        message = (
            f"The study '{predecessor}' cannot be superseded by '{successor}': it is"
            + f" '{successor}' itself or one of its successors, so it would close a"
            + " cycle."
        )
        super().__init__(message)


class SuccessorWithoutStudyPidError(PredecessorError):
    """Raised when a submission supersedes studies but holds no study PID itself."""

    def __init__(self, *, submission_id: str, supersedes: Sequence[str]):
        message = (
            f"The submission '{submission_id}' supersedes {list(supersedes)} but"
            + " holds no study PID."
        )
        super().__init__(message)


def check_predecessor_to_continue(
    *, predecessors: Sequence[str], predecessor_to_continue: str
) -> None:
    """Check that the study to continue is one of the superseded studies with a study
    PID. Only those are checked for being superseded already, so continuing any
    other study could mint a study PID that another submission has.

    Raises:
        InvalidContinuationError: If it is not.
    """
    continuable = [pid for pid in predecessors if is_study_pid(pid)]
    if predecessor_to_continue not in continuable:
        raise InvalidContinuationError(
            study_pid=predecessor_to_continue, continuable=continuable
        )


@dataclass(frozen=True)
class SupersedeIndex:
    """The studies held by the submissions, and the successor of each superseded one."""

    submissions_by_study: dict[str, SubmissionSummary]
    successor_by_study: dict[str, str]

    @classmethod
    def from_submissions(
        cls, submissions: Iterable[SubmissionSummary], *, study_anchor: str
    ) -> Self:
        """Index the given submissions, pending ones included, so that a study
        superseded by a run that stopped before completing counts as superseded.

        A submission without a study PID is left out: it has no metadata yet.

        Raises:
            SuccessorWithoutStudyPidError: If a submission supersedes studies but
                holds no study PID, since `supersedes` is only ever saved together
                with the study PID.
        """
        submissions_by_study: dict[str, SubmissionSummary] = {}
        successor_by_study: dict[str, str] = {}

        for submission in submissions:
            study_pid = lookup_study_pid(
                anchor=study_anchor, accession_map=submission.accession_map
            )
            if study_pid is None:
                if submission.supersedes:
                    raise SuccessorWithoutStudyPidError(
                        submission_id=submission.id, supersedes=submission.supersedes
                    )
                continue

            submissions_by_study[study_pid] = submission
            for predecessor in submission.supersedes:
                successor_by_study[predecessor] = study_pid

        return cls(
            submissions_by_study=submissions_by_study,
            successor_by_study=successor_by_study,
        )

    def validate_predecessors(self, predecessors: Sequence[str]) -> None:
        """Validate the studies a new submission declares it supersedes:

        - the caller passes no study PID more than once (in dskit, these are the
          PIDs given with `--replaces`);
        - each study is held by a submission in the submission store;
        - that submission has the status completed;
        - no submission supersedes the study already, pending submissions included.

        Raises:
            DuplicatePredecessorError: If a study is declared more than once.
            PredecessorNotFoundError: If no submission holds a study.
            PredecessorNotCompletedError: If a study's submission is not completed.
            PredecessorSupersededByPendingError: If a study is superseded already by
                a study whose submission is pending.
            PredecessorAlreadySupersededError: If a study is superseded already by
                any other study.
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
            if successor is None:
                continue

            # the successor's submission is indexed together with its supersedes
            successor_submission = self.submissions_by_study[successor]
            if successor_submission.current_status == SubmissionStatus.PENDING:
                raise PredecessorSupersededByPendingError(
                    study_pid=study_pid,
                    successor=successor,
                    submission_id=successor_submission.id,
                )
            raise PredecessorAlreadySupersededError(
                study_pid=study_pid, successor=successor
            )

    def validate_successor(self, study_pid: str) -> SubmissionSummary:
        """Validate a study that is declared to supersede a stored study after both
        are submitted, and return the submission that holds it. That submission must
        be completed, so a reservation or a run that stopped is refused.

        Raises:
            SuccessorNotFoundError: If no submission holds the study.
            SuccessorNotCompletedError: If the study's submission is not completed.
        """
        submission = self.submissions_by_study.get(study_pid)
        if submission is None:
            raise SuccessorNotFoundError(study_pid=study_pid)

        if submission.current_status != SubmissionStatus.COMPLETED:
            raise SuccessorNotCompletedError(
                study_pid=study_pid, submission_id=submission.id
            )

        return submission

    def check_no_cycle(self, *, predecessor: str, successor: str) -> None:
        """Check that `successor` superseding `predecessor` closes no cycle, that is,
        `predecessor` is neither `successor` nor reached by following the successors
        of `successor`. A new study has no successors yet, so only a relation between
        two stored studies needs this check.

        Raises:
            SupersedeCycleError: If the relation would close a cycle.
        """
        visited: set[str] = set()
        study_pid: str | None = successor
        # the visited set ends the walk even if the store holds a cycle already
        while study_pid is not None and study_pid not in visited:
            if study_pid == predecessor:
                raise SupersedeCycleError(predecessor=predecessor, successor=successor)
            visited.add(study_pid)
            study_pid = self.successor_by_study.get(study_pid)


class SettledPredecessors(NamedTuple):
    """The studies a submission supersedes, and the supersede index they were
    checked against, or None if the submission supersedes none.
    """

    supersedes: tuple[str, ...]
    supersede_index: SupersedeIndex | None


def settle_predecessors(
    *,
    submission: SubmissionSummary,
    supersedes: Sequence[str] | None,
    predecessor_to_continue: str | None,
    read_supersede_index: Callable[[], SupersedeIndex],
) -> SettledPredecessors:
    """Settle the studies the submission supersedes and check them before anything
    is minted.

    Without `supersedes`, the studies the submission declared in an earlier run are
    kept, so that a run that stopped can be repeated without declaring them again.
    The supersede index is read only if there are studies to check.

    Raises:
        PredecessorError: If a study cannot be superseded, or
            `predecessor_to_continue` is not one of the superseded studies with a
            study PID.
    """
    settled_supersedes = (
        submission.supersedes if supersedes is None else tuple(supersedes)
    )

    supersede_index = None
    if settled_supersedes:
        supersede_index = read_supersede_index()
        supersede_index.validate_predecessors(settled_supersedes)

    if predecessor_to_continue is not None:
        check_predecessor_to_continue(
            predecessors=settled_supersedes,
            predecessor_to_continue=predecessor_to_continue,
        )

    return SettledPredecessors(
        supersedes=settled_supersedes, supersede_index=supersede_index
    )
