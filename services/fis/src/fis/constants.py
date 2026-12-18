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
"""Service specific constants."""

from opentelemetry import trace

SERVICE_NAME = "fis"
TRACER = trace.get_tracer_provider().get_tracer(SERVICE_NAME)
AUTH_CHECK_CLAIMS = ["iss", "aud", "iat", "exp", "sub"]
GHGA = "GHGA"
DHFS_USER_AGENT_PREFIX = "GHGA DataHubFileService"
OLD_DHFS_USER_AGENT_PREFIX = "DataHubFileService"
FILES_COLLECTION = "files"
OBJECT_LEDGER_COLLECTION = "objectLedger"
UPLOAD_BOX_PRIORITY_COLLECTION = "uploadBoxPriority"
BOX_PRIORITY_EVENT_KEY = "global"
MAX_FILES_PER_REQUEST = 5
# Object IDs per ledger query when checking which objects are removable
REMOVABILITY_BATCH_SIZE = 1000
CLAIM_CANDIDATE_COUNT = 5
