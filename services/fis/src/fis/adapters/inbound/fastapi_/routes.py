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
"""FastAPI routes for S3 upload metadata ingest"""

import logging
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Request, Response, status
from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import UUID4

from fis.adapters.inbound.fastapi_ import dummies
from fis.adapters.inbound.fastapi_.http_authorization import JWT, require_data_hub_jwt
from fis.constants import (
    DHFS_USER_AGENT_PREFIX,
    MAX_FILES_PER_REQUEST,
    OLD_DHFS_USER_AGENT_PREFIX,
    TRACER,
)
from fis.core import models
from fis.ports.inbound.interrogation import InterrogationHandlerPort

log = logging.getLogger(__name__)
router = APIRouter()


def check_and_log_user_agent_header(
    *,
    request: Request,
    endpoint_description: str,
    dhfs_version_constraint: str,
    storage_alias: str = "",
) -> None:
    """Log a structured message from the User-Agent header.

    Expects the format 'ClientName/1.0.0'. Adapts the message for a missing or
    malformed header, or a missing storage alias.

    If the User-Agent indicates the request comes from a DHFS instance, the DHFS version
    is evaluated against the configured allowable range. Disallowed versions result
    in a 426 Upgrade Required response.
    """
    raw_user_agent = request.headers.get("user-agent")
    extra = {
        "user_agent": raw_user_agent,
        "storage_alias": storage_alias,
        "dhfs_version_constraint": dhfs_version_constraint,
    }
    alias_part = f", originating from {storage_alias}" if storage_alias else ""
    client_part = raw_user_agent

    accepted = True
    parts = (raw_user_agent or "").split("/")

    # Note: this is a naive implementation and we might want/need to use regex later
    if (len(parts) == 2) and all(parts):
        extra["client_name"] = parts[0]
        extra["client_version"] = parts[1]
        version_part = parts[1]
        client_part = f"from {parts[0]}, version {version_part}"

        # If the User Agent specifies DHFS, enforce the version requirement
        if parts[0] in [DHFS_USER_AGENT_PREFIX, OLD_DHFS_USER_AGENT_PREFIX]:
            try:
                accepted = Version(version_part) in SpecifierSet(
                    dhfs_version_constraint
                )
            except InvalidVersion:
                # Invalid version would come from version_part, not dhfs_version_constraint
                #  as the latter is already screened during config instantiation.
                accepted = False

    # Log all requests either way
    if accepted:
        log.info(
            "Received request %s for the %s endpoint%s.",
            client_part,
            endpoint_description,
            alias_part,
            extra=extra,
        )
    else:
        log.warning(
            "Rejected request from DHFS version %s, which doesn't satisfy constraint %s.",
            version_part,
            dhfs_version_constraint,
            extra=extra,
        )
        raise HTTPException(
            status_code=status.HTTP_426_UPGRADE_REQUIRED,
            detail=(
                "Data Hub File Service must satisfy the following version"
                + f" constraint(s): {dhfs_version_constraint}"
            ),
        )


@router.get(
    "/health",
    summary="health",
    tags=["FileIngestService"],
    status_code=200,
)
async def health(
    request: Request,
    _dhfs_version_constraint: dummies.DhfsVersionConstraint,
):
    """Used to test if this service is alive"""
    check_and_log_user_agent_header(
        request=request,
        endpoint_description="health",
        dhfs_version_constraint=_dhfs_version_constraint,
    )
    return {"status": "OK"}


@router.get(
    "/storages/{storage_alias}/uploads",
    summary="Serve a list of new file uploads (yet to be interrogated)",
    description=(
        f"Return up to {MAX_FILES_PER_REQUEST} not-yet-interrogated files for a Data"
        + " Hub (storage_alias). Files of boxes in the upload box priority list come"
        + " first, in list order."
    ),
    operation_id="listUploads",
    tags=["FileIngestService"],
    status_code=status.HTTP_200_OK,
    deprecated=True,
)
@TRACER.start_as_current_span("routes.list_uploads")
async def list_uploads(
    storage_alias: str,
    request: Request,
    interrogator: dummies.InterrogatorPort,
    _token: Annotated[JWT, require_data_hub_jwt],
    _dhfs_version_constraint: dummies.DhfsVersionConstraint,
) -> list[models.BaseFileInformation]:
    """Return up to `MAX_FILES_PER_REQUEST` not-yet-interrogated files for a Data Hub
    (storage_alias), highest priority first.
    """
    check_and_log_user_agent_header(
        request=request,
        dhfs_version_constraint=_dhfs_version_constraint,
        endpoint_description="list_uploads",
        storage_alias=storage_alias,
    )
    try:
        return await interrogator.get_files_not_yet_interrogated(
            storage_alias=storage_alias
        )
    except Exception as err:
        error = HTTPException(status_code=500, detail="Something went wrong.")
        log.error(error, exc_info=True)
        raise error from err


@router.get(
    "/storages/{storage_alias}/validate-version",
    summary="Check that FIS accepts the caller's DHFS version and token",
    operation_id="validateVersion",
    tags=["FileIngestService"],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "No token was supplied"},
        status.HTTP_403_FORBIDDEN: {"description": "The token was rejected"},
        status.HTTP_426_UPGRADE_REQUIRED: {
            "description": "The DHFS version is rejected"
        },
    },
)
@TRACER.start_as_current_span("routes.validate_version")
async def validate_version(
    storage_alias: str,
    request: Request,
    _token: Annotated[JWT, require_data_hub_jwt],
    _dhfs_version_constraint: dummies.DhfsVersionConstraint,
) -> None:
    """Tell the caller whether FIS accepts its DHFS version and its token."""
    check_and_log_user_agent_header(
        request=request,
        dhfs_version_constraint=_dhfs_version_constraint,
        endpoint_description="validate_version",
        storage_alias=storage_alias,
    )


@router.post(
    "/rpc/storages/{storage_alias}/uploads/claim",
    summary="Lease the next waiting file to the caller",
    description=(
        "Serve at most one file of the Data Hub (storage_alias) and lease it to the"
        + " caller. Files of the highest-priority upload box go first. The response"
        + " carries a new object ID to write the re-encrypted file under."
    ),
    operation_id="claimUpload",
    tags=["FileIngestService"],
    status_code=status.HTTP_200_OK,
    response_model=models.ClaimedFile,
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "No file is waiting"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "The claim could not be completed"
        },
    },
)
@TRACER.start_as_current_span("routes.claim_upload")
async def claim_upload(
    storage_alias: str,
    request: Request,
    interrogator: dummies.InterrogatorPort,
    _token: Annotated[JWT, require_data_hub_jwt],
    _dhfs_version_constraint: dummies.DhfsVersionConstraint,
    claimant: models.Claimant = Body(),
) -> models.ClaimedFile | Response:
    """Lease the next waiting file of a Data Hub (storage_alias) to the caller."""
    check_and_log_user_agent_header(
        request=request,
        dhfs_version_constraint=_dhfs_version_constraint,
        endpoint_description="claim_upload",
        storage_alias=storage_alias,
    )
    try:
        file = await interrogator.claim_file(
            storage_alias=storage_alias, claimant_id=claimant.claimant_id
        )
    except InterrogationHandlerPort.FileClaimError as err:
        # 503 lets the caller's retry transport try again
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The claim could not be completed. Try again later.",
        ) from err
    except Exception as err:
        error = HTTPException(status_code=500, detail="Something went wrong.")
        log.error(error, exc_info=True, extra={"claimant_id": claimant.claimant_id})
        raise error from err

    if file is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return file


@router.post(
    "/rpc/storages/{storage_alias}/uploads/{file_id}/renew",
    summary="Extend the caller's lease on a file",
    description=(
        "Reset the clock for the caller's lease on a file. Only the lease holder may"
        + " renew it, while the file waits for interrogation to finish and the claim"
        + " hasn't reached the lease-hold cap. A lease that ran out can still be"
        + " renewed, as long as no one else has claimed the file since."
    ),
    operation_id="renewLease",
    tags=["FileIngestService"],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The file is unknown, or belongs to another Data Hub"
        },
        status.HTTP_409_CONFLICT: {
            "description": (
                "The caller no longer holds the lease, the file is no longer waiting"
                + " for interrogation, or the claim has reached the hold cap. The"
                + " detail says which."
            )
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "The renewal could not be completed"
        },
    },
)
@TRACER.start_as_current_span("routes.renew_lease")
async def renew_lease(
    storage_alias: str,
    file_id: UUID4,
    request: Request,
    interrogator: dummies.InterrogatorPort,
    _token: Annotated[JWT, require_data_hub_jwt],
    _dhfs_version_constraint: dummies.DhfsVersionConstraint,
    claimant: models.Claimant = Body(),
) -> Response:
    """Extend the caller's lease on a file of a Data Hub (storage_alias)."""
    check_and_log_user_agent_header(
        request=request,
        dhfs_version_constraint=_dhfs_version_constraint,
        endpoint_description="renew_lease",
        storage_alias=storage_alias,
    )
    try:
        await interrogator.renew_lease(
            storage_alias=storage_alias,
            file_id=file_id,
            claimant_id=claimant.claimant_id,
        )
    except InterrogationHandlerPort.FileNotFoundError as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"File {file_id} not found."
        ) from err
    except InterrogationHandlerPort.RenewalRefusedError as err:
        # The caller stops working on the file, and logs the reason
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=err.reason
        ) from err
    except InterrogationHandlerPort.FileUpdateError as err:
        # 503 lets the caller's retry transport try again
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The renewal could not be completed. Try again later.",
        ) from err
    except Exception as err:
        error = HTTPException(status_code=500, detail="Something went wrong.")
        log.error(
            error,
            exc_info=True,
            extra={"file_id": file_id, "claimant_id": claimant.claimant_id},
        )
        raise error from err

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/rpc/storages/{storage_alias}/uploads/{file_id}/release",
    summary="Take a file back from the caller",
    description=(
        "End the caller's lease on a file, so it can be claimed again after a backoff."
        + " A release from a caller that no longer holds the lease changes nothing,"
        + " but still returns 204."
    ),
    operation_id="releaseFile",
    tags=["FileIngestService"],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The file is unknown, or belongs to another Data Hub"
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "The release could not be completed"
        },
    },
)
@TRACER.start_as_current_span("routes.release_file")
async def release_file(
    storage_alias: str,
    file_id: UUID4,
    request: Request,
    interrogator: dummies.InterrogatorPort,
    _token: Annotated[JWT, require_data_hub_jwt],
    _dhfs_version_constraint: dummies.DhfsVersionConstraint,
    claimant: models.Claimant = Body(),
) -> Response:
    """Take a file of a Data Hub (storage_alias) back from the caller."""
    check_and_log_user_agent_header(
        request=request,
        dhfs_version_constraint=_dhfs_version_constraint,
        endpoint_description="release_file",
        storage_alias=storage_alias,
    )
    try:
        await interrogator.release_file(
            storage_alias=storage_alias,
            file_id=file_id,
            claimant_id=claimant.claimant_id,
        )
    except InterrogationHandlerPort.FileNotFoundError as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"File {file_id} not found."
        ) from err
    except InterrogationHandlerPort.FileUpdateError as err:
        # 503 lets the caller's retry transport try again
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The release could not be completed. Try again later.",
        ) from err
    except Exception as err:
        error = HTTPException(status_code=500, detail="Something went wrong.")
        log.error(
            error,
            exc_info=True,
            extra={"file_id": file_id, "claimant_id": claimant.claimant_id},
        )
        raise error from err

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/storages/{storage_alias}/uploads/can_remove",
    summary="Returns a list of IDs indicating which objects can be removed from the interrogation bucket",
    operation_id="getRemovableFiles",
    tags=["FileIngestService"],
    status_code=status.HTTP_200_OK,
)
@TRACER.start_as_current_span("routes.get_removable_files")
async def get_removable_files(
    storage_alias: str,
    request: Request,
    interrogator: dummies.InterrogatorPort,
    _token: Annotated[JWT, require_data_hub_jwt],
    _dhfs_version_constraint: dummies.DhfsVersionConstraint,
    object_ids: list[UUID4] = Body(),
) -> list[UUID4]:
    """Returns a subset of the provided object ID list containing the IDs of all S3
    objects which may be now removed from the interrogation bucket.

    Object IDs that don't match any FileUploads of the Data Hub are not removable.
    """
    check_and_log_user_agent_header(
        request=request,
        dhfs_version_constraint=_dhfs_version_constraint,
        endpoint_description="get_removable_files",
        storage_alias=storage_alias,
    )
    try:
        return await interrogator.get_removable_object_ids(
            storage_alias=storage_alias, object_ids=object_ids
        )
    except Exception as err:
        error = HTTPException(status_code=500, detail="Something went wrong.")
        log.error(error, exc_info=True)
        raise error from err


@router.post(
    "/storages/{storage_alias}/interrogation-reports",
    summary="Accepts an InterrogationReport for a file",
    operation_id="postInterrogationReport",
    tags=["FileIngestService"],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": (
                "The file is unknown, or the file or the report belongs to another"
                + " Data Hub"
            )
        },
        status.HTTP_409_CONFLICT: {"description": "Report conflicts with database"},
        # Declaring 422 replaces FastAPI's validation response, so list both shapes
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "The report is invalid (detail is a list), or GHGA Central could not"
                + " decrypt or decode the file secret (detail is a string)"
            ),
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": "#/components/schemas/HTTPValidationError"},
                            {
                                "type": "object",
                                "properties": {"detail": {"type": "string"}},
                                "required": ["detail"],
                            },
                        ]
                    }
                }
            },
        },
    },
)
@TRACER.start_as_current_span("routes.post_interrogation_report")
async def post_interrogation_report(
    storage_alias: str,
    request: Request,
    interrogator: dummies.InterrogatorPort,
    _token: Annotated[JWT, require_data_hub_jwt],
    _dhfs_version_constraint: dummies.DhfsVersionConstraint,
    report: models.InterrogationReportWithSecret = Body(),
) -> None:
    """Post an InterrogationReport"""
    check_and_log_user_agent_header(
        request=request,
        dhfs_version_constraint=_dhfs_version_constraint,
        endpoint_description="post_interrogation_report",
        storage_alias=storage_alias,
    )
    try:
        await interrogator.handle_interrogation_report(
            storage_alias=storage_alias, report=report
        )
    except InterrogationHandlerPort.FileNotFoundError as err:
        raise HTTPException(
            status_code=404, detail=f"File {report.file_id} not found."
        ) from err
    except InterrogationHandlerPort.InterrogationReportConflict as err:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Already received an InterrogationReport for file {report.file_id}"
                + " and this one does not match."
            ),
        ) from err
    except InterrogationHandlerPort.SecretRejected as err:
        log.error(
            "EKSS rejected the secret for file %s from %s (%s).",
            report.file_id,
            storage_alias,
            err.cause,
            extra={
                "file_id": report.file_id,
                "storage_alias": storage_alias,
                "cause": err.cause,
            },
        )
        raise HTTPException(
            status_code=422,
            detail=f"Could not use the file secret for file {report.file_id}"
            + f" ({err.cause}).",
        ) from err
    except Exception as err:
        error = HTTPException(status_code=500, detail="Something went wrong.")
        log.error(
            error,
            exc_info=True,
            extra={"file_id": report.file_id, "storage_alias": storage_alias},
        )
        raise error from err
