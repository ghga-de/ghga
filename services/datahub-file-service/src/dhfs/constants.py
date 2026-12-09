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

"""Constants to use for the DHFS"""

import crypt4gh.lib

__all__ = [
    "AUTH_TOKEN_VALID_SECONDS",
    "DOWNLOAD_URL_CACHE_TIME",
    "DOWNLOAD_URL_LIFESPAN",
    "ENCRYPTION_SECRET_LENGTH",
    "JWT_AUD",
    "JWT_ISS",
    "LEASE_RENEWAL_INTERVAL_SECONDS",
    "NONCE_LENGTH",
    "RUN_INTERVAL_JITTER",
    "SEGMENT_OVERHEAD",
    "SQUASHED_LOGGERS",
    "TAG_LENGTH",
    "UPLOAD_CHUNK_SIZE",
]

AUTH_TOKEN_VALID_SECONDS = 60
JWT_ISS = "GHGA"
JWT_AUD = "GHGA"
NONCE_LENGTH = 12

# Bytes encryption adds to every Crypt4GH segment (nonce + Poly1305 auth tag).
SEGMENT_OVERHEAD = crypt4gh.lib.CIPHER_DIFF
TAG_LENGTH = SEGMENT_OVERHEAD - NONCE_LENGTH
ENCRYPTION_SECRET_LENGTH = 32
DOWNLOAD_URL_LIFESPAN = 300  # five minutes
DOWNLOAD_URL_CACHE_TIME = DOWNLOAD_URL_LIFESPAN - 5
URL_CACHE_SIZE = 250
RUN_INTERVAL_JITTER = 0.1
LEASE_RENEWAL_INTERVAL_SECONDS = 4 * 60

# Number of bytes to read at once from a file part when streaming the httpx2.put request
# This does not change the overall amount of bytes sent
UPLOAD_CHUNK_SIZE = 1024**2
SQUASHED_LOGGERS = [
    "httpx2",
    "crypt4gh",
    "hexkit",
    "ghga_service_commons",
    "boto3",
    "botocore",
    "httpcore2",
    "urllib3",
]
