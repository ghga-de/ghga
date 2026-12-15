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
"""Tests that check the REST API's behavior and auth handling"""

from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ghga_service_commons.api.testing import AsyncTestClient
from hexkit.utils import now_utc_ms_prec
from rs.config import Config
from rs.constants import (
    EXC_ID_ACCESSION_MAP_ERROR,
    EXC_ID_BOX_NOT_FOUND,
    EXC_ID_BOX_STATE_ERROR,
    EXC_ID_BOX_VERSION_OUTDATED,
    EXC_ID_FILE_UPLOAD_NOT_FOUND,
    EXC_ID_FILE_UPLOAD_STATE_ERROR,
    EXC_ID_INCOMPLETE_OR_FAILED,
    EXC_ID_REQUEUE_ERROR,
)
from rs.core.models import (
    BoxRequeueResult,
    BoxRetrievalResults,
    BoxUploadsPage,
    FileUploadWithAccession,
    GrantId,
    GrantWithBoxInfo,
    HubStorageSummary,
    ResearchDataUploadBox,
    Study,
    StudyStatus,
    UploadBoxPriorityEntry,
    UploadBoxPriorityResponse,
)
from rs.inject import prepare_rest_app
from rs.ports.inbound.priority import UploadBoxPriorityManagerPort
from rs.ports.inbound.rdub_manager import RDUBManagerPort
from rs.ports.inbound.registry import RegistryPort
from rs.ports.outbound.http import FileBoxClientPort
from tests.fixtures.utils import TEST_BOX_ID, TEST_DS_ID, TEST_MAX_SIZE

pytestmark = pytest.mark.asyncio


async def test_health(config: Config):
    """Test the health endpoint returns a 200"""
    async with (
        prepare_rest_app(config=config, registry_override=AsyncMock()) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        response = await rest_client.get("/health")
        assert response.status_code == 200


async def test_get_research_data_upload_box(
    config: Config, user_auth_headers, bad_auth_headers
):
    """Test the GET /upload-boxes/{box_id} endpoint."""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        # unauthenticated
        url = f"/upload-boxes/{TEST_BOX_ID}"
        response = await rest_client.get(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # normal response (patch mock)
        box = ResearchDataUploadBox(
            version=0,
            state="open",
            title="test",
            description="desc",
            last_changed=now_utc_ms_prec(),
            changed_by=TEST_DS_ID,
            id=TEST_BOX_ID,
            file_upload_box_id=uuid4(),
            file_upload_box_version=0,
            file_upload_box_state="open",
            storage_alias="HD",
            max_size=TEST_MAX_SIZE,
        )
        registry.rdub_manager.get_research_data_upload_box.return_value = box
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 200
        assert response.json() == box.model_dump(mode="json")

        # handle box access error from core -- we obscure this with 404 for security
        registry.reset_mock()
        registry.rdub_manager.get_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxAccessError()
        )
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 404

        # handle box not found error from core
        registry.reset_mock()
        registry.rdub_manager.get_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxNotFoundError(box_id=box.id)
        )
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 404

        # handle other exception
        registry.reset_mock()
        registry.rdub_manager.get_research_data_upload_box.side_effect = TypeError()
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 500


async def test_get_storage_overview(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the GET /storages endpoint"""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/storages"

        # unauthenticated
        response = await rest_client.get(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # normal response but user is not a data steward (no data_steward role)
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 403

        # normal response with data steward role
        summaries = [
            HubStorageSummary(
                storage_alias="HD01", total_size=1500, file_count=5, box_count=2
            ),
            HubStorageSummary(
                storage_alias="TUE01", total_size=250, file_count=1, box_count=1
            ),
        ]
        registry.rdub_manager.get_storage_overview.return_value = summaries
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == [
            summary.model_dump(mode="json") for summary in summaries
        ]

        # handle other exception
        registry.reset_mock()
        registry.rdub_manager.get_storage_overview.side_effect = TypeError()
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_get_file_state_counts(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the GET /upload-boxes/file-state-counts endpoint"""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-boxes/file-state-counts"

        # unauthenticated
        response = await rest_client.get(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # normal response but user is not a data steward (no data_steward role)
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 403

        # normal response with data steward role, not shadowed by GET /{box_id}
        box_id = uuid4()
        registry.rdub_manager.get_file_state_counts.return_value = {
            box_id: {"inbox": 2, "archived": 3}
        }
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == {str(box_id): {"inbox": 2, "archived": 3}}
        registry.rdub_manager.get_research_data_upload_box.assert_not_called()
        registry.rdub_manager.get_file_state_counts.assert_awaited_once_with(
            box_ids=None
        )

        # only the given boxes
        other_box_id = uuid4()
        registry.reset_mock()
        response = await rest_client.get(
            url,
            headers=ds_auth_headers,
            params={"box_id": [str(box_id), str(other_box_id)]},
        )
        assert response.status_code == 200
        registry.rdub_manager.get_file_state_counts.assert_awaited_once_with(
            box_ids=[box_id, other_box_id]
        )

        # too many boxes for one request
        registry.reset_mock()
        response = await rest_client.get(
            url,
            headers=ds_auth_headers,
            params={"box_id": [str(uuid4()) for _ in range(101)]},
        )
        assert response.status_code == 422
        registry.rdub_manager.get_file_state_counts.assert_not_called()

        # handle other exception
        registry.reset_mock()
        registry.rdub_manager.get_file_state_counts.side_effect = TypeError()
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_create_research_data_upload_box(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the POST /upload-boxes endpoint"""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-boxes"
        request_data = {
            "title": "Test Box",
            "description": "Test description",
            "storage_alias": "HD01",
            "max_size": TEST_MAX_SIZE,
        }

        # unauthenticated
        response = await rest_client.post(url, json=request_data)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.post(
            url, json=request_data, headers=bad_auth_headers
        )
        assert response.status_code == 401

        # normal response but user is not a data steward (no data_steward role)
        response = await rest_client.post(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 403

        # normal response with data steward role
        # Mock the rdub_manager to return a box ID
        test_box_id = uuid4()
        registry.rdub_manager.create_research_data_upload_box.return_value = test_box_id
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 201
        assert response.json() == str(test_box_id)

        # handle title collision / 409
        registry.reset_mock()
        registry.rdub_manager.create_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxTitleExistsError()
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 409
        assert response.json()["description"] == (
            "A ResearchDataUploadBox with the title 'Test Box' already exists."
        )

        # handle file box service error from core
        registry.reset_mock()
        registry.rdub_manager.create_research_data_upload_box.side_effect = (
            FileBoxClientPort.OperationError()
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 500

        # handle other exception
        registry.reset_mock()
        registry.rdub_manager.create_research_data_upload_box.side_effect = TypeError()
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 500


async def test_update_research_data_upload_box(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the PATCH /upload-boxes/{box_id} endpoint."""
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}"
        request_data = {
            "version": 0,
            "title": "Updated Title",
            "description": "Updated description",
        }

        # unauthenticated
        response = await rest_client.patch(url, json=request_data)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.patch(
            url, json=request_data, headers=bad_auth_headers
        )
        assert response.status_code == 401

        # normal response with user auth (should work for regular users too)
        rdub_manager.rdub_manager.update_research_data_upload_box.return_value = None
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 204

        # normal response with data steward auth
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.return_value = None
        response = await rest_client.patch(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 204

        # handle box access error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxAccessError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 403

        # handle box not found error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxNotFoundError(box_id=TEST_BOX_ID)
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 404

        # handle title collision / 409
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxTitleExistsError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 409
        assert response.json()["description"] == (
            "A ResearchDataUploadBox with the title 'Updated Title' already exists."
        )

        # handle version error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxVersionError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 409
        assert response.json()["exception_id"] == EXC_ID_BOX_VERSION_OUTDATED

        # handle state change error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.StateChangeError(old_state="archived", new_state="open")
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 409

        # handle box max size too low error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxMaxSizeTooLowError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 409

        # handle file box service error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            FileBoxClientPort.OperationError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 500

        # make sure the API translates the BoxIncompleteOrFailedError correctly
        rdub_manager.reset_mock()
        incomplete_uploads = [uuid4(), uuid4()]
        need_attention = [uuid4()]
        not_uploaded = [uuid4(), uuid4()]
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxIncompleteOrFailedError(
                incomplete_uploads=incomplete_uploads,
                need_attention=need_attention,
                not_uploaded=not_uploaded,
            )
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 409
        body = response.json()
        assert body["exception_id"] == EXC_ID_INCOMPLETE_OR_FAILED
        assert body["data"]["incomplete_uploads"] == [
            str(fid) for fid in incomplete_uploads
        ]
        assert body["data"]["need_attention"] == [str(fid) for fid in need_attention]
        assert body["data"]["not_uploaded"] == [str(fid) for fid in not_uploaded]

        # the response holds the list of missing files even when there are none
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxIncompleteOrFailedError(
                incomplete_uploads=incomplete_uploads, need_attention=[]
            )
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 409
        assert response.json()["data"]["not_uploaded"] == []

        # handle other exception
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            TypeError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 500

        # force=True is forwarded to the manager
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = None
        rdub_manager.rdub_manager.update_research_data_upload_box.return_value = None
        response = await rest_client.patch(
            url,
            json={**request_data, "force": True},
            headers=ds_auth_headers,
        )
        assert response.status_code == 204
        call_kwargs = (
            rdub_manager.rdub_manager.update_research_data_upload_box.call_args.kwargs
        )
        assert call_kwargs["force"] is True


async def test_grant_upload_access(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the POST /upload-grants endpoint"""
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-grants"
        request_data = {
            "user_id": str(uuid4()),
            "iva_id": str(uuid4()),
            "box_id": str(TEST_BOX_ID),
            "valid_from": now_utc_ms_prec().isoformat(),
            "valid_until": (now_utc_ms_prec() + timedelta(minutes=180)).isoformat(),
        }

        # unauthenticated
        response = await rest_client.post(url, json=request_data)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.post(
            url, json=request_data, headers=bad_auth_headers
        )
        assert response.status_code == 401

        # normal response but user is not a data steward (no data_steward role)
        response = await rest_client.post(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 403

        # normal response with data steward role
        test_grant_id = uuid4()
        rdub_manager.rdub_manager.grant_upload_access.return_value = GrantId(
            id=test_grant_id
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 201
        assert response.json() == {"id": str(test_grant_id)}

        # handle other exception
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.grant_upload_access.side_effect = TypeError()
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 500


async def test_list_upload_box_files(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the GET /upload-boxes/{box_id}/uploads endpoint."""
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}/uploads"

        # unauthenticated
        response = await rest_client.get(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # normal response with user auth
        file_list = [
            FileUploadWithAccession(
                id=uuid4(),
                box_id=TEST_BOX_ID,
                storage_alias="HD01",
                bucket_id="inbox",
                object_id=uuid4(),
                alias=f"test{i}",
                decrypted_sha256=f"checksum{i}",
                decrypted_size=1000 + i * 100,
                encrypted_size=1100 + i * 100,
                part_size=100,
                state="archived",
                state_updated=now_utc_ms_prec(),
            )
            for i in range(3)
        ]

        # Set the RDUBManager's get_upload_box_files method to return the desired value
        file_list_json = [file.model_dump(mode="json") for file in file_list]
        page_json = {"items": file_list_json, "total_count": len(file_list)}
        rdub_manager.rdub_manager.get_upload_box_files.return_value = BoxUploadsPage(
            items=file_list, total_count=len(file_list)
        )
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 200
        assert response.json() == page_json

        # normal response with data steward auth
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == page_json

        # Verify that the skip/limit query params are passed to the RDUBManager
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.get_upload_box_files.return_value = BoxUploadsPage(
            items=file_list, total_count=len(file_list)
        )
        response = await rest_client.get(
            url, headers=user_auth_headers, params={"skip": 2, "limit": 10}
        )
        assert response.status_code == 200
        _, kwargs = rdub_manager.rdub_manager.get_upload_box_files.call_args
        assert kwargs["skip"] == 2
        assert kwargs["limit"] == 10
        # No sort specified, so it defaults to alias ascending
        assert kwargs["sort"] == ["alias"]
        # with_checksums defaults to False when not specified
        assert kwargs["with_checksums"] is False

        # Verify that a comma-separated sort value is split and passed to the RDUBManager
        #  also check that `with_checksums` is sent to the RDUBManager
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.get_upload_box_files.return_value = BoxUploadsPage(
            items=file_list, total_count=len(file_list)
        )
        response = await rest_client.get(
            url,
            headers=user_auth_headers,
            params={"sort": "alias,-state", "with_checksums": "true"},
        )
        assert response.status_code == 200
        _, kwargs = rdub_manager.rdub_manager.get_upload_box_files.call_args
        assert kwargs["sort"] == ["alias", "-state"]
        assert kwargs["with_checksums"] is True

        # Verify that the accession is accepted as a sort field, even though it is not
        # a field of the file uploads as provided by the file box service
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.get_upload_box_files.return_value = BoxUploadsPage(
            items=file_list, total_count=len(file_list)
        )
        response = await rest_client.get(
            url, headers=user_auth_headers, params={"sort": "-accession,alias"}
        )
        assert response.status_code == 200
        _, kwargs = rdub_manager.rdub_manager.get_upload_box_files.call_args
        assert kwargs["sort"] == ["-accession", "alias"]

        # handle box access error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.get_upload_box_files.side_effect = (
            RDUBManagerPort.BoxAccessError()
        )
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 403

        # handle box not found error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.get_upload_box_files.side_effect = (
            RDUBManagerPort.BoxNotFoundError(box_id=TEST_BOX_ID)
        )
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 404

        # handle other exception (including FileBoxClient errors that bubble up)
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.get_upload_box_files.side_effect = TypeError()
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 500


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 1001},
        {"limit": -1},
        {"skip": -1},
        {"sort": "bogus_field"},
        {"sort": "-bogus_field"},
        {"sort": "alias,bogus_field"},
        {"sort": "-"},
        {"sort": "alias,"},
        {"sort": ",state"},
    ],
)
async def test_list_upload_box_files_invalid_params(
    config: Config, user_auth_headers, params: dict
):
    """Test that out-of-range skip/limit values and invalid sort specs on the file
    list endpoint return 422.
    """
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}/uploads"
        response = await rest_client.get(url, headers=user_auth_headers, params=params)
        assert response.status_code == 422


async def test_revoke_upload_access_grant(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the DELETE /upload-grants/{grant_id} endpoint"""
    rdub_manager = AsyncMock()
    test_grant_id = uuid4()

    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-grants/{test_grant_id}"

        # unauthenticated
        response = await rest_client.delete(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.delete(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # normal response but user is not a data steward (no data_steward role)
        response = await rest_client.delete(url, headers=user_auth_headers)
        assert response.status_code == 403

        # normal response with data steward role
        rdub_manager.rdub_manager.revoke_upload_access_grant.return_value = None
        response = await rest_client.delete(url, headers=ds_auth_headers)
        assert response.status_code == 204

        # handle grant not found error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.revoke_upload_access_grant.side_effect = (
            RDUBManagerPort.GrantNotFoundError(grant_id=test_grant_id)
        )
        response = await rest_client.delete(url, headers=ds_auth_headers)
        assert response.status_code == 404

        # handle other exception
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.revoke_upload_access_grant.side_effect = TypeError()
        response = await rest_client.delete(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_get_upload_access_grants_auth_guard(config: Config, bad_auth_headers):
    """Test auth guarding for GET /upload-grants."""
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-grants"

        response = await rest_client.get(url)
        assert response.status_code == 401

        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401


async def test_get_upload_access_grants_user_implicit_own(
    config: Config, user_auth_headers
):
    """Test that regular users can fetch their own grants without user_id filter."""
    rdub_manager = AsyncMock()
    rdub_manager.rdub_manager.get_upload_access_grants.return_value = []

    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-grants"
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 200
        rdub_manager.rdub_manager.get_upload_access_grants.assert_awaited_once_with(
            user_id=TEST_DS_ID,
            iva_id=None,
            box_id=None,
            valid=None,
        )


async def test_get_upload_access_grants_user_explicit_own(
    config: Config, user_auth_headers
):
    """Test that regular users can fetch their own grants with explicit user_id."""
    rdub_manager = AsyncMock()
    rdub_manager.rdub_manager.get_upload_access_grants.return_value = []

    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-grants"
        response = await rest_client.get(
            url,
            headers=user_auth_headers,
            params={"user_id": str(TEST_DS_ID), "valid": "true"},
        )
        assert response.status_code == 200
        rdub_manager.rdub_manager.get_upload_access_grants.assert_awaited_once_with(
            user_id=TEST_DS_ID,
            iva_id=None,
            box_id=None,
            valid=True,
        )


async def test_get_upload_access_grants_user_other_user_forbidden(
    config: Config, user_auth_headers
):
    """Test that regular users cannot fetch grants belonging to other users."""
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-grants"
        response = await rest_client.get(
            url,
            headers=user_auth_headers,
            params={"user_id": str(uuid4())},
        )
        assert response.status_code == 403
        rdub_manager.rdub_manager.get_upload_access_grants.assert_not_called()


async def test_get_upload_access_grants_steward_can_query_all_and_filtered(
    config: Config, ds_auth_headers
):
    """Test that data stewards can query all grants and apply arbitrary filters."""
    rdub_manager = AsyncMock()
    test_grants = [
        GrantWithBoxInfo(
            id=uuid4(),
            user_id=uuid4(),
            iva_id=uuid4(),
            box_id=TEST_BOX_ID,
            created=now_utc_ms_prec(),
            valid_from=now_utc_ms_prec(),
            valid_until=now_utc_ms_prec() + timedelta(days=7),
            user_name="Test User",
            user_email="test@example.com",
            user_title="Dr.",
            box_title="Test Box",
            box_description="Test box description",
            box_state="open",
            box_version=0,
        )
    ]
    rdub_manager.rdub_manager.get_upload_access_grants.return_value = test_grants

    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-grants"

        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == [
            grant.model_dump(mode="json") for grant in test_grants
        ]

        response = await rest_client.get(
            url,
            headers=ds_auth_headers,
            params={"user_id": str(uuid4()), "valid": "true"},
        )
        assert response.status_code == 200


async def test_get_upload_access_grants_maps_unexpected_errors_to_500(
    config: Config, ds_auth_headers
):
    """Test that unexpected manager errors are mapped to HTTP 500."""
    rdub_manager = AsyncMock()
    rdub_manager.rdub_manager.get_upload_access_grants.side_effect = TypeError()

    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-grants"
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_get_boxes(
    config: Config,
    ds_auth_headers: dict[str, str],
    user_auth_headers: dict[str, str],
):
    """Test GET /upload-boxes endpoint."""
    rdub_manager = AsyncMock()

    # Create test boxes
    test_boxes = [
        ResearchDataUploadBox(
            version=0,
            id=uuid4(),
            state="open",
            title="Box A",
            description="Description A",
            last_changed=now_utc_ms_prec(),
            changed_by=TEST_DS_ID,
            file_upload_box_id=uuid4(),
            file_upload_box_version=0,
            file_upload_box_state="open",
            storage_alias="HD01",
            max_size=TEST_MAX_SIZE,
        ),
        ResearchDataUploadBox(
            version=0,
            id=uuid4(),
            state="open",
            title="Box B",
            description="Description B",
            last_changed=now_utc_ms_prec(),
            changed_by=TEST_DS_ID,
            file_upload_box_id=uuid4(),
            file_upload_box_version=0,
            file_upload_box_state="open",
            storage_alias="HD01",
            max_size=TEST_MAX_SIZE,
        ),
    ]

    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-boxes"

        # Test successful data steward request
        rdub_manager.rdub_manager.get_research_data_upload_boxes.return_value = (
            BoxRetrievalResults(count=2, boxes=test_boxes)
        )
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        response_data = response.json()
        assert response_data["count"] == 2
        assert len(response_data["boxes"]) == 2
        assert response_data["boxes"][0]["title"] == "Box A"
        assert response_data["boxes"][1]["title"] == "Box B"

        # Test with non-data steward (regular user)
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.get_research_data_upload_boxes.return_value = (
            BoxRetrievalResults(count=1, boxes=[test_boxes[0]])
        )
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 200
        response_data = response.json()
        assert response_data["count"] == 1
        assert len(response_data["boxes"]) == 1

        # Test locked parameter filtering
        rdub_manager.reset_mock()
        locked_box = test_boxes[0].model_copy(update={"locked": True})
        rdub_manager.rdub_manager.get_research_data_upload_boxes.return_value = (
            BoxRetrievalResults(count=1, boxes=[locked_box])
        )
        response = await rest_client.get(
            url, headers=ds_auth_headers, params={"state": "locked"}
        )
        assert response.status_code == 200
        response_data = response.json()
        assert response_data["count"] == 1
        assert len(response_data["boxes"]) == 1

        # Verify rdub_manager was called with state="locked"
        call_args = rdub_manager.rdub_manager.get_research_data_upload_boxes.call_args
        assert call_args.kwargs["state"] == "locked"

        # Test locked=false parameter
        rdub_manager.reset_mock()
        unlocked_box = test_boxes[1].model_copy(update={"locked": False})
        rdub_manager.rdub_manager.get_research_data_upload_boxes.return_value = (
            BoxRetrievalResults(count=1, boxes=[unlocked_box])
        )
        response = await rest_client.get(
            url, headers=ds_auth_headers, params={"state": "open"}
        )
        assert response.status_code == 200
        call_args = rdub_manager.rdub_manager.get_research_data_upload_boxes.call_args
        assert call_args.kwargs["state"] == "open"

        # Test other exception
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.get_research_data_upload_boxes.side_effect = (
            ValueError("Test error")
        )
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 500


@pytest.mark.parametrize(
    "params",
    [
        {"skip": -1},
        {"skip": "abc"},
        {"limit": -1},
        {"limit": "abc"},
    ],
)
async def test_get_boxes_bad_parameters(config: Config, ds_auth_headers, params):
    """Test the GET /upload-boxes endpoint with bad parameters but valid auth context"""
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-boxes"
        response = await rest_client.get(url, headers=ds_auth_headers, params=params)
        assert response.status_code == 422


async def test_archive_via_update_endpoint(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test archiving a box through the PATCH /upload-boxes/{box_id} endpoint"""
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}"
        request_data = {"version": 1, "state": "archived"}

        # unauthenticated
        response = await rest_client.patch(url, json=request_data)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.patch(
            url, json=request_data, headers=bad_auth_headers
        )
        assert response.status_code == 401

        # normal response but user is not a data steward (regular users can't archive)
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.BoxAccessError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 403

        # normal response with data steward role
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = None
        rdub_manager.rdub_manager.update_research_data_upload_box.return_value = None
        response = await rest_client.patch(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 204

        # handle archival prerequisites error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            RDUBManagerPort.ArchivalPrereqsError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 409

        # handle other exception
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.update_research_data_upload_box.side_effect = (
            TypeError()
        )
        response = await rest_client.patch(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 500


async def test_submit_accession_map(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the POST /upload-boxes/{box_id}/accessions endpoint"""
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}/file-ids"
        request_data = {
            "box_version": 0,
            "mapping": {"GHGAF001": str(uuid4()), "GHGAF002": str(uuid4())},
            "study_id": "GHGA-STUDY-001",
        }

        # unauthenticated
        response = await rest_client.post(url, json=request_data)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.post(
            url, json=request_data, headers=bad_auth_headers
        )
        assert response.status_code == 401

        # normal response but user is not a data steward (no data_steward role)
        response = await rest_client.post(
            url, json=request_data, headers=user_auth_headers
        )
        assert response.status_code == 403

        # normal response with data steward role
        rdub_manager.rdub_manager.store_accession_map.return_value = None
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 204

        # Make sure file ID problems net us a 400 status code
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.store_accession_map.side_effect = (
            RDUBManagerPort.AccessionMapError(
                "duplicate", error_type="duplicate_file_ids"
            )
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 400
        assert response.json()["exception_id"] == EXC_ID_ACCESSION_MAP_ERROR
        assert response.json()["data"]["error_type"] == "duplicate_file_ids"

        # Make sure an archived box or accession conflict return a 409
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.store_accession_map.side_effect = (
            RDUBManagerPort.AccessionMapError("archived", error_type="archived")
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 409
        assert response.json()["exception_id"] == EXC_ID_ACCESSION_MAP_ERROR
        assert response.json()["data"]["error_type"] == "archived"

        # handle box not found error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.store_accession_map.side_effect = (
            RDUBManagerPort.BoxNotFoundError(box_id=TEST_BOX_ID)
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 404

        # handle version error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.store_accession_map.side_effect = (
            RDUBManagerPort.BoxVersionError()
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 409
        assert response.json()["exception_id"] == EXC_ID_BOX_VERSION_OUTDATED

        # handle accession conflict - immutable mapping would be overwritten
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.store_accession_map.side_effect = (
            RDUBManagerPort.AccessionMapError(
                "conflict",
                error_type="accession_conflict",
                conflicting_accessions=["GHGAF001", "GHGAF002"],
            )
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 409
        body = response.json()
        assert body["exception_id"] == EXC_ID_ACCESSION_MAP_ERROR
        assert body["data"]["error_type"] == "accession_conflict"
        assert body["data"]["conflicting_accessions"] == ["GHGAF001", "GHGAF002"]
        assert body["data"]["affected_file_ids"] == []

        # handle other exception
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.store_accession_map.side_effect = TypeError()
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 500


@pytest.mark.parametrize(
    "error_kwargs,expected_data",
    [
        (
            {"error_type": "archived"},
            {
                "error_type": "archived",
                "conflicting_accessions": [],
                "unknown_accessions": [],
                "affected_file_ids": [],
            },
        ),
        (
            {
                "error_type": "duplicate_file_ids",
                "affected_file_ids": ["file-1", "file-2"],
            },
            {
                "error_type": "duplicate_file_ids",
                "conflicting_accessions": [],
                "unknown_accessions": [],
                "affected_file_ids": ["file-1", "file-2"],
            },
        ),
        (
            {
                "error_type": "unknown_file_ids",
                "affected_file_ids": ["file-3"],
            },
            {
                "error_type": "unknown_file_ids",
                "conflicting_accessions": [],
                "unknown_accessions": [],
                "affected_file_ids": ["file-3"],
            },
        ),
        (
            {
                "error_type": "unmapped_file_ids",
                "affected_file_ids": ["file-4", "file-5"],
            },
            {
                "error_type": "unmapped_file_ids",
                "conflicting_accessions": [],
                "unknown_accessions": [],
                "affected_file_ids": ["file-4", "file-5"],
            },
        ),
        (
            {
                "error_type": "accession_conflict",
                "conflicting_accessions": ["GHGAF001", "GHGAF002"],
            },
            {
                "error_type": "accession_conflict",
                "conflicting_accessions": ["GHGAF001", "GHGAF002"],
                "unknown_accessions": [],
                "affected_file_ids": [],
            },
        ),
        (
            {
                "error_type": "unknown_accessions",
                "unknown_accessions": ["GHGAF001", "GHGAF002"],
            },
            {
                "error_type": "unknown_accessions",
                "conflicting_accessions": [],
                "unknown_accessions": ["GHGAF001", "GHGAF002"],
                "affected_file_ids": [],
            },
        ),
    ],
)
async def test_accession_map_error_translation(
    config: Config,
    ds_auth_headers,
    error_kwargs,
    expected_data,
):
    """Test that every AccessionMapError permutation translates to an
    HttpAccessionMapError with the correct status code (409 for conflict/archived,
    400 for file ID errors),
    the correct exception_id, and the correct populated data fields.
    """
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}/file-ids"
        request_data = {
            "box_version": 0,
            "mapping": {"GHGAF001": str(uuid4()), "GHGAF002": str(uuid4())},
            "study_id": "GHGA-STUDY-001",
        }
        rdub_manager.rdub_manager.store_accession_map.side_effect = (
            RDUBManagerPort.AccessionMapError("", **error_kwargs)
        )
        response = await rest_client.post(
            url, json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == (
            409
            if error_kwargs["error_type"] in {"archived", "accession_conflict"}
            else 400
        )
        body = response.json()
        assert body["exception_id"] == EXC_ID_ACCESSION_MAP_ERROR
        assert body["data"] == expected_data


@pytest.mark.parametrize(
    "blank_field",
    ["title", "description", "storage_alias"],
)
async def test_create_box_rejects_blank_fields(
    config: Config, ds_auth_headers, blank_field: str
):
    """Test that whitespace-only values for title, description, and storage_alias
    are rejected with a 422.
    """
    base_data = {
        "title": "Test Box",
        "description": "Test description",
        "storage_alias": "HD01",
        "max_size": TEST_MAX_SIZE,
    }
    request_data = {**base_data, blank_field: "   "}
    async with (
        prepare_rest_app(config=config, registry_override=AsyncMock()) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        response = await rest_client.post(
            "/upload-boxes", json=request_data, headers=ds_auth_headers
        )
        assert response.status_code == 422


@pytest.mark.parametrize(
    "request_body",
    [
        {"version": 0, "state": "locked", "max_size": TEST_MAX_SIZE},
        {"version": 0, "max_size": 0},
        {"version": 0, "max_size": -1},
    ],
)
async def test_update_box_invalid_request_body(
    config: Config, ds_auth_headers, request_body
):
    """Test that the PATCH /upload-boxes endpoint rejects invalid request bodies with
    422.

    Covers two model-level constraints: state and max_size are mutually exclusive,
    and max_size must be a positive integer when provided.
    """
    async with (
        prepare_rest_app(config=config, registry_override=AsyncMock()) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}"
        response = await rest_client.patch(
            url, json=request_body, headers=ds_auth_headers
        )
        assert response.status_code == 422


async def test_delete_file_upload(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test that the DELETE /upload-boxes/{box_id}/uploads/{file_id} endpoint makes a
    call to the correct RDUBManager method and returns a 204.
    """
    rdub_manager = AsyncMock()
    test_file_id = uuid4()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}/uploads/{test_file_id}"

        # unauthenticated
        response = await rest_client.delete(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.delete(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # normal response with user auth (endpoint is accessible to non-DS users)
        rdub_manager.rdub_manager.delete_file_upload.return_value = None
        response = await rest_client.delete(url, headers=user_auth_headers)
        rdub_manager.rdub_manager.delete_file_upload.assert_awaited_once()
        assert response.status_code == 204

        # normal response with data steward auth
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.delete_file_upload.reset_mock()
        response = await rest_client.delete(url, headers=ds_auth_headers)
        rdub_manager.rdub_manager.delete_file_upload.assert_awaited_once()
        assert response.status_code == 204


async def test_delete_research_data_upload_box(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the DELETE /upload-boxes/{box_id} endpoint: auth guarding, the happy path,
    and that the version query param is forwarded to the manager.
    """
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}"
        params = {"version": 3}

        # unauthenticated requests should get a 401
        response = await rest_client.delete(url, params=params)
        assert response.status_code == 401

        # Verify that invalid credentials net a 401 too
        response = await rest_client.delete(
            url, params=params, headers=bad_auth_headers
        )
        assert response.status_code == 401

        # Verify that attempts by regular users are rejected with a 403
        response = await rest_client.delete(
            url, params=params, headers=user_auth_headers
        )
        assert response.status_code == 403

        # Make sure box version is required
        response = await rest_client.delete(url, headers=ds_auth_headers)
        assert response.status_code == 422

        # happy path with data steward role
        rdub_manager.rdub_manager.delete_research_data_upload_box.return_value = None
        response = await rest_client.delete(url, params=params, headers=ds_auth_headers)
        assert response.status_code == 204
        call_kwargs = (
            rdub_manager.rdub_manager.delete_research_data_upload_box.call_args.kwargs
        )
        assert call_kwargs["box_id"] == TEST_BOX_ID
        assert call_kwargs["version"] == 3


@pytest.mark.parametrize(
    "core_error, status_code, exception_id",
    [
        (RDUBManagerPort.BoxNotFoundError(box_id=TEST_BOX_ID), 404, None),
        (RDUBManagerPort.BoxVersionError(), 409, EXC_ID_BOX_VERSION_OUTDATED),
        (
            RDUBManagerPort.BoxStateError(operation="delete the box", state="archived"),
            409,
            EXC_ID_BOX_STATE_ERROR,
        ),
        (TypeError(), 500, None),
    ],
    ids=["BoxNotFoundError", "BoxVersionError", "BoxStateError", "RandomError"],
)
async def test_delete_research_data_upload_box_error_translation(
    config: Config,
    ds_auth_headers,
    core_error: Exception,
    status_code: int,
    exception_id: str | None,
):
    """Test that the DELETE /upload-boxes/{box_id} endpoint translates core errors to
    the correct status codes and exception_ids.
    """
    rdub_manager = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}"
        params = {"version": 0}
        rdub_manager.rdub_manager.delete_research_data_upload_box.side_effect = (
            core_error
        )

        response = await rest_client.delete(url, params=params, headers=ds_auth_headers)

        assert response.status_code == status_code
        if exception_id is not None:
            assert response.json()["exception_id"] == exception_id

        # Make sure that 'state' is included in BoxStateError translation
        if isinstance(core_error, RDUBManagerPort.BoxStateError):
            assert response.json()["data"]["state"] == core_error.state


async def test_delete_file_upload_error_translation(config: Config, user_auth_headers):
    """Test that the DELETE /upload-boxes/{box_id}/uploads/{file_id} endpoint translates
    errors as expected.
    """
    rdub_manager = AsyncMock()
    test_file_id = uuid4()
    async with (
        prepare_rest_app(config=config, registry_override=rdub_manager) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/upload-boxes/{TEST_BOX_ID}/uploads/{test_file_id}"

        # handle box access error from core
        rdub_manager.rdub_manager.delete_file_upload.side_effect = (
            RDUBManagerPort.BoxAccessError()
        )
        response = await rest_client.delete(url, headers=user_auth_headers)
        assert response.status_code == 403

        # handle box not found error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.delete_file_upload.side_effect = (
            RDUBManagerPort.BoxNotFoundError(box_id=TEST_BOX_ID)
        )
        response = await rest_client.delete(url, headers=user_auth_headers)
        assert response.status_code == 404

        # handle box state error from core
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.delete_file_upload.side_effect = (
            RDUBManagerPort.BoxStateError(operation="delete box", state="locked")
        )
        response = await rest_client.delete(url, headers=user_auth_headers)
        assert response.status_code == 409

        # handle other exception
        rdub_manager.reset_mock()
        rdub_manager.rdub_manager.delete_file_upload.side_effect = TypeError()
        response = await rest_client.delete(url, headers=user_auth_headers)
        assert response.status_code == 500


def _make_study(study_id: str) -> Study:
    """Build a Study for use in the studies endpoint tests."""
    return Study(
        id=study_id,
        title=f"Title of {study_id}",
        description=f"Description of {study_id}",
        types=["genomics"],
        affiliations=["EMBL"],
        status=StudyStatus.ARCHIVED,
        created_by=TEST_DS_ID,
    )


async def test_get_study(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the GET /studies/{study_id} endpoint (data steward only)."""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/studies/GHGAS_test"

        # unauthenticated
        response = await rest_client.get(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # a non-steward user is not authorized
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 403
        registry.get_study.assert_not_called()

        # normal response for a data steward
        study = _make_study("GHGAS_test")
        registry.get_study.return_value = study
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == study.model_dump(mode="json")
        registry.get_study.assert_awaited_once_with("GHGAS_test")

        # study not found is translated to a 404
        registry.reset_mock()
        registry.get_study.side_effect = RegistryPort.StudyNotFoundError(
            study_id="GHGAS_test"
        )
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 404

        # unexpected errors are translated to a 500
        registry.reset_mock()
        registry.get_study.side_effect = TypeError()
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_get_studies(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the GET /studies endpoint, including the with_unmapped_files filter."""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/studies"

        # unauthenticated
        response = await rest_client.get(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # a non-steward user is not authorized
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 403
        registry.get_studies.assert_not_called()

        # normal response for a data steward (no filter -> with_unmapped_files False)
        studies = [_make_study("GHGAS_a"), _make_study("GHGAS_b")]
        studies_json = [study.model_dump(mode="json") for study in studies]
        registry.get_studies.return_value = studies
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == studies_json
        registry.get_studies.assert_awaited_once_with(with_unmapped_files=False)

        # the with_unmapped_files filter is forwarded to the core
        registry.reset_mock()
        registry.get_studies.return_value = studies[:1]
        response = await rest_client.get(
            url, headers=ds_auth_headers, params={"with_unmapped_files": "true"}
        )
        assert response.status_code == 200
        assert response.json() == studies_json[:1]
        registry.get_studies.assert_awaited_once_with(with_unmapped_files=True)

        # unexpected errors are translated to a 500
        registry.reset_mock()
        registry.get_studies.side_effect = TypeError()
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_get_accession_map(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the GET /studies/{study_id}/file-ids endpoint (data steward only)."""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/studies/GHGAS_test/file-ids"

        # unauthenticated
        response = await rest_client.get(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # a non-steward user is not authorized
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 403
        registry.file_controller.get_accession_map.assert_not_called()

        # normal response for a data steward, with mapped and unmapped accessions
        file_id = uuid4()
        registry.get_study.return_value = _make_study("GHGAS_test")
        registry.file_controller.get_accession_map.return_value = {
            "GHGAF_mapped": file_id,
            "GHGAF_unmapped": None,
        }
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == {
            "GHGAF_mapped": str(file_id),
            "GHGAF_unmapped": None,
        }
        registry.get_study.assert_awaited_once_with("GHGAS_test")
        registry.file_controller.get_accession_map.assert_awaited_once_with(
            study_id="GHGAS_test"
        )

        # a missing study is translated to a 404 and the map is not fetched
        registry.reset_mock()
        registry.get_study.side_effect = RegistryPort.StudyNotFoundError(
            study_id="GHGAS_test"
        )
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 404
        registry.file_controller.get_accession_map.assert_not_called()

        # unexpected errors are translated to a 500
        registry.reset_mock()
        registry.get_study.side_effect = TypeError()
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_requeue_single_file_upload_happy(config: Config, ds_auth_headers):
    """Test that the `POST /rpc/upload-boxes/{box_id}/uploads/{file_id}/requeue` endpoint works in the happy case.

    Check the following:
    - The response status code is 204
    - The response payload is empty
    - The core method `requeue_single_file_upload()` is called correctly.
    """
    registry = AsyncMock()
    test_file_id = uuid4()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/rpc/upload-boxes/{TEST_BOX_ID}/uploads/{test_file_id}/requeue"

        registry.rdub_manager.requeue_single_file_upload.return_value = None
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 204
        assert not response.content

        # The requesting Data Steward's ID is forwarded for the audit record
        registry.rdub_manager.requeue_single_file_upload.assert_awaited_once_with(
            box_id=TEST_BOX_ID, file_id=test_file_id, data_steward_id=TEST_DS_ID
        )


async def test_requeue_single_file_upload_is_ds_only(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Verify that only Data Stewards can use the
    `POST /rpc/upload-boxes/{box_id}/uploads/{file_id}/requeue` endpoint.
    """
    registry = AsyncMock()
    test_file_id = uuid4()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/rpc/upload-boxes/{TEST_BOX_ID}/uploads/{test_file_id}/requeue"
        registry.rdub_manager.requeue_single_file_upload.return_value = None

        # unauthenticated
        response = await rest_client.post(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.post(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # regular users are rejected with a 403
        response = await rest_client.post(url, headers=user_auth_headers)
        assert response.status_code == 403

        # None of the above should have reached the core
        registry.rdub_manager.requeue_single_file_upload.assert_not_awaited()

        # Data Stewards are allowed
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 204
        registry.rdub_manager.requeue_single_file_upload.assert_awaited_once()


async def test_requeue_single_file_upload_error_translation(
    config: Config, ds_auth_headers
):
    """Test the core-to-HTTP Response error translation in the
    `POST /rpc/upload-boxes/{box_id}/uploads/{file_id}/requeue` endpoint.
    """
    registry = AsyncMock()
    test_file_id = uuid4()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/rpc/upload-boxes/{TEST_BOX_ID}/uploads/{test_file_id}/requeue"

        # handle box not found error from core
        registry.rdub_manager.requeue_single_file_upload.side_effect = (
            RDUBManagerPort.BoxNotFoundError(box_id=TEST_BOX_ID)
        )
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 404
        assert response.json()["exception_id"] == EXC_ID_BOX_NOT_FOUND

        # handle box state error from core (the box is archived)
        registry.reset_mock()
        registry.rdub_manager.requeue_single_file_upload.side_effect = (
            RDUBManagerPort.BoxStateError(
                operation="requeue file uploads", state="archived"
            )
        )
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 409
        assert response.json()["exception_id"] == EXC_ID_BOX_STATE_ERROR
        assert response.json()["data"]["state"] == "archived"

        # handle file upload not found error from core
        registry.reset_mock()
        registry.rdub_manager.requeue_single_file_upload.side_effect = (
            RDUBManagerPort.FileUploadNotFoundError(file_id=test_file_id)
        )
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 404
        assert response.json()["exception_id"] == EXC_ID_FILE_UPLOAD_NOT_FOUND
        assert response.json()["data"]["file_id"] == str(test_file_id)

        # handle file upload state error from core - the reason is relayed to the client
        registry.reset_mock()
        state_error = RDUBManagerPort.FileUploadStateError(
            f"Cannot requeue FileUpload {test_file_id} because it isn't in the"
            + " 'failed_interrogation' state."
        )
        registry.rdub_manager.requeue_single_file_upload.side_effect = state_error
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 409
        assert response.json()["exception_id"] == EXC_ID_FILE_UPLOAD_STATE_ERROR
        assert response.json()["data"]["file_id"] == str(test_file_id)
        assert response.json()["description"] == str(state_error)

        # handle requeue error from core - the reason is relayed to the client
        registry.reset_mock()
        requeue_error = RDUBManagerPort.RequeueError(
            f"Cannot requeue FileUpload {test_file_id} because its uploaded object"
            + " is no longer in the inbox."
        )
        registry.rdub_manager.requeue_single_file_upload.side_effect = requeue_error
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 500
        assert response.json()["exception_id"] == EXC_ID_REQUEUE_ERROR
        assert response.json()["data"]["file_id"] == str(test_file_id)
        assert response.json()["description"] == str(requeue_error)

        # handle other exception
        registry.reset_mock()
        registry.rdub_manager.requeue_single_file_upload.side_effect = TypeError()
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 500


@pytest.mark.parametrize(
    "requeued_count, skipped_count", [(0, 0), (2, 0), (0, 2), (2, 2)]
)
async def test_requeue_whole_box_uploads_happy(
    config: Config, ds_auth_headers, requeued_count: int, skipped_count: int
):
    """Test that the `POST /rpc/upload-boxes/{box_id}/requeue` endpoint works in the happy case.

    Check the following:
    - The response status code is 200
    - The response payload contains an instance of BoxRequeueResults which matches
      whatever the core returned.
    - The core method `requeue_all_box_uploads()` is called correctly.
    """
    registry = AsyncMock()
    results = BoxRequeueResult(
        requeued=[uuid4() for _ in range(requeued_count)],
        skipped=[uuid4() for _ in range(skipped_count)],
    )
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/rpc/upload-boxes/{TEST_BOX_ID}/requeue"

        registry.rdub_manager.requeue_all_box_uploads.return_value = results
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == results.model_dump(mode="json")

        # The requesting Data Steward's ID is forwarded for the audit record
        registry.rdub_manager.requeue_all_box_uploads.assert_awaited_once_with(
            box_id=TEST_BOX_ID, data_steward_id=TEST_DS_ID
        )


async def test_requeue_whole_box_uploads_is_ds_only(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Verify that only Data Stewards can use the
    `POST /rpc/upload-boxes/{box_id}/requeue` endpoint.
    """
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/rpc/upload-boxes/{TEST_BOX_ID}/requeue"
        registry.rdub_manager.requeue_all_box_uploads.return_value = BoxRequeueResult(
            requeued=[], skipped=[]
        )

        # unauthenticated
        response = await rest_client.post(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.post(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # regular users are rejected with a 403
        response = await rest_client.post(url, headers=user_auth_headers)
        assert response.status_code == 403

        # None of the above should have reached the core
        registry.rdub_manager.requeue_all_box_uploads.assert_not_awaited()

        # Data Stewards are allowed
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 200
        registry.rdub_manager.requeue_all_box_uploads.assert_awaited_once()


async def test_requeue_whole_box_uploads_error_translation(
    config: Config, ds_auth_headers
):
    """Test the core-to-HTTP Response error translation in the
    `POST /rpc/upload-boxes/{box_id}/requeue` endpoint works in the happy case.
    """
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = f"/rpc/upload-boxes/{TEST_BOX_ID}/requeue"

        # handle box not found error from core
        registry.rdub_manager.requeue_all_box_uploads.side_effect = (
            RDUBManagerPort.BoxNotFoundError(box_id=TEST_BOX_ID)
        )
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 404
        assert response.json()["exception_id"] == EXC_ID_BOX_NOT_FOUND

        # handle box state error from core (the box is archived)
        registry.reset_mock()
        registry.rdub_manager.requeue_all_box_uploads.side_effect = (
            RDUBManagerPort.BoxStateError(
                operation="requeue file uploads", state="archived"
            )
        )
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 409
        assert response.json()["exception_id"] == EXC_ID_BOX_STATE_ERROR
        assert response.json()["data"]["state"] == "archived"

        # handle other exception
        registry.reset_mock()
        registry.rdub_manager.requeue_all_box_uploads.side_effect = TypeError()
        response = await rest_client.post(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_get_upload_box_priority(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the GET /upload-box-priority endpoint"""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-box-priority"

        # unauthenticated
        response = await rest_client.get(url)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.get(url, headers=bad_auth_headers)
        assert response.status_code == 401

        # normal response but user is not a data steward (no data_steward role)
        response = await rest_client.get(url, headers=user_auth_headers)
        assert response.status_code == 403
        registry.priority_manager.get_priority.assert_not_called()

        # normal response with data steward role, before the first list is stored
        registry.priority_manager.get_priority.return_value = (
            UploadBoxPriorityResponse.from_priority(None)
        )
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == {
            "version": 0,
            "changed_by": None,
            "last_changed": None,
            "reordered_by": None,
            "reordered_at": None,
            "entries": [],
        }

        # handle other exception
        registry.priority_manager.get_priority.side_effect = TypeError()
        response = await rest_client.get(url, headers=ds_auth_headers)
        assert response.status_code == 500


async def test_set_upload_box_priority(
    config: Config, ds_auth_headers, user_auth_headers, bad_auth_headers
):
    """Test the PUT /upload-box-priority endpoint"""
    registry = AsyncMock()
    async with (
        prepare_rest_app(config=config, registry_override=registry) as app,
        AsyncTestClient(app=app) as rest_client,
    ):
        url = "/upload-box-priority"
        box_ids = [uuid4(), uuid4()]
        body = {"version": 7, "box_ids": [str(box_id) for box_id in box_ids]}

        # unauthenticated
        response = await rest_client.put(url, json=body)
        assert response.status_code == 401

        # bad credentials
        response = await rest_client.put(url, json=body, headers=bad_auth_headers)
        assert response.status_code == 401

        # normal response but user is not a data steward (no data_steward role)
        response = await rest_client.put(url, json=body, headers=user_auth_headers)
        assert response.status_code == 403
        registry.priority_manager.set_order.assert_not_called()

        # normal response with data steward role
        saved_at = now_utc_ms_prec()
        priority = UploadBoxPriorityResponse(
            version=8,
            changed_by=TEST_DS_ID,
            last_changed=saved_at,
            reordered_by=TEST_DS_ID,
            reordered_at=saved_at,
            entries=[
                UploadBoxPriorityEntry(
                    research_data_upload_box_id=box_id, file_upload_box_id=uuid4()
                )
                for box_id in box_ids
            ],
        )
        registry.priority_manager.set_order.return_value = priority
        response = await rest_client.put(url, json=body, headers=ds_auth_headers)
        assert response.status_code == 200
        assert response.json() == priority.model_dump(mode="json")
        registry.priority_manager.set_order.assert_awaited_once_with(
            version=7, box_ids=box_ids, user_id=TEST_DS_ID
        )

        # malformed body
        registry.reset_mock()
        for bad_body in [
            {"box_ids": body["box_ids"]},
            {"version": 7},
            {"version": -1, "box_ids": []},
            {"version": 7, "box_ids": [str(box_ids[0])] * 2},
        ]:
            response = await rest_client.put(
                url, json=bad_body, headers=ds_auth_headers
            )
            assert response.status_code == 422
        registry.priority_manager.set_order.assert_not_called()

        # the list changed since the version, or holds other boxes
        registry.priority_manager.set_order.side_effect = (
            UploadBoxPriorityManagerPort.PriorityChangedError(version=7)
        )
        response = await rest_client.put(url, json=body, headers=ds_auth_headers)
        assert response.status_code == 409
        assert response.json()["exception_id"] == EXC_ID_BOX_VERSION_OUTDATED

        # handle other exception
        registry.priority_manager.set_order.side_effect = TypeError()
        response = await rest_client.put(url, json=body, headers=ds_auth_headers)
        assert response.status_code == 500
