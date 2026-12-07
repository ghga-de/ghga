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

"""Tests for reading the metric values from MongoDB"""

import pytest

from fis.adapters.outbound.metrics import interrogated_file_counter
from tests_fis.fixtures.joint import JointFixture
from tests_fis.fixtures.utils import create_file_under_interrogation

pytestmark = pytest.mark.asyncio()


async def test_count_interrogated_files(joint_fixture: JointFixture):
    """Every file that passed interrogation and may not be removed yet is counted
    once, per storage alias.
    """
    files = [
        ("HD01", "interrogated", True, False),
        ("HD01", "interrogated", True, False),
        ("B01", "interrogated", True, False),
        ("HD01", "inbox", False, False),
        ("HD01", "failed_interrogation", True, True),
        ("HD01", "archived", True, True),
    ]
    for storage_alias, state, interrogated, can_remove in files:
        file = create_file_under_interrogation(storage_alias)
        file.state = state
        file.interrogated = interrogated
        file.can_remove = can_remove
        await joint_fixture.file_dao.insert(file)

    async with interrogated_file_counter(config=joint_fixture.config) as count:
        readings = await count()
    counted = {
        reading.attributes["ghga.storage_alias"]: reading.value for reading in readings
    }
    assert counted == {"HD01": 2, "B01": 1}


async def test_count_interrogated_files_empty(joint_fixture: JointFixture):
    """Without files in the interrogation bucket there are no readings."""
    async with interrogated_file_counter(config=joint_fixture.config) as count:
        assert await count() == []
