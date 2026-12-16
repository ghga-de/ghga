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

"""Mint accessions in the flat scheme 'prefix + digits' that predates study PIDs, for
amending a submission accessioned under it and for submitting one whose study was
promised a flat accession.

Only the kit uses them, so this module lives here: metldata keeps the flat accessions
in the store's `legacy` list but does not mint them.
"""

from collections import Counter
from string import digits

from metldata.accession_registry.accession_registry import AccessionRegistry
from metldata.accession_registry.accession_registry_utils import (
    MAX_RANDOM_ATTEMPTS,
    generate_random_block,
)
from metldata.accession_registry.accession_store import (
    AccessionStore,
    DatasetRandomBlock,
)
from metldata.custom_types import Json
from metldata.metadata_utils import lookup_self_id
from metldata.model_utils.anchors import AnchorPoint
from metldata.model_utils.config import ModelClassesConfig
from metldata.model_utils.metadata_validator import raise_on_errors

# the prefix per class and the suffix length the flat scheme minted with
LEGACY_PREFIXES = {
    "Study": "GHGAS",
    "ExperimentMethod": "GHGAQ",
    "Experiment": "GHGAX",
    "ResearchDataFile": "GHGAF",
    "ProcessDataFile": "GHGAF",
    "ExperimentMethodSupportingFile": "GHGAF",
    "AnalysisMethodSupportingFile": "GHGAF",
    "IndividualSupportingFile": "GHGAF",
    "DataAccessPolicy": "GHGAP",
    "DataAccessCommittee": "GHGAC",
    "AnalysisMethod": "GHGAZ",
    "Publication": "GHGAU",
    "Analysis": "GHGAR",
    "Individual": "GHGAI",
    "Sample": "GHGAN",
    "Dataset": "GHGAD",
}
LEGACY_SUFFIX_LENGTH = 14


def check_alias_uniqueness_per_class(
    *, content: Json, anchor_points_by_target: dict[str, AnchorPoint]
) -> None:
    """Check that no two entities of one class share an alias, since they would
    share one accession.

    Raises:
        MetadataValidationError: naming each alias repeated within its class.
    """
    raise_on_errors(
        (
            f"the alias is used by {count} entities of the class"
            + f" '{anchor_point.target_class}', but must be unique within its class",
            "alias",
            alias,
        )
        for anchor_point in anchor_points_by_target.values()
        for alias, count in Counter(
            lookup_self_id(
                resource=resource, identifier_slot=anchor_point.identifier_slot
            )
            for resource in content.get(anchor_point.root_slot, [])
        ).items()
        if count > 1
    )


class LegacyAccessionStore(AccessionStore):
    """Accession store that also registers flat accessions."""

    class LegacyAccessionAlreadyExistsError(RuntimeError):
        """Raised when a flat accession already exists."""

        def __init__(self, *, accession: str):
            super().__init__(f"The accession '{accession}' already exists.")

    def has_legacy(self, *, accession: str) -> bool:
        """Tell whether the flat accession is registered."""
        return accession in self._load().legacy

    def save_legacy(self, *, accession: str) -> None:
        """Save a new flat accession.

        Raises:
            LegacyAccessionAlreadyExistsError: If the accession already exists.
        """
        content = self._load()
        if accession in content.legacy:
            raise self.LegacyAccessionAlreadyExistsError(accession=accession)

        content.legacy.append(accession)
        self._dump(content)


class LegacyAccessionRegistry(AccessionRegistry):
    """Accession registry minting flat accessions instead of study-PID ones."""

    def __init__(
        self, *, config: ModelClassesConfig, accession_store: LegacyAccessionStore
    ):
        """Initialize with the study and dataset classes and the accession store,
        which also takes flat accessions.
        """
        super().__init__(config=config, accession_store=accession_store)
        self._legacy_store = accession_store

    def stores_accession(self, class_name: str) -> bool:
        """Tell that the accessions of every class are kept in the accession map,
        since flat accessions cannot be derived from the study accession.
        """
        return True

    def generate_accession(
        self,
        *,
        class_name: str,
        alias: str,
        study_pid: str,
        reused_random_block: DatasetRandomBlock | None = None,
    ) -> str:
        """Get the flat accession of a resource of the given class.

        The study keeps its accession, which `generate_accession_map` passes as
        `study_pid`. Every other resource gets a new one, registered in the store.
        `reused_random_block` is ignored, since a flat accession has no random block.

        Raises:
            AccessionGenerationError: If the class has no flat prefix, or no unused
                accession was drawn.
        """
        if self.is_study_class(class_name):
            return study_pid

        prefix = LEGACY_PREFIXES.get(class_name)
        if prefix is None:
            raise self.AccessionGenerationError(
                f"The class '{class_name}' has no flat accession prefix, so a new"
                + f" '{class_name}' cannot be accessioned in a flat-accessioned"
                + " submission."
            )

        for _ in range(MAX_RANDOM_ATTEMPTS):
            accession = prefix + generate_random_block(digits, LEGACY_SUFFIX_LENGTH)
            try:
                self._legacy_store.save_legacy(accession=accession)
            except LegacyAccessionStore.LegacyAccessionAlreadyExistsError:
                continue

            return accession

        raise self.AccessionGenerationError(
            f"No unused accession with the prefix '{prefix}' was drawn in"
            + f" {MAX_RANDOM_ATTEMPTS} attempts."
        )


def check_flat_prefixes(
    *,
    content: Json,
    anchor_points_by_target: dict[str, AnchorPoint],
    study_class_name: str,
) -> None:
    """Check that every class with resources in the content, the study aside, has a
    flat prefix, so that such a class is refused before anything is minted.

    Raises:
        AccessionGenerationError: naming every class without a flat prefix.
    """
    missing = sorted(
        class_name
        for class_name, anchor_point in anchor_points_by_target.items()
        if class_name != study_class_name
        and class_name not in LEGACY_PREFIXES
        and content.get(anchor_point.root_slot)
    )
    if missing:
        raise LegacyAccessionRegistry.AccessionGenerationError(
            f"The classes {missing} have no flat accession prefix, so they cannot be"
            + " accessioned in a flat-accessioned submission."
        )
