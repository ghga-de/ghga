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

"""This file contains general utility api calls"""

import httpx2


def is_service_healthy(api_url: str, *, timeout_in_seconds: int = 5) -> bool:
    """Check if the corresponding health endpoint is available"""
    # Adjust url so the the health endpoint is actually called
    api_url = api_url.rstrip("/")
    if not api_url.endswith("/health"):
        api_url += "/health"

    return check_url(api_url=api_url, timeout_in_seconds=timeout_in_seconds)


def check_url(api_url: str, *, timeout_in_seconds: int = 5) -> bool:
    """Checks, if an url is reachable within a certain time"""
    try:
        # Don't cache health checks
        response = httpx2.get(url=api_url, timeout=timeout_in_seconds)
    except httpx2.RequestError:
        return False

    status_code = response.status_code
    if status_code != 200:
        return False

    content = response.json()
    return "status" in content and content["status"].lower() == "ok"


def exception_id_of(response: httpx2.Response) -> str | None:
    """Return the exception ID in an error response's body, or None if it has none.

    A proxy's error page has no exception ID, and neither has a body that was not read.
    """
    try:
        return response.json().get("exception_id")
    except (ValueError, AttributeError, httpx2.ResponseNotRead):
        return None
