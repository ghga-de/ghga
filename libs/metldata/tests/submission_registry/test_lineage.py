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
from metldata.submission_registry.lineage import (
    DuplicatePredecessorError,
    InvalidContinuationError,
    Lineage,
    PredecessorAlreadySupersededError,
    PredecessorNotCompletedError,
    PredecessorNotFoundError,
    choose_continued_study_pid,
)
from metldata.submission_registry.models import (
    StatusChange,
    SubmissionStatus,
    SubmissionSummary,
)

STUDY_A = "GHGA.24.AAA.1"
STUDY_B = "GHGA.24.BBB.1"
LEGACY_STUDY = "GHGAS00000000000001"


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


def make_lineage(*submissions: SubmissionSummary) -> Lineage:
    """Index the given submissions."""
    return Lineage.from_submissions(submissions, study_anchor="studies")


def test_check_predecessors_accepts_completed_study():
    """A completed study that nothing supersedes yet can be superseded."""
    make_lineage(make_submission(STUDY_A)).check_predecessors([STUDY_A])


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
            PredecessorAlreadySupersededError,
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
def test_check_predecessors_refuses(
    submissions: list[SubmissionSummary],
    predecessors: list[str],
    expected_error: type[Exception],
):
    """A study that cannot be superseded is refused, with the matching error. A
    pending submission superseding it counts too, such as a run that crashed.
    """
    with pytest.raises(expected_error, match=STUDY_A):
        make_lineage(*submissions).check_predecessors(predecessors)


@pytest.mark.parametrize(
    "predecessors, chosen_study_pid, expected",
    [
        ([], None, None),
        ([STUDY_A], None, STUDY_A),
        ([LEGACY_STUDY], None, None),
        ([STUDY_A, STUDY_B], None, None),
        ([STUDY_A, STUDY_B], STUDY_B, STUDY_B),
        ([STUDY_A, LEGACY_STUDY], STUDY_A, STUDY_A),
    ],
    ids=[
        "no_predecessor",
        "one_study_pid",
        "one_flat_accession",
        "merge_new_lineage",
        "merge_continues_choice",
        "merge_with_flat_accession",
    ],
)
def test_choose_continued_study_pid(
    predecessors: list[str], chosen_study_pid: str | None, expected: str | None
):
    """The PID that gets the next version: a single study PID, or the one chosen for a
    merge. None means a new lineage.
    """
    assert (
        choose_continued_study_pid(
            predecessors=predecessors, chosen_study_pid=chosen_study_pid
        )
        == expected
    )


@pytest.mark.parametrize(
    "chosen_study_pid", [LEGACY_STUDY, "GHGA.24.ZZZ.1"], ids=["flat", "not_superseded"]
)
def test_choose_continued_study_pid_refuses(chosen_study_pid: str):
    """A merge cannot continue a flat accession, nor a study it does not supersede."""
    with pytest.raises(InvalidContinuationError):
        choose_continued_study_pid(
            predecessors=[STUDY_A, LEGACY_STUDY], chosen_study_pid=chosen_study_pid
        )
