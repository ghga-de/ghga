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

"""Test the helpers that parse study and dataset PIDs."""

import pytest

from metldata.accession_registry.accession_registry_utils import (
    belongs_to_study,
    is_first_version,
    lineage_root,
)


@pytest.mark.parametrize(
    "accession, root",
    [
        ("GHGA.26.K7Q.1", "GHGA.26.K7Q"),
        ("GHGA.26.K7Q.12", "GHGA.26.K7Q"),
        ("GHGAS00000000000001", None),
    ],
)
def test_lineage_root(accession: str, root: str | None):
    """A study PID's lineage root drops its version; a flat accession has none."""
    assert lineage_root(accession) == root


@pytest.mark.parametrize(
    "study_pid, first", [("GHGA.26.K7Q.1", True), ("GHGA.26.K7Q.2", False)]
)
def test_is_first_version(study_pid: str, first: bool):
    """Only version 1 is the first version of its lineage."""
    assert is_first_version(study_pid) is first


@pytest.mark.parametrize(
    "accession, belongs",
    [
        ("GHGA.26.K7Q.1.file_a", True),
        ("GHGA.26.K7Q.1.DS.M4X", True),
        ("GHGA.26.K7Q.2.file_a", False),
        ("GHGA.26.K7Q.10.file_a", False),
    ],
)
def test_belongs_to_study(accession: str, belongs: bool):
    """An accession belongs to the study it is composed under, not to another
    version, nor to a study whose PID only starts with the same characters.
    """
    assert belongs_to_study(accession, "GHGA.26.K7Q.1") is belongs
