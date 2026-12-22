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

SERVICE_NAME = "ucs"
TRACER = trace.get_tracer_provider().get_tracer(SERVICE_NAME)
FILE_UPLOAD_BOXES_COLLECTION = "fileUploadBoxes"
FILE_UPLOADS_COLLECTION = "fileUploads"
# FileUpload states that count toward a box's file_count and size (i.e. files that
#  have finished uploading and have not been cancelled or failed). Files that failed
#  interrogation still count because their data remains in the inbox bucket.
COUNTED_UPLOAD_STATES = (
    "inbox",
    "interrogated",
    "failed_interrogation",
    "awaiting_archival",
    "archived",
)
MIN_PART_SIZE = 5 * 1024**2
MAX_PART_SIZE = 5 * 1024**3
MAX_PART_COUNT = 10000
UPLOAD_ACTIVITY_COLLECTION = "uploadActivities"
BOX_STATS_QUEUE_COLLECTION = "boxStatsQueue"
BOX_STATS_CLAIM_SECONDS = 30
BOX_STATS_POLL_SECONDS = 1
# How long a worker lets pending stat changes accumulate before refreshing
BOX_STATS_WAIT_SECONDS = 0.25
BOX_STATS_RETRY_SECONDS = 1
