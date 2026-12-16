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

"""Utils for validating event payloads against event schemas."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any, TypeVar

import pydantic

JsonObject = Mapping[str, Any]
Schema = TypeVar("Schema", bound=pydantic.BaseModel)

from ghga_event_schemas import __version__


class EventSchemaValidationError(ValueError):
    """Raised when an event schema failed to validate against an event schema."""

    def __init__(
        self,
        *,
        payload: JsonObject,
        error: pydantic.ValidationError,
        schema: type[Schema],
    ):
        # The message names the fields that failed, never their values or the
        # payload: it reaches logs, and payloads hold personal data. The dead letter
        # queue keeps the payload.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in problem['loc']) or 'payload'}:"
            + f" {problem['msg']} [type={problem['type']}]"
            for problem in error.errors(include_input=False, include_url=False)
        )
        message = (
            "The event payload failed validation against the schema"
            + f" '{schema.__name__}' from ghga-event-schemas v{__version__}: {problems}."
        )
        super().__init__(message)
        self.payload = payload


def get_validated_payload(payload: JsonObject, schema: type[Schema]) -> Schema:
    """Validate an event payload against a specified pydantic-based event schema
    and return the validated pydantic model.
    """
    try:
        return schema(**payload)
    except pydantic.ValidationError as error:
        # Not chained: pydantic's error quotes the invalid values
        raise EventSchemaValidationError(
            payload=payload, error=error, schema=schema
        ) from None


def validated_upload_date(upload_date: str):
    """Ensure that the provided upload date string can be interpreted as a datetime"""
    try:
        datetime.fromisoformat(upload_date)
    except ValueError as exc:
        raise ValueError(
            f"Could not convert upload date to datetime: {upload_date}"
        ) from exc
    return upload_date
