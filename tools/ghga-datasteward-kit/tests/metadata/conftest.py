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

"""Fixtures shared by the tests of the metadata commands"""

import pytest

# The test modules import the helpers of this module, which is not a test module
# itself, so it is registered to get rich assertion introspection. That only works
# before the module is first imported.
pytest.register_assert_rewrite("tests.fixtures.metadata_cli")

import os
import shutil
from collections.abc import Generator
from functools import partial
from pathlib import Path

from ghga_datasteward_kit.amendment import amendment, legacy_accessioning
from tests.fixtures.metadata import ORIGINAL_MODEL_PATH
from tests.fixtures.metadata_cli import TEST_LEGACY_PREFIXES


def workdir_factory(original_model_path: Path):
    """Prepare a work directory for the provided model."""

    @pytest.fixture
    def workdir(tmp_path: Path) -> Generator[Path]:
        """Prepare a work directory for"""
        tmp_path.joinpath("event_store").mkdir()
        tmp_path.joinpath("submission_store").mkdir()
        tmp_path.joinpath("accession_store").touch()
        tmp_path.joinpath("artifact_model").touch()
        shutil.copyfile(original_model_path, tmp_path / "original_model.yaml")
        cwd = os.getcwd()
        os.chdir(tmp_path)
        yield tmp_path
        os.chdir(cwd)

    return workdir


example_workdir = workdir_factory(ORIGINAL_MODEL_PATH)


# the file classes of the test model, in place of the GHGA model's
TEST_FILE_CLASS_NAMES = ("SampleFile", "ExperimentFile")


@pytest.fixture
def legacy_amendment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let an amendment run on the test model: mint legacy accessions with prefixes for
    its classes, and compare its file classes.
    """
    monkeypatch.setattr(legacy_accessioning, "LEGACY_PREFIXES", TEST_LEGACY_PREFIXES)
    monkeypatch.setattr(
        amendment,
        "find_accession_changes",
        partial(amendment.find_accession_changes, class_names=TEST_FILE_CLASS_NAMES),
    )
