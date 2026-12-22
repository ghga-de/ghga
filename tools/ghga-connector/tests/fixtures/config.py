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

"""Config utilies."""

import base64

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghga_connector.config import Config
from ghga_connector.constants import DEFAULT_PART_SIZE

# The WKVS mock signs its responses with this key, and the test config trusts it
TEST_WKVS_SIGNING_KEY = Ed25519PrivateKey.generate()
TEST_WKVS_PUBLIC_KEY = base64.b64encode(
    TEST_WKVS_SIGNING_KEY.public_key().public_bytes_raw()
).decode()

DEFAULT_TEST_CONFIG = Config(
    client_num_retries=0,
    max_wait_time=2,
    part_size=DEFAULT_PART_SIZE,
    wkvs_api_url="https://127.0.0.1",
    wkvs_public_key=TEST_WKVS_PUBLIC_KEY,
)


def get_test_config(**kwargs):
    """Get test config params with the defaults being overwritten by the parameter
    passed as kwargs.
    """
    return DEFAULT_TEST_CONFIG.model_copy(update=kwargs)
