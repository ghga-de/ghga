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
"""DAO translators for accessing the database."""

from fis.constants import (
    FILES_COLLECTION,
    OBJECT_LEDGER_COLLECTION,
    UPLOAD_BOX_PRIORITY_COLLECTION,
)
from fis.core.models import (
    FileUnderInterrogation,
    InterrogationReport,
    ObjectLedgerRecord,
    UploadBoxPriority,
)
from fis.ports.outbound.dao import (
    FileDao,
    InterrogationReportDao,
    ObjectLedgerDao,
    UploadBoxPriorityDao,
)
from hexkit.protocols.dao import DaoFactoryProtocol
from hexkit.providers.mongodb import MongoDbIndex


async def get_file_dao(*, dao_factory: DaoFactoryProtocol) -> FileDao:
    """Setup the DAOs using the specified provider of the DaoFactoryProtocol."""
    return await dao_factory.get_dao(
        name=FILES_COLLECTION,
        dto_model=FileUnderInterrogation,
        id_field="id",
        indexes=[
            MongoDbIndex(fields="object_id"),
            # Serves the $match of the waiting files
            MongoDbIndex(fields={"storage_alias": 1, "state": 1, "interrogated": 1}),
            # Lets the interrogated file gauge count from the index instead of the
            # documents
            MongoDbIndex(
                fields={"interrogated": 1, "can_remove": 1, "storage_alias": 1}
            ),
            MongoDbIndex(  # for the claim query
                fields={
                    "storage_alias": 1,
                    "state": 1,
                    "interrogated": 1,
                    "leased_until": 1,
                    "state_updated": 1,
                }
            ),
        ],
    )


async def get_interrogation_report_dao(
    *, dao_factory: DaoFactoryProtocol
) -> InterrogationReportDao:
    """Setup the DAOs using the specified provider of the DaoFactoryProtocol."""
    return await dao_factory.get_dao(
        name="reports",
        dto_model=InterrogationReport,
        id_field="file_id",
    )


async def get_object_ledger_dao(*, dao_factory: DaoFactoryProtocol) -> ObjectLedgerDao:
    """Setup the DAOs using the specified provider of the DaoFactoryProtocol."""
    return await dao_factory.get_dao(
        name=OBJECT_LEDGER_COLLECTION,
        dto_model=ObjectLedgerRecord,
        id_field="object_id",
        # For finding records when UCS deletes a FileUpload
        indexes=[MongoDbIndex(fields="file_id")],
    )


async def get_upload_box_priority_dao(
    *, dao_factory: DaoFactoryProtocol
) -> UploadBoxPriorityDao:
    """Setup the DAOs using the specified provider of the DaoFactoryProtocol."""
    return await dao_factory.get_dao(
        name=UPLOAD_BOX_PRIORITY_COLLECTION,
        dto_model=UploadBoxPriority,
        id_field="id",
    )
