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

"""Test the user event."""

from typing import Any

from ghga_event_schemas.pydantic_ import User

# A user event as published before the LS Login ID was added
OLD_PAYLOAD: dict[str, Any] = {
    "user_id": "b2a6e1f4-6f3d-4c8e-9a51-0e8c2d7f4a90",
    "name": "Rosalind Franklin",
    "title": "Dr.",
    "email": "rosalind@home.org",
}


def test_user_without_ext_id():
    """An event published before the LS Login ID existed is still valid."""
    user = User.model_validate(OLD_PAYLOAD)
    assert user.ext_id is None


def test_user_with_ext_id():
    """The LS Login ID is carried through a round trip."""
    payload = {**OLD_PAYLOAD, "ext_id": "rosalind@lifescience-ri.eu"}
    user = User.model_validate(payload)
    assert user.ext_id == "rosalind@lifescience-ri.eu"
    assert user.model_dump(mode="json") == payload
