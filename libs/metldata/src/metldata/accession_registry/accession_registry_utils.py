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

"""Util functions for accession registry"""

import re
import secrets

from ghga_service_commons.utils.accessions import STUDY_PID_PATTERN
from metldata.accession_registry.accession_store import (
    DatasetRandomBlock,
    StudyRandomBlock,
    Year,
)

MAX_RANDOM_ATTEMPTS = 100


def is_study_pid(accession: str) -> bool:
    """Tell whether the accession is a study PID rather than a flat accession, which
    has no root and version, so no lineage to continue.
    """
    return re.fullmatch(STUDY_PID_PATTERN, accession) is not None


def split_study_pid(study_pid: str) -> tuple[Year, StudyRandomBlock]:
    """Return the year and the random block of a study PID 'PREFIX.YY.XXX.V'.

    The caller checks with `is_study_pid` first, since a flat accession has neither.
    """
    _, year, study_random_block, _ = study_pid.split(".")
    return year, study_random_block


def split_root_and_version(study_pid: str) -> tuple[str, int]:
    """Return the root 'PREFIX.YY.XXX' and the version of a study PID
    'PREFIX.YY.XXX.V'.

    The caller checks with `is_study_pid` first, since a flat accession has neither.
    """
    root, version = study_pid.rsplit(".", 1)
    return root, int(version)


def lineage_root(accession: str) -> str | None:
    """Return the root 'PREFIX.YY.XXX' that every version in the lineage of a study
    PID shares, or None for a flat accession, which has no lineage.
    """
    if not is_study_pid(accession):
        return None
    root, _ = split_root_and_version(accession)
    return root


def is_first_version(study_pid: str) -> bool:
    """Tell whether a study PID is the first version of its lineage, which has no
    earlier version.

    The caller checks with `is_study_pid` first, since a flat accession has none.
    """
    _, version = split_root_and_version(study_pid)
    return version == 1


def belongs_to_study(accession: str, study_pid: str) -> bool:
    """Tell whether an accession is composed under the given study PID, as the
    accession '{study_pid}.{alias}' of an entity or the PID '{study_pid}.DS.XXX' of
    a dataset.
    """
    return accession.startswith(f"{study_pid}.")


def dataset_random_block(dataset_pid: str) -> DatasetRandomBlock:
    """Return the random block of a dataset PID '{study_pid}.DS.XXX'."""
    return dataset_pid.rsplit(".", 1)[1]


def generate_random_block(alphabet: str, random_block_length: int) -> str:
    """Return a random block of a certain length from an alphabet, e.g., base 32"""
    return "".join(secrets.choice(alphabet) for _ in range(random_block_length))


def random_block_at(alphabet: str, random_block_length: int, index: int) -> str:
    """Return the random block at the given index of the space of all random
    blocks, reading the index as a number in an alphabet, e.g., base 32.
    """
    characters = []
    for _ in range(random_block_length):
        index, remainder = divmod(index, len(alphabet))
        characters.append(alphabet[remainder])

    return "".join(reversed(characters))


def find_unused_pid(
    alphabet: str,
    random_block_length: int,
    used_pids: set[str],
) -> str | None:
    """Find a random block not in `used_pids`.

    Starts at a random index of the space of all random blocks and walks it, wrapping
    around, holding one candidate at a time. Returns None if every block is used.
    """
    space_size = len(alphabet) ** random_block_length
    start = secrets.randbelow(space_size)

    for step in range(space_size):
        random_block = random_block_at(
            alphabet, random_block_length, (start + step) % space_size
        )
        if random_block not in used_pids:
            return random_block

    return None


def choose_unused_pid(
    alphabet: str,
    random_block_length: int,
    used_pids: set[str],
) -> str | None:
    """Choose a random block not in `used_pids`.

    Draws up to MAX_RANDOM_ATTEMPTS random candidates first, since a draw almost
    always hits an unused block. Once they all collide, `find_unused_pid` walks the
    space instead. Returns None if every block is used.
    """
    for _ in range(MAX_RANDOM_ATTEMPTS):
        random_block = generate_random_block(alphabet, random_block_length)
        if random_block not in used_pids:
            return random_block

    return find_unused_pid(
        alphabet=alphabet,
        random_block_length=random_block_length,
        used_pids=used_pids,
    )
