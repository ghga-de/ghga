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

"""Testing of the MongoDB testutils."""

import pytest
from pymongo import MongoClient
from pymongo.errors import OperationFailure

from hexkit.providers.mongodb.testutils import (
    MongoDbContainerFixture,
    mongodb_container_fixture,  # noqa: F401
)


def test_container_starts_mongod_once(mongodb_container: MongoDbContainerFixture):
    """The container starts one mongod, which serves the configured DSN.

    A second start means the image ran its init phase, whose temporary mongod can
    still hold the port when the real one binds it.
    """
    dsn = str(mongodb_container.mongodb_config.mongo_dsn.get_secret_value())
    client: MongoClient[dict] = MongoClient(dsn, serverSelectionTimeoutMS=10000)
    with client:
        assert client.admin.command("ping")["ok"] == 1

    # Read after the ping: the temporary mongod is not reachable from the host
    logs = mongodb_container.get_wrapped_container().logs().decode()
    assert logs.count('"MongoDB starting"') == 1

