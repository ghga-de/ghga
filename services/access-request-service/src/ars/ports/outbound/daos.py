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

"""DAO interface for accessing the database."""

from ars.core import models
from hexkit.protocols.dao import (
    Dao,
    PreconditionFailedError,
    ResourceNotFoundError,
    race_condition_retries,
)
from hexkit.protocols.daopub import DaoPublisher

__all__ = [
    "AccessRequestDaoPort",
    "DatasetDaoPort",
    "PendingContactEmailCodeDaoPort",
    "PreconditionFailedError",
    "ResourceNotFoundError",
    "SentContactEmailCodeDaoPort",
    "VerifiedContactEmailDaoPort",
    "race_condition_retries",
]

# ports described by type aliases:
AccessRequestDaoPort = DaoPublisher[models.AccessRequest]
DatasetDaoPort = Dao[models.Dataset]
VerifiedContactEmailDaoPort = Dao[models.VerifiedContactEmail]
PendingContactEmailCodeDaoPort = Dao[models.PendingContactEmailCode]
SentContactEmailCodeDaoPort = Dao[models.SentContactEmailCode]
