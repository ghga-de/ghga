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

"""Outbound HTTP calls"""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, Literal
from uuid import UUID

import httpx2
from jwcrypto import jwk
from pydantic import (
    UUID4,
    Field,
    HttpUrl,
    PositiveInt,
    SecretStr,
    TypeAdapter,
    ValidationError,
)
from pydantic_settings import BaseSettings

from ghga_service_commons.utils.utc_dates import UTCDatetime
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
    UCS_UPLOADS_PAGE_SIZE,
)
from rs.core.models import (
    BaseWorkOrderToken,
    BoxRequeueResult,
    ChangeFileBoxWorkOrder,
    CreateFileBoxWorkOrder,
    DeleteFileBoxWorkOrder,
    DeleteFileUploadWorkOrder,
    FileStateCounts,
    FileUploadWithAccession,
    GrantId,
    RequeueAllFailedWorkOrder,
    RequeueFailedFileWorkOrder,
    ResizeFileBoxWorkOrder,
    UploadGrant,
    ViewFileBoxStatsWorkOrder,
    ViewFileBoxWorkOrder,
)
from rs.core.tokens import sign_work_order_token
from rs.ports.outbound.http import (
    AccessClientPort,
    FileBoxClientPort,
)

log = logging.getLogger(__name__)

DEFAULT_HTTPX_TIMEOUT = 60.0

_file_state_counts_adapter = TypeAdapter(dict[UUID4, FileStateCounts])
_box_access_valid_until_adapter = TypeAdapter(UTCDatetime | None)


@asynccontextmanager
async def get_configured_httpx_client(
    *, base_transport: httpx2.AsyncBaseTransport | None = None
) -> AsyncGenerator[httpx2.AsyncClient]:
    """Produce the httpx2 AsyncClient used for all outbound HTTP calls.

    `base_transport` replaces the transport that actually performs the request. It is
    meant for tests, which can supply a mock transport in its place.
    """
    async with httpx2.AsyncClient(
        timeout=DEFAULT_HTTPX_TIMEOUT, transport=base_transport
    ) as client:
        yield client


def _extract_exception_id(response: httpx2.Response) -> str | None:
    """Safely pull the ``exception_id`` out of a (possibly malformed) error response.

    Returns ``None`` when the body isn't valid JSON, isn't a JSON object, or has no
    ``exception_id`` field, so callers can branch on the value without first checking
    the shape of the response body.
    """
    try:
        return response.json()["exception_id"]
    except KeyError, ValueError, TypeError:
        return None


class WOTSigningConfig(BaseSettings):
    """Base config for JWT use"""

    work_order_signing_key: SecretStr = Field(
        default=...,
        description="The private key for signing work order tokens and other JWTs",
        examples=['{"crv": "P-256", "kty": "EC", "x": "...", "y": "..."}'],
    )


class HttpxTimeoutConfig(BaseSettings):
    """Configuration for long and short timeout durations"""

    httpx_standard_timeout_sec: float = Field(
        default=60.0,
        description="The timeout duration, in seconds, to use for most HTTP calls.",
    )
    httpx_long_timeout_sec: float = Field(
        default=600.0,
        description=(
            "The timeout duration, in seconds, to use for HTTP calls which"
            + " have the potential to be especially long-running."
        ),
    )


class AccessApiConfig(HttpxTimeoutConfig):
    """Config parameters for managing upload access grants."""

    access_url: HttpUrl = Field(
        default=...,
        description="URL pointing to the internal access API.",
        examples=["http://127.0.0.1/access"],
    )


class AccessClient(AccessClientPort):
    """An adapter for interacting with the access API to manage upload access grants"""

    def __init__(self, *, config: AccessApiConfig, httpx_client: httpx2.AsyncClient):
        self._access_url = str(config.access_url).rstrip("/")
        self._client = httpx_client
        self._standard_timeout = config.httpx_standard_timeout_sec
        self._long_timeout = config.httpx_long_timeout_sec

    async def grant_upload_access(
        self,
        *,
        user_id: UUID4,
        iva_id: UUID4,
        box_id: UUID4,
        valid_from: UTCDatetime,
        valid_until: UTCDatetime,
    ) -> GrantId:
        """Grant upload access to a user for a box.

        Returns the created grant ID.

        Raises:
            AccessAPIError: if there's a problem during the operation.
        """
        url = (
            f"{self._access_url}/upload-access/users"
            + f"/{user_id}/ivas/{iva_id}/boxes/{box_id}"
        )
        body = {
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
        }

        response = await self._client.post(
            url, json=body, timeout=self._standard_timeout
        )
        if response.status_code != 201:
            log.warning(
                "Failed to grant upload access for user %s to box %s.",
                user_id,
                box_id,
                extra={
                    "user_id": user_id,
                    "iva_id": iva_id,
                    "box_id": box_id,
                    "valid_from": valid_from,
                    "valid_until": valid_until,
                    "status_code": response.status_code,
                    "response_text": response.text,
                },
            )
            raise self.AccessAPIError("Failed to grant upload access.")
        try:
            return GrantId(id=response.json()["id"])
        except Exception as err:
            msg = (
                "Failed to extract the ID of the newly created access grant"
                " from the response body."
            )
            log.error(msg, exc_info=True)
            raise self.AccessAPIError(msg) from err

    async def revoke_upload_access(self, *, grant_id: UUID4) -> None:
        """Revoke a user's access to an upload box.

        Raises:
            GrantNotFoundError: if the grant wasn't found.
            AccessAPIError: if there's a problem during the operation.
        """
        url = f"{self._access_url}/upload-access/grants/{grant_id}"
        response = await self._client.delete(url, timeout=self._standard_timeout)
        if response.status_code == 204:
            return

        if response.status_code == 404:
            raise self.GrantNotFoundError()
        log.warning(
            "Failed to revoke upload access for grant ID %s.",
            grant_id,
            extra={
                "grant_id": grant_id,
                "status_code": response.status_code,
                "response_text": response.text,
            },
        )
        raise self.AccessAPIError("Failed to revoke upload access.")

    async def get_upload_access_grants(
        self,
        *,
        user_id: UUID4 | None = None,
        iva_id: UUID4 | None = None,
        box_id: UUID4 | None = None,
        valid: bool | None = None,
    ) -> list[UploadGrant]:
        """Get a list of upload grants.

        Raises:
            AccessAPIError: if there's a problem during the operation.
        """
        params: dict[str, Any] = {
            "user_id": str(user_id) if user_id is not None else user_id,
            "iva_id": str(iva_id) if iva_id is not None else iva_id,
            "box_id": str(box_id) if box_id is not None else box_id,
            "valid": valid,
        }
        params = {key: value for key, value in params.items() if value is not None}

        url = f"{self._access_url}/upload-access/grants"
        response = await self._client.get(
            url, params=params, timeout=self._standard_timeout
        )
        if response.status_code != 200:
            msg = "Failed to retrieve upload access grants."
            log.warning(
                msg,
                extra={
                    **params,
                    "status_code": response.status_code,
                    "response_text": response.text,
                },
            )
            raise self.AccessAPIError(msg)

        try:
            return [UploadGrant.model_validate(grant) for grant in response.json()]
        except Exception as err:
            msg = "Failed to extract grant information from response."
            log.error(msg, exc_info=True, extra=params)
            raise self.AccessAPIError(msg) from err

    async def get_accessible_upload_boxes(self, user_id: UUID4) -> list[UUID4]:
        """Get list of upload box IDs accessible to a user.

        Raises:
            AccessAPIError: if there's a problem during the operation.
        """
        url = f"{self._access_url}/upload-access/users/{user_id}/boxes"
        response = await self._client.get(url, timeout=self._standard_timeout)
        status_code = response.status_code
        if status_code == httpx2.codes.NOT_FOUND:
            return []
        if status_code != httpx2.codes.OK:
            log.warning(
                "Failed to retrieve list of research data upload boxes accessible to"
                + " user %s from the access API.",
                user_id,
                extra={"status_code": response.status_code},
            )
            raise self.AccessAPIError(
                f"Failed to retrieve list of boxes for user {user_id}"
            )

        try:
            box_ids = response.json()
            return [UUID(box_id) for box_id in box_ids]
        except Exception as err:
            msg = "Failed to extract box IDs from response."
            log.error(msg, exc_info=True, extra={"user_id": user_id})
            raise self.AccessAPIError(msg) from err

    async def check_box_access(self, *, user_id: UUID4, box_id: UUID4) -> bool:
        """Check if a user has access to a specific upload box.

        Raises:
            AccessAPIError: if there's a problem during the operation.
        """
        url = f"{self._access_url}/upload-access/users/{user_id}/boxes/{box_id}"

        try:
            response = await self._client.get(url, timeout=self._standard_timeout)

            # A 200 body holds the date until which the user has access, or null if
            # the user has no access. 403/404 also mean no access.
            if response.status_code == 200:
                try:
                    valid_until = _box_access_valid_until_adapter.validate_json(
                        response.content
                    )
                except ValidationError as err:
                    log.warning(
                        "Invalid response body when checking box access for user %s"
                        + " and box %s.",
                        user_id,
                        box_id,
                        extra={
                            "user_id": user_id,
                            "box_id": box_id,
                            "response_body": response.text,
                        },
                    )
                    raise self.AccessAPIError("Failed to check box access.") from err
                return valid_until is not None
            if response.status_code in (403, 404):
                return False
            log.warning(
                "Unexpected response when checking box access for user %s and box %s.",
                user_id,
                box_id,
                extra={
                    "user_id": user_id,
                    "box_id": box_id,
                    "status_code": response.status_code,
                    "response_body": response.text,
                },
            )
            raise self.AccessAPIError("Failed to check box access.")

        except httpx2.RequestError as err:
            log.warning(
                "Request failed when checking box access for user %s and box %s.",
                user_id,
                box_id,
                exc_info=True,
                extra={"user_id": user_id, "box_id": box_id},
            )
            raise self.AccessAPIError("Failed to check box access.") from err


class FileBoxClientConfig(WOTSigningConfig, HttpxTimeoutConfig):
    """Config parameters for interacting with the service owning
    FileUploadBoxes.
    """

    ucs_url: HttpUrl = Field(
        default=...,
        description="URL pointing to the API of the service that owns FileUploadBoxes"
        + " (currently the UCS).",
        examples=["http://127.0.0.1/upload"],
    )


class FileBoxClient(FileBoxClientPort):
    """An adapter for interacting with the service that owns FileUploadBoxes.

    This class is responsible for WOT generation and all pertinent error handling.
    """

    def __init__(
        self, *, config: FileBoxClientConfig, httpx_client: httpx2.AsyncClient
    ):
        self._ucs_url = str(config.ucs_url).rstrip("/")
        self._client = httpx_client
        self._standard_timeout = config.httpx_standard_timeout_sec
        self._long_timeout = config.httpx_long_timeout_sec
        self._signing_key = jwk.JWK.from_json(
            config.work_order_signing_key.get_secret_value()
        )
        if not self._signing_key.has_private:
            key_error = KeyError("No private work order signing key found.")
            log.error(key_error)
            raise key_error

    def _auth_header(self, wot: BaseWorkOrderToken) -> dict[str, str]:
        signed_wot = sign_work_order_token(wot, self._signing_key)
        return {"Authorization": f"Bearer {signed_wot}"}

    def _raise_if_stats_unavailable(
        self, *, response: httpx2.Response, operation: str, box_id: UUID4
    ) -> None:
        """Raise FUBStatsUnavailableError for the owning service's 503 stats error.

        Returns without raising for every other response, so callers can put this in
        front of their generic error handling.
        """
        if response.status_code != 503:
            return
        if _extract_exception_id(response) != EXC_ID_BOX_STATS_UNAVAILABLE:
            return
        log.warning(
            "FileUploadBox %s stats are stale after the %s operation, but the operation"
            + " itself succeeded.",
            box_id,
            operation,
            extra={"box_id": box_id, "response_text": response.text},
        )
        raise self.FUBStatsUnavailableError(box_id=box_id)

    def _raise_for_409(
        self,
        *,
        response: httpx2.Response,
        body: dict[str, Any],
        operation: Literal[
            "lock",
            "unlock",
            "archive",
            "resize",
            "delete file from",
            "delete",
            "requeue a file in",
            "requeue all failed files in",
        ],
        box_id: UUID4,
    ):
        """Log and raise an error for a 409 response."""
        exception_id = _extract_exception_id(response)
        extra = {"box_id": box_id, "response_text": response.text}
        for field in ["version", "max_size"]:
            if field in body:
                extra[field] = body[field]

        if exception_id == EXC_ID_INCOMPLETE_OR_FAILED:
            # exception_id parsed, so the body is a JSON object we can re-read
            data = response.json().get("data", {})
            # All groups arrive as (file ID, alias) pairs; only the IDs are relayed
            incomplete_uploads = [
                UUID(item[0]) for item in data.get("incomplete_uploads", [])
            ]
            need_attention = [UUID(item[0]) for item in data.get("need_attention", [])]
            not_uploaded = [UUID(item[0]) for item in data.get("not_uploaded", [])]
            extra["incomplete_uploads"] = incomplete_uploads
            extra["need_attention"] = need_attention
            extra["not_uploaded"] = not_uploaded
            log.info(
                "Failed to %s FileUploadBox %s: %d file(s) have incomplete uploads,"
                + " %d file(s) need attention and %d file(s) were not uploaded.",
                operation,
                box_id,
                len(incomplete_uploads),
                len(need_attention),
                len(not_uploaded),
                extra=extra,
            )
            raise self.FUBIncompleteOrFailedError(
                incomplete_uploads=incomplete_uploads,
                need_attention=need_attention,
                not_uploaded=not_uploaded,
            )
        if exception_id == EXC_ID_BOX_VERSION_OUTDATED:
            log.info(
                "Failed to %s FileUploadBox %s because the version specified"
                + " in the request is out of date.",
                operation,
                box_id,
                extra=extra,
            )
            raise self.FUBVersionError(box_id=box_id)
        if exception_id == EXC_ID_BOX_MAX_SIZE_TOO_LOW:
            max_size = body["max_size"]
            log.info(
                "Failed to resize FileUploadBox %s because the new max_size %i is"
                + " smaller than the bytes already uploaded.",
                box_id,
                max_size,
                extra=extra,
            )
            raise self.FUBMaxSizeTooLowError(
                f"New max_size {max_size} is smaller than the bytes already uploaded."
            )
        if exception_id == EXC_ID_BOX_STATE_ERROR:
            msg = (
                f"Cannot {operation} FileUploadBox {box_id} because the box's state"
                + " prevents it. The RS and UCS box states might be out of sync."
            )
            log.warning(msg, extra=extra)
            raise self.FUBStateError(msg)
        msg = (
            f"Failed to {operation} FileUploadBox {box_id} because the response status"
            + f" code was 409 but the exception ID ({exception_id}) was missing or"
            + " unrecognized."
        )
        log.warning(msg, extra=body)
        raise self.OperationError(msg)

    async def create_file_upload_box(
        self, *, storage_alias: str, max_size: PositiveInt
    ) -> UUID4:
        """Create a new FileUploadBox in owning service.

        Raises:
            OperationError if there's a problem with the operation.
        """
        headers = self._auth_header(CreateFileBoxWorkOrder())
        body = {"storage_alias": storage_alias, "max_size": max_size}
        response = await self._client.post(
            f"{self._ucs_url}/boxes",
            headers=headers,
            json=body,
            timeout=self._standard_timeout,
        )
        if response.status_code != 201:
            log.warning(
                "Error creating new FileUploadBox in external service with storage"
                " alias %s.",
                storage_alias,
                extra={
                    "status_code": response.status_code,
                    "response_text": response.text,
                },
            )
            if response.status_code == 400:
                # Make error text more specific if it's a storage alias problem
                raise self.OperationError(
                    f"{storage_alias} is not a valid storage alias."
                )
            raise self.OperationError("Failed to create new FileUploadBox.")

        try:
            box_id = response.json()
            return UUID(box_id)
        except Exception as err:
            msg = "Failed to extract box ID from response body."
            log.error(msg, exc_info=True)
            raise self.OperationError(msg) from err

    async def lock_file_upload_box(
        self, *, box_id: UUID4, version: int, force: bool = False
    ) -> None:
        """Lock a FileUploadBox in the owning service.

        Raises:
            FUBIncompleteOrFailedError if force=False and there are incomplete uploads,
                failed files that require attention, or failed or deleted uploads.
            FUBVersionError if the remote box version differs from `version`.
            OperationError if there's a problem with the operation.
            FUBStatsUnavailableError if the operation succeeded but the owning
                service could not recompute the box stats.
        """
        wot = ChangeFileBoxWorkOrder(work_type="lock", box_id=box_id)
        headers = self._auth_header(wot)
        body = {"version": version, "state": "locked", "force": force}
        response = await self._client.patch(
            f"{self._ucs_url}/boxes/{box_id}",
            headers=headers,
            json=body,
            timeout=self._standard_timeout,
        )
        if response.status_code == 409:
            self._raise_for_409(
                response=response, body=body, operation="lock", box_id=box_id
            )
        elif response.status_code != 204:
            self._raise_if_stats_unavailable(
                response=response, operation="lock", box_id=box_id
            )
            log.warning(
                "Error locking FileUploadBox ID %s in external service.",
                box_id,
                extra={
                    "status_code": response.status_code,
                    "response_text": response.text,
                },
            )
            raise self.OperationError("Failed to lock FileUploadBox.")

    async def unlock_file_upload_box(self, *, box_id: UUID4, version: int) -> None:
        """Unlock a FileUploadBox in the owning service.

        Raises:
            FUBVersionError if the remote box version differs from `version`.
            OperationError if there's a problem with the operation.
            FUBStatsUnavailableError if the operation succeeded but the owning
                service could not recompute the box stats.
        """
        wot = ChangeFileBoxWorkOrder(work_type="unlock", box_id=box_id)

        headers = self._auth_header(wot)
        body = {"version": version, "state": "open"}
        response = await self._client.patch(
            f"{self._ucs_url}/boxes/{box_id}",
            headers=headers,
            json=body,
            timeout=self._standard_timeout,
        )
        if response.status_code == 409:
            self._raise_for_409(
                response=response,
                body=body,
                operation="unlock",
                box_id=box_id,
            )
        elif response.status_code != 204:
            self._raise_if_stats_unavailable(
                response=response, operation="unlock", box_id=box_id
            )
            log.warning(
                "Error unlocking FileUploadBox ID %s in external service.",
                box_id,
                extra={
                    "status_code": response.status_code,
                    "response_text": response.text,
                },
            )
            raise self.OperationError("Failed to unlock FileUploadBox.")

    async def get_file_upload_list(  # noqa: PLR0913
        self,
        *,
        box_id: UUID4,
        skip: int = 0,
        limit: int | None = None,
        sort: list[str] | None = None,
        with_checksums: bool = False,
        missing_box_ok: bool = False,
    ) -> tuple[list[FileUploadWithAccession], int]:
        """Get a page of file uploads in a FileUploadBox.

        Returns a 2-tuple of the page's file uploads and the total (unpaginated) count.
        It is assumed that `skip`, `limit`, and `sort` are validated beforehand - they
        are not validated in this method.

        `skip`, `limit`, and `sort` are forwarded to the owning service's paginated
        endpoint. `sort` is a list of FileUpload field names to sort by, each optionally
        prefixed with a dash to denote descending order. When omitted, the owning
        service's default ordering (by alias) is used.

        `with_checksums` is forwarded to the owning service to control whether the
        per-part checksum lists (`encrypted_parts_md5` and `encrypted_parts_sha256`) are
        included on each file upload. When False, the owning service returns None for
        those fields.

        If the FileUploadBox does not exist and `missing_box_ok` is set to True, this
        method will return an empty page. Otherwise it will raise an OperationError.

        Raises:
            OperationError if there's a problem with the operation.
        """
        wot = ViewFileBoxWorkOrder(box_id=box_id)
        headers = self._auth_header(wot)
        params: dict[str, Any] = {"skip": skip, "with_checksums": with_checksums}
        if limit is not None:
            params["limit"] = limit
        if sort:
            # Forward as a single comma-separated value (non-exploded) to match the
            # owning service's query-param convention. Passing the list directly would
            # make httpx2 emit repeated `sort=...` params instead.
            params["sort"] = ",".join(sort)
        response = await self._client.get(
            f"{self._ucs_url}/boxes/{box_id}/uploads",
            headers=headers,
            params=params,
            timeout=self._standard_timeout,
        )
        if response.status_code != 200:
            if response.status_code == 404 and missing_box_ok:
                log.warning(
                    "Received a 404 when getting files list for FileUploadBox %s."
                    + " It is likely that conflicting state exists between RS and UCS."
                    + " Returning an empty page to continue processing.",
                    box_id,
                )
                return [], 0
            log.warning(
                "Error getting file list for FileUploadBox %s.",
                box_id,
                extra={
                    "file_upload_box_id": box_id,
                    "status_code": response.status_code,
                    "response_body": response.json(),
                },
            )
            raise self.OperationError("Failed to get FileUploadBox file list.")

        try:
            page = response.json()
            file_uploads = [FileUploadWithAccession(**file) for file in page["items"]]
            total_count = page["total_count"]
        except Exception as err:
            msg = "Failed to extract list of file uploads from response body."
            log.error(msg, exc_info=True)
            raise self.OperationError(msg) from err

        return file_uploads, total_count

    async def get_all_file_uploads(
        self,
        *,
        box_id: UUID4,
        with_checksums: bool = False,
        missing_box_ok: bool = False,
    ) -> list[FileUploadWithAccession]:
        """Get every file upload in a FileUploadBox by paging through the endpoint.

        Use this instead of `get_file_upload_list` when the complete set of uploads is
        required (e.g. for deletion or validation) rather than a single page.

        `with_checksums` determines if per-part checksum lists are populated or `None`.

        If the FileUploadBox does not exist and `missing_box_ok` is set to True, this
        method will return an empty list. Otherwise it will raise an OperationError.

        Raises:
            OperationError if there's a problem with the operation.
        """
        file_uploads: list[FileUploadWithAccession] = []
        skip = 0
        while True:
            page, total_count = await self.get_file_upload_list(
                box_id=box_id,
                skip=skip,
                limit=UCS_UPLOADS_PAGE_SIZE,
                with_checksums=with_checksums,
                missing_box_ok=missing_box_ok,
            )
            file_uploads.extend(page)
            skip += len(page)

            # Stop once every upload is collected
            if skip >= total_count or not page:
                break

        return file_uploads

    async def get_file_state_counts(
        self, *, box_ids: list[UUID4]
    ) -> dict[UUID4, FileStateCounts]:
        """Get the number of file uploads per state in each of the given
        FileUploadBoxes.

        All states are included, also those that do not count toward a box's
        `file_count`. Boxes without file uploads, including unknown ones, are absent
        from the result, as are states without file uploads.

        Raises:
            OperationError if there's a problem with the operation.
        """
        wot = ViewFileBoxStatsWorkOrder()
        headers = self._auth_header(wot)
        response = await self._client.post(
            f"{self._ucs_url}/rpc/boxes/file-state-counts",
            headers=headers,
            json={"box_ids": [str(box_id) for box_id in box_ids]},
            timeout=self._standard_timeout,
        )
        if response.status_code != 200:
            log.warning(
                "Error getting file state counts for %i FileUploadBoxes.",
                len(box_ids),
                extra={
                    "status_code": response.status_code,
                    "response_text": response.text,
                },
            )
            raise self.OperationError("Failed to get FileUploadBox file state counts.")

        try:
            return _file_state_counts_adapter.validate_json(response.content)
        except Exception as err:
            msg = "Failed to extract file state counts from response body."
            log.error(msg, exc_info=True)
            raise self.OperationError(msg) from err

    async def archive_file_upload_box(self, *, box_id: UUID4, version: int) -> None:
        """Archive a FileUploadBox in the owning service.

        Raises:
            FUBVersionError if the remote box version differs from `version`.
            OperationError if there's any other problem with the operation.
            FUBStatsUnavailableError if the operation succeeded but the owning
                service could not recompute the box stats.
        """
        wot = ChangeFileBoxWorkOrder(work_type="archive", box_id=box_id)
        headers = self._auth_header(wot)
        body = {"version": version, "state": "archived"}
        response = await self._client.patch(
            f"{self._ucs_url}/boxes/{box_id}",
            headers=headers,
            json=body,
            # Archiving has to settle every FileUpload in the box, so it can
            #  take much longer than a normal request.
            timeout=self._long_timeout,
        )
        if response.status_code == 409:
            self._raise_for_409(
                response=response,
                body=body,
                operation="archive",
                box_id=box_id,
            )
        elif response.status_code != 204:
            self._raise_if_stats_unavailable(
                response=response, operation="archive", box_id=box_id
            )
            log.warning(
                "Error archiving FileUploadBox ID %s in external service.",
                box_id,
                extra={
                    "status_code": response.status_code,
                    "response_text": response.text,
                },
            )
            raise self.OperationError("Failed to archive FileUploadBox.")

    async def resize_file_upload_box(
        self, *, box_id: UUID4, version: int, max_size: PositiveInt
    ) -> None:
        """Resize a FileUploadBox in the owning service.

        Raises:
            FUBVersionError if the remote box version differs from `version`.
            FUBMaxSizeTooLowError if the new max_size is smaller than bytes already
            uploaded.
            OperationError if there's a problem with the operation.
        """
        wot = ResizeFileBoxWorkOrder(box_id=box_id)
        headers = self._auth_header(wot)
        body = {"version": version, "max_size": max_size}
        response = await self._client.patch(
            f"{self._ucs_url}/boxes/{box_id}",
            headers=headers,
            json=body,
            timeout=self._standard_timeout,
        )
        if response.status_code == 204:
            return

        if response.status_code == 409:
            self._raise_for_409(
                response=response,
                body=body,
                operation="resize",
                box_id=box_id,
            )

        log.warning(
            "Error resizing FileUploadBox ID %s in external service.",
            box_id,
            extra={
                "status_code": response.status_code,
                "response_text": response.text,
            },
        )
        raise self.OperationError("Failed to resize FileUploadBox.")

    async def delete_file_upload(self, *, box_id: UUID4, file_id: UUID4) -> None:
        """Delete a FileUpload from a FileUploadBox in the owning service.

        Raises:
            OperationError if there's a problem with the operation.
            FUBStatsUnavailableError if the file was deleted but the owning
                service could not update the box stats.
        """
        wot = DeleteFileUploadWorkOrder(box_id=box_id, file_id=file_id)
        headers = self._auth_header(wot)
        response = await self._client.delete(
            f"{self._ucs_url}/boxes/{box_id}/uploads/{file_id}",
            headers=headers,
            timeout=self._standard_timeout,
        )
        if response.status_code == 204:
            return

        extra: dict[str, Any] = {
            "box_id": box_id,
            "file_id": file_id,
            "response_text": response.text,
            "status_code": response.status_code,
        }

        if response.status_code == 404:
            log.warning(
                "FileUploadBox %s not found in external service when attempting to"
                + " delete FileUpload %s. The RDUB and FUB states may be out of sync.",
                box_id,
                file_id,
                extra=extra,
            )
            raise self.OperationError(
                f"FileUploadBox {box_id} was not found in the external service."
            )

        if response.status_code == 409:
            self._raise_for_409(
                response=response,
                body={},
                operation="delete file from",
                box_id=box_id,
            )

        self._raise_if_stats_unavailable(
            response=response, operation="delete file from", box_id=box_id
        )

        log.warning(
            "Error deleting FileUpload %s from FileUploadBox %s.",
            file_id,
            box_id,
            extra=extra,
        )
        raise self.OperationError(f"Failed to delete file upload {file_id}.")

    async def delete_file_upload_box(self, *, box_id: UUID4, version: int) -> None:
        """Delete a FileUploadBox and all its FileUploads in the owning service.

        A 404 (box not found) is treated as success so that retries after a partial
        deletion are idempotent.

        Raises:
            FUBVersionError if the remote box version differs from `version`.
            OperationError if there's any other problem with the operation.
        """
        wot = DeleteFileBoxWorkOrder(box_id=box_id)
        headers = self._auth_header(wot)
        response = await self._client.delete(
            f"{self._ucs_url}/boxes/{box_id}",
            headers=headers,
            params={"version": version},
            timeout=self._long_timeout,
        )
        if response.status_code == 204:
            return

        extra: dict[str, Any] = {
            "box_id": box_id,
            "version": version,
            "status_code": response.status_code,
            "response_text": response.text,
        }

        if response.status_code == 404:
            log.warning(
                "FileUploadBox %s was already absent from the external service when"
                + " attempting to delete it. Treating it as a success.",
                box_id,
                extra=extra,
            )
            return

        if response.status_code == 409:
            self._raise_for_409(
                response=response,
                body={},
                operation="delete",
                box_id=box_id,
            )

        log.warning(
            "Error deleting FileUploadBox %s in external service.",
            box_id,
            extra=extra,
        )
        raise self.OperationError(f"Failed to delete FileUploadBox {box_id}.")

    async def requeue_single_file_upload(
        self, *, box_id: UUID4, file_id: UUID4
    ) -> None:
        """Requeue a FileUpload that failed interrogation in the owning service.

        The uploaded object is still in the inbox, so the file is only set back to the
        inbox state - it does not have to be uploaded again.

        Raises:
            FileUploadNotFoundError if the FileUpload doesn't exist.
            FUBStateError if the FileUploadBox is archived.
            FileUploadStateError if the FileUpload isn't in the 'failed_interrogation'
                state.
            RequeueError if the FileUpload's uploaded object is no longer in the inbox.
            OperationError if there's any other problem with the operation.
        """
        wot = RequeueFailedFileWorkOrder(box_id=box_id, file_id=file_id)
        headers = self._auth_header(wot)
        response = await self._client.post(
            f"{self._ucs_url}/rpc/boxes/{box_id}/uploads/{file_id}/requeue",
            headers=headers,
            timeout=self._standard_timeout,
        )
        if response.status_code == 204:
            return

        extra: dict[str, Any] = {
            "box_id": box_id,
            "file_id": file_id,
            "status_code": response.status_code,
            "response_text": response.text,
        }
        exception_id = _extract_exception_id(response)

        if response.status_code == 404:
            if exception_id == EXC_ID_FILE_UPLOAD_NOT_FOUND:
                log.warning(
                    "FileUpload %s was not found in FileUploadBox %s when attempting"
                    + " to requeue it.",
                    file_id,
                    box_id,
                    extra=extra,
                )
                raise self.FileUploadNotFoundError(file_id=file_id)
            if exception_id == EXC_ID_BOX_NOT_FOUND:
                log.warning(
                    "FileUploadBox %s not found in external service when attempting to"
                    + " requeue FileUpload %s. The RDUB and FUB states may be out of sync.",
                    box_id,
                    file_id,
                    extra=extra,
                )
                raise self.OperationError(
                    f"FileUploadBox {box_id} was not found in the external service."
                )

        if response.status_code == 409:
            if exception_id == EXC_ID_FILE_UPLOAD_STATE_ERROR:
                msg = (
                    f"Cannot requeue FileUpload {file_id} because it isn't in the"
                    + " 'failed_interrogation' state."
                )
                log.warning(msg, extra=extra)
                raise self.FileUploadStateError(msg)
            self._raise_for_409(
                response=response,
                body={},
                operation="requeue a file in",
                box_id=box_id,
            )

        if response.status_code == 500 and exception_id == EXC_ID_REQUEUE_ERROR:
            # The uploaded object is gone from the inbox, so there is nothing left
            #  to interrogate again. The file has to be uploaded anew.
            msg = (
                f"Cannot requeue FileUpload {file_id} because its uploaded object"
                + " is no longer in the inbox."
            )
            log.warning(msg, extra=extra)
            raise self.RequeueError(msg)

        log.warning(
            "Error requeuing FileUpload %s in FileUploadBox %s.",
            file_id,
            box_id,
            extra=extra,
        )
        raise self.OperationError(f"Failed to requeue FileUpload {file_id}.")

    async def requeue_all_box_uploads(self, *, box_id: UUID4) -> BoxRequeueResult:
        """Requeue every FileUpload in a FileUploadBox that failed interrogation.

        Files that couldn't be requeued due to an error are reported in the result's
        `skipped` list instead of failing the whole operation.

        Raises:
            FUBStateError if the FileUploadBox is archived.
            OperationError if there's any other problem with the operation.
        """
        wot = RequeueAllFailedWorkOrder(box_id=box_id)
        headers = self._auth_header(wot)
        response = await self._client.post(
            f"{self._ucs_url}/rpc/boxes/{box_id}/requeue",
            headers=headers,
            # A whole-box requeue touches every failed FileUpload in the box,
            #  so it can take much longer than a normal request.
            timeout=self._long_timeout,
        )
        if response.status_code == 200:
            try:
                return BoxRequeueResult(**response.json())
            except Exception as err:
                msg = "Failed to extract the requeue results from the response body."
                log.error(msg, exc_info=True)
                raise self.OperationError(msg) from err

        extra: dict[str, Any] = {
            "box_id": box_id,
            "status_code": response.status_code,
            "response_text": response.text,
        }

        if response.status_code == 404:
            log.warning(
                "FileUploadBox %s not found in external service when attempting to"
                + " requeue its failed files. The RDUB and FUB states may be out of"
                + " sync.",
                box_id,
                extra=extra,
            )
            raise self.OperationError(
                f"FileUploadBox {box_id} was not found in the external service."
            )

        if response.status_code == 409:
            self._raise_for_409(
                response=response,
                body={},
                operation="requeue all failed files in",
                box_id=box_id,
            )

        log.warning(
            "Error requeuing the failed files in FileUploadBox %s.",
            box_id,
            extra=extra,
        )
        raise self.OperationError(
            f"Failed to requeue the failed files in FileUploadBox {box_id}."
        )
