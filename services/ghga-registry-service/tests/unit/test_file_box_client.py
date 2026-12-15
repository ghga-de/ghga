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

"""Unit tests for the file box client"""

import json
from uuid import UUID, uuid4

import httpx2
import pytest
from jwcrypto.jwk import JWK

from ghga_service_commons.http.mock_api import respond
from ghga_service_commons.utils.jwt_helpers import decode_and_validate_token
from hexkit.utils import now_utc_ms_prec
from rs.adapters.outbound.http import FileBoxClient
from rs.config import Config
from rs.constants import (
    EXC_ID_BOX_MAX_SIZE_TOO_LOW,
    EXC_ID_BOX_NOT_FOUND,
    EXC_ID_BOX_STATE_ERROR,
    EXC_ID_BOX_STATS_UNAVAILABLE,
    EXC_ID_BOX_VERSION_OUTDATED,
    EXC_ID_FILE_UPLOAD_NOT_FOUND,
    EXC_ID_FILE_UPLOAD_STATE_ERROR,
    EXC_ID_INCOMPLETE_OR_FAILED,
    EXC_ID_REQUEUE_ERROR,
)
from rs.core.models import BoxRequeueResult, FileUploadWithAccession
from tests.fixtures.external_apis import FileBoxApiMock
from tests.fixtures.utils import TEST_MAX_SIZE

pytestmark = pytest.mark.asyncio

TEST_BOX_ID = UUID("2735c960-5e15-45dc-b27a-59162fbb2fd7")


async def test_create_file_upload_box(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Test the create_file_upload_box function"""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_box_api.on_create_file_upload_box = respond(201, json=str(TEST_BOX_ID))
    box_id = await file_upload_box_client.create_file_upload_box(
        storage_alias="HD01", max_size=TEST_MAX_SIZE
    )
    assert box_id == TEST_BOX_ID, "Failed happy path"

    # Check off-normal status code
    file_box_api.on_create_file_upload_box = respond(500, json="Some error occurred.")
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.create_file_upload_box(
            storage_alias="HD01", max_size=TEST_MAX_SIZE
        )

    # Check with successful status code but garbled response body
    file_box_api.on_create_file_upload_box = respond(201, json="id123")
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.create_file_upload_box(
            storage_alias="HD01", max_size=TEST_MAX_SIZE
        )


async def test_lock_file_upload_box(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Test the lock_file_upload_box function"""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)

    # Happy path - force defaults to False
    file_box_api.on_update_file_upload_box = respond(204)
    await file_upload_box_client.lock_file_upload_box(box_id=TEST_BOX_ID, version=0)
    assert json.loads(file_box_api.requests[0].content) == {
        "version": 0,
        "state": "locked",
        "force": False,
    }

    # Make sure force=True is forwarded in the request body
    await file_upload_box_client.lock_file_upload_box(
        box_id=TEST_BOX_ID, version=0, force=True
    )

    # Inspect the request body recorded by the mock
    assert json.loads(file_box_api.requests[1].content) == {
        "version": 0,
        "state": "locked",
        "force": True,
    }

    # 409 "boxVersionOutdated" -> FUBVersionError
    file_box_api.on_update_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_VERSION_OUTDATED}
    )
    with pytest.raises(FileBoxClient.FUBVersionError) as fub_version_err:
        await file_upload_box_client.lock_file_upload_box(box_id=TEST_BOX_ID, version=0)
    assert str(fub_version_err.value) == str(
        FileBoxClient.FUBVersionError(box_id=TEST_BOX_ID)
    )

    # Verify that 409 "boxStateError" is translated to an FUBStateError
    file_box_api.on_update_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_STATE_ERROR}
    )
    with pytest.raises(FileBoxClient.FUBStateError) as fub_state_err:
        await file_upload_box_client.lock_file_upload_box(box_id=TEST_BOX_ID, version=0)
    fub_state_err_msg = (
        f"Cannot lock FileUploadBox {TEST_BOX_ID} because the box's state"
        + " prevents it. The RS and UCS box states might be out of sync."
    )
    assert str(fub_state_err.value) == fub_state_err_msg

    # 409 "incompleteOrFailed" -> FUBIncompleteOrFailedError, with the groups of
    #  file IDs reported by the owning service kept separate. An older UCS does not
    #  report `not_uploaded`, which must read as an empty list.
    incomplete_uploads = [uuid4(), uuid4()]
    need_attention = [uuid4()]
    file_box_api.on_update_file_upload_box = respond(
        409,
        json={
            "exception_id": EXC_ID_INCOMPLETE_OR_FAILED,
            "data": {
                "box_id": str(TEST_BOX_ID),
                "incomplete_uploads": [
                    [str(fid), f"alias-{i}"] for i, fid in enumerate(incomplete_uploads)
                ],
                "need_attention": [
                    [str(fid), f"failed-alias-{i}"]
                    for i, fid in enumerate(need_attention)
                ],
            },
        },
    )
    with pytest.raises(FileBoxClient.FUBIncompleteOrFailedError) as fub_uploads_err:
        await file_upload_box_client.lock_file_upload_box(box_id=TEST_BOX_ID, version=0)
    assert fub_uploads_err.value.incomplete_uploads == incomplete_uploads
    assert fub_uploads_err.value.need_attention == need_attention
    assert fub_uploads_err.value.not_uploaded == []

    # Either group on its own is enough to trigger the error
    file_box_api.on_update_file_upload_box = respond(
        409,
        json={
            "exception_id": EXC_ID_INCOMPLETE_OR_FAILED,
            "data": {
                "box_id": str(TEST_BOX_ID),
                "incomplete_uploads": [],
                "need_attention": [[str(need_attention[0]), "failed-alias-0"]],
            },
        },
    )
    with pytest.raises(FileBoxClient.FUBIncompleteOrFailedError) as fub_uploads_err:
        await file_upload_box_client.lock_file_upload_box(box_id=TEST_BOX_ID, version=0)
    assert fub_uploads_err.value.incomplete_uploads == []
    assert fub_uploads_err.value.need_attention == need_attention

    # ...and check vice versa: incomplete_uploads populated, need_attention empty
    file_box_api.on_update_file_upload_box = respond(
        409,
        json={
            "exception_id": EXC_ID_INCOMPLETE_OR_FAILED,
            "data": {
                "box_id": str(TEST_BOX_ID),
                "incomplete_uploads": [
                    [str(fid), f"alias-{i}"] for i, fid in enumerate(incomplete_uploads)
                ],
                "need_attention": [],
            },
        },
    )
    with pytest.raises(FileBoxClient.FUBIncompleteOrFailedError) as fub_uploads_err:
        await file_upload_box_client.lock_file_upload_box(box_id=TEST_BOX_ID, version=0)
    assert fub_uploads_err.value.incomplete_uploads == incomplete_uploads
    assert fub_uploads_err.value.need_attention == []

    # ...and with only `not_uploaded` populated
    not_uploaded = [uuid4(), uuid4()]
    file_box_api.on_update_file_upload_box = respond(
        409,
        json={
            "exception_id": EXC_ID_INCOMPLETE_OR_FAILED,
            "data": {
                "box_id": str(TEST_BOX_ID),
                "incomplete_uploads": [],
                "need_attention": [],
                "not_uploaded": [
                    [str(fid), f"missing-alias-{i}"]
                    for i, fid in enumerate(not_uploaded)
                ],
            },
        },
    )
    with pytest.raises(FileBoxClient.FUBIncompleteOrFailedError) as fub_uploads_err:
        await file_upload_box_client.lock_file_upload_box(box_id=TEST_BOX_ID, version=0)
    assert fub_uploads_err.value.incomplete_uploads == []
    assert fub_uploads_err.value.need_attention == []
    assert fub_uploads_err.value.not_uploaded == not_uploaded

    # Non-409, non-204 -> OperationError
    file_box_api.on_update_file_upload_box = respond(500, json="Some error occurred.")
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.lock_file_upload_box(box_id=TEST_BOX_ID, version=0)


async def test_unlock_file_upload_box(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Test the unlock_file_upload_box function"""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_box_api.on_update_file_upload_box = respond(204)
    await file_upload_box_client.unlock_file_upload_box(
        box_id=TEST_BOX_ID, version=0
    )  # no error == success
    assert json.loads(file_box_api.requests[0].content) == {
        "version": 0,
        "state": "open",
    }

    # Verify that 409 "boxVersionOutdated" is translated to an FUBVersionError
    file_box_api.on_update_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_VERSION_OUTDATED}
    )
    with pytest.raises(FileBoxClient.FUBVersionError) as fub_version_err:
        await file_upload_box_client.unlock_file_upload_box(
            box_id=TEST_BOX_ID, version=0
        )
    assert str(fub_version_err.value) == str(
        FileBoxClient.FUBVersionError(box_id=TEST_BOX_ID)
    )

    # Verify that 409 "boxStateError" is translated to an FUBStateError
    file_box_api.on_update_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_STATE_ERROR}
    )
    with pytest.raises(FileBoxClient.FUBStateError) as fub_state_err:
        await file_upload_box_client.unlock_file_upload_box(
            box_id=TEST_BOX_ID, version=0
        )
    fub_state_err_msg = (
        f"Cannot unlock FileUploadBox {TEST_BOX_ID} because the box's state"
        + " prevents it. The RS and UCS box states might be out of sync."
    )
    assert str(fub_state_err.value) == fub_state_err_msg

    # Check off-normal status code
    file_box_api.on_update_file_upload_box = respond(500, json="Some error occurred.")
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.unlock_file_upload_box(
            box_id=TEST_BOX_ID, version=0
        )


def _make_file_uploads(count: int) -> list[FileUploadWithAccession]:
    """Build a list of distinct FileUploadWithAccession instances for testing."""
    return [
        FileUploadWithAccession(
            id=uuid4(),
            box_id=uuid4(),
            storage_alias="HD01",
            bucket_id="permanent",
            object_id=uuid4(),
            alias=f"test{i}",
            decrypted_sha256=f"checksum{i}",
            decrypted_size=1000 + i * 100,
            encrypted_size=1100 + i * 100,
            state="archived",
            state_updated=now_utc_ms_prec(),
            part_size=100,
        )
        for i in range(count)
    ]


async def test_get_file_upload_list(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Test the get_file_upload_list function returns a single page and total count."""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_list_response = _make_file_uploads(3)
    file_box_api.on_get_file_upload_list = respond(
        200,
        json={
            "items": [x.model_dump(mode="json") for x in file_list_response],
            "total_count": len(file_list_response),
        },
    )
    file_list, total_count = await file_upload_box_client.get_file_upload_list(
        box_id=TEST_BOX_ID, skip=5, limit=10, sort=["alias", "-state"]
    )
    assert file_list == file_list_response
    assert total_count == len(file_list_response)

    # Confirm skip/limit/sort were forwarded to the endpoint as query parameters.
    # sort must be forwarded as a single, non-exploded comma-separated value.
    request = file_box_api.requests[-1]
    assert request.url.params.get("skip") == "5"
    assert request.url.params.get("limit") == "10"
    assert request.url.params.get_list("sort") == ["alias,-state"]
    assert request.url.params.get("sort") == "alias,-state"
    # with_checksums defaults to False and is always forwarded
    assert request.url.params.get("with_checksums") == "false"

    # Confirm sort is omitted entirely when not provided, and that with_checksums=True
    # is forwarded when requested.
    await file_upload_box_client.get_file_upload_list(
        box_id=TEST_BOX_ID, with_checksums=True
    )
    request = file_box_api.requests[-1]
    assert "sort" not in request.url.params
    assert request.url.params.get("with_checksums") == "true"

    # Check off-normal status code
    file_box_api.on_get_file_upload_list = respond(500, json="Some error occurred.")
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.get_file_upload_list(box_id=TEST_BOX_ID)

    # Check with successful status code but garbled response body
    file_box_api.on_get_file_upload_list = respond(200, json="id123")
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.get_file_upload_list(box_id=TEST_BOX_ID)

    # Check with empty page response
    file_box_api.on_get_file_upload_list = respond(
        200, json={"items": [], "total_count": 0}
    )
    file_list, total_count = await file_upload_box_client.get_file_upload_list(
        box_id=TEST_BOX_ID
    )
    assert file_list == []
    assert total_count == 0


async def test_get_file_upload_list_missing_box(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
):
    """Test that a 404 is softened to an empty list when missing_box_ok is set."""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_box_api.on_get_file_upload_list = respond(
        404, json={"exception_id": EXC_ID_BOX_NOT_FOUND}
    )
    file_list, total_count = await file_upload_box_client.get_file_upload_list(
        box_id=TEST_BOX_ID, missing_box_ok=True
    )
    assert file_list == []
    assert total_count == 0

    # Verify that 404 results in OperationError if missing_box_ok is set to False
    # (default)
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.get_file_upload_list(box_id=TEST_BOX_ID)


async def test_get_file_upload_list_with_none_checksums(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Verify the client parses file uploads when the owning service omits the per-part
    checksum lists.

    With `with_checksums=False` (the default) the owning service returns
    `encrypted_parts_md5` and `encrypted_parts_sha256` as None, so the RS must not break
    when those fields are null.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_list_response = _make_file_uploads(2)

    # Build the response body with the checksum lists explicitly set to None, mimicking
    # what the owning service returns when checksums are not requested.
    items = []
    for file_upload in file_list_response:
        item = file_upload.model_dump(mode="json")
        item["encrypted_parts_md5"] = None
        item["encrypted_parts_sha256"] = None
        items.append(item)

    file_box_api.on_get_file_upload_list = respond(
        200, json={"items": items, "total_count": len(items)}
    )
    file_list, total_count = await file_upload_box_client.get_file_upload_list(
        box_id=TEST_BOX_ID
    )
    assert total_count == len(items)
    assert file_list == file_list_response

    # Confirm the checksum fields came through as None rather than causing a failure
    for file_upload in file_list:
        assert file_upload.encrypted_parts_md5 is None
        assert file_upload.encrypted_parts_sha256 is None


async def test_get_file_upload_list_with_populated_checksums(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Verify the client parses file uploads when the owning service includes the
    per-part checksum lists. This is a regression test to verify that the old behavior,
    i.e. receiving the populated checksum lists, still works.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_list_response = _make_file_uploads(2)

    # Build the response body with distinct per-part checksum lists on each file upload,
    # mimicking what the owning service returns when checksums are requested.
    items = []
    expected_checksums = {}
    for index, file_upload in enumerate(file_list_response):
        md5 = [f"md5-{index}-{part}" for part in range(3)]
        sha256 = [f"sha256-{index}-{part}" for part in range(3)]
        expected_checksums[file_upload.id] = (md5, sha256)
        item = file_upload.model_dump(mode="json")
        item["encrypted_parts_md5"] = md5
        item["encrypted_parts_sha256"] = sha256
        items.append(item)

    file_box_api.on_get_file_upload_list = respond(
        200, json={"items": items, "total_count": len(items)}
    )
    file_list, total_count = await file_upload_box_client.get_file_upload_list(
        box_id=TEST_BOX_ID, with_checksums=True
    )
    assert total_count == len(items)

    # Confirm the checksum lists were parsed onto the correct file uploads
    for file_upload in file_list:
        expected_md5, expected_sha256 = expected_checksums[file_upload.id]
        assert file_upload.encrypted_parts_md5 == expected_md5
        assert file_upload.encrypted_parts_sha256 == expected_sha256


async def test_get_all_file_uploads(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify that get_all_file_uploads pages through the endpoint and concatenates
    every page into a single list.
    """
    # Shrink the page size so a handful of uploads spans multiple pages
    monkeypatch.setattr("rs.adapters.outbound.http.UCS_UPLOADS_PAGE_SIZE", 2)
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_list_response = _make_file_uploads(5)
    total_count = len(file_list_response)

    def page(request: httpx2.Request) -> httpx2.Response:
        skip, limit = int(request.url.params["skip"]), int(request.url.params["limit"])
        items = file_list_response[skip : skip + limit]
        return httpx2.Response(
            200,
            json={
                "items": [x.model_dump(mode="json") for x in items],
                "total_count": total_count,
            },
        )

    file_box_api.on_get_file_upload_list = page
    file_list = await file_upload_box_client.get_all_file_uploads(
        box_id=TEST_BOX_ID, with_checksums=True
    )
    assert file_list == file_list_response

    # Confirm each page was requested with the expected skip/limit query params and that
    # with_checksums was forwarded on every page request.
    requests = file_box_api.requests
    assert [
        (r.url.params.get("skip"), r.url.params.get("limit")) for r in requests
    ] == [("0", "2"), ("2", "2"), ("4", "2")]
    assert all(r.url.params.get("with_checksums") == "true" for r in requests)


async def test_get_all_file_uploads_missing_box(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Test that a 404 is softened to an empty list when missing_box_ok is set."""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_box_api.on_get_file_upload_list = respond(
        404, json={"exception_id": EXC_ID_BOX_NOT_FOUND}
    )
    file_list = await file_upload_box_client.get_all_file_uploads(
        box_id=TEST_BOX_ID, missing_box_ok=True
    )
    assert file_list == []

    with pytest.raises(FileBoxClient.OperationError):
        file_list = await file_upload_box_client.get_all_file_uploads(
            box_id=TEST_BOX_ID, missing_box_ok=False
        )


async def test_get_file_state_counts(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    work_order_jwk: JWK,
):
    """Test the get_file_state_counts function"""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    other_box_id = uuid4()

    # Happy path - verify request body and WOT work_type
    file_box_api.on_get_file_state_counts = respond(
        200,
        json={
            str(TEST_BOX_ID): {"inbox": 2, "archived": 3},
            str(other_box_id): {"failed_interrogation": 1},
        },
    )
    counts = await file_upload_box_client.get_file_state_counts(
        box_ids=[TEST_BOX_ID, other_box_id]
    )
    assert counts == {
        TEST_BOX_ID: {"inbox": 2, "archived": 3},
        other_box_id: {"failed_interrogation": 1},
    }
    request = file_box_api.requests[0]
    assert json.loads(request.content) == {
        "box_ids": [str(TEST_BOX_ID), str(other_box_id)]
    }
    raw_token = request.headers["authorization"].removeprefix("Bearer ")
    wot_claims = decode_and_validate_token(raw_token, work_order_jwk)
    assert wot_claims["work_type"] == "view_stats"
    assert "box_id" not in wot_claims

    # Check off-normal status code
    file_box_api.on_get_file_state_counts = respond(500, json="Some error occurred.")
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.get_file_state_counts(box_ids=[TEST_BOX_ID])

    # Check with successful status code but garbled response body
    file_box_api.on_get_file_state_counts = respond(
        200, json={str(TEST_BOX_ID): {"no_such_state": 1}}
    )
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.get_file_state_counts(box_ids=[TEST_BOX_ID])


async def test_archive_file_upload_box(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Test the archive_file_upload_box function"""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_box_api.on_update_file_upload_box = respond(204)
    await file_upload_box_client.archive_file_upload_box(
        box_id=TEST_BOX_ID, version=0
    )  # no error == success
    assert json.loads(file_box_api.requests[0].content) == {
        "version": 0,
        "state": "archived",
    }

    # Verify that 409 "boxVersionOutdated" is translated to an FUBVersionError
    file_box_api.on_update_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_VERSION_OUTDATED}
    )
    with pytest.raises(FileBoxClient.FUBVersionError) as fub_version_err:
        await file_upload_box_client.archive_file_upload_box(
            box_id=TEST_BOX_ID, version=0
        )
    assert str(fub_version_err.value) == str(
        FileBoxClient.FUBVersionError(box_id=TEST_BOX_ID)
    )

    # Verify that 409 "boxStateError" is translated to an FUBStateError
    file_box_api.on_update_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_STATE_ERROR}
    )
    with pytest.raises(FileBoxClient.FUBStateError) as fub_state_err:
        await file_upload_box_client.archive_file_upload_box(
            box_id=TEST_BOX_ID, version=0
        )
    fub_state_err_msg = (
        f"Cannot archive FileUploadBox {TEST_BOX_ID} because the box's state"
        + " prevents it. The RS and UCS box states might be out of sync."
    )
    assert str(fub_state_err.value) == fub_state_err_msg

    # Check off-normal status code
    file_box_api.on_update_file_upload_box = respond(500, json="Some error occurred.")
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.archive_file_upload_box(
            box_id=TEST_BOX_ID, version=0
        )


async def test_resize_file_upload_box(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    work_order_jwk: JWK,
):
    """Test the resize_file_upload_box function"""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)

    # Happy path - verify request body and WOT work_type/box_id
    file_box_api.on_update_file_upload_box = respond(204)
    await file_upload_box_client.resize_file_upload_box(
        box_id=TEST_BOX_ID, version=0, max_size=TEST_MAX_SIZE
    )
    request = file_box_api.requests[0]
    assert json.loads(request.content) == {"version": 0, "max_size": TEST_MAX_SIZE}

    raw_token = request.headers["authorization"].removeprefix("Bearer ")
    wot_claims = decode_and_validate_token(raw_token, work_order_jwk)
    assert wot_claims["work_type"] == "resize"
    assert wot_claims["box_id"] == str(TEST_BOX_ID)

    # Make sure 409 "boxVersionOutdated" is translated as FUBVersionError
    file_box_api.on_update_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_VERSION_OUTDATED}
    )
    with pytest.raises(FileBoxClient.FUBVersionError) as fub_version_err:
        await file_upload_box_client.resize_file_upload_box(
            box_id=TEST_BOX_ID, version=0, max_size=TEST_MAX_SIZE
        )
    assert str(fub_version_err.value) == str(
        FileBoxClient.FUBVersionError(box_id=TEST_BOX_ID)
    )

    # Make sure 409 "boxMaxSizeTooLow" is translated as FUBMaxSizeTooLowError
    file_box_api.on_update_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_MAX_SIZE_TOO_LOW}
    )
    with pytest.raises(FileBoxClient.FUBMaxSizeTooLowError):
        await file_upload_box_client.resize_file_upload_box(
            box_id=TEST_BOX_ID, version=0, max_size=1
        )

    # Make sure any other non-204 response is translated as OperationError
    file_box_api.on_update_file_upload_box = respond(
        500, json={"exception_id": "miscError"}
    )
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.resize_file_upload_box(
            box_id=TEST_BOX_ID, version=0, max_size=TEST_MAX_SIZE
        )


async def test_delete_file_upload(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    work_order_jwk: JWK,
):
    """Test the delete_file_upload function"""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    test_file_id = uuid4()

    # Happy path - verify WOT work_type/box_id/file_id
    file_box_api.on_delete_file_upload = respond(204)
    await file_upload_box_client.delete_file_upload(
        box_id=TEST_BOX_ID, file_id=test_file_id
    )  # no error == success
    request = file_box_api.requests[0]
    raw_token = request.headers["authorization"].removeprefix("Bearer ")
    wot_claims = decode_and_validate_token(raw_token, work_order_jwk)
    assert wot_claims["work_type"] == "delete"
    assert wot_claims["box_id"] == str(TEST_BOX_ID)
    assert wot_claims["file_id"] == str(test_file_id)

    # Make sure 409/boxStateError is translated as FUBStateError
    file_box_api.on_delete_file_upload = respond(
        409, json={"exception_id": EXC_ID_BOX_STATE_ERROR}
    )
    with pytest.raises(FileBoxClient.FUBStateError) as fub_state_err:
        await file_upload_box_client.delete_file_upload(
            box_id=TEST_BOX_ID, file_id=test_file_id
        )
    fub_state_err_msg = (
        f"Cannot delete file from FileUploadBox {TEST_BOX_ID} because the box's state"
        + " prevents it. The RS and UCS box states might be out of sync."
    )
    assert str(fub_state_err.value) == fub_state_err_msg

    # Make sure 400, 404, and 500 are translated as OperationError
    for status_code in (400, 404, 500):
        file_box_api.on_delete_file_upload = respond(
            status_code, json="Some error occurred."
        )
        with pytest.raises(FileBoxClient.OperationError):
            await file_upload_box_client.delete_file_upload(
                box_id=TEST_BOX_ID, file_id=test_file_id
            )


async def test_delete_file_upload_box(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    work_order_jwk: JWK,
):
    """Test the delete_file_upload_box function"""
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)

    # Set the UCS response to be 204
    file_box_api.on_delete_file_upload_box = respond(204)
    await file_upload_box_client.delete_file_upload_box(box_id=TEST_BOX_ID, version=0)
    request = file_box_api.requests[0]

    # Verify basic request details
    assert request.method == "DELETE"
    assert request.url.path.endswith(f"/boxes/{TEST_BOX_ID}")

    # Verify that the FUB version is set as a query parameter
    assert request.url.params["version"] == "0"

    # Inspect/verify the WOT details
    raw_token = request.headers["authorization"].removeprefix("Bearer ")
    wot_claims = decode_and_validate_token(raw_token, work_order_jwk)
    assert wot_claims["work_type"] == "delete_box"
    assert wot_claims["box_id"] == str(TEST_BOX_ID)
    assert "file_id" not in wot_claims

    # Verify that 404 (boxNotFound) is treated as success so retries are idempotent
    file_box_api.on_delete_file_upload_box = respond(
        404, json={"exception_id": EXC_ID_BOX_NOT_FOUND}
    )
    await file_upload_box_client.delete_file_upload_box(box_id=TEST_BOX_ID, version=0)

    # Verify that 409 "boxVersionOutdated" is translated to an FUBVersionError
    file_box_api.on_delete_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_VERSION_OUTDATED}
    )
    with pytest.raises(FileBoxClient.FUBVersionError) as fub_version_err:
        await file_upload_box_client.delete_file_upload_box(
            box_id=TEST_BOX_ID, version=0
        )
    assert str(fub_version_err.value) == str(
        FileBoxClient.FUBVersionError(box_id=TEST_BOX_ID)
    )

    # Verify that 409 "boxStateError" is translated to an FUBStateError
    file_box_api.on_delete_file_upload_box = respond(
        409, json={"exception_id": EXC_ID_BOX_STATE_ERROR}
    )
    with pytest.raises(FileBoxClient.FUBStateError) as fub_state_err:
        await file_upload_box_client.delete_file_upload_box(
            box_id=TEST_BOX_ID, version=0
        )
    fub_state_err_msg = (
        f"Cannot delete FileUploadBox {TEST_BOX_ID} because the box's state"
        + " prevents it. The RS and UCS box states might be out of sync."
    )
    assert str(fub_state_err.value) == fub_state_err_msg

    # Make sure other status codes result in an OperationError
    for status_code in (400, 500):
        file_box_api.on_delete_file_upload_box = respond(
            status_code, json="Some error occurred."
        )
        with pytest.raises(FileBoxClient.OperationError):
            await file_upload_box_client.delete_file_upload_box(
                box_id=TEST_BOX_ID, version=0
            )


async def test_requeue_single_file_upload(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    work_order_jwk: JWK,
):
    """Test the happy path for the FileBoxClient's `requeue_single_file_upload()` method.

    Checks that:
    - The correct URL is used
    - The correct HTTP method is used
    - The correct WOT is used
    - The expected 'success' code is correct (204, update without payload)
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    test_file_id = uuid4()

    # Set the UCS response to be 204
    file_box_api.on_requeue_single_file_upload = respond(204)
    await file_upload_box_client.requeue_single_file_upload(
        box_id=TEST_BOX_ID, file_id=test_file_id
    )

    # Verify HTTP method is POST and there's no payload
    request = file_box_api.requests[0]
    assert request.method == "POST"
    assert request.url.path.endswith(
        f"/rpc/boxes/{TEST_BOX_ID}/uploads/{test_file_id}/requeue"
    )
    assert not request.content

    # Inspect/verify the WOT details
    raw_token = request.headers["authorization"].removeprefix("Bearer ")
    wot_claims = decode_and_validate_token(raw_token, work_order_jwk)
    assert wot_claims["work_type"] == "requeue"
    assert wot_claims["box_id"] == str(TEST_BOX_ID)
    assert wot_claims["file_id"] == str(test_file_id)


async def test_requeue_single_file_404(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
):
    """Check `requeue_single_file_upload()` for correct handling of the
    two 404 cases.

    Does not test outbound HTTP error translation, because that has a
    dedicated test.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    test_file_id = uuid4()

    # Case #1: 404 "fileUploadNotFound" -> FileUploadNotFoundError
    file_box_api.on_requeue_single_file_upload = respond(
        404, json={"exception_id": EXC_ID_FILE_UPLOAD_NOT_FOUND}
    )
    with pytest.raises(FileBoxClient.FileUploadNotFoundError) as file_not_found_err:
        await file_upload_box_client.requeue_single_file_upload(
            box_id=TEST_BOX_ID, file_id=test_file_id
        )
    assert str(file_not_found_err.value) == str(
        FileBoxClient.FileUploadNotFoundError(file_id=test_file_id)
    )

    # Case #2: 404 fallback interpreted as box not found
    file_box_api.on_requeue_single_file_upload = respond(
        404, json={"exception_id": EXC_ID_BOX_NOT_FOUND}
    )
    with pytest.raises(FileBoxClient.OperationError) as operation_err:
        await file_upload_box_client.requeue_single_file_upload(
            box_id=TEST_BOX_ID, file_id=test_file_id
        )
    box_not_found_msg = (
        f"FileUploadBox {TEST_BOX_ID} was not found in the external service."
    )
    assert str(operation_err.value) == box_not_found_msg

    # Bonus case: 404 with no exception_id
    file_box_api.on_requeue_single_file_upload = respond(
        404, json="Some unformatted error text."
    )
    with pytest.raises(FileBoxClient.OperationError) as operation_err:
        await file_upload_box_client.requeue_single_file_upload(
            box_id=TEST_BOX_ID, file_id=test_file_id
        )
    assert str(operation_err.value) == f"Failed to requeue FileUpload {test_file_id}."


async def test_requeue_single_file_409(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
):
    """Check `requeue_single_file_upload()` for correct handling of the
    two 409 cases.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    test_file_id = uuid4()

    # Check the case where the FileUpload isn't in the 'failed_interrogation' state
    file_box_api.on_requeue_single_file_upload = respond(
        409, json={"exception_id": EXC_ID_FILE_UPLOAD_STATE_ERROR}
    )
    with pytest.raises(FileBoxClient.FileUploadStateError) as state_err:
        await file_upload_box_client.requeue_single_file_upload(
            box_id=TEST_BOX_ID, file_id=test_file_id
        )
    assert str(state_err.value) == (
        f"Cannot requeue FileUpload {test_file_id} because it isn't in the"
        + " 'failed_interrogation' state."
    )

    # Check the case where the FileUploadBox doesn't exist, which indicates
    #  a serious sync issue between RS and UCS.
    file_box_api.on_requeue_single_file_upload = respond(
        409, json={"exception_id": EXC_ID_BOX_STATE_ERROR}
    )
    with pytest.raises(FileBoxClient.FUBStateError) as fub_state_err:
        await file_upload_box_client.requeue_single_file_upload(
            box_id=TEST_BOX_ID, file_id=test_file_id
        )
    assert str(fub_state_err.value) == (
        f"Cannot requeue a file in FileUploadBox {TEST_BOX_ID} because the box's state"
        + " prevents it. The RS and UCS box states might be out of sync."
    )


async def test_requeue_single_file_500(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
):
    """Check that `requeue_single_file_upload()` raises a RequeueError naming the
    missing object when the response is a 500 "requeueError".
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    test_file_id = uuid4()

    file_box_api.on_requeue_single_file_upload = respond(
        500, json={"exception_id": EXC_ID_REQUEUE_ERROR}
    )
    with pytest.raises(FileBoxClient.RequeueError) as requeue_err:
        await file_upload_box_client.requeue_single_file_upload(
            box_id=TEST_BOX_ID, file_id=test_file_id
        )
    assert str(requeue_err.value) == (
        f"Cannot requeue FileUpload {test_file_id} because its uploaded object is no"
        + " longer in the inbox."
    )


@pytest.mark.parametrize("status_code", [400, 500])
async def test_requeue_single_file_fallback_error(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    status_code: int,
):
    """Check `requeue_single_file_upload()` for correct handling of the
    case where the response code is not 204, 404, or 409.

    We just check a few samples of possible other off-normal codes.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    test_file_id = uuid4()

    file_box_api.on_requeue_single_file_upload = respond(
        status_code, json="Some error occurred."
    )
    with pytest.raises(FileBoxClient.OperationError) as operation_err:
        await file_upload_box_client.requeue_single_file_upload(
            box_id=TEST_BOX_ID, file_id=test_file_id
        )
    assert str(operation_err.value) == f"Failed to requeue FileUpload {test_file_id}."


async def test_requeue_all_box_uploads(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    work_order_jwk: JWK,
):
    """Test the happy path for `requeue_all_box_uploads()`.

    Checks that:
    - The correct URL is used
    - The correct HTTP method is used
    - The correct WOT is used
    - The expected 'success' code is correct (200, because there is a payload)
    - The return value (instance of BoxRequeueResult) is correct
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    requeued = [uuid4(), uuid4()]
    skipped = [uuid4()]

    file_box_api.on_requeue_all_box_uploads = respond(
        200,
        json={
            "requeued": [str(file_id) for file_id in requeued],
            "skipped": [str(file_id) for file_id in skipped],
        },
    )
    results = await file_upload_box_client.requeue_all_box_uploads(box_id=TEST_BOX_ID)
    assert results == BoxRequeueResult(requeued=requeued, skipped=skipped)

    # Verify basic request details - the requeue is a payload-free POST
    request = file_box_api.requests[0]
    assert request.method == "POST"
    assert request.url.path.endswith(f"/rpc/boxes/{TEST_BOX_ID}/requeue")
    assert not request.content

    # Inspect/verify the WOT details. The work type differs from the single-file
    #  requeue so that a single-file WOT can't authorize a whole-box requeue.
    raw_token = request.headers["authorization"].removeprefix("Bearer ")
    wot_claims = decode_and_validate_token(raw_token, work_order_jwk)
    assert wot_claims["work_type"] == "requeue_box"
    assert wot_claims["box_id"] == str(TEST_BOX_ID)
    assert "file_id" not in wot_claims

    # Check with successful status code but garbled response body
    file_box_api.on_requeue_all_box_uploads = respond(200, json={"requeued": "all"})
    with pytest.raises(FileBoxClient.OperationError) as operation_err:
        await file_upload_box_client.requeue_all_box_uploads(box_id=TEST_BOX_ID)
    assert str(operation_err.value) == (
        "Failed to extract the requeue results from the response body."
    )


async def test_requeue_all_box_uploads_empty_lists(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
):
    """Test the alternative happy path for `requeue_all_box_uploads()`,
    where both `requeued` and `skipped` are empty.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    file_box_api.on_requeue_all_box_uploads = respond(
        200, json={"requeued": [], "skipped": []}
    )
    results = await file_upload_box_client.requeue_all_box_uploads(box_id=TEST_BOX_ID)
    assert results == BoxRequeueResult(requeued=[], skipped=[])


async def test_requeue_all_box_uploads_404(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
):
    """Check `requeue_all_box_uploads()` for correct handling of 404.

    At the moment, this op is only set up to expect one 404 situation,
    and that is for a missing FileUploadBox.
    This should trigger an OperationError since it means RS and UCS
    are out of sync.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)

    file_box_api.on_requeue_all_box_uploads = respond(
        404, json={"exception_id": EXC_ID_BOX_NOT_FOUND}
    )
    with pytest.raises(FileBoxClient.OperationError) as operation_err:
        await file_upload_box_client.requeue_all_box_uploads(box_id=TEST_BOX_ID)
    assert str(operation_err.value) == (
        f"FileUploadBox {TEST_BOX_ID} was not found in the external service."
    )


async def test_requeue_all_box_uploads_409(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
):
    """Check `requeue_all_box_uploads()` for correct handling of 409.

    At the moment, this op is only set up to expect one 409 situation,
    and that occurs if the FileUploadBox is marked 'archived'.
    This shouldn't be possible in normal operations because RS checks
    upfront if its box is archived and blocks the requeue entirely if
    so. It's conceivable that subsequent requests sent a just the right
    interval could trigger the state updates such that UCS's box is
    archived before RS's box has been updated (but unlikely).

    We're testing it anyway. It should raise an FUBStateError.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)

    file_box_api.on_requeue_all_box_uploads = respond(
        409, json={"exception_id": EXC_ID_BOX_STATE_ERROR}
    )
    with pytest.raises(FileBoxClient.FUBStateError) as fub_state_err:
        await file_upload_box_client.requeue_all_box_uploads(box_id=TEST_BOX_ID)
    assert str(fub_state_err.value) == (
        f"Cannot requeue all failed files in FileUploadBox {TEST_BOX_ID} because the"
        + " box's state prevents it. The RS and UCS box states might be out of sync."
    )


@pytest.mark.parametrize("status_code", [400, 500])
async def test_requeue_all_box_uploads_fallback_error(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    status_code: int,
):
    """Check `requeue_all_box_uploads()` for correct handling of the
    case where the response code is not 200, 404, or 409.

    We just check a few samples of possible other off-normal codes.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)

    file_box_api.on_requeue_all_box_uploads = respond(
        status_code, json="Some error occurred."
    )
    with pytest.raises(FileBoxClient.OperationError) as operation_err:
        await file_upload_box_client.requeue_all_box_uploads(box_id=TEST_BOX_ID)
    assert str(operation_err.value) == (
        f"Failed to requeue the failed files in FileUploadBox {TEST_BOX_ID}."
    )


@pytest.mark.parametrize(
    "operation",
    ["lock_file_upload_box", "unlock_file_upload_box", "archive_file_upload_box"],
)
async def test_state_change_503_means_the_operation_succeeded(
    config: Config,
    file_box_api: FileBoxApiMock,
    httpx_client: httpx2.AsyncClient,
    operation: str,
):
    """Test that a 503 'boxStatsUnavailable' becomes FUBStatsUnavailableError.

    The owning service recomputes the box stats after applying the state change, so
    this reports a stale stat, not a failed operation, and must be distinguishable
    from one.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)
    call = getattr(file_upload_box_client, operation)

    file_box_api.on_update_file_upload_box = respond(
        503, json={"exception_id": EXC_ID_BOX_STATS_UNAVAILABLE}
    )
    with pytest.raises(FileBoxClient.FUBStatsUnavailableError):
        await call(box_id=TEST_BOX_ID, version=0)

    # Any other 503 is still a plain failure
    file_box_api.on_update_file_upload_box = respond(
        503, json={"exception_id": "other"}
    )
    with pytest.raises(FileBoxClient.OperationError):
        await call(box_id=TEST_BOX_ID, version=0)


async def test_resize_503_is_not_a_stats_error(
    config: Config, file_box_api: FileBoxApiMock, httpx_client: httpx2.AsyncClient
):
    """Test that resize does not translate a 503 as a stats failure.

    Unlike the state changes, update_box_max_size never recomputes the box stats, so
    it cannot report one as stale.
    """
    file_upload_box_client = FileBoxClient(config=config, httpx_client=httpx_client)

    file_box_api.on_update_file_upload_box = respond(
        503, json={"exception_id": EXC_ID_BOX_STATS_UNAVAILABLE}
    )
    with pytest.raises(FileBoxClient.OperationError):
        await file_upload_box_client.resize_file_upload_box(
            box_id=TEST_BOX_ID, version=0, max_size=TEST_MAX_SIZE
        )
