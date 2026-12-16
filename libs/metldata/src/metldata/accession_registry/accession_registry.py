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

"""Handling of the accession handler."""

from ghga_service_commons.utils.accessions import (
    BASE32_ALPHABET,
    DATASET_PID_PREFIX,
    RANDOM_BLOCK_LENGTH,
    STUDY_PID_PREFIX,
)
from ghga_service_commons.utils.utc_dates import now_as_utc
from metldata.accession_registry.accession_registry_utils import (
    choose_unused_pid,
    is_study_pid,
    split_study_pid,
)
from metldata.accession_registry.accession_store import (
    AccessionStore,
    DatasetRandomBlock,
)
from metldata.model_utils.config import ModelClassesConfig


class AccessionRegistry:
    """Generates the accessions of new resources, registering study PIDs in the
    accession store.
    """

    class AccessionGenerationError(RuntimeError):
        """Raised when a the generation of a new accession failed."""

    def __init__(self, *, config: ModelClassesConfig, accession_store: AccessionStore):
        """Initialize with the study and dataset classes and the accession store."""
        self._config = config
        self._accession_store = accession_store

    def _compose_study_pid_root(self, *, year: str, random_block: str) -> str:
        """Compose the study PID root 'PREFIX.YY.XXX'."""
        return f"{STUDY_PID_PREFIX}.{year}.{random_block}"

    def _compose_dataset_pid(self, *, study_pid: str, random_block: str) -> str:
        """Compose the dataset PID '{study_pid}.DS.XXX'."""
        return f"{study_pid}.{DATASET_PID_PREFIX}.{random_block}"

    def _compose_study_pid(self, *, root: str, version: int) -> str:
        """Compose the study PID '{root}.V'."""
        return f"{root}.{version}"

    def _next_version_pid(self, study_pid: str) -> str:
        """Return the next version of the given study PID, on the same root.

        Nothing is registered: the root's random block already is, under the year
        it was minted in, which the root keeps.

        Raises:
            AccessionGenerationError: If the given PID is not a study PID, such as a
                flat accession, which has no root to continue.
        """
        if not is_study_pid(study_pid):
            raise self.AccessionGenerationError(
                f"'{study_pid}' is not a study PID, so its lineage cannot be continued."
            )

        root, version = study_pid.rsplit(".", 1)
        return self._compose_study_pid(root=root, version=int(version) + 1)

    def generate_study_accession(
        self, *, predecessor_to_continue: str | None = None
    ) -> str:
        """Generate the PID of a study.

        Without `predecessor_to_continue`, a new lineage 'PREFIX.YY.XXX.1' is minted.
        Its random block 'XXX' is registered under its year, since it must be unique
        within its year across all versions. With it, that predecessor's lineage is
        continued instead: its root with the version raised by one.

        Raises:
            AccessionGenerationError: If every study PID root of the year is taken, or
                `predecessor_to_continue` is not a study PID.
        """
        if predecessor_to_continue is not None:
            return self._next_version_pid(predecessor_to_continue)

        # fixed once, so a call crossing midnight on New Year's Eve stays in one year
        year = now_as_utc().strftime("%y")

        random_block = choose_unused_pid(
            alphabet=BASE32_ALPHABET,
            random_block_length=RANDOM_BLOCK_LENGTH,
            used_pids=self._accession_store.get_random_blocks(year=year),
        )
        if random_block is None:
            raise self.AccessionGenerationError(
                f"All study PIDs of the year '{year}' are in use."
            )

        self._accession_store.save(year=year, random_block=random_block)
        root = self._compose_study_pid_root(year=year, random_block=random_block)

        return self._compose_study_pid(root=root, version=1)

    def generate_dataset_accession(
        self, *, study_pid: str, reused_random_block: DatasetRandomBlock | None = None
    ) -> str:
        """Generate the PID '{study_pid}.DS.XXX' of a dataset.

        With `reused_random_block`, the PID is built from that block, which a dataset
        of an earlier version in the lineage holds already, so nothing is drawn or
        registered. Otherwise the random block 'XXX' must be unique in the lineage,
        across all versions of the study, so it is drawn against the dataset random
        blocks the store holds under the study's random block, and registered there.

        Raises:
            AccessionGenerationError: If `study_pid` is not a study PID, or every
                dataset PID of the lineage is taken.
        """
        if not is_study_pid(study_pid):
            raise self.AccessionGenerationError(
                f"'{study_pid}' is not a study PID, so no dataset PID can be minted"
                + " under it."
            )

        if reused_random_block is not None:
            return self._compose_dataset_pid(
                study_pid=study_pid, random_block=reused_random_block
            )

        year, study_random_block = split_study_pid(study_pid)

        random_block = choose_unused_pid(
            alphabet=BASE32_ALPHABET,
            random_block_length=RANDOM_BLOCK_LENGTH,
            used_pids=self._accession_store.get_dataset_random_blocks(
                year=year, study_random_block=study_random_block
            ),
        )
        if random_block is None:
            raise self.AccessionGenerationError(
                f"All dataset PIDs of the lineage of '{study_pid}' are in use."
            )

        self._accession_store.save_dataset_random_block(
            year=year,
            study_random_block=study_random_block,
            dataset_random_block=random_block,
        )

        return self._compose_dataset_pid(study_pid=study_pid, random_block=random_block)

    def is_study_class(self, class_name: str) -> bool:
        """Tell whether the given class is the one whose entity takes the study PID."""
        return class_name == self._config.study_class_name

    def is_dataset_class(self, class_name: str) -> bool:
        """Tell whether the given class is the one whose entities take dataset PIDs."""
        return class_name == self._config.dataset_class_name

    def stores_accession(self, class_name: str) -> bool:
        """Tell whether the accessions of the given class are kept in the accession
        map, which holds only the study and dataset PIDs.
        """
        return self.is_study_class(class_name) or self.is_dataset_class(class_name)

    def generate_accession(
        self,
        *,
        class_name: str,
        alias: str,
        study_pid: str,
        reused_random_block: DatasetRandomBlock | None = None,
    ) -> str:
        """Get the accession of a resource of the given class within a study.

        The study entity takes the study PID, and datasets get a PID unique in the
        lineage, or one built from `reused_random_block` if given. Every other
        resource is accessioned from the study PID and its alias by the
        `add_accessions` transformation, so it gets none here.

        Raises:
            AccessionGenerationError: If the class is neither the study nor the
                dataset class, or every dataset PID of the lineage is taken.
        """
        if self.is_study_class(class_name):
            return study_pid

        if self.is_dataset_class(class_name):
            return self.generate_dataset_accession(
                study_pid=study_pid, reused_random_block=reused_random_block
            )

        raise self.AccessionGenerationError(
            f"The class '{class_name}' is neither the study nor the dataset class, so"
            + f" its resource '{alias}' gets no accession from the registry."
        )
