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

"""Fixtures for the submission registry tests."""

import pytest

from metldata.accession_registry.accession_registry import AccessionRegistry
from metldata.accession_registry.accession_store import AccessionStore
from metldata.config import SubmissionConfig
from metldata.event_handling.event_handling import FileSystemEventPublisher
from metldata.submission_registry.event_publisher import SourceEventPublisher
from metldata.submission_registry.submission_registry import SubmissionRegistry
from metldata.submission_registry.submission_store import SubmissionStore
from tests.fixtures.event_handling import FileSystemEventFixture


@pytest.fixture(name="submission_store")
def submission_store_fixture(config_sub_fixture: SubmissionConfig) -> SubmissionStore:
    """The submission store in the directory of the test config."""
    return SubmissionStore(config=config_sub_fixture)


@pytest.fixture(name="accession_store")
def accession_store_fixture(config_sub_fixture: SubmissionConfig) -> AccessionStore:
    """The accession store in the file of the test config."""
    return AccessionStore(config=config_sub_fixture)


@pytest.fixture(name="submission_registry")
def submission_registry_fixture(
    config_sub_fixture: SubmissionConfig,
    submission_store: SubmissionStore,
    accession_store: AccessionStore,
    file_system_event_fixture: FileSystemEventFixture,
) -> SubmissionRegistry:
    """The submission registry on the store fixtures, so a test that requests both
    sees what the registry writes. Source events go to the file system event fixture.
    """
    provider = FileSystemEventPublisher(config=file_system_event_fixture.config)
    return SubmissionRegistry(
        config=config_sub_fixture,
        submission_store=submission_store,
        event_publisher=SourceEventPublisher(
            config=config_sub_fixture, provider=provider
        ),
        accession_registry=AccessionRegistry(
            config=config_sub_fixture, accession_store=accession_store
        ),
    )
