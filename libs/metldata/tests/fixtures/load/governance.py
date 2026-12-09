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

"""Governance artifact info and artifact for the loader's governance tests."""

import json

from metldata.artifacts_rest.artifact_info import load_artifact_info
from metldata.load.models import ArtifactJson
from metldata.model_utils.essentials import MetadataModel
from tests.fixtures.load.joint import (
    ADDED_ACCESSIONS_MODEL_PATH,
    ADDED_ACCESSIONS_PATH,
)

GOVERNANCE_ARTIFACT_NAME = "added_accessions"

ARTIFACT_INFO = load_artifact_info(
    name=GOVERNANCE_ARTIFACT_NAME,
    description=GOVERNANCE_ARTIFACT_NAME,
    model=MetadataModel.init_from_path(ADDED_ACCESSIONS_MODEL_PATH),
)


def load_artifact() -> ArtifactJson:
    """Load the added_accessions artifact as the loader receives it."""
    content = json.loads(ADDED_ACCESSIONS_PATH.read_text())["payload"]["content"]
    return ArtifactJson(
        artifact_name=GOVERNANCE_ARTIFACT_NAME,
        study_accession=content["studies"][0]["accession"],
        content=content,
    )
