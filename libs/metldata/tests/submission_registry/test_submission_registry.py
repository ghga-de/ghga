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

"""Test the submission registry."""

import copy
import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from ghga_service_commons.utils.utc_dates import now_as_utc
from metldata.accession_registry.accession_registry import AccessionRegistry
from metldata.accession_registry.accession_registry_utils import (
    dataset_block,
    split_study_pid,
)
from metldata.accession_registry.accession_store import AccessionStore
from metldata.config import SubmissionConfig
from metldata.custom_types import SubmissionContent
from metldata.event_handling.event_handling import FileSystemEventPublisher
from metldata.metadata_utils import normalize_alias
from metldata.submission_registry import models
from metldata.submission_registry.event_publisher import SourceEventPublisher
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.submission_store import SubmissionStore
from metldata.submission_registry.supersede import (
    PredecessorAlreadySupersededError,
    PredecessorNotCompletedError,
)
from tests.fixtures.config import config_sub_fixture  # noqa: F401
from tests.fixtures.event_handling import (
    FileSystemEventFixture,
    file_system_event_fixture,  # noqa: F401
)
from tests.fixtures.metadata import (
    INVALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLE,
    VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES,
)
from tests.submission_registry.test_event_publisher import check_source_events


def test_happy(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Test the happy path of using the submission registry."""
    config = config_sub_fixture
    submission_store, accession_store, submission_registry = build_submission_registry(
        config=config, event_fixture=file_system_event_fixture
    )

    # create a new submission:
    submission_header = models.SubmissionHeader(title="test", description="test")
    submission_id = submission_registry.init_submission(header=submission_header)

    # check submission in store:
    observed_submission = submission_store.get_by_id(submission_id)
    assert observed_submission.title == submission_header.title
    assert observed_submission.description == submission_header.description
    assert observed_submission.content is None
    assert observed_submission.current_status == models.SubmissionStatus.PENDING

    # provide content:
    submission_content = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0]
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=submission_content
    )

    # check submission in store:
    observed_submission = submission_store.get_by_id(submission_id)
    assert observed_submission.content == submission_content
    assert observed_submission.current_status == models.SubmissionStatus.PENDING
    study_pid = observed_submission.accession_map["studies"]["test_study"]

    # update content:
    submission_content_updated = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1]
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=submission_content_updated
    )

    # check submission in store:
    observed_submission = submission_store.get_by_id(submission_id)
    assert observed_submission.content == submission_content_updated
    assert observed_submission.current_status == models.SubmissionStatus.PENDING

    # check the update kept the study PID, which every other accession derives from:
    assert observed_submission.accession_map["studies"]["test_study"] == study_pid
    for accessions_by_alias in observed_submission.accession_map.values():
        for accession in accessions_by_alias.values():
            assert accession.startswith(study_pid)

    # check only the random block of the study PID is registered, under its year:
    _, year, random_block, _ = study_pid.split(".")
    assert accession_store.get_random_blocks(year=year) == {random_block}

    # check published source event:
    check_source_events(
        expected_submissions=[observed_submission],
        source_event_topic=config.source_event_topic,
        source_event_type=config.source_event_type,
        file_system_event_fixture=file_system_event_fixture,
    )

    # declare submission is complete:
    submission_registry.complete_submission(id_=submission_id)

    # check submission in store:
    observed_submission = submission_store.get_by_id(submission_id)
    assert observed_submission.current_status == models.SubmissionStatus.COMPLETED

    # check published source event:
    check_source_events(
        expected_submissions=[observed_submission],
        source_event_topic=config.source_event_topic,
        source_event_type=config.source_event_type,
        file_system_event_fixture=file_system_event_fixture,
    )


@pytest.mark.parametrize(
    "submission_content",
    [
        INVALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLE,
        {
            "studies": [{"alias": "shared"}],
            "data_access_committees": [{"alias": "test_dac"}],
            "data_access_policies": [
                {"alias": "test_dap", "data_access_committee": "test_dac"}
            ],
            "datasets": [{"alias": "test_dataset", "data_access_policy": "test_dap"}],
            "files": [
                {
                    "alias": "shared",
                    "filename": "shared.fastq",
                    "dataset": "test_dataset",
                }
            ],
        },
    ],
    ids=["invalid_against_model", "shared_alias"],
)
def test_failed_content_validation(
    submission_content: dict,
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Test that invalid content cannot be upserted, and that no study PID is minted
    for it.
    """
    submission_store, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )

    # create a new submission:
    submission_header = models.SubmissionHeader(title="test", description="test")
    submission_id = submission_registry.init_submission(header=submission_header)

    # check submission in store:
    observed_submission_original = submission_store.get_by_id(submission_id)

    # provide invalid content:
    with pytest.raises(SubmissionRegistry.ValidationError):
        submission_registry.upsert_submission_content(
            submission_id=submission_id, content=submission_content
        )

    # check that the submission was not changed and no study PID was minted:
    observed_submission_updated = submission_store.get_by_id(submission_id)
    assert observed_submission_original == observed_submission_updated
    year = now_as_utc().strftime("%y")
    assert accession_store.get_random_blocks(year=year) == set()


def test_update_after_completion(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Test no updates can be carried out after completion."""
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )

    # create a new submission:
    submission_header = models.SubmissionHeader(title="test", description="test")
    submission_id = submission_registry.init_submission(header=submission_header)

    # provide content:
    submission_content = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0]
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=submission_content
    )

    # check submission in store:
    observed_submission = submission_store.get_by_id(submission_id)

    # declare submission is complete:
    submission_registry.complete_submission(id_=submission_id)

    # try to update content:
    submission_content_updated = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1]
    with pytest.raises(SubmissionRegistry.StatusError):
        submission_registry.upsert_submission_content(
            submission_id=submission_id, content=submission_content_updated
        )

    # check that the submission content did not change:
    observed_submission = submission_store.get_by_id(submission_id)
    assert observed_submission.content == submission_content


def build_submission_registry(
    *, config: SubmissionConfig, event_fixture: FileSystemEventFixture
) -> tuple[SubmissionStore, AccessionStore, SubmissionRegistry]:
    """Build the submission registry with its stores, which are returned too."""
    submission_store = SubmissionStore(config=config)
    provider = FileSystemEventPublisher(config=event_fixture.config)
    accession_store = AccessionStore(config=config)
    submission_registry = SubmissionRegistry(
        config=config,
        submission_store=submission_store,
        event_publisher=SourceEventPublisher(config=config, provider=provider),
        accession_registry=AccessionRegistry(
            config=config, accession_store=accession_store
        ),
    )
    return submission_store, accession_store, submission_registry


def test_reserve_study_pid(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Test that a reserved study PID is registered and held by a pending submission
    without content, and that upserting the content keeps it under the study alias.
    """
    submission_store, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )

    submission_header = models.SubmissionHeader(title="internal name")
    submission_id, study_pid = submission_registry.reserve_study_pid(
        header=submission_header
    )

    observed_submission = submission_store.get_by_id(submission_id)
    assert observed_submission.title == submission_header.title
    assert observed_submission.content is None
    assert observed_submission.current_status == models.SubmissionStatus.PENDING
    assert observed_submission.accession_map == {"studies": {study_pid: study_pid}}
    _, year, random_block, _ = study_pid.split(".")
    assert accession_store.get_random_blocks(year=year) == {random_block}

    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0],
    )

    accession_map = submission_store.get_by_id(submission_id).accession_map
    assert accession_map["studies"] == {"test_study": study_pid}
    # no second study PID was minted
    assert accession_store.get_random_blocks(year=year) == {random_block}


def test_check_study_pid(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Test that the check passes for the study PID a pending submission holds,
    refuses the study PID of another submission, and refuses the submission once it
    is completed.
    """
    _, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    header = models.SubmissionHeader(title="internal name")
    submission_id, study_pid = submission_registry.reserve_study_pid(header=header)
    _, other_study_pid = submission_registry.reserve_study_pid(header=header)

    submission_registry.check_study_pid(
        submission_id=submission_id, study_pid=study_pid
    )
    with pytest.raises(SubmissionRegistry.StudyPidMismatchError):
        submission_registry.check_study_pid(
            submission_id=submission_id, study_pid=other_study_pid
        )

    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0],
    )
    submission_registry.complete_submission(id_=submission_id)
    with pytest.raises(SubmissionRegistry.StatusError):
        submission_registry.check_study_pid(
            submission_id=submission_id, study_pid=study_pid
        )


def test_get_pending_submissions(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Test that every pending submission is listed with the study PID it holds, or
    None, and that a completed one is left out.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    header = models.SubmissionHeader(title="test")
    content = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0]

    reserved_id, reserved_pid = submission_registry.reserve_study_pid(header=header)
    empty_id = submission_registry.init_submission(header=header)
    stopped_id = submission_registry.init_submission(header=header)
    submission_registry.upsert_submission_content(
        submission_id=stopped_id, content=content
    )
    completed_id = submission_registry.init_submission(header=header)
    submission_registry.upsert_submission_content(
        submission_id=completed_id, content=content
    )
    submission_registry.complete_submission(id_=completed_id)
    stopped_pid = submission_store.get_by_id(stopped_id).accession_map["studies"][
        "test_study"
    ]

    observed = {
        submission.id: study_pid
        for submission, study_pid in submission_registry.get_pending_submissions()
    }

    assert observed == {
        reserved_id: reserved_pid,
        empty_id: None,
        stopped_id: stopped_pid,
    }


def test_update_submission_header(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Test that the header of a pending submission can be replaced, and that of a
    completed one cannot.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="old", description="old")
    )

    new_header = models.SubmissionHeader(title="new", description="new")
    submission_registry.update_submission_header(
        submission_id=submission_id, header=new_header
    )

    observed_submission = submission_store.get_by_id(submission_id)
    assert observed_submission.title == new_header.title
    assert observed_submission.description == new_header.description

    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0],
    )
    submission_registry.complete_submission(id_=submission_id)
    completed_submission = submission_store.get_by_id(submission_id)

    with pytest.raises(SubmissionRegistry.StatusError):
        submission_registry.update_submission_header(
            submission_id=submission_id,
            header=models.SubmissionHeader(title="newer"),
        )

    assert submission_store.get_by_id(submission_id) == completed_submission


def submit_completed(
    submission_registry: SubmissionRegistry,
    content: SubmissionContent = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0],
) -> str:
    """Submit and complete a study, by default the first example metadata, and
    return its study PID.
    """
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="predecessor")
    )
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=content
    )
    submission_registry.complete_submission(id_=submission_id)
    return submission_registry.get_submission(id_=submission_id).accession_map[
        "studies"
    ]["test_study"]


def submit_superseding(
    submission_registry: SubmissionRegistry,
    *,
    content: SubmissionContent,
    supersedes: list[str],
    predecessor_to_continue: str | None = None,
) -> models.Submission:
    """Submit a study superseding the given studies, continuing the given one or
    none, as `submit --replaces` does, and return its submission.
    """
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="successor")
    )
    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=content,
        supersedes=supersedes,
        predecessor_to_continue=predecessor_to_continue,
    )
    return submission_registry.get_submission(id_=submission_id)


def submit_successor(
    submission_registry: SubmissionRegistry,
    *,
    predecessor: str,
    content: SubmissionContent,
) -> models.Submission:
    """Submit a study continuing the given predecessor, as `submit --replaces` does,
    and return its submission.
    """
    return submit_superseding(
        submission_registry,
        content=content,
        supersedes=[predecessor],
        predecessor_to_continue=predecessor,
    )


def lineage_dataset_blocks(accession_store: AccessionStore, study_pid: str) -> set[str]:
    """Return the dataset blocks the accession store holds for the lineage of the
    given study. A reused block is never registered, only a new one is.
    """
    year, root_block = split_study_pid(study_pid)
    return accession_store.get_dataset_blocks(year=year, root_block=root_block)


def submission_dataset_block(submission: models.Submission, alias: str) -> str:
    """Return the dataset block of the PID of the submission's dataset with the alias."""
    return dataset_block(submission.accession_map["datasets"][alias])


def test_supersede_continues_lineage(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A submission superseding a study gets the next version of its PID and saves
    the superseded study. No new random block is registered.
    """
    _, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    year, root_block = split_study_pid(predecessor)

    successor = submit_successor(
        submission_registry,
        predecessor=predecessor,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
    )

    expected_pid = predecessor.removesuffix(".1") + ".2"
    assert successor.accession_map["studies"]["test_study"] == expected_pid
    assert successor.supersedes == (predecessor,)
    assert accession_store.get_random_blocks(year=year) == {root_block}


def test_supersede_draws_dataset_pids_unique_in_lineage(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A submission continuing a lineage gets dataset PIDs whose dataset blocks no
    earlier version holds, and the store holds those of both versions under the
    study's root block.
    """
    _, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    (predecessor_block,) = lineage_dataset_blocks(accession_store, predecessor)

    successor = submit_successor(
        submission_registry,
        predecessor=predecessor,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
    )

    successor_dataset_pid = successor.accession_map["datasets"]["test_dataset"]
    successor_block = submission_dataset_block(successor, "test_dataset")
    assert successor_dataset_pid.startswith(predecessor.removesuffix(".1") + ".2.DS.")
    assert successor_block != predecessor_block
    assert lineage_dataset_blocks(accession_store, predecessor) == {
        predecessor_block,
        successor_block,
    }


def reusing_files_of(study_pid: str) -> SubmissionContent:
    """Return the first example metadata, each of its files reusing the file with
    the same alias in the given study.
    """
    content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    for file in content["files"]:
        file["reused_accession"] = f"{study_pid}.{normalize_alias(file['alias'])}"
    return content


def test_submit_pending_reuses_dataset_block_of_lineage(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A continued submission that stopped before completing is upserted again as
    `submit-pending` does, without a predecessor to continue. Its lineage comes from
    the study PID it holds, so a dataset whose files equal those of the
    predecessor's dataset reuses that dataset's dataset block, although the first
    run gave it a new one.
    """
    submission_store, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    (predecessor_block,) = lineage_dataset_blocks(accession_store, predecessor)
    # the first run holds new files, so its dataset gets a new dataset block
    first_run = submit_successor(
        submission_registry,
        predecessor=predecessor,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0],
    )

    submission_registry.upsert_submission_content(
        submission_id=first_run.id, content=reusing_files_of(predecessor)
    )

    successor = submission_store.get_by_id(first_run.id)
    successor_pid = predecessor.removesuffix(".1") + ".2"
    reused_dataset_pid = f"{successor_pid}.DS.{predecessor_block}"
    assert successor.accession_map["studies"]["test_study"] == successor_pid
    assert first_run.accession_map["datasets"]["test_dataset"] != reused_dataset_pid
    assert successor.accession_map["datasets"]["test_dataset"] == reused_dataset_pid


def test_supersede_reuses_dataset_block_with_same_files(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A dataset whose files all reuse the files of a dataset of the predecessor
    keeps that dataset's dataset block, and no new block is registered.
    """
    _, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    (predecessor_block,) = lineage_dataset_blocks(accession_store, predecessor)

    successor = submit_successor(
        submission_registry,
        predecessor=predecessor,
        content=reusing_files_of(predecessor),
    )

    successor_pid = predecessor.removesuffix(".1") + ".2"
    assert (
        successor.accession_map["datasets"]["test_dataset"]
        == f"{successor_pid}.DS.{predecessor_block}"
    )
    assert lineage_dataset_blocks(accession_store, predecessor) == {predecessor_block}


def test_supersede_draws_new_dataset_block_with_added_file(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A dataset that reuses the files of a dataset of the predecessor but adds a new
    file gets a new dataset block, which is registered in the accession store.
    """
    _, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    (predecessor_block,) = lineage_dataset_blocks(accession_store, predecessor)
    content = reusing_files_of(predecessor)
    content["files"].append(
        {
            "alias": "test_sample_02_R1",
            "filename": "test_sample_02_R1.fastq",
            "dataset": "test_dataset",
        }
    )

    successor = submit_successor(
        submission_registry, predecessor=predecessor, content=content
    )

    successor_block = submission_dataset_block(successor, "test_dataset")
    assert successor_block != predecessor_block
    assert lineage_dataset_blocks(accession_store, predecessor) == {
        predecessor_block,
        successor_block,
    }


def test_supersede_refused_writes_nothing(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A study that cannot be superseded is refused, and the submission stays as it was."""
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="successor")
    )
    submission_before = submission_store.get_by_id(submission_id)

    with pytest.raises(SubmissionRegistry.PredecessorError):
        submission_registry.check_predecessors(supersedes=["GHGA.24.ZZZ.1"])
    with pytest.raises(SubmissionRegistry.PredecessorError):
        submission_registry.upsert_submission_content(
            submission_id=submission_id,
            content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
            supersedes=["GHGA.24.ZZZ.1"],
        )

    assert submission_store.get_by_id(submission_id) == submission_before


def test_supersede_refuses_continuing_a_study_not_superseded(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Continuing a study that is not in `supersedes` is refused, and the submission
    stays as it was, since that study was never checked for being superseded.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    other_study = submit_completed(submission_registry)
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="successor")
    )
    submission_before = submission_store.get_by_id(submission_id)

    with pytest.raises(SubmissionRegistry.PredecessorError):
        submission_registry.upsert_submission_content(
            submission_id=submission_id,
            content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
            supersedes=[predecessor],
            predecessor_to_continue=other_study,
        )

    assert submission_store.get_by_id(submission_id) == submission_before


def test_supersede_rerun_keeps_pid_and_supersedes(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A superseding submission that crashed before completing can be filled again,
    with or without the superseded studies. It keeps its study PID, while its
    datasets are accessioned again, since the content may have changed; the earlier
    dataset blocks stay registered in the accession store.
    """
    submission_store, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="successor")
    )
    content = VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1]
    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=content,
        supersedes=[predecessor],
        predecessor_to_continue=predecessor,
    )
    first_run = submission_store.get_by_id(submission_id)

    # as `submit-pending` does, without the superseded studies
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=content
    )
    # with them again: the submission does not count as superseding them already
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=content, supersedes=[predecessor]
    )

    rerun = submission_store.get_by_id(submission_id)
    assert rerun.accession_map["studies"] == first_run.accession_map["studies"]
    first_dataset_pid = first_run.accession_map["datasets"]["test_dataset"]
    rerun_dataset_pid = rerun.accession_map["datasets"]["test_dataset"]
    assert rerun_dataset_pid != first_dataset_pid
    assert {
        submission_dataset_block(first_run, "test_dataset"),
        submission_dataset_block(rerun, "test_dataset"),
    } <= lineage_dataset_blocks(accession_store, predecessor)
    assert rerun.supersedes == (predecessor,)


def test_new_root_reusing_files_passes(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A new root whose files reuse other files, each in one dataset, is accepted,
    although it has no lineage to reuse a dataset block from.
    """
    _, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    other_study = submit_completed(submission_registry)

    study_pid = submit_completed(
        submission_registry, content=reusing_files_of(other_study)
    )

    assert study_pid.endswith(".1")
    assert study_pid != other_study


def merging_content(first: str, second: str) -> SubmissionContent:
    """Return the first example metadata with its files reusing those of the first
    study, and a second dataset whose files reuse those of the second study.
    """
    content = reusing_files_of(first)
    content["datasets"].append(
        {"alias": "second_dataset", "data_access_policy": "test_dap"}
    )
    for file in VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0]["files"]:
        content["files"].append(
            {
                "alias": f"second_{file['alias']}",
                "filename": f"second_{file['filename']}",
                "dataset": "second_dataset",
                "reused_accession": f"{second}.{normalize_alias(file['alias'])}",
            }
        )
    return content


def test_merge_reuses_dataset_blocks_of_continued_lineage_only(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A merge that continues one lineage reuses the block of that lineage's dataset
    with the same files. A dataset with the same files as a dataset of the other
    merged study gets a new block in the continued lineage.
    """
    _, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    continued = submit_completed(submission_registry)
    other = submit_completed(submission_registry)
    (continued_block,) = lineage_dataset_blocks(accession_store, continued)

    successor = submit_superseding(
        submission_registry,
        content=merging_content(continued, other),
        supersedes=[continued, other],
        predecessor_to_continue=continued,
    )

    assert successor.accession_map["studies"]["test_study"] == (
        continued.removesuffix(".1") + ".2"
    )
    assert submission_dataset_block(successor, "test_dataset") == continued_block
    assert lineage_dataset_blocks(accession_store, continued) == {
        continued_block,
        submission_dataset_block(successor, "second_dataset"),
    }


def test_new_root_after_merge_keeps_no_dataset_blocks(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A merge that continues no lineage gets a new root, so each of its datasets
    gets a new block, even one with the same files as a dataset of a merged study.
    """
    _, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    first = submit_completed(submission_registry)
    second = submit_completed(submission_registry)

    successor = submit_superseding(
        submission_registry,
        content=merging_content(first, second),
        supersedes=[first, second],
    )

    study_pid = successor.accession_map["studies"]["test_study"]
    assert study_pid.endswith(".1")
    assert study_pid not in (first, second)
    assert lineage_dataset_blocks(accession_store, study_pid) == {
        submission_dataset_block(successor, "test_dataset"),
        submission_dataset_block(successor, "second_dataset"),
    }


def test_datasets_without_files_get_different_blocks(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Two datasets without files get different new blocks. Neither reuses a block
    of the predecessor, not even that of its dataset without files.
    """
    _, accession_store, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    empty_datasets = [
        {"alias": alias, "data_access_policy": "test_dap"}
        for alias in ("empty_dataset_1", "empty_dataset_2")
    ]
    predecessor_content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    predecessor_content["datasets"].append(empty_datasets[0])
    predecessor = submit_completed(submission_registry, content=predecessor_content)
    predecessor_blocks = lineage_dataset_blocks(accession_store, predecessor)
    # files that reuse the predecessor's, so the successor's datasets are matched
    content = reusing_files_of(predecessor)
    content["datasets"].extend(empty_datasets)

    successor = submit_successor(
        submission_registry, predecessor=predecessor, content=content
    )

    empty_blocks = {
        submission_dataset_block(successor, dataset["alias"])
        for dataset in empty_datasets
    }
    assert len(empty_blocks) == 2
    assert empty_blocks.isdisjoint(predecessor_blocks)
    assert lineage_dataset_blocks(accession_store, predecessor) == (
        predecessor_blocks | empty_blocks
    )


LEGACY_STUDY = "GHGAS00000000000001"


class StoredStudies(NamedTuple):
    """The completed studies a flow may supersede: a study with a study PID, a
    second one whose files reuse the first one's, and one with a legacy accession.
    """

    predecessor: str
    reusing_study: str
    legacy_study: str


def store_legacy_study(submission_store: SubmissionStore) -> str:
    """Store a completed submission of a study with a legacy accession, which
    `submit` cannot make, and return that accession.
    """
    created = now_as_utc()
    submission_store.insert_new(
        submission=models.Submission(
            id="legacy-submission",
            title="legacy",
            accession_map={"studies": {"test_study": LEGACY_STUDY}},
            status_history=(
                models.StatusChange(
                    timestamp=created, new_status=models.SubmissionStatus.PENDING
                ),
                models.StatusChange(
                    timestamp=created, new_status=models.SubmissionStatus.COMPLETED
                ),
            ),
        )
    )
    return LEGACY_STUDY


# Each flow prepares a submission as one way of submitting does, and returns the
# submission's ID and the arguments of the upsert that brings the metadata. As in
# dskit, a single study PID is continued, and a legacy accession or a merge that
# continues none gets a new root. A stopped run is a first upsert of valid
# metadata, after which `submit-pending` upserts again without arguments.
Flow = Callable[[SubmissionRegistry, StoredStudies], tuple[str, dict[str, Any]]]


def _init(submission_registry: SubmissionRegistry) -> str:
    return submission_registry.init_submission(
        header=models.SubmissionHeader(title="successor")
    )


def _stopped(
    submission_registry: SubmissionRegistry, **upsert_arguments: Any
) -> tuple[str, dict[str, Any]]:
    submission_id = _init(submission_registry)
    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
        **upsert_arguments,
    )
    return submission_id, {}


def _replacing_legacy(studies: StoredStudies) -> dict[str, Any]:
    return {"supersedes": [studies.legacy_study]}


def _merging_into_new_root(studies: StoredStudies) -> dict[str, Any]:
    return {"supersedes": [studies.predecessor, studies.reusing_study]}


def _continuing(studies: StoredStudies) -> dict[str, Any]:
    return {
        "supersedes": [studies.predecessor],
        "predecessor_to_continue": studies.predecessor,
    }


FLOWS: dict[str, Flow] = {
    "submit": lambda registry, _: (_init(registry), {}),
    "submit_replaces_legacy": lambda registry, studies: (
        _init(registry),
        _replacing_legacy(studies),
    ),
    "submit_merge_new_root": lambda registry, studies: (
        _init(registry),
        _merging_into_new_root(studies),
    ),
    "submit_replaces_continued": lambda registry, studies: (
        _init(registry),
        _continuing(studies),
    ),
    "submit_pending_reserved": lambda registry, _: (
        registry.reserve_study_pid(header=models.SubmissionHeader(title="reserved"))[0],
        {},
    ),
    "submit_pending_stopped_submit": lambda registry, _: _stopped(registry),
    "submit_pending_stopped_replaces_legacy": lambda registry, studies: _stopped(
        registry, **_replacing_legacy(studies)
    ),
    "submit_pending_stopped_merge_new_root": lambda registry, studies: _stopped(
        registry, **_merging_into_new_root(studies)
    ),
    "submit_pending_stopped_replaces_continued": lambda registry, studies: _stopped(
        registry, **_continuing(studies)
    ),
}


def holding_one_file_twice(
    *, reused_study: str, second_reused_study: str, in_two_datasets: bool
) -> SubmissionContent:
    """Return the first example metadata with a second dataset, its two files
    reusing the first file of the given studies, both in the first dataset or one
    in each.
    """
    content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    content["datasets"].append(
        {"alias": "test_dataset_2", "data_access_policy": "test_dap"}
    )
    first_file, second_file = content["files"]
    reused_alias = normalize_alias(first_file["alias"])
    first_file["reused_accession"] = f"{reused_study}.{reused_alias}"
    second_file["reused_accession"] = f"{second_reused_study}.{reused_alias}"
    if in_two_datasets:
        second_file["dataset"] = "test_dataset_2"
    return content


@pytest.mark.parametrize("in_two_datasets", [True, False], ids=["two_datasets", "one"])
@pytest.mark.parametrize("through_chain", [False, True], ids=["literal", "chain"])
@pytest.mark.parametrize("flow", FLOWS.values(), ids=FLOWS.keys())
def test_one_file_twice_refused_before_minting(
    flow: Flow,
    through_chain: bool,
    in_two_datasets: bool,
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Metadata holding one file in two datasets, or twice in one dataset, is
    refused on every way of submitting, before anything is minted or written. The
    two files reuse the same accession, or two accessions of one reuse chain: the
    predecessor's file, and the file of another study that reuses it.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    reusing_study = submit_completed(
        submission_registry, content=reusing_files_of(predecessor)
    )
    studies = StoredStudies(
        predecessor=predecessor,
        reusing_study=reusing_study,
        legacy_study=store_legacy_study(submission_store),
    )
    submission_id, upsert_arguments = flow(submission_registry, studies)
    submission_before = submission_store.get_by_id(submission_id)
    # the whole file, so that blocks minted under a new root are caught too
    accession_store_before = config_sub_fixture.accession_store_path.read_bytes()
    content = holding_one_file_twice(
        reused_study=predecessor,
        second_reused_study=reusing_study if through_chain else predecessor,
        in_two_datasets=in_two_datasets,
    )

    with pytest.raises(
        SubmissionRegistry.ValidationError,
        match="test_sample_01_R1, test_sample_01_R2",
    ):
        submission_registry.upsert_submission_content(
            submission_id=submission_id, content=content, **upsert_arguments
        )

    assert submission_store.get_by_id(submission_id) == submission_before
    assert (
        config_sub_fixture.accession_store_path.read_bytes() == accession_store_before
    )


@pytest.mark.parametrize("stopped_run", [False, True], ids=["reserved", "stopped"])
def test_reuse_of_own_study_refused_before_minting(
    stopped_run: bool,
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A file reusing a file of the study PID its submission holds already, as a
    reservation or a run that stopped, is refused before anything is minted or
    written. Indexed without accessions, the two files would otherwise not count as
    one, so one physical file could sit in two datasets.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    if stopped_run:
        submission_id, _ = _stopped(submission_registry)
    else:
        submission_id, _ = submission_registry.reserve_study_pid(
            header=models.SubmissionHeader(title="reserved")
        )
    submission_before = submission_store.get_by_id(submission_id)
    (own_study_pid,) = submission_before.accession_map["studies"].values()
    accession_store_before = config_sub_fixture.accession_store_path.read_bytes()
    content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    content["datasets"].append(
        {"alias": "test_dataset_2", "data_access_policy": "test_dap"}
    )
    first_file, second_file = content["files"]
    second_file["dataset"] = "test_dataset_2"
    second_file["reused_accession"] = (
        f"{own_study_pid}.{normalize_alias(first_file['alias'])}"
    )

    with pytest.raises(SubmissionRegistry.ValidationError, match="its own study"):
        submission_registry.upsert_submission_content(
            submission_id=submission_id, content=content
        )

    assert submission_store.get_by_id(submission_id) == submission_before
    assert (
        config_sub_fixture.accession_store_path.read_bytes() == accession_store_before
    )


@pytest.mark.parametrize(
    "reusing_file, in_two_datasets",
    [("second", True), ("second", False), ("first", False)],
    ids=["other_file_two_datasets", "other_file_one_dataset", "itself"],
)
def test_rerun_refuses_reuse_of_own_file_through_another_study(
    reusing_file: str,
    in_two_datasets: bool,
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A rerun of a stopped submission is refused, before anything is minted or
    written, when a file reuses a file of another study that reuses the rerun's
    first file. The reusing file is then the first file itself, or the same
    physical file in the same or another dataset.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    content = copy.deepcopy(VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[0])
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="stopped")
    )
    submission_registry.upsert_submission_content(
        submission_id=submission_id, content=content
    )
    submission_before = submission_store.get_by_id(submission_id)
    (own_study_pid,) = submission_before.accession_map["studies"].values()
    # each file of the other study reuses the file with its alias in the stopped run
    reusing_study = submit_completed(
        submission_registry, content=reusing_files_of(own_study_pid)
    )
    accession_store_before = config_sub_fixture.accession_store_path.read_bytes()
    first_file, second_file = content["files"]
    file = first_file if reusing_file == "first" else second_file
    file["reused_accession"] = f"{reusing_study}.{normalize_alias(first_file['alias'])}"
    if in_two_datasets:
        content["datasets"].append(
            {"alias": "test_dataset_2", "data_access_policy": "test_dap"}
        )
        file["dataset"] = "test_dataset_2"

    with pytest.raises(SubmissionRegistry.ValidationError, match="its own study"):
        submission_registry.upsert_submission_content(
            submission_id=submission_id, content=content
        )

    assert submission_store.get_by_id(submission_id) == submission_before
    assert (
        config_sub_fixture.accession_store_path.read_bytes() == accession_store_before
    )


def test_continuing_refuses_a_study_pid_held_already(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """A study PID another submission holds is never minted again, even when nothing
    declares that submission a successor. Nothing is written.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    next_version = predecessor.removesuffix(".1") + ".2"
    submission_store.insert_new(
        submission=models.Submission(
            id="holds-the-next-version",
            title="holder",
            accession_map={"studies": {"study": next_version}},
        )
    )
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="successor")
    )
    submission_before = submission_store.get_by_id(submission_id)

    with pytest.raises(SubmissionRegistry.StudyPidInUseError, match=next_version):
        submission_registry.upsert_submission_content(
            submission_id=submission_id,
            content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
            supersedes=[predecessor],
            predecessor_to_continue=predecessor,
        )

    assert submission_store.get_by_id(submission_id) == submission_before


UNKNOWN_STUDY = "GHGA.24.ZZZ.1"


def read_files(directory: Path) -> dict[Path, bytes]:
    """Return the bytes of every file below the directory, by path."""
    return {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}


def submission_path_of(
    submission_store: SubmissionStore, submission_store_dir: Path, study_pid: str
) -> Path:
    """Return the path of the stored submission holding the study PID."""
    (submission_id,) = (
        submission_id
        for submission_id in submission_store.get_all_submission_ids()
        if study_pid
        in submission_store.get_summary_by_id(submission_id=submission_id)
        .accession_map.get("studies", {})
        .values()
    )
    return submission_store_dir / f"{submission_id}.json"


def submit_stopped(submission_registry: SubmissionRegistry) -> str:
    """Submit a study whose run stopped before completing, and return its study PID."""
    submission_id = submission_registry.init_submission(
        header=models.SubmissionHeader(title="stopped")
    )
    submission_registry.upsert_submission_content(
        submission_id=submission_id,
        content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1],
    )
    return submission_registry.get_submission(id_=submission_id).accession_map[
        "studies"
    ]["test_study"]


def test_add_predecessor_records_the_relation_only(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Recording that a completed study supersedes another adds the predecessor to
    the successor's `supersedes` and changes nothing else: the predecessor, the
    other fields of the successor, the source events and the accession store stay as
    they were.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    successor = submit_completed(
        submission_registry, content=VALID_MINIMAL_METADATA_WITH_STUDY_EXAMPLES[1]
    )
    store_dir = config_sub_fixture.submission_store_dir
    predecessor_path = submission_path_of(submission_store, store_dir, predecessor)
    successor_path = submission_path_of(submission_store, store_dir, successor)
    predecessor_before = predecessor_path.read_bytes()
    successor_before = json.loads(successor_path.read_text(encoding="utf-8"))
    events_before = read_files(file_system_event_fixture.config.event_store_path)
    accession_store_before = config_sub_fixture.accession_store_path.read_bytes()

    assert submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )

    successor_after = json.loads(successor_path.read_text(encoding="utf-8"))
    assert successor_after == {**successor_before, "supersedes": [predecessor]}
    assert predecessor_path.read_bytes() == predecessor_before
    assert (
        read_files(file_system_event_fixture.config.event_store_path) == events_before
    )
    assert config_sub_fixture.accession_store_path.read_bytes() == (
        accession_store_before
    )


@pytest.mark.parametrize("legacy_is_successor", [False, True], ids=["as_old", "as_new"])
def test_add_predecessor_with_legacy_accession(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
    legacy_is_successor: bool,
):
    """A study with a legacy accession can supersede and be superseded."""
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    legacy_study = store_legacy_study(submission_store)
    study_pid = submit_completed(submission_registry)
    predecessor, successor = (
        (study_pid, legacy_study) if legacy_is_successor else (legacy_study, study_pid)
    )

    assert submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )

    successor_path = submission_path_of(
        submission_store, config_sub_fixture.submission_store_dir, successor
    )
    stored = json.loads(successor_path.read_text(encoding="utf-8"))
    assert stored["supersedes"] == [predecessor]


def test_add_predecessor_repeated_writes_nothing(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
):
    """Recording a relation that is recorded already returns False and leaves the
    successor's file as it was.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    successor = submit_completed(submission_registry)
    submission_registry.add_predecessor(predecessor=predecessor, successor=successor)
    successor_path = submission_path_of(
        submission_store, config_sub_fixture.submission_store_dir, successor
    )
    successor_before = successor_path.read_bytes()

    assert not submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )

    assert successor_path.read_bytes() == successor_before


# Each case stores studies and returns the predecessor and the successor of a
# relation that is refused.
RefusedCase = Callable[[SubmissionRegistry], tuple[str, str]]


def _superseded_already(registry: SubmissionRegistry) -> tuple[str, str]:
    predecessor = submit_completed(registry)
    registry.add_predecessor(
        predecessor=predecessor, successor=submit_completed(registry)
    )
    return predecessor, submit_completed(registry)


def _closing_a_cycle(registry: SubmissionRegistry) -> tuple[str, str]:
    first = submit_completed(registry)
    second = submit_completed(registry)
    registry.add_predecessor(predecessor=first, successor=second)
    return second, first


@pytest.mark.parametrize(
    "case, expected_error",
    [
        (
            lambda registry: (UNKNOWN_STUDY, submit_completed(registry)),
            SubmissionRegistry.PredecessorNotFoundError,
        ),
        (
            lambda registry: (submit_completed(registry), UNKNOWN_STUDY),
            SubmissionRegistry.SuccessorNotFoundError,
        ),
        (
            lambda registry: (submit_stopped(registry), submit_completed(registry)),
            PredecessorNotCompletedError,
        ),
        (
            lambda registry: (
                registry.reserve_study_pid(
                    header=models.SubmissionHeader(title="reserved")
                )[1],
                submit_completed(registry),
            ),
            PredecessorNotCompletedError,
        ),
        (
            lambda registry: (submit_completed(registry), submit_stopped(registry)),
            SubmissionRegistry.SuccessorNotCompletedError,
        ),
        (
            lambda registry: (
                submit_completed(registry),
                registry.reserve_study_pid(
                    header=models.SubmissionHeader(title="reserved")
                )[1],
            ),
            SubmissionRegistry.SuccessorNotCompletedError,
        ),
        (_superseded_already, PredecessorAlreadySupersededError),
        (_closing_a_cycle, SubmissionRegistry.SupersedeCycleError),
    ],
    ids=[
        "old_missing",
        "new_missing",
        "old_pending",
        "old_reserved",
        "new_pending",
        "new_reserved",
        "old_superseded_already",
        "cycle",
    ],
)
def test_add_predecessor_refused_writes_nothing(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
    case: RefusedCase,
    expected_error: type[Exception],
):
    """A relation that cannot be declared is refused with the matching error, and no
    stored submission changes.
    """
    _, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor, successor = case(submission_registry)
    submissions_before = read_files(config_sub_fixture.submission_store_dir)

    with pytest.raises(SubmissionRegistry.PredecessorError) as error_info:
        submission_registry.add_predecessor(
            predecessor=predecessor, successor=successor
        )

    assert type(error_info.value) is expected_error
    assert read_files(config_sub_fixture.submission_store_dir) == submissions_before


@pytest.mark.parametrize(
    "change_stored_json, changed_field",
    [
        (lambda stored: {**stored, "unknown_field": 1}, "unknown_field"),
        (
            lambda stored: {k: v for k, v in stored.items() if k != "description"},
            "description",
        ),
        (
            lambda stored: {
                **stored,
                "status_history": [
                    {**change, "unknown_field": 1}
                    for change in stored["status_history"]
                ],
            },
            "status_history",
        ),
    ],
    ids=["key_the_model_drops", "default_the_model_adds", "status_key_the_model_drops"],
)
def test_add_predecessor_refuses_other_changes(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
    change_stored_json: Callable[[dict], dict],
    changed_field: str,
):
    """A relation whose write would change the successor's stored JSON beyond
    `supersedes`, such as by dropping a key the model does not know or adding a
    default for a missing one, is refused, and the file is not written.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    successor = submit_completed(submission_registry)
    successor_path = submission_path_of(
        submission_store, config_sub_fixture.submission_store_dir, successor
    )
    stored = json.loads(successor_path.read_text(encoding="utf-8"))
    successor_path.write_text(json.dumps(change_stored_json(stored)), encoding="utf-8")
    successor_before = successor_path.read_bytes()

    with pytest.raises(SubmissionRegistry.UnexpectedChangeError, match=changed_field):
        submission_registry.add_predecessor(
            predecessor=predecessor, successor=successor
        )

    assert successor_path.read_bytes() == successor_before


@pytest.mark.parametrize(
    "utc_offset",
    [timedelta(0), timedelta(hours=2)],
    ids=["plus_zero_hours", "plus_two_hours"],
)
def test_add_predecessor_accepts_timestamps_in_another_format(
    config_sub_fixture: SubmissionConfig,  # noqa: F811
    file_system_event_fixture: FileSystemEventFixture,  # noqa: F811
    utc_offset: timedelta,
):
    """A successor whose stored timestamps write the same moments with an offset,
    as versions before Pydantic 2 wrote `+00:00` instead of `Z`, is not refused as
    changed, and the relation is written.
    """
    submission_store, _, submission_registry = build_submission_registry(
        config=config_sub_fixture, event_fixture=file_system_event_fixture
    )
    predecessor = submit_completed(submission_registry)
    successor = submit_completed(submission_registry)
    successor_path = submission_path_of(
        submission_store, config_sub_fixture.submission_store_dir, successor
    )
    stored = json.loads(successor_path.read_text(encoding="utf-8"))
    stored["status_history"] = [
        {
            **change,
            "timestamp": datetime.fromisoformat(change["timestamp"])
            .astimezone(timezone(utc_offset))
            .isoformat(),
        }
        for change in stored["status_history"]
    ]
    successor_path.write_text(json.dumps(stored), encoding="utf-8")

    assert submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )

    stored_after = json.loads(successor_path.read_text(encoding="utf-8"))
    assert stored_after["supersedes"] == [predecessor]
