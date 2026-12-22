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

"""Metadata paths for tests"""

from tests.fixtures.utils import BASE_DIR

METADATA_CONFIG_PATH = BASE_DIR / "metadata_config.yaml"
ORIGINAL_METADATA_PATH = BASE_DIR / "original_metadata.yaml"
AMENDED_METADATA_PATH = BASE_DIR / "original_metadata_amended.yaml"
DROPPED_METADATA_PATH = BASE_DIR / "original_metadata_dropped.yaml"
ORIGINAL_MODEL_PATH = BASE_DIR / "original_model.yaml"

# a completed submission of the original metadata with legacy accessions for every
# alias, as stored before study PIDs; its content must match ORIGINAL_METADATA_PATH
LEGACY_SUBMISSION_PATH = BASE_DIR / "legacy_submission.json"
LEGACY_SUBMISSION_ID = "5b1e0a63-3c4e-4f0a-9d6b-2f8e7c1a9d40"

ARCHIVE_METADATA_CONFIG_PATH = BASE_DIR / "archive_metadata_config.yaml"
ARCHIVE_ORIGINAL_METADATA_PATH = BASE_DIR / "archive_original_metadata.yaml"
ARCHIVE_ORIGINAL_MODEL_PATH = BASE_DIR / "archive_original_model.yaml"
