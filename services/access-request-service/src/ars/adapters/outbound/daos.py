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

"""DAO translators for accessing the database."""

from ars.core import models
from ars.core.contact_emails import SENT_CODES_WINDOW
from ars.ports.outbound.daos import (
    AccessRequestDaoPort,
    DatasetDaoPort,
    PendingContactEmailCodeDaoPort,
    SentContactEmailCodeDaoPort,
    VerifiedContactEmailDaoPort,
)
from ghga_event_schemas import pydantic_ as event_schemas
from ghga_event_schemas.configs.stateful import AccessRequestEventsConfig
from hexkit.custom_types import JsonObject
from hexkit.protocols.dao import DaoFactoryProtocol
from hexkit.protocols.daopub import DaoPublisherFactoryProtocol
from hexkit.providers.mongodb import MongoDbIndex

__all__ = [
    "AccessRequestDaoConfig",
    "get_access_request_dao",
    "get_dataset_dao",
    "get_pending_contact_email_code_dao",
    "get_sent_contact_email_code_dao",
    "get_verified_contact_email_dao",
]


class AccessRequestDaoConfig(AccessRequestEventsConfig):
    """Config containing the event topic used to send Access Request events"""


def _access_request_to_event(access_request: models.AccessRequest) -> JsonObject:
    """Convert an access request object to a dumped AccessRequestDetails object."""
    event = event_schemas.AccessRequestDetails(
        id=access_request.id,
        user_id=access_request.user_id,
        dataset_id=access_request.dataset_id,
        dataset_title=access_request.dataset_title,
        dataset_description=access_request.dataset_description,
        contact_email=access_request.email,
        contact_email_verified_at=access_request.contact_email_verified_at,
        status=access_request.status,
        request_text=access_request.request_text,
        iva_id=access_request.iva_id,
        iva_type=access_request.iva_type,
        iva_value=access_request.iva_value,
        form=access_request.form,
        dac_alias=access_request.dac_alias,
        dac_email=access_request.dac_email,
        access_starts=access_request.access_starts,
        access_ends=access_request.access_ends,
        ticket_id=access_request.ticket_id,
    )
    return event.model_dump()


async def get_access_request_dao(
    *,
    config: AccessRequestDaoConfig,
    dao_publisher_factory: DaoPublisherFactoryProtocol,
) -> AccessRequestDaoPort:
    """Get an Access Request DAO.

    This DAO automatically publishes changes as events.
    """
    return await dao_publisher_factory.get_dao(
        name="accessRequests",
        dto_model=models.AccessRequest,
        dto_to_event=_access_request_to_event,
        event_topic=config.access_request_topic,
        id_field="id",
    )


async def get_dataset_dao(*, dao_factory: DaoFactoryProtocol) -> DatasetDaoPort:
    """Get a Dataset DAO."""
    return await dao_factory.get_dao(
        name="datasets",
        dto_model=models.Dataset,
        id_field="id",
    )


async def get_verified_contact_email_dao(
    *, dao_factory: DaoFactoryProtocol
) -> VerifiedContactEmailDaoPort:
    """Get a DAO for the verified contact e-mail addresses.

    Records whose verification has expired are kept for a while, so that users
    can be told when that happened; MongoDB purges them at their `purge_at` date.
    The ID is derived from the user ID and the address, so it keeps them unique.
    """
    return await dao_factory.get_dao(
        name="contactEmails",
        dto_model=models.VerifiedContactEmail,
        id_field="id",
        indexes=[
            MongoDbIndex(fields="user_id"),
            MongoDbIndex(fields="purge_at", properties={"expireAfterSeconds": 0}),
        ],
    )


async def get_pending_contact_email_code_dao(
    *, dao_factory: DaoFactoryProtocol
) -> PendingContactEmailCodeDaoPort:
    """Get a DAO for the pending verification codes of contact e-mail addresses.

    MongoDB purges a record when its code expires, since the address it holds
    may belong to somebody else and has not been verified. Records are only
    accessed by their ID, which is derived from the user ID and the address.
    """
    return await dao_factory.get_dao(
        name="contactEmailCodes",
        dto_model=models.PendingContactEmailCode,
        id_field="id",
        indexes=[
            MongoDbIndex(fields="expires", properties={"expireAfterSeconds": 0}),
        ],
    )


async def get_sent_contact_email_code_dao(
    *, dao_factory: DaoFactoryProtocol
) -> SentContactEmailCodeDaoPort:
    """Get a DAO for the records of sent verification codes.

    MongoDB purges a record once it is out of the window in which codes are counted.
    """
    return await dao_factory.get_dao(
        name="sentContactEmailCodes",
        dto_model=models.SentContactEmailCode,
        id_field="id",
        indexes=[
            MongoDbIndex(fields="user_id"),
            MongoDbIndex(
                fields="sent",
                properties={
                    "expireAfterSeconds": int(SENT_CODES_WINDOW.total_seconds())
                },
            ),
        ],
    )
