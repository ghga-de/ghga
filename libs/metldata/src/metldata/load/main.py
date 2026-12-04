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

"""Compose the main app and resolve dependencies."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import fastapi
from fastapi import FastAPI

from ghga_service_commons.api import configure_app
from hexkit.providers.mongodb.provider import ConfiguredMongoClient, MongoDbDaoFactory
from metldata.load.aggregator import MongoDbAggregator
from metldata.load.api import rest_api_factory
from metldata.load.config import ArtifactLoaderAPIConfig


@asynccontextmanager
async def get_app(config: ArtifactLoaderAPIConfig) -> AsyncGenerator[FastAPI]:
    """Get the FastAPI app for loading artifacts. Performs dependency injection."""
    # When using OpenTelemetry, FastAPI is replaced with an instrumented version on the
    # module level. Instantiating directly from the imported `FastAPI` would create an
    # uninstrumented version based on the original class
    app = fastapi.FastAPI(
        title="Artifacts Loader",
        description="Load artifacts into services for querying via user-accessible API.",
    )
    configure_app(app=app, config=config)

    async with ConfiguredMongoClient(config=config) as client:
        dao_factory = MongoDbDaoFactory(config=config, client=client)
        db_aggregator = MongoDbAggregator(config=config, client=client)
        api_router = await rest_api_factory(
            artifact_infos=config.artifact_infos,
            primary_artifact_name=config.primary_artifact_name,
            config=config,
            dao_factory=dao_factory,
            db_aggregator=db_aggregator,
            token_hashes=config.loader_token_hashes,
        )

        app.include_router(api_router)

        yield app
