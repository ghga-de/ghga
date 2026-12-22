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

"""Test the supersede relation between studies."""

from datetime import timedelta

import pytest

from ghga_service_commons.utils.utc_dates import now_as_utc
from metldata.submission_registry.models import (
    StatusChange,
    SubmissionStatus,
    SubmissionSummary,
)
from metldata.submission_registry.supersede import (
    DuplicatePredecessorError,
    InvalidContinuationError,
    PredecessorAlreadySupersededError,
    PredecessorNotCompletedError,
    PredecessorNotFoundError,
    PredecessorSupersededByPendingError,
    SuccessorNotCompletedError,
    SuccessorNotFoundError,
    SuccessorWithoutStudyPidError,
    SupersedeCycleError,
    SupersedeIndex,
    check_predecessor_to_continue,
)
from tests.fixtures.submissions import LEGACY_STUDY, UNKNOWN_STUDY

STUDY_A = "GHGA.24.AAA.1"
STUDY_B = "GHGA.24.BBB.1"
STUDY_C = "GHGA.24.CCC.1"


def make_submission(
    study_pid: str, *, supersedes: tuple[str, ...] = (), completed: bool = True
) -> SubmissionSummary:
    """Build a test submission record whose study has the given PID and which
    supersedes the studies in `supersedes`. Its status is completed, or pending with
    `completed=False`.
    """
    created = now_as_utc()
    status_history = [
        StatusChange(timestamp=created, new_status=SubmissionStatus.PENDING)
    ]
    if completed:
        status_history.append(
            StatusChange(
                timestamp=created + timedelta(seconds=1),
                new_status=SubmissionStatus.COMPLETED,
            )
        )

    return SubmissionSummary(
        id=f"submission-of-{study_pid}",
        title=study_pid,
        accession_map={"studies": {"study": study_pid}},
        status_history=tuple(status_history),
        supersedes=supersedes,
    )


def make_supersede_index(*submissions: SubmissionSummary) -> SupersedeIndex:
    """Index the given submissions."""
    return SupersedeIndex.from_submissions(submissions, study_anchor="studies")


def test_validate_predecessors_accepts_completed_study():
    """A completed study that nothing supersedes yet can be superseded."""
    make_supersede_index(make_submission(STUDY_A)).validate_predecessors([STUDY_A])


@pytest.mark.parametrize(
    "submissions, predecessors, expected_error",
    [
        ([], [STUDY_A], PredecessorNotFoundError),
        (
            [make_submission(STUDY_A, completed=False)],
            [STUDY_A],
            PredecessorNotCompletedError,
        ),
        (
            [make_submission(STUDY_A), make_submission(STUDY_B, supersedes=(STUDY_A,))],
            [STUDY_A],
            PredecessorAlreadySupersededError,
        ),
        (
            [
                make_submission(STUDY_A),
                make_submission(STUDY_B, supersedes=(STUDY_A,), completed=False),
            ],
            [STUDY_A],
            PredecessorSupersededByPendingError,
        ),
        ([make_submission(STUDY_A)], [STUDY_A, STUDY_A], DuplicatePredecessorError),
    ],
    ids=[
        "no_submission",
        "not_completed",
        "superseded_by_completed",
        "superseded_by_pending",
        "declared_twice",
    ],
)
def test_validate_predecessors_refuses(
    submissions: list[SubmissionSummary],
    predecessors: list[str],
    expected_error: type[Exception],
):
    """A study that cannot be superseded is refused, with the matching error. A
    pending submission superseding it counts too, such as a run that crashed, and
    gets its own error, which names that submission.
    """
    with pytest.raises(expected_error, match=STUDY_A) as error_info:
        make_supersede_index(*submissions).validate_predecessors(predecessors)

    # the pending error is a subclass, so the exact class is checked
    assert type(error_info.value) is expected_error


def test_validate_predecessors_refuses_a_merge_with_one_invalid_study():
    """In a merge, every superseded study is validated: one that is not completed
    refuses the merge, even though the other one is valid.
    """
    supersede_index = make_supersede_index(
        make_submission(STUDY_A), make_submission(STUDY_B, completed=False)
    )

    with pytest.raises(PredecessorNotCompletedError, match=STUDY_B):
        supersede_index.validate_predecessors([STUDY_A, STUDY_B])


def test_index_refuses_successor_without_study_pid():
    """A submission that supersedes studies but holds no study PID means the store
    is compromised, since both are always saved together, so indexing fails.
    """
    submission = make_submission(STUDY_B, supersedes=(STUDY_A,)).model_copy(
        update={"accession_map": {}}
    )

    with pytest.raises(SuccessorWithoutStudyPidError, match=STUDY_A):
        make_supersede_index(submission)


def test_check_predecessor_to_continue_accepts_superseded_study():
    """A superseded study with a study PID can be continued."""
    check_predecessor_to_continue(
        predecessors=[STUDY_A, LEGACY_STUDY], predecessor_to_continue=STUDY_A
    )


@pytest.mark.parametrize(
    "predecessor_to_continue",
    [LEGACY_STUDY, UNKNOWN_STUDY],
    ids=["legacy_accession", "not_superseded"],
)
def test_check_predecessor_to_continue_refuses(predecessor_to_continue: str):
    """A legacy accession cannot be continued, nor a study that is not superseded."""
    with pytest.raises(InvalidContinuationError):
        check_predecessor_to_continue(
            predecessors=[STUDY_A, LEGACY_STUDY],
            predecessor_to_continue=predecessor_to_continue,
        )


@pytest.mark.parametrize(
    "submissions, predecessor, successor",
    [
        (
            [make_submission(STUDY_A), make_submission(STUDY_B, supersedes=(STUDY_A,))],
            STUDY_B,
            STUDY_A,
        ),
        (
            [
                make_submission(STUDY_A),
                make_submission(STUDY_B, supersedes=(STUDY_A,)),
                make_submission(STUDY_C, supersedes=(STUDY_B,)),
            ],
            STUDY_C,
            STUDY_A,
        ),
        ([make_submission(STUDY_A)], STUDY_A, STUDY_A),
    ],
    ids=["direct_successor", "successor_two_hops_away", "same_study"],
)
def test_check_no_cycle_refuses(
    submissions: list[SubmissionSummary], predecessor: str, successor: str
):
    """A study cannot be superseded by itself or by a study it is reached from by
    following successors, since either closes a cycle.
    """
    supersede_index = make_supersede_index(*submissions)

    with pytest.raises(SupersedeCycleError, match=predecessor):
        supersede_index.check_no_cycle(predecessor=predecessor, successor=successor)


def test_check_no_cycle_accepts_unrelated_chain():
    """A study whose successors do not lead to the predecessor closes no cycle."""
    supersede_index = make_supersede_index(
        make_submission(STUDY_A),
        make_submission(STUDY_B, supersedes=(STUDY_A,)),
        make_submission(STUDY_C),
    )

    supersede_index.check_no_cycle(predecessor=STUDY_C, successor=STUDY_A)


def test_validate_successor_returns_its_submission():
    """A study held by a completed submission can supersede, and its submission is
    returned.
    """
    submission = make_submission(STUDY_B)

    assert make_supersede_index(submission).validate_successor(STUDY_B) == submission


@pytest.mark.parametrize(
    "submissions, expected_error",
    [
        ([], SuccessorNotFoundError),
        ([make_submission(STUDY_B, completed=False)], SuccessorNotCompletedError),
    ],
    ids=["no_submission", "not_completed"],
)
def test_validate_successor_refuses(
    submissions: list[SubmissionSummary], expected_error: type[Exception]
):
    """A study no submission holds, or whose submission is pending, cannot supersede."""
    with pytest.raises(expected_error, match=STUDY_B):
        make_supersede_index(*submissions).validate_successor(STUDY_B)
