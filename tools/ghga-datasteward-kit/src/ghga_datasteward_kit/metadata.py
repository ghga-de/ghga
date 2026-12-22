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

"""Submit metadata to the submission registry."""

import asyncio
import json
from collections.abc import Callable, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Self

import yaml
from pydantic import Field, model_validator

from ghga_datasteward_kit.utils import load_config_yaml
from metldata.accession_registry.accession_registry import AccessionRegistry
from metldata.accession_registry.accession_registry_utils import is_study_pid
from metldata.accession_registry.accession_store import AccessionStore
from metldata.accession_registry.config import Config as AccessionConfig
from metldata.artifacts_rest.artifact_info import load_artifact_info
from metldata.artifacts_rest.models import ArtifactInfo
from metldata.builtin_workflows.ghga_archive import GHGA_ARCHIVE_WORKFLOW
from metldata.custom_types import Json
from metldata.event_handling.event_handling import FileSystemEventPublisher
from metldata.model_utils.essentials import MetadataModel
from metldata.submission_registry.config import Config as SubmissionConfig
from metldata.submission_registry.event_publisher import SourceEventPublisher
from metldata.submission_registry.identifiers import MissingStudyError
from metldata.submission_registry.models import SubmissionHeader
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.submission_store import SubmissionStore
from metldata.transform.handling import WorkflowHandler
from metldata.transform.main import (
    TransformationEventHandlingConfig,
    run_workflow_on_all_source_events,
)


class MergeLineageAbortedError(RuntimeError):
    """Raised when the lineage a merged study continues could not be chosen."""


class SubmissionNotCompletedError(RuntimeError):
    """Raised when a submission was created but could not be completed, so that it
    is left pending in the submission store.
    """

    def __init__(self, *, submission_id: str, cause: Exception):
        message = (
            f"Submission {submission_id} was created but not completed: {cause}\n"
            "It stays pending, and 'dskit metadata list-pending' shows it. If it"
            " shows a study PID, fix the cause and finish it with 'dskit metadata"
            " submit-pending'. If it shows '-', fix the cause and run 'submit' again."
        )
        super().__init__(message)


class MetadataConfig(
    SubmissionConfig,
    AccessionConfig,
    TransformationEventHandlingConfig,
):
    """Config parameters used for submission and transformation of metadata."""

    artifact_model_dir: Path = Field(
        default=...,
        description="Path to save the artifact models and artifact infos to.",
    )

    workflow_config: GHGA_ARCHIVE_WORKFLOW.config_cls = Field(
        default=...,
        description="Configuration for the metadata transformation workflow.",
    )

    @model_validator(mode="after")
    def share_study_class_name(self) -> Self:
        """Give the add_accessions step the study class the accession registry uses,
        so that the transformation finds the study PID where submit stored it.

        Raises:
            ValueError: if the add_accessions step sets a different study class.
        """
        add_accessions = self.workflow_config.add_accessions
        if (
            "study_class_name" in add_accessions.model_fields_set
            and add_accessions.study_class_name != self.study_class_name
        ):
            raise ValueError(
                "The add_accessions step sets the study class"
                + f" '{add_accessions.study_class_name}', but the config sets"
                + f" '{self.study_class_name}'. Set it only at the top level."
            )
        add_accessions.study_class_name = self.study_class_name
        return self


def build_submission_registry(*, config: MetadataConfig) -> SubmissionRegistry:
    """Build the submission registry and the stores it works with from the config."""
    submission_store = SubmissionStore(config=config)
    event_publisher = FileSystemEventPublisher(config=config)
    source_event_publisher = SourceEventPublisher(
        config=config, provider=event_publisher
    )
    accession_store = AccessionStore(config=config)
    accession_registry = AccessionRegistry(
        config=config, accession_store=accession_store
    )
    return SubmissionRegistry(
        config=config,
        submission_store=submission_store,
        event_publisher=source_event_publisher,
        accession_registry=accession_registry,
    )


# asks which of the given study PIDs the merged study continues; None for a new one
ChooseMergeLineage = Callable[[Sequence[str]], str | None]


def _decide_predecessor_to_continue(
    supersedes: Sequence[str], choose_merge_lineage: ChooseMergeLineage | None
) -> str | None:
    """Decide which superseded study the new study PID continues, or None for a new
    root. A single study with a study PID is continued, legacy accessions alone get a
    new root, and for a merge the data steward is asked.
    """
    continuable = [pid for pid in supersedes if is_study_pid(pid)]
    if not continuable:
        return None
    if len(supersedes) == 1:
        return continuable[0]

    if choose_merge_lineage is None:
        raise MergeLineageAbortedError(
            "A merge needs the lineage the new study continues to be chosen."
        )
    return choose_merge_lineage(continuable)


def submit_metadata(  # noqa: PLR0913
    *,
    submission_title: str,
    submission_description: str,
    metadata: Json,
    config: MetadataConfig,
    supersedes: Sequence[str] = (),
    choose_merge_lineage: ChooseMergeLineage | None = None,
) -> str:
    """Submit metadata to the submission registry, its study superseding the studies
    in `supersedes`.

    The superseded studies are checked, and for a merge its lineage is chosen, before
    the submission is created, so that a refusal leaves nothing behind.

    Raises:
        SubmissionRegistry.PredecessorError: when a study cannot be superseded.
        MergeLineageAbortedError: when the lineage of a merge was not chosen.
    """
    submission_registry = build_submission_registry(config=config)
    submission_registry.check_predecessors(supersedes=supersedes)
    predecessor_to_continue = _decide_predecessor_to_continue(
        supersedes, choose_merge_lineage
    )

    submission_header = SubmissionHeader(
        title=submission_title, description=submission_description
    )
    submission_id = submission_registry.init_submission(header=submission_header)
    try:
        submission_registry.upsert_submission_content(
            submission_id=submission_id,
            content=metadata,
            supersedes=supersedes,
            predecessor_to_continue=predecessor_to_continue,
        )
        submission_registry.complete_submission(id_=submission_id)
    # the errors that can occur once the submission exists; any other is a bug
    except (
        SubmissionRegistry.ValidationError,
        SubmissionRegistry.PredecessorError,
        SubmissionRegistry.StudyPidInUseError,
        SubmissionRegistry.DatasetBlockConflictError,
        MissingStudyError,
        AccessionRegistry.AccessionGenerationError,
        OSError,
    ) as error:
        raise SubmissionNotCompletedError(
            submission_id=submission_id, cause=error
        ) from error

    return submission_id


def submit_metadata_from_path(  # noqa: PLR0913
    *,
    submission_title: str,
    submission_description: str,
    metadata_path: Path,
    config_path: Path,
    supersedes: Sequence[str] = (),
    choose_merge_lineage: ChooseMergeLineage | None = None,
):
    """Read metadata and config from the specified paths and then submit
    metadata to the submission registry.
    """
    with open(metadata_path, encoding="utf8") as metadata_file:
        metadata = yaml.safe_load(metadata_file)

    config = load_config_yaml(path=config_path, config_cls=MetadataConfig)

    return submit_metadata(
        submission_title=submission_title,
        submission_description=submission_description,
        metadata=metadata,
        config=config,
        supersedes=supersedes,
        choose_merge_lineage=choose_merge_lineage,
    )


def replace_study(*, predecessor: str, successor: str, config: MetadataConfig) -> bool:
    """Save in the replacing study's submission that it replaces the other study.
    Both studies must be submitted already.

    Returns True if the replacement was saved, and False if the replacing study's
    submission lists the replaced study already, in which case nothing is written.

    Raises:
        SubmissionRegistry.PredecessorError: when the study cannot be replaced by
            the replacing study.
        SubmissionRegistry.UnexpectedChangeError: when saving would change more of
            the replacing study's submission than the studies it replaces.
    """
    submission_registry = build_submission_registry(config=config)
    return submission_registry.add_predecessor(
        predecessor=predecessor, successor=successor
    )


def replace_study_from_path(
    *, predecessor: str, successor: str, config_path: Path
) -> bool:
    """Read the config from the specified path and then record that the study
    `successor` supersedes the study `predecessor`.
    """
    config = load_config_yaml(path=config_path, config_cls=MetadataConfig)

    return replace_study(predecessor=predecessor, successor=successor, config=config)


def migrate_accession_store_from_path(*, config_path: Path) -> None:
    """Read the config from the specified path and convert its accession store from
    a flat list of accessions into the JSON format.
    """
    config = load_config_yaml(path=config_path, config_cls=MetadataConfig)
    AccessionStore(config=config).migrate_legacy_store()


def save_artifact_models(
    *, artifact_models: dict[str, MetadataModel], artifact_model_dir: Path
):
    """Save an artifact model."""
    for artifact_name, artifact_model in artifact_models.items():
        artifact_model_path = artifact_model_dir / f"{artifact_name}_model.yaml"
        artifact_model.write_yaml(path=artifact_model_path)


def save_artifact_infos(
    *, artifact_infos: list[ArtifactInfo], artifact_model_dir: Path
):
    """Save artifact infos."""
    artifact_infos_path = artifact_model_dir / "artifact_infos.json"
    artifact_infos_json = [
        json.loads(artifact_info.json()) for artifact_info in artifact_infos
    ]
    with open(artifact_infos_path, "w", encoding="utf8") as artifact_infos_file:
        json.dump(artifact_infos_json, artifact_infos_file, indent=2)

    simplified_artifact_infos = deepcopy(artifact_infos)
    for artifact_info in simplified_artifact_infos:
        for resource_class in artifact_info.resource_classes.values():
            resource_class.json_schema = {}
    simplified_artifact_infos_path = (
        artifact_model_dir / "simplified_artifact_infos.json"
    )
    simplified_artifact_infos_json = [
        json.loads(artifact_info.json()) for artifact_info in simplified_artifact_infos
    ]
    with open(
        simplified_artifact_infos_path, "w", encoding="utf8"
    ) as simplified_artifact_infos_file:
        json.dump(
            simplified_artifact_infos_json, simplified_artifact_infos_file, indent=2
        )


def get_artifact_infos(
    *,
    artifact_models: dict[str, MetadataModel],
) -> list[ArtifactInfo]:
    """Get artifact infos from artifact models."""
    return [
        load_artifact_info(
            name=artifact_name,
            description=artifact_name,
            model=artifact_model,
        )
        for artifact_name, artifact_model in artifact_models.items()
    ]


def generate_artifact_models(*, config: MetadataConfig) -> None:
    """Generate artifact models and artifact infos and save them to file."""
    if not config.artifact_model_dir.is_dir():
        raise RuntimeError(
            f"Artifact model path {config.artifact_model_dir} is not a directory."
        )

    workflow_handler = WorkflowHandler(
        workflow_definition=GHGA_ARCHIVE_WORKFLOW,
        workflow_config=config.workflow_config,
        original_model=config.metadata_model,
    )

    artifact_infos = get_artifact_infos(
        artifact_models=workflow_handler.artifact_models
    )

    save_artifact_models(
        artifact_models=workflow_handler.artifact_models,
        artifact_model_dir=config.artifact_model_dir,
    )
    save_artifact_infos(
        artifact_infos=artifact_infos, artifact_model_dir=config.artifact_model_dir
    )


def generate_artifact_models_from_path(*, config_path: Path) -> None:
    """Generate artifact models and artifact infos and save them to file."""
    config = load_config_yaml(path=config_path, config_cls=MetadataConfig)

    generate_artifact_models(config=config)


def transform_metadata(*, config: MetadataConfig) -> None:
    """Run transformation workflow on submitted metadata to produce artifacts."""
    asyncio.run(
        run_workflow_on_all_source_events(
            event_config=config,
            workflow_definition=GHGA_ARCHIVE_WORKFLOW,
            workflow_config=config.workflow_config,
            original_model=config.metadata_model,
        )
    )


def transform_metadata_from_path(*, config_path: Path) -> None:
    """Load config from path and run transformation workflow on submitted
    metadata to produce artifacts.
    """
    config = load_config_yaml(path=config_path, config_cls=MetadataConfig)

    transform_metadata(config=config)
