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

"""Logic for handling submissions."""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any, NamedTuple

from ghga_service_commons.utils.utc_dates import now_as_utc
from metldata.accession_registry.accession_registry import AccessionRegistry
from metldata.accession_registry.accession_registry_utils import (
    is_first_version,
    study_root,
)
from metldata.accession_registry.accession_store import DatasetBlock
from metldata.custom_types import SubmissionContent
from metldata.document_index import DocumentIndex
from metldata.model_utils.anchors import get_anchors_points_by_target
from metldata.model_utils.config import MetadataModelConfig
from metldata.model_utils.essentials import REUSED_ACCESSION_SLOT, is_file_class
from metldata.model_utils.metadata_validator import MetadataValidator
from metldata.submission_registry import models
from metldata.submission_registry.event_publisher import SourceEventPublisher
from metldata.submission_registry.file_sets import (
    DatasetBlockConflictError,
    check_files_in_one_dataset,
    check_no_reuse_of_own_study,
    match_dataset_blocks,
)
from metldata.submission_registry.identifiers import (
    generate_accession_map,
    generate_submission_id,
    get_study_pid,
    lookup_study_pid,
)
from metldata.submission_registry.submission_store import SubmissionStore
from metldata.submission_registry.supersede import (
    PredecessorError,
    PredecessorNotFoundError,
    PredecessorSupersededByPendingError,
    SuccessorNotCompletedError,
    SuccessorNotFoundError,
    SupersedeCycleError,
    SupersedeIndex,
    settle_predecessors,
)

# a Submission is a SubmissionHeader too, so a header argument may carry the other
# fields of a submission, which must not be copied with the header
HEADER_FIELDS = set(models.SubmissionHeader.model_fields)

# tells a key missing from a submission's JSON apart from a key set to null
_MISSING = object()


def _comparable(field: str, value: Any) -> Any:
    """Return the value of a top-level field of a submission's JSON in a form whose
    equality means the same data. Timestamps are compared as points in time, since
    the same moment is written as `+00:00` by older versions and as `Z` by the
    current one.
    """
    if field == "status_history" and isinstance(value, list):
        return [
            {**change, "timestamp": datetime.fromisoformat(change["timestamp"])}
            for change in value
        ]
    return value


class _IndexedSubmissions(NamedTuple):
    """The other stored submissions, and their index with the new content as the
    last document.
    """

    indexed_documents: DocumentIndex
    other_submissions: list[models.Submission]

    @property
    def new_document_index(self) -> int:
        """The index of the new content's document."""
        return len(self.other_submissions)


class SubmissionRegistryConfig(MetadataModelConfig):
    """Config parameters and their defaults."""


class SubmissionRegistry:
    """A class for handling submissions."""

    # error shortcuts:
    SubmissionDoesNotExistError = SubmissionStore.SubmissionDoesNotExistError
    ValidationError = MetadataValidator.ValidationError
    PredecessorError = PredecessorError
    PredecessorNotFoundError = PredecessorNotFoundError
    PredecessorSupersededByPendingError = PredecessorSupersededByPendingError
    SuccessorNotFoundError = SuccessorNotFoundError
    SuccessorNotCompletedError = SuccessorNotCompletedError
    SupersedeCycleError = SupersedeCycleError
    DatasetBlockConflictError = DatasetBlockConflictError

    class StatusError(RuntimeError):
        """Raised when the requested action requires a different submission status."""

        def __init__(
            self, *, submission_id: str, current_status: str, expected_status: str
        ):
            message = (
                f"The submission with id '{submission_id}' has the status"
                + f" '{current_status}' but expected '{expected_status}'."
            )
            super().__init__(message)

    class ContentEmptyError(RuntimeError):
        """Raised when the content of a submission is empty.."""

        def __init__(self, *, submission_id: str):
            message = (
                f"The content for the submission with id '{submission_id}' has not yet"
                + " been specified."
            )
            super().__init__(message)

    class StudyPidMismatchError(RuntimeError):
        """Raised when a submission does not hold the study PID it is expected to."""

        def __init__(self, *, submission_id: str, study_pid: str):
            message = (
                f"The submission '{submission_id}' does not hold the study PID"
                + f" '{study_pid}'."
            )
            super().__init__(message)

    class StudyPidInUseError(RuntimeError):
        """Raised when a study PID is held by another submission already."""

        def __init__(self, *, study_pid: str, submission_id: str):
            message = (
                f"The study PID '{study_pid}' is held by the submission"
                + f" '{submission_id}' already, and a study PID is never used twice."
            )
            super().__init__(message)

    class UnexpectedChangeError(RuntimeError):
        """Raised when a write meant to change one field of a stored submission would
        change other fields too.
        """

        def __init__(self, *, submission_id: str, fields: Sequence[str]):
            message = (
                f"Writing the submission '{submission_id}' would also change the"
                + f" fields {list(fields)}, so nothing was written."
            )
            super().__init__(message)

    def __init__(
        self,
        *,
        config: SubmissionRegistryConfig,
        submission_store: SubmissionStore,
        event_publisher: SourceEventPublisher,
        accession_registry: AccessionRegistry,
    ):
        """Initialize with dependencies and config parameters."""
        # the property loads and checks the model file on every read
        model = config.metadata_model
        self._submission_store = submission_store
        self._metadata_validator = MetadataValidator(model=model)
        self._event_publisher = event_publisher
        self._accession_registry = accession_registry
        self._anchor_points_by_target = get_anchors_points_by_target(model=model)
        self._study_class_name = config.study_class_name
        self._dataset_class_name = config.dataset_class_name
        self._file_class_names = [
            class_name
            for class_name in self._anchor_points_by_target
            if is_file_class(class_name)
        ]
        self._study_anchor = self._anchor_points_by_target[
            config.study_class_name
        ].root_slot

    def _get_submission_with_status(
        self, *, id_: str, expected_status: models.SubmissionStatus
    ) -> models.Submission:
        """Get details for a submission that is assumed to have the specified status.

        Raises:
            SubmissionRegistry.SubmissionDoesNotExistError:
                when no submission with the specified ID exists.
            SubmissionRegistry.StatusError:
                when the submission does not have the expected status.
        """
        # raises SubmissionDoesNotExistError if failed to get submission by id:
        submission = self._submission_store.get_by_id(submission_id=id_)

        if submission.current_status != expected_status:
            raise self.StatusError(
                submission_id=id_,
                current_status=submission.current_status.value,
                expected_status=expected_status.value,
            )

        return submission

    def init_submission(self, *, header: models.SubmissionHeader) -> str:
        """Initialize a new submission by providing header information. Returns the
        ID of the created submission. No source event is published, yet, since the
        submission content is still empty.
        """
        id_ = generate_submission_id()
        submission_creation = models.Submission(
            id=id_, **header.model_dump(include=HEADER_FIELDS)
        )
        self._submission_store.insert_new(submission=submission_creation)

        return id_

    def reserve_study_pid(self, *, header: models.SubmissionHeader) -> tuple[str, str]:
        """Initialize a new submission that holds a new study PID, so the PID can be
        handed out before the metadata exists. Returns the ID of the created
        submission and the study PID. No source event is published, since the
        submission content is still empty.

        The PID is filed under itself as alias, since the study alias is not known
        yet. Upserting the content keeps it, whatever its alias, and files it under
        the alias of the study in the content.

        Raises:
            AccessionRegistry.AccessionGenerationError:
                when every study PID of the year is taken.
        """
        # minted before the submission is stored, so a failure leaves at most an
        # unused PID, never a submission without one
        study_pid = self._accession_registry.generate_study_accession()
        submission_creation = models.Submission(
            id=generate_submission_id(),
            **header.model_dump(include=HEADER_FIELDS),
            accession_map={self._study_anchor: {study_pid: study_pid}},
        )
        self._submission_store.insert_new(submission=submission_creation)

        return submission_creation.id, study_pid

    def get_submission(self, *, id_: str) -> models.Submission:
        """Get details on the existing submission with the specified id.

        Raises:
            SubmissionRegistry.SubmissionDoesNotExistError:
                when no submission with the specified ID exists.
        """
        return self._submission_store.get_by_id(id_)

    def get_pending_submissions(
        self,
    ) -> list[tuple[models.SubmissionSummary, str | None]]:
        """Get every pending submission, such as a reserved study PID or a run that
        stopped before completing, each with the study PID it holds, or None if it
        holds none yet. The oldest comes first.

        The submissions come without their metadata content, which is read but not
        validated, so that a store full of completed submissions is listed quickly.
        """
        pending_submissions = []
        for submission_id in self._submission_store.get_all_submission_ids():
            submission = self._submission_store.get_summary_by_id(
                submission_id=submission_id
            )
            if submission.current_status != models.SubmissionStatus.PENDING:
                continue
            study_pid = lookup_study_pid(
                anchor=self._study_anchor, accession_map=submission.accession_map
            )
            pending_submissions.append((submission, study_pid))

        # oldest first, since submission IDs are random
        return sorted(
            pending_submissions,
            key=lambda item: min(change.timestamp for change in item[0].status_history),
        )

    def check_study_pid(self, *, submission_id: str, study_pid: str) -> None:
        """Check that the existing submission with the specified id is pending and holds
        the provided study PID, so that content meant for one study is not added to
        another, and a submission that cannot take content is refused up front.

        Raises:
            SubmissionRegistry.SubmissionDoesNotExistError:
                when no submission with the specified ID exists.
            SubmissionRegistry.StatusError:
                when the status of the specified submission is not pending.
            SubmissionRegistry.StudyPidMismatchError:
                when the submission does not hold the provided study PID.
        """
        submission = self._get_submission_with_status(
            id_=submission_id, expected_status=models.SubmissionStatus.PENDING
        )
        held_study_pid = lookup_study_pid(
            anchor=self._study_anchor, accession_map=submission.accession_map
        )
        if held_study_pid != study_pid:
            raise self.StudyPidMismatchError(
                submission_id=submission_id, study_pid=study_pid
            )

    def _read_supersede_index(
        self, *, excluded_submission_id: str | None = None
    ) -> SupersedeIndex:
        """Index the studies of every stored submission and their successors. Each
        submission file is parsed whole, but its metadata content is neither validated
        nor kept. The excluded submission is left out, so a submission that is filled
        again does not count as superseding its own predecessors.
        """
        submissions = (
            self._submission_store.get_summary_by_id(submission_id=submission_id)
            for submission_id in self._submission_store.get_all_submission_ids()
            if submission_id != excluded_submission_id
        )
        return SupersedeIndex.from_submissions(
            submissions, study_anchor=self._study_anchor
        )

    def check_predecessors(self, *, supersedes: Sequence[str]) -> None:
        """Check that a new submission can supersede the given studies, so that a
        caller can refuse them before creating the submission.

        Raises:
            SubmissionRegistry.PredecessorError: naming the study that cannot be
                superseded and why.
        """
        if supersedes:
            self._read_supersede_index().validate_predecessors(supersedes)

    def _has_reused_accession(self, content: SubmissionContent) -> bool:
        """Return whether a file of the content carries a reused accession."""
        return any(
            file.get(REUSED_ACCESSION_SLOT)
            for class_name in self._file_class_names
            for file in content.get(
                self._anchor_points_by_target[class_name].root_slot, []
            )
        )

    def _index_with_other_submissions(
        self, *, submission_id: str, content: SubmissionContent
    ) -> _IndexedSubmissions:
        """Index every other submission, and the content as the last document.

        Every other submission is read in full, since a file may reuse a file of any
        study. The submission's own stored content is left out, so that a run that
        is repeated is not compared with its earlier run.
        """
        other_submissions = [
            self._submission_store.get_by_id(other_id)
            for other_id in self._submission_store.get_all_submission_ids()
            if other_id != submission_id
        ]
        # indexed without accessions, so its files are found through their reused
        # accessions, and its datasets need no PID yet
        new_submission = models.Submission(id=submission_id, title="", content=content)
        indexed_documents = DocumentIndex.from_submissions(
            submissions=[*other_submissions, new_submission],
            anchor_points_by_target=self._anchor_points_by_target,
            study_class_name=self._study_class_name,
            class_names=[self._dataset_class_name],
        )
        return _IndexedSubmissions(
            indexed_documents=indexed_documents, other_submissions=other_submissions
        )

    def _find_reused_dataset_blocks(
        self, *, indexed_submissions: _IndexedSubmissions, study_pid: str
    ) -> dict[str, DatasetBlock]:
        """Return the dataset block each dataset of the content reuses from a dataset
        of an earlier version in the lineage of `study_pid`, keyed by the dataset's
        alias. A study at version 1 has no earlier version, so nothing is reused.
        """
        root = study_root(study_pid)
        if root is None or is_first_version(study_pid):
            return {}

        lineage_document_indices = [
            index
            for index, other_submission in enumerate(
                indexed_submissions.other_submissions
            )
            if (
                other_pid := lookup_study_pid(
                    anchor=self._study_anchor,
                    accession_map=other_submission.accession_map,
                )
            )
            and study_root(other_pid) == root
        ]

        return match_dataset_blocks(
            indexed_documents=indexed_submissions.indexed_documents,
            new_document_index=indexed_submissions.new_document_index,
            lineage_document_indices=lineage_document_indices,
            dataset_class_name=self._dataset_class_name,
        )

    def upsert_submission_content(
        self,
        *,
        submission_id: str,
        content: SubmissionContent,
        supersedes: Sequence[str] | None = None,
        predecessor_to_continue: str | None = None,
    ) -> None:
        """Insert or update the content of a pending submission.
        The metadata is validated against the model, persisted in the submission store,
        and finally published as source event.

        `supersedes` declares the studies the submission's study supersedes; they are
        checked before anything is minted. Leaving it out keeps the declared studies,
        so that a run that stopped before completing can be repeated.

        A new study PID continues `predecessor_to_continue` if given, which must be one
        of the superseded studies, and gets a new root if not. A study PID the
        submission holds already is kept.

        Raises:
            SubmissionRegistry.SubmissionDoesNotExistError:
                when no submission exists for the specified id.
            SubmissionRegistry.ValidationError:
                when the provided content failed validation against the metadata model,
                or holds one file, compared by reuse chain, in two datasets or twice
                in one dataset, or reuses a file of the study PID it holds already.
            SubmissionRegistry.StatusError:
                when the status of the specified submission is not pending.
            SubmissionRegistry.PredecessorError:
                when a declared study cannot be superseded, or
                `predecessor_to_continue` is not one of the superseded studies with a
                study PID.
            SubmissionRegistry.StudyPidInUseError:
                when another submission holds the study PID already.
            SubmissionRegistry.DatasetBlockConflictError:
                when two datasets of the lineage hold the same physical files under
                different dataset blocks, so it is unclear which block to reuse.
        """
        submission = self._get_submission_with_status(
            id_=submission_id,
            expected_status=models.SubmissionStatus.PENDING,
        )

        # raises ValidationError if not valid, before any accession is minted:
        self._metadata_validator.validate(content)
        self._metadata_validator.check_aliases_are_ascii(content)
        self._metadata_validator.check_alias_uniqueness(content)

        # the stored submission is left out, so that it does not count as superseding
        # its own predecessors
        predecessors = settle_predecessors(
            submission=submission,
            supersedes=supersedes,
            predecessor_to_continue=predecessor_to_continue,
            read_supersede_index=lambda: self._read_supersede_index(
                excluded_submission_id=submission_id
            ),
        )

        # A file of new content is the same as another file only through a reused
        # accession. Without one, there is nothing to check and no dataset block to
        # reuse, so the other submissions are not read.
        indexed_submissions = None
        if self._has_reused_accession(content):
            indexed_submissions = self._index_with_other_submissions(
                submission_id=submission_id, content=content
            )
            check_files_in_one_dataset(
                indexed_documents=indexed_submissions.indexed_documents,
                document_index=indexed_submissions.new_document_index,
                dataset_class_name=self._dataset_class_name,
            )
            held_study_pid = lookup_study_pid(
                anchor=self._study_anchor, accession_map=submission.accession_map
            )
            if held_study_pid is not None:
                check_no_reuse_of_own_study(
                    indexed_documents=indexed_submissions.indexed_documents,
                    document_index=indexed_submissions.new_document_index,
                    study_pid=held_study_pid,
                )

        # settled after the checks, since a new root is minted here; its lineage
        # decides which dataset blocks are reused
        study_pid = get_study_pid(
            content=content,
            accession_map=submission.accession_map,
            accession_registry=self._accession_registry,
            anchor_points_by_target=self._anchor_points_by_target,
            predecessor_to_continue=predecessor_to_continue,
        )

        # no existing map: the content may differ from an earlier run of this
        # pending submission, so every dataset is accessioned again
        updated_accession_map = generate_accession_map(
            content=content,
            study_pid=study_pid,
            accession_registry=self._accession_registry,
            anchor_points_by_target=self._anchor_points_by_target,
            reused_dataset_blocks=(
                {}
                if indexed_submissions is None
                else self._find_reused_dataset_blocks(
                    indexed_submissions=indexed_submissions, study_pid=study_pid
                )
            ),
        )

        # the submission store is the source of truth for the study PIDs, and a
        # continued PID is registered nowhere else, while a new root is kept unique
        # by the accession store
        if predecessors.supersede_index is not None and (
            holder := predecessors.supersede_index.submissions_by_study.get(study_pid)
        ):
            raise self.StudyPidInUseError(study_pid=study_pid, submission_id=holder.id)

        updated_submission = submission.model_copy(
            update={
                "content": content,
                "accession_map": updated_accession_map,
                "supersedes": predecessors.supersedes,
            }
        )
        self._submission_store.update_existing(submission=updated_submission)

        self._event_publisher.publish_submission(updated_submission)

    def update_submission_header(
        self, *, submission_id: str, header: models.SubmissionHeader
    ) -> None:
        """Replace the title and description of a pending submission. No source event
        is published, since the event does not carry them.

        Raises:
            SubmissionRegistry.SubmissionDoesNotExistError:
                when no submission exists for the specified id.
            SubmissionRegistry.StatusError:
                when the status of the specified submission is not pending.
        """
        submission = self._get_submission_with_status(
            id_=submission_id,
            expected_status=models.SubmissionStatus.PENDING,
        )

        updated_submission = submission.model_copy(
            update=header.model_dump(include=HEADER_FIELDS)
        )
        self._submission_store.update_existing(submission=updated_submission)

    def complete_submission(self, *, id_: str) -> None:
        """Declare an existing submission as complete. The content of the submission
        cannot change anymore afterwards.


        Raises:
            SubmissionRegistry.SubmissionDoesNotExistError:
                when no submission exists for the specified id.
            SubmissionRegistry.StatusError:
                when the status of the specified submission is not pending.
            SubmissionRegistry.ContentEmptyError:
                when the content of the specified sumbission has not yet been specified.
        """
        submission = self._get_submission_with_status(
            id_=id_, expected_status=models.SubmissionStatus.PENDING
        )

        if submission.content is None:
            raise self.ContentEmptyError(submission_id=id_)

        status_change = models.StatusChange(
            timestamp=now_as_utc(), new_status=models.SubmissionStatus.COMPLETED
        )
        updated_submission = submission.model_copy(
            update={
                "status_history": submission.status_history  # noqa: RUF005
                + (status_change,)
            }
        )
        self._submission_store.update_existing(submission=updated_submission)

        self._event_publisher.publish_submission(updated_submission)

    def add_predecessor(self, *, predecessor: str, successor: str) -> bool:
        """Record that the study `successor` supersedes the study `predecessor`, both
        held by completed submissions, by adding `predecessor` to the `supersedes` of
        the successor's submission. Returns True if the relation was written, and
        False if that submission lists the predecessor already.

        Unlike every other write of the registry, this one changes a completed
        submission, since a relation between two submitted studies can only be
        recorded on a submitted study. It changes the `supersedes` field only: no
        content, accession or status changes, and no source event is published.

        Raises:
            SubmissionRegistry.SuccessorNotFoundError:
                when no submission holds the successor.
            SubmissionRegistry.SuccessorNotCompletedError:
                when the successor's submission is not completed.
            SubmissionRegistry.PredecessorError:
                when the predecessor cannot be superseded, such as one that another
                study supersedes already, or the relation would close a cycle.
            SubmissionRegistry.UnexpectedChangeError:
                when writing the submission would change more than `supersedes`.
        """
        supersede_index = self._read_supersede_index()
        successor_summary = supersede_index.validate_successor(successor)

        # checked before the predecessor, which counts as superseded by now
        if predecessor in successor_summary.supersedes:
            return False

        supersede_index.validate_predecessors([predecessor])
        supersede_index.check_no_cycle(predecessor=predecessor, successor=successor)

        submission = self._submission_store.get_by_id(successor_summary.id)
        # validated again, so that the model's checks on `supersedes` run
        updated_submission = models.Submission.model_validate(
            {
                **submission.model_dump(),
                "supersedes": (*submission.supersedes, predecessor),
            }
        )
        self._check_only_supersedes_changes(updated_submission)

        self._submission_store.update_existing(submission=updated_submission)
        return True

    def _check_only_supersedes_changes(self, submission: models.Submission) -> None:
        """Check that saving the submission changes nothing in its stored JSON but
        `supersedes`. Reading and writing it through the model could drop a key the
        model does not know or add a default for a missing one. A timestamp written
        in another format for the same moment is not a change.

        Raises:
            SubmissionRegistry.UnexpectedChangeError: naming the other changed fields.
        """
        stored = self._submission_store.get_stored_json(submission_id=submission.id)
        updated = json.loads(submission.model_dump_json())
        changed_fields = sorted(
            field
            for field in (stored.keys() | updated.keys()) - {"supersedes"}
            if _comparable(field, stored.get(field, _MISSING))
            != _comparable(field, updated.get(field, _MISSING))
        )
        if changed_fields:
            raise self.UnexpectedChangeError(
                submission_id=submission.id, fields=changed_fields
            )
