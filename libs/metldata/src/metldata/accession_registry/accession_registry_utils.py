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
from collections.abc import Callable

from ghga_service_commons.utils.accessions import STUDY_PID_PATTERN

MAX_RANDOM_ATTEMPTS = 100


def is_study_pid(accession: str) -> bool:
    """Tell whether the accession is a study PID rather than a flat accession, which
    has no root and version, so no lineage to continue.
    """
    return re.fullmatch(STUDY_PID_PATTERN, accession) is not None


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
    compose: Callable[[str], str],
    used_pids: set[str],
) -> str | None:
    """Find a PID not in `used_pids`, composing candidates from random blocks.

    Starts at a random index of the space of all random blocks and walks it, wrapping
    around, holding one candidate at a time. Returns None if every PID is used.
    """
    space_size = len(alphabet) ** random_block_length
    start = secrets.randbelow(space_size)

    for step in range(space_size):
        random_block = random_block_at(
            alphabet, random_block_length, (start + step) % space_size
        )
        pid = compose(random_block)
        if pid not in used_pids:
            return pid

    return None


def choose_unused_pid(
    alphabet: str,
    random_block_length: int,
    compose: Callable[[str], str],
    used_pids: set[str],
) -> str | None:
    """Choose a PID not in `used_pids`, composing candidates from random blocks.

    Draws up to MAX_RANDOM_ATTEMPTS random candidates first, since a draw almost
    always hits an unused PID. Once they all collide, `find_unused_pid` walks the
    space instead. Returns None if every PID is used.
    """
    for _ in range(MAX_RANDOM_ATTEMPTS):
        pid = compose(generate_random_block(alphabet, random_block_length))
        if pid not in used_pids:
            return pid

    return find_unused_pid(
        alphabet=alphabet,
        random_block_length=random_block_length,
        compose=compose,
        used_pids=used_pids,
    )
