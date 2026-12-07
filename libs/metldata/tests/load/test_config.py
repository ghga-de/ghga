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

"""Test the config of the loader API."""

import json

import pytest
from pydantic import ValidationError

from tests.fixtures.load.config import get_config
from tests.fixtures.load.joint import ARTIFACT_INFOS_PATH

ARTIFACT_INFOS = json.loads(ARTIFACT_INFOS_PATH.read_text())

# The settings the loader needs besides its artifacts, with placeholder values:
OTHER_REQUIRED_SETTINGS = {
    "service_name": "metldata",
    "kafka_servers": ["kafka:9092"],
    "service_instance_id": "1",
    "mongo_dsn": "mongodb://mongodb:27017",
    "db_name": "metadata-artifacts",
    "loader_token_hashes": [],
}


def test_known_governance_artifact_name_accepted():
    """Test that the config loads if `governance_artifact_name` names one of the
    configured artifact infos.
    """
    # Load a config with the default name, which the artifact infos hold:
    config = get_config([OTHER_REQUIRED_SETTINGS, {"artifact_infos": ARTIFACT_INFOS}])

    # The default name is kept:
    assert config.governance_artifact_name == "added_accessions"


@pytest.mark.parametrize(
    "governance_settings",
    [
        {
            "governance_artifact_name": "added_accesions",
            "artifact_infos": ARTIFACT_INFOS,
        },
        {"governance_artifact_name": "added_accessions", "artifact_infos": []},
    ],
    ids=["misspelled_name", "no_artifact_infos"],
)
def test_unknown_governance_artifact_name_rejected(
    governance_settings: dict[str, object],
):
    """Test that the config is rejected if `governance_artifact_name` names none of
    the configured artifact infos.
    """
    # Loading the config fails before any database work:
    with pytest.raises(ValidationError, match="names none of the configured"):
        get_config([OTHER_REQUIRED_SETTINGS, governance_settings])
