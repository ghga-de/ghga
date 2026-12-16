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

"""Logic for handling identifiers and accessions."""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import uuid4

from pydantic import Json

from metldata.accession_registry import AccessionRegistry
from metldata.accession_registry.accession_store import DatasetRandomBlock
from metldata.custom_types import SubmissionContent
from metldata.metadata_utils import lookup_self_id
from metldata.model_utils.anchors import (
    AnchorPoint,
    invert_anchor_points_by_target,
    lookup_anchor_point,
    lookup_class_by_anchor_point,
)
from metldata.submission_registry.models import AccessionMap


class MissingStudyError(ValueError):
    """Raised when the submission content holds no study, so there is no study PID
    to derive the other accessions from.
    """


@dataclass(frozen=True)
class SubmissionParams:
    """The parameters shared by the steps that accession one submission."""

    accession_registry: AccessionRegistry
    target_by_anchor_point: dict[str, str]
    accession_map: AccessionMap


def generate_submission_id() -> str:
    """Generate a new submission ID."""
    return str(uuid4())


def lookup_accession(
    *,
    anchor: str,
    alias: str,
    accession_map: AccessionMap,
) -> str | None:
    """Lookup the accession for a resource with the provided user-defined alias of
    the class with the provided anchor. If no accession exists, None is returned.
    """
    return accession_map.get(anchor, {}).get(alias, None)


def get_accession(
    *,
    anchor: str,
    alias: str,
    params: SubmissionParams,
    study_pid: str,
    reused_random_block: DatasetRandomBlock | None = None,
) -> str:
    """Get the accession of the resource with the given alias, in the class under
    the given anchor.

    The accession in the existing map is kept. An alias without one gets an
    accession from the accession registry, built from `reused_random_block` if the
    resource is a dataset that reuses a block of its lineage.

    Raises:
        AccessionGenerationError: If the accession registry finds no unused accession.
    """
    accession = lookup_accession(
        anchor=anchor, alias=alias, accession_map=params.accession_map
    )
    if accession:
        return accession

    class_name = lookup_class_by_anchor_point(
        root_slot=anchor, target_by_anchor_point=params.target_by_anchor_point
    )
    return params.accession_registry.generate_accession(
        class_name=class_name,
        alias=alias,
        study_pid=study_pid,
        reused_random_block=reused_random_block,
    )


def get_aliases_for_resources(
    *,
    resources: list[Json],
    root_slot: str,
    anchor_points_by_target: dict[str, AnchorPoint],
    target_by_anchor_point: dict[str, str],
) -> Iterable[str]:
    """Get the aliases for the provided resources."""
    class_name = lookup_class_by_anchor_point(
        root_slot=root_slot, target_by_anchor_point=target_by_anchor_point
    )
    anchor_point = lookup_anchor_point(
        class_name=class_name, anchor_points_by_target=anchor_points_by_target
    )

    for resource in resources:
        yield lookup_self_id(
            resource=resource, identifier_slot=anchor_point.identifier_slot
        )


def lookup_study_pid(*, anchor: str, accession_map: AccessionMap) -> str | None:
    """Lookup the study PID held in the accession map under the provided study
    anchor. If none is held, None is returned.
    """
    # only the first PID, since a submission holds exactly one study; not looked up
    # by alias, since a new alias does not make it a new study
    return next(iter(accession_map.get(anchor, {}).values()), None)


def get_study_pid(
    *,
    content: SubmissionContent,
    params: SubmissionParams,
    predecessor_to_continue: str | None = None,
) -> str:
    """Get the PID of the study in the provided content.

    A submission is assumed to hold exactly one study. The PID found under the study
    in the provided accession map is kept, whatever its alias, so re-upserting a
    submission never changes it. Otherwise one is requested from the accession
    registry: the next version of `predecessor_to_continue` if given, else a new
    lineage.

    Raises:
        MissingStudyError: If the content holds no study.
        AccessionGenerationError: If no study PID can be generated.
    """
    for anchor, resources in content.items():
        class_name = lookup_class_by_anchor_point(
            root_slot=anchor, target_by_anchor_point=params.target_by_anchor_point
        )
        if not params.accession_registry.is_study_class(class_name) or not resources:
            continue

        return lookup_study_pid(
            anchor=anchor, accession_map=params.accession_map
        ) or params.accession_registry.generate_study_accession(
            predecessor_to_continue=predecessor_to_continue
        )

    raise MissingStudyError("The submission content holds no study.")


def settle_study_pid(
    *,
    content: SubmissionContent,
    existing_accession_map: AccessionMap,
    accession_registry: AccessionRegistry,
    anchor_points_by_target: dict[str, AnchorPoint],
    predecessor_to_continue: str | None = None,
) -> str:
    """Get the PID of the study in the provided content before any other accession,
    as `get_study_pid` does: the PID the existing map holds, else the next version of
    `predecessor_to_continue` if given, else a new root.

    Raises:
        MissingStudyError: If the content holds no study.
        AccessionGenerationError: If no study PID can be generated.
    """
    return get_study_pid(
        content=content,
        params=SubmissionParams(
            accession_registry=accession_registry,
            target_by_anchor_point=invert_anchor_points_by_target(
                anchor_points_by_target=anchor_points_by_target
            ),
            accession_map=existing_accession_map,
        ),
        predecessor_to_continue=predecessor_to_continue,
    )


def get_pid_anchors(
    *,
    accession_registry: AccessionRegistry,
    anchor_points_by_target: dict[str, AnchorPoint],
) -> set[str]:
    """Get the anchors of the classes whose accessions the accession registry keeps
    in the accession map.
    """
    return {
        anchor_point.root_slot
        for class_name, anchor_point in anchor_points_by_target.items()
        if accession_registry.stores_accession(class_name)
    }


def generate_accession_map(  # noqa: PLR0913
    *,
    content: SubmissionContent,
    existing_accession_map: AccessionMap | None = None,
    accession_registry: AccessionRegistry,
    anchor_points_by_target: dict[str, AnchorPoint],
    predecessor_to_continue: str | None = None,
    reused_dataset_blocks: dict[str, DatasetRandomBlock] | None = None,
) -> AccessionMap:
    """Generate an accession map for the provided content, holding the study PID
    and the dataset PIDs only. Every other accession is composed from the study PID
    and its alias by the `add_accessions` transformation.

    If an existing accession map is provided, an updated version is returned. Thereby,
    new accessions are added for new content resources. Existing accessions are kept if
    the corresponding content resource still exists, otherwise they are removed.

    The study PID is settled first, since every other accession derives from it. A
    new one continues the lineage of `predecessor_to_continue` if given.

    `reused_dataset_blocks` maps the alias of a dataset to the random block it
    reuses from its lineage; such a dataset gets a PID built from that block.

    Raises:
        MissingStudyError: If the content holds no study.
        AccessionGenerationError: If the accession registry finds no unused accession.
    """
    if existing_accession_map is None:
        existing_accession_map = {}

    params = SubmissionParams(
        accession_registry=accession_registry,
        target_by_anchor_point=invert_anchor_points_by_target(
            anchor_points_by_target=anchor_points_by_target
        ),
        accession_map=existing_accession_map,
    )

    study_pid = get_study_pid(
        content=content,
        params=params,
        predecessor_to_continue=predecessor_to_continue,
    )

    # the anchors of the study and dataset classes, such as 'studies' and 'datasets',
    # since the map holds the accessions of these two classes only
    pid_anchors = get_pid_anchors(
        accession_registry=accession_registry,
        anchor_points_by_target=anchor_points_by_target,
    )

    accession_map = {
        anchor: {
            alias: get_accession(
                anchor=anchor,
                alias=alias,
                params=params,
                study_pid=study_pid,
                reused_random_block=(reused_dataset_blocks or {}).get(alias),
            )
            for alias in get_aliases_for_resources(
                resources=resources,
                root_slot=anchor,
                anchor_points_by_target=anchor_points_by_target,
                target_by_anchor_point=params.target_by_anchor_point,
            )
        }
        for anchor, resources in content.items()
        if anchor in pid_anchors
    }
    return accession_map
