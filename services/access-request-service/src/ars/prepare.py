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

"""Module hosting the dependency injection framework."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext
from typing import NamedTuple

import httpx2
from fastapi import FastAPI

from ars.adapters.inbound.event_sub import EventSubTranslator
from ars.adapters.inbound.fastapi_ import dummies
from ars.adapters.inbound.fastapi_.configure import get_configured_app
from ars.adapters.outbound.daos import (
    get_access_request_dao,
    get_dataset_dao,
    get_pending_contact_email_code_dao,
    get_sent_contact_email_code_dao,
    get_verified_contact_email_dao,
)
from ars.adapters.outbound.event_pub import ContactEmailCodeNotifier, SmsNotifier
from ars.adapters.outbound.http import AccessGrantsAdapter
from ars.config import Config
from ars.core.contact_emails import ContactEmailRegistry
from ars.core.repository import AccessRequestRepository
from ars.ports.inbound.contact_emails import ContactEmailRegistryPort
from ars.ports.inbound.repository import AccessRequestRepositoryPort
from ars.ports.outbound.daos import AccessRequestDaoPort
from ghga_service_commons.auth.ghga import AuthContext, GHGAAuthContextProvider
from hexkit.providers.akafka import KafkaEventPublisher, KafkaEventSubscriber
from hexkit.providers.mongodb import MongoDbDaoFactory
from hexkit.providers.mongokafka import MongoKafkaDaoPublisherFactory


@asynccontextmanager
async def prepare_access_request_dao(
    *,
    config: Config,
) -> AsyncGenerator[AccessRequestDaoPort]:
    """Prepare an access request DAO as a context manager"""
    async with MongoKafkaDaoPublisherFactory.construct(
        config=config
    ) as dao_publisher_factory:
        yield await get_access_request_dao(
            config=config, dao_publisher_factory=dao_publisher_factory
        )


class Core(NamedTuple):
    """The core components, which are the inbound ports of the service."""

    repository: AccessRequestRepositoryPort
    contact_emails: ContactEmailRegistryPort


@asynccontextmanager
async def prepare_core(
    *,
    config: Config,
    access_grants_transport: httpx2.AsyncBaseTransport | None = None,
) -> AsyncGenerator[Core]:
    """Constructs and initializes all core components and their outbound dependencies.

    By default, the access grants adapter talks to the download access API over the
    network, but you can intercept its requests using the access_grants_transport
    parameter.
    """
    async with (
        MongoDbDaoFactory.construct(config=config) as dao_factory,
        prepare_access_request_dao(config=config) as access_request_dao,
        AccessGrantsAdapter.construct(
            config=config, transport=access_grants_transport
        ) as access_grants,
        # a plain publisher: an outbox or a persistent one would store the codes
        KafkaEventPublisher.construct(config=config) as event_publisher,
    ):
        dataset_dao = await get_dataset_dao(dao_factory=dao_factory)
        sms_notifier = SmsNotifier(config=config, event_publisher=event_publisher)
        contact_emails = ContactEmailRegistry(
            config=config,
            verified_email_dao=await get_verified_contact_email_dao(
                dao_factory=dao_factory
            ),
            pending_code_dao=await get_pending_contact_email_code_dao(
                dao_factory=dao_factory
            ),
            sent_code_dao=await get_sent_contact_email_code_dao(
                dao_factory=dao_factory
            ),
            code_notifier=ContactEmailCodeNotifier(
                config=config, event_publisher=event_publisher
            ),
        )
        repository = AccessRequestRepository(
            access_request_dao=access_request_dao,
            dataset_dao=dataset_dao,
            access_grants=access_grants,
            sms_notifier=sms_notifier,
            contact_emails=contact_emails,
            config=config,
        )
        try:
            yield Core(repository=repository, contact_emails=contact_emails)
        finally:
            # revoke unused grants while the access grants adapter is still open
            await repository.wait_for_discarded_grants()


def _prepare_core_with_override(
    *,
    config: Config,
    core_override: Core | None = None,
):
    """Resolve the prepare_core context manager based on config and override (if any)."""
    return (
        nullcontext(core_override)
        if core_override is not None
        else prepare_core(config=config)
    )


@asynccontextmanager
async def prepare_rest_app(
    *,
    config: Config,
    core_override: Core | None = None,
) -> AsyncGenerator[FastAPI]:
    """Construct and initialize a REST API app along with all its dependencies.

    By default, the core dependencies are automatically prepared, but you can also
    provide them using the core_override parameter.
    """
    app = get_configured_app(config=config)

    async with (
        _prepare_core_with_override(config=config, core_override=core_override) as core,
        GHGAAuthContextProvider.construct(
            config=config, context_class=AuthContext
        ) as auth_context,
    ):
        app.dependency_overrides[dummies.auth_provider] = lambda: auth_context
        app.dependency_overrides[dummies.access_request_repo_port] = lambda: (
            core.repository
        )
        app.dependency_overrides[dummies.contact_email_registry_port] = lambda: (
            core.contact_emails
        )
        yield app


class Consumer(NamedTuple):
    """Container for an event subscriber and the repository that is used."""

    repository: AccessRequestRepositoryPort
    event_subscriber: KafkaEventSubscriber


@asynccontextmanager
async def prepare_consumer(
    *,
    config: Config,
    core_override: Core | None = None,
) -> AsyncGenerator[Consumer]:
    """Construct and initialize an event subscriber with all its dependencies.

    By default, the core dependencies are automatically prepared, but you can also
    provide them using the core_override parameter.
    """
    async with _prepare_core_with_override(
        config=config, core_override=core_override
    ) as core:
        repository = core.repository
        event_sub_translator = EventSubTranslator(repository=repository, config=config)

        async with (
            KafkaEventPublisher.construct(config=config) as dlq_publisher,
            KafkaEventSubscriber.construct(
                config=config,
                translator=event_sub_translator,
                dlq_publisher=dlq_publisher,
            ) as event_subscriber,
        ):
            yield Consumer(repository, event_subscriber)
