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

"""Module containing the main FastAPI router and all route functions."""

import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Path, Query, status
from pydantic import UUID4

from ghga_event_schemas.pydantic_ import FileUploadState
from ucs.adapters.inbound.fastapi_ import (
    dummies,
    http_authorization,
    http_exceptions,
    rest_models,
)
from ucs.constants import MAX_PART_COUNT, TRACER
from ucs.ports.inbound.controller import UploadControllerPort

router = APIRouter(tags=["UploadControllerService"])

log = logging.getLogger(__name__)

ERROR_RESPONSES = {
    "noSuchStorage": {
        "description": (
            "Exceptions by ID:"
            + "\n- noSuchStorage: The storage node for the given alias does not exist."
        ),
        "model": http_exceptions.HttpUnknownStorageAliasError.get_body_model(),
    },
    "boxStatsUnavailable": {
        "description": (
            "Exceptions by ID:"
            + "\n- boxStatsUnavailable: The FileUploadBox stats could not be checked"
            + " or updated. Repeat the request."
        ),
        "model": http_exceptions.HttpBoxStatsUnavailableError.get_body_model(),
    },
    "boxStatsUnavailableVersioned": {
        "description": (
            "Exceptions by ID:"
            + "\n- boxStatsUnavailable: The FileUploadBox stats could not be checked"
            + " or updated. Fetch the box again and repeat the request with its latest"
            + " version."
        ),
        "model": http_exceptions.HttpBoxStatsUnavailableError.get_body_model(),
    },
    "boxNotFound": {
        "description": (
            "Exceptions by ID:"
            + "\n- boxNotFound: The FileUploadBox with the given ID does not exist."
        ),
        "model": http_exceptions.HttpBoxNotFoundError.get_body_model(),
    },
    "boxStateError": {
        "description": (
            "Exceptions by ID:"
            + "\n- boxStateError: The FileUploadBox's state precludes the requested action."
        ),
        "model": http_exceptions.HttpBoxStateError.get_body_model(),
    },
    "boxVersionOutdated": {
        "description": (
            "Exceptions by ID:"
            + "\n- boxVersionOutdated: The requested FileUploadBox version is outdated."
        ),
        "model": http_exceptions.HttpBoxVersionError.get_body_model(),
    },
    "fileUploadAlreadyExists": {
        "description": (
            "Exceptions by ID:"
            + "\n- fileUploadAlreadyExists: A FileUpload with the given alias already exists in this box."
        ),
        "model": http_exceptions.HttpFileUploadAlreadyExistsError.get_body_model(),
    },
    "orphanedMultipartUpload": {
        "description": (
            "Exceptions by ID:"
            + "\n- orphanedMultipartUpload: A multipart upload is already in progress"
            + " for this file but cannot be aborted. Request file deletion and then"
            + " attempt the upload again."
        ),
        "model": http_exceptions.HttpOrphanedMultipartUploadError.get_body_model(),
    },
    "s3UploadNotFound": {
        "description": (
            "Exceptions by ID:"
            + "\n- s3UploadNotFound: The S3 multipart upload could not be found."
        ),
        "model": http_exceptions.HttpS3UploadNotFoundError.get_body_model(),
    },
    "fileUploadNotFound": {
        "description": (
            "Exceptions by ID:"
            + "\n- fileUploadNotFound: The FileUpload could not be found."
        ),
        "model": http_exceptions.HttpFileUploadNotFoundError.get_body_model(),
    },
    "s3UploadCompletionFailure": {
        "description": (
            "Exceptions by ID:"
            + "\n- s3UploadCompletionFailure: There was an error completing the s3"
            + " multipart upload. Delete the file from the file upload box and retry."
        ),
        "model": http_exceptions.HttpUploadCompletionError.get_body_model(),
    },
    "uploadAbortError": {
        "description": (
            "Exceptions by ID:"
            + "\n- uploadAbortError: There was an error aborting the s3"
            + " multipart upload."
        ),
        "model": http_exceptions.HttpUploadAbortError.get_body_model(),
    },
    "checksumMismatch": {
        "description": (
            "Exceptions by ID:"
            + "\n- checksumMismatch: The user-supplied encrypted checksum doesn't match S3."
        ),
        "model": http_exceptions.HttpChecksumMismatchError.get_body_model(),
    },
    "uploadSizeMismatch": {
        "description": (
            "Exceptions by ID:"
            + "\n- uploadSizeMismatch: The actual object size doesn't match the declared encrypted_size."
        ),
        "model": http_exceptions.HttpUploadSizeMismatchError.get_body_model(),
    },
    "boxMaxSizeExceeded": {
        "description": (
            "Exceptions by ID:"
            + "\n- boxMaxSizeExceeded: Adding this file would exceed the box's size limit."
        ),
        "model": http_exceptions.HttpBoxMaxSizeExceededError.get_body_model(),
    },
    "boxMaxSizeTooLow": {
        "description": (
            "Exceptions by ID:"
            + "\n- boxMaxSizeTooLow: The requested max_size is less than the"
            + " box's current committed size."
        ),
        "model": http_exceptions.HttpMaxSizeTooLowError.get_body_model(),
    },
    "tooManyOpenUploads": {
        "description": (
            "Exceptions by ID:"
            + "\n- tooManyOpenUploads: The box already has the maximum number"
            + " of concurrent in-progress uploads."
        ),
        "model": http_exceptions.HttpTooManyOpenUploadsError.get_body_model(),
    },
    "invalidPartSize": {
        "description": (
            "Exceptions by ID:"
            + "\n- invalidPartSize: The specified part size is invalid (too small,"
            + " too large, or would result in too many parts)."
        ),
        "model": http_exceptions.HttpPartSizeError.get_body_model(),
    },
    "fileUploadStateError": {
        "description": (
            "Exceptions by ID:"
            + "\n- fileUploadStateError: The action is incompatible with the"
            + " FileUpload's current state."
        ),
        "model": http_exceptions.HttpFileUploadStateError.get_body_model(),
    },
    "incompleteOrFailed": {
        "description": (
            "Exceptions by ID:"
            + "\n- incompleteOrFailed: The box has in-progress uploads and/or"
            + " files that could not be successfully re-encrypted, both of which"
            + " must be resolved before the box may be locked or archived. Locking is"
            + " also refused if uploads failed or were deleted and the files were not"
            + " uploaded again. The `force` parameter overrides this error when"
            + " locking."
        ),
        "model": http_exceptions.HttpIncompleteOrFailedError.get_body_model(),
    },
    "requeueError": {
        "description": (
            "Exceptions by ID:"
            + "\n- requeueError: The FileUpload is in the 'failed_interrogation' state,"
            + " but its object is unexpectedly missing from the inbox bucket. The file"
            + " must be uploaded again."
        ),
        "model": http_exceptions.HttpRequeueError.get_body_model(),
    },
}

# For the update_box endpoint, map the work type required to change to a given box state
BOX_STATE_TO_WORK_TYPE: dict[str, str] = {
    "open": "unlock",
    "locked": "lock",
    "archived": "archive",
}


@router.get(
    "/health",
    summary="health",
    status_code=status.HTTP_200_OK,
)
async def health():
    """Used to test if this service is alive"""
    return {"status": "OK"}


@router.post(
    "/boxes",
    summary="Create a new FileUploadBox",
    operation_id="createBox",
    status_code=status.HTTP_201_CREATED,
    response_model=UUID4,
    response_description="The box_id of the newly created FileUploadBox",
    responses={status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["noSuchStorage"]},
)
@TRACER.start_as_current_span("routes.create_box")
async def create_box(
    box_creation: rest_models.BoxCreationRequest,
    work_order: Annotated[
        rest_models.CreateFileBoxWorkOrder,
        http_authorization.require_create_file_box_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
) -> UUID4:
    """Create a new FileUploadBox.

    Requires CreateFileBoxWorkOrder token and only allowed for Data Stewards via the RS.
    Request body should contain the storage alias to use for uploads within the box.
    Returns the box_id of the newly created FileUploadBox.
    """
    try:
        return await upload_controller.create_file_upload_box(
            storage_alias=box_creation.storage_alias,
            max_size=box_creation.max_size,
        )
    except UploadControllerPort.UnknownStorageAliasError as error:
        raise http_exceptions.HttpUnknownStorageAliasError() from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error


@router.patch(
    "/boxes/{box_id}",
    summary="Update a FileUploadBox (lock/unlock/archive/resize)",
    operation_id="updateBox",
    status_code=status.HTTP_204_NO_CONTENT,
    response_description="FileUploadBox successfully updated",
    responses={
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["boxNotFound"],
        status.HTTP_409_CONFLICT: ERROR_RESPONSES["boxVersionOutdated"]
        | ERROR_RESPONSES["boxMaxSizeTooLow"]
        | ERROR_RESPONSES["incompleteOrFailed"],
        status.HTTP_503_SERVICE_UNAVAILABLE: ERROR_RESPONSES[
            "boxStatsUnavailableVersioned"
        ],
    },
)
@TRACER.start_as_current_span("routes.update_box")
async def update_box(  # noqa: C901, PLR0912
    box_id: UUID4,
    box_update: rest_models.BoxUpdateRequest,
    work_order: Annotated[
        rest_models.ChangeFileBoxWorkOrder,
        http_authorization.require_change_file_box_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
) -> None:
    """Update a FileUploadBox state or max_size.

    Request body must contain a `version` field (for optimistic locking) plus either
    a `state` field indicating the target state or a `max_size` field with the
    new size limit. Requires ChangeFileBoxWorkOrder token from the RS. When updating
    state, the work type must match the target state. When updating max_size, the
    work type must be 'resize'. Users are only allowed to lock the box; a Data Steward
    role is required to do everything else.
    """
    if box_update.state is not None:
        required_work_type = BOX_STATE_TO_WORK_TYPE.get(box_update.state)
        if not required_work_type:
            raise http_exceptions.HttpNotAuthorizedError()
    else:  # the validator guarantees that max_size is set in this case
        required_work_type = "resize"

    if work_order.box_id != box_id or work_order.work_type != required_work_type:
        raise http_exceptions.HttpNotAuthorizedError()

    try:
        if box_update.max_size is not None:
            await upload_controller.update_box_max_size(
                box_id=box_id, version=box_update.version, max_size=box_update.max_size
            )
        else:
            match box_update.state:
                case "locked":
                    await upload_controller.lock_file_upload_box(
                        box_id=box_id,
                        version=box_update.version,
                        force=box_update.force,
                    )
                case "open":
                    await upload_controller.unlock_file_upload_box(
                        box_id=box_id, version=box_update.version
                    )
                case "archived":
                    await upload_controller.archive_file_upload_box(
                        box_id=box_id, version=box_update.version
                    )
    except UploadControllerPort.BoxNotFoundError as error:
        raise http_exceptions.HttpBoxNotFoundError(box_id=box_id) from error
    except UploadControllerPort.BoxVersionError as error:
        raise http_exceptions.HttpBoxVersionError(box_id=box_id) from error
    except UploadControllerPort.BoxMaxSizeTooLowError as error:
        raise http_exceptions.HttpMaxSizeTooLowError(
            box_id=box_id, max_size=error.max_size, current_size=error.current_size
        ) from error
    except UploadControllerPort.IncompleteOrFailedError as error:
        raise http_exceptions.HttpIncompleteOrFailedError(
            box_id=error.box_id,
            incomplete_uploads=error.incomplete_uploads,
            need_attention=error.need_attention,
            not_uploaded=error.not_uploaded,
        ) from error
    except UploadControllerPort.BoxStatsError as error:
        # The controller already logs the underlying cause, so don't re-log here
        raise http_exceptions.HttpBoxStatsUnavailableError(
            box_id=box_id, versioned=True
        ) from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error


@router.get(
    "/boxes/{box_id}/uploads",
    summary="Retrieve a paginated list of file uploads for the given box",
    operation_id="getBoxUploads",
    status_code=status.HTTP_200_OK,
    response_model=rest_models.BoxUploadsPage,
    response_description="Paginated list of file uploads for the box",
    responses={
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["boxNotFound"],
    },
)
@TRACER.start_as_current_span("routes.get_box_uploads")
async def get_box_uploads(  # noqa: PLR0913
    box_id: UUID4,
    work_order: Annotated[
        rest_models.ViewFileBoxWorkOrder,
        http_authorization.require_view_file_box_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=0, le=1000)] = 10,
    sort: Annotated[
        rest_models.SortString | None,
        Query(
            description="A comma-separated list of FileUpload field names defining"
            + " the sort order, where field names prefixed with '-' indicate"
            + " descending order (e.g. 'state,-decrypted_size')."
            + " Defaults to sorting by alias in ascending order."
            + " If 'alias' is not referenced, it is appended as an ascending"
            + " tiebreaker to guarantee a stable order."
        ),
    ] = None,
    with_checksums: Annotated[
        bool,
        Query(
            description="If True, include the part checksum lists"
            + " (encrypted_parts_md5 and encrypted_parts_sha256) in the returned"
            + " FileUploads. They are omitted by default as they can be very large."
        ),
    ] = False,
) -> rest_models.BoxUploadsPage:
    """Retrieve a paginated list of FileUploads for a FileUploadBox.

    Requires ViewFileBoxWorkOrder token from the RS.
    """
    if work_order.box_id != box_id:
        raise http_exceptions.HttpNotAuthorizedError()

    try:
        file_uploads, total_count = await upload_controller.get_box_file_info(
            box_id=box_id,
            skip=skip,
            limit=limit,
            sort=sort.split(",") if sort else ["alias"],
            with_checksums=with_checksums,
        )
    except UploadControllerPort.BoxNotFoundError as error:
        raise http_exceptions.HttpBoxNotFoundError(box_id=box_id) from error
    except UploadControllerPort.PaginationError as error:
        raise http_exceptions.HttpPaginationError() from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error

    return rest_models.BoxUploadsPage(items=file_uploads, total_count=total_count)


@router.post(
    "/rpc/boxes/file-state-counts",
    summary="Count the file uploads per state in the given boxes",
    operation_id="getFileStateCounts",
    status_code=status.HTTP_200_OK,
    response_model=dict[UUID4, dict[FileUploadState, int]],
    response_description=(
        "The number of file uploads per state for each box. All states are included,"
        + " also init, failed and cancelled, which do not count toward a box's"
        + " file_count. Boxes without uploads and states without uploads are absent."
    ),
)
@TRACER.start_as_current_span("routes.get_file_state_counts")
async def get_file_state_counts(
    request: rest_models.FileStateCountsRequest,
    work_order: Annotated[
        rest_models.ViewFileBoxStatsWorkOrder,
        http_authorization.require_view_file_box_stats_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
) -> dict[UUID4, dict[FileUploadState, int]]:
    """Count the FileUploads per state in each of the given FileUploadBoxes.

    Unknown box IDs are ignored. Requires a ViewFileBoxStatsWorkOrder token from the RS.
    """
    try:
        return await upload_controller.get_file_state_counts(box_ids=request.box_ids)
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error


@router.post(
    "/boxes/{box_id}/uploads",
    summary="Add a new FileUpload to an existing FileUploadBox",
    operation_id="createFileUpload",
    status_code=status.HTTP_201_CREATED,
    response_model=rest_models.FileUploadCreationResponse,
    response_description="The file_id of the newly created FileUpload",
    responses={
        status.HTTP_400_BAD_REQUEST: ERROR_RESPONSES["noSuchStorage"]
        | ERROR_RESPONSES["invalidPartSize"],
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["boxNotFound"],
        status.HTTP_409_CONFLICT: ERROR_RESPONSES["boxStateError"]
        | ERROR_RESPONSES["fileUploadAlreadyExists"]
        | ERROR_RESPONSES["orphanedMultipartUpload"],
        status.HTTP_507_INSUFFICIENT_STORAGE: ERROR_RESPONSES["boxMaxSizeExceeded"],
        status.HTTP_429_TOO_MANY_REQUESTS: ERROR_RESPONSES["tooManyOpenUploads"],
        status.HTTP_503_SERVICE_UNAVAILABLE: ERROR_RESPONSES["boxStatsUnavailable"],
    },
)
@TRACER.start_as_current_span("routes.create_file_upload")
async def create_file_upload(  # noqa: C901
    box_id: UUID4,
    file_upload_creation: rest_models.FileUploadCreationRequest,
    work_order: Annotated[
        rest_models.CreateFileWorkOrder,
        http_authorization.require_create_file_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
) -> rest_models.FileUploadCreationResponse:
    """Add a new FileUpload to an existing FileUploadBox.

    Creates a new file upload within the specified box with the provided alias, checksum, and size.
    Initiates a multipart upload and returns the file ID, file alias, and storage alias
    for the newly created upload. The file alias may be used by clients to ensure the
    response pertains to the correct file.

    Requires a CreateFileWorkOrder token from the WPS.
    """
    file_alias = file_upload_creation.alias
    if work_order.box_id != box_id or work_order.alias != file_alias:
        raise http_exceptions.HttpNotAuthorizedError()

    try:
        file_id, storage_alias = await upload_controller.initiate_file_upload(
            box_id=box_id,
            alias=file_alias,
            decrypted_size=file_upload_creation.decrypted_size,
            encrypted_size=file_upload_creation.encrypted_size,
            part_size=file_upload_creation.part_size,
            overwrite=file_upload_creation.overwrite,
        )
    except UploadControllerPort.BoxNotFoundError as error:
        raise http_exceptions.HttpBoxNotFoundError(box_id=box_id) from error
    except UploadControllerPort.BoxStateError as error:
        raise http_exceptions.HttpBoxStateError(
            box_id=box_id, box_state=error.box_state
        ) from error
    except UploadControllerPort.BoxMaxSizeExceededError as error:
        raise http_exceptions.HttpBoxMaxSizeExceededError(
            box_id=box_id,
            max_size=error.max_size,
            current_size=error.current_size,
            file_alias=file_alias,
        ) from error
    except UploadControllerPort.TooManyOpenUploadsError as error:
        raise http_exceptions.HttpTooManyOpenUploadsError(
            box_id=box_id,
            max_concurrent=error.max_concurrent,
        ) from error
    except UploadControllerPort.FileUploadAlreadyExists as error:
        raise http_exceptions.HttpFileUploadAlreadyExistsError(
            alias=file_alias
        ) from error
    except UploadControllerPort.UnknownStorageAliasError as error:
        # This should not happen in normal operation since the box was already created
        # with a valid storage alias, but handle it just in case
        raise http_exceptions.HttpUnknownStorageAliasError() from error
    except UploadControllerPort.UploadAlreadyInProgressError as error:
        raise http_exceptions.HttpOrphanedMultipartUploadError(
            file_alias=file_alias
        ) from error
    except UploadControllerPort.PartSizeError as error:
        raise http_exceptions.HttpPartSizeError(
            file_alias=file_alias, part_size=error.part_size
        ) from error
    except UploadControllerPort.BoxStatsError as error:
        # The box's size could not be counted, the request should be repeated
        raise http_exceptions.HttpBoxStatsUnavailableError(box_id=box_id) from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error

    return rest_models.FileUploadCreationResponse(
        file_id=file_id, alias=file_alias, storage_alias=storage_alias
    )


@router.get(
    "/boxes/{box_id}/uploads/{file_id}/parts/{part_no}",
    summary="Get pre-signed S3 upload URL for file part",
    operation_id="getPartUploadUrl",
    status_code=status.HTTP_200_OK,
    response_model=str,
    response_description="The pre-signed URL for uploading the file part",
    responses={
        status.HTTP_400_BAD_REQUEST: ERROR_RESPONSES["noSuchStorage"],
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["fileUploadNotFound"]
        | ERROR_RESPONSES["s3UploadNotFound"],
    },
)
@TRACER.start_as_current_span("routes.get_part_upload_url")
async def get_part_upload_url(  # noqa: PLR0913
    box_id: UUID4,
    file_id: UUID4,
    part_no: Annotated[int, Path(ge=1, le=MAX_PART_COUNT)],
    work_order: Annotated[
        rest_models.UploadFileWorkOrder,
        http_authorization.require_upload_file_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
    background_tasks: BackgroundTasks,
) -> str:
    """Get pre-signed S3 upload URL for a specific file part.

    Returns a pre-signed URL that can be used to upload the bytes for the specified
    part number of the specified file upload.
    Requires an UploadFileWorkOrder token from the WPS.
    """
    if work_order.box_id != box_id or work_order.file_id != file_id:
        raise http_exceptions.HttpNotAuthorizedError()
    if work_order.work_type != "upload":
        raise http_exceptions.HttpNotAuthorizedError(status_code=401)

    try:
        presigned_url = await upload_controller.get_part_upload_url(
            box_id=box_id, file_id=file_id, part_no=part_no
        )
        background_tasks.add_task(
            upload_controller.refresh_upload_activity, file_id=file_id
        )
    except UploadControllerPort.FileUploadNotFound as error:
        raise http_exceptions.HttpFileUploadNotFoundError(file_id=file_id) from error
    except UploadControllerPort.UnknownStorageAliasError as error:
        raise http_exceptions.HttpUnknownStorageAliasError() from error
    except UploadControllerPort.UploadSessionNotFoundError as error:
        raise http_exceptions.HttpS3UploadNotFoundError() from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error

    return presigned_url


@router.patch(
    "/boxes/{box_id}/uploads/{file_id}",
    summary="Complete file upload",
    operation_id="completeFileUpload",
    status_code=status.HTTP_204_NO_CONTENT,
    response_description="File upload completed successfully",
    responses={
        status.HTTP_400_BAD_REQUEST: ERROR_RESPONSES["checksumMismatch"]
        | ERROR_RESPONSES["uploadSizeMismatch"],
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["boxNotFound"]
        | ERROR_RESPONSES["fileUploadNotFound"],
        status.HTTP_409_CONFLICT: ERROR_RESPONSES["boxStateError"]
        | ERROR_RESPONSES["fileUploadStateError"],
        status.HTTP_500_INTERNAL_SERVER_ERROR: ERROR_RESPONSES[
            "s3UploadCompletionFailure"
        ],
        status.HTTP_503_SERVICE_UNAVAILABLE: ERROR_RESPONSES["boxStatsUnavailable"],
    },
)
@TRACER.start_as_current_span("routes.complete_file_upload")
async def complete_file_upload(  # noqa: C901
    box_id: UUID4,
    file_id: UUID4,
    file_upload_completion: rest_models.FileUploadCompletionRequest,
    work_order: Annotated[
        rest_models.CloseFileWorkOrder,
        http_authorization.require_close_file_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
) -> None:
    """Complete file upload by instructing S3 to finalize the multipart upload.

    Concludes the file upload process in UCS by instructing S3 to complete the
    multipart upload for the specified file.
    Requires a CloseFileWorkOrder token from the WPS.
    """
    if work_order.box_id != box_id or work_order.file_id != file_id:
        raise http_exceptions.HttpNotAuthorizedError()

    try:
        await upload_controller.complete_file_upload(
            box_id=box_id,
            file_id=file_id,
            unencrypted_checksum=file_upload_completion.decrypted_sha256,
            encrypted_checksum=file_upload_completion.encrypted_md5,
            encrypted_parts_md5=file_upload_completion.encrypted_parts_md5,
            encrypted_parts_sha256=file_upload_completion.encrypted_parts_sha256,
        )
    except UploadControllerPort.BoxNotFoundError as error:
        raise http_exceptions.HttpBoxNotFoundError(box_id=box_id) from error
    except UploadControllerPort.BoxStateError as error:
        raise http_exceptions.HttpBoxStateError(
            box_id=box_id, box_state=error.box_state
        ) from error
    except UploadControllerPort.FileUploadNotFound as error:
        raise http_exceptions.HttpFileUploadNotFoundError(file_id=file_id) from error
    except UploadControllerPort.FileUploadStateError as error:
        raise http_exceptions.HttpFileUploadStateError(file_id=file_id) from error
    except UploadControllerPort.UploadCompletionError as error:
        raise http_exceptions.HttpUploadCompletionError(
            box_id=box_id, file_id=file_id
        ) from error
    except UploadControllerPort.ChecksumMismatchError as error:
        raise http_exceptions.HttpChecksumMismatchError(file_id=file_id) from error
    except UploadControllerPort.UploadSizeMismatchError as error:
        raise http_exceptions.HttpUploadSizeMismatchError(file_id=file_id) from error
    except UploadControllerPort.BoxStatsError as error:
        # The controller already logs the underlying cause, so don't re-log here
        raise http_exceptions.HttpBoxStatsUnavailableError(box_id=box_id) from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error


@router.post(
    "/rpc/boxes/{box_id}/uploads/{file_id}/requeue",
    summary="Requeue a FileUpload that failed interrogation",
    operation_id="requeueFileUpload",
    status_code=status.HTTP_204_NO_CONTENT,
    response_description="FileUpload requeued successfully",
    responses={
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["boxNotFound"]
        | ERROR_RESPONSES["fileUploadNotFound"],
        status.HTTP_409_CONFLICT: ERROR_RESPONSES["boxStateError"]
        | ERROR_RESPONSES["fileUploadStateError"],
        status.HTTP_500_INTERNAL_SERVER_ERROR: ERROR_RESPONSES["requeueError"],
    },
)
@TRACER.start_as_current_span("routes.requeue_file_upload")
async def requeue_file_upload(
    box_id: UUID4,
    file_id: UUID4,
    work_order: Annotated[
        rest_models.RequeueFailedFileWorkOrder,
        http_authorization.require_requeue_file_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
) -> None:
    """Set a 'failed_interrogation' FileUpload back to 'inbox' to interrogate it again.

    The object is still in the inbox bucket, so no re-upload is needed.
    Returns 409 if the box is archived or the FileUpload's state precludes a requeue.
    Returns 500 with `requeueError` if the object is missing from the inbox bucket.
    Requires a `RequeueFailedFileWorkOrder` token.
    """
    if work_order.box_id != box_id or work_order.file_id != file_id:
        raise http_exceptions.HttpNotAuthorizedError()

    try:
        await upload_controller.requeue_single_file_upload(
            box_id=box_id, file_id=file_id
        )
    except UploadControllerPort.BoxNotFoundError as error:
        raise http_exceptions.HttpBoxNotFoundError(box_id=box_id) from error
    except UploadControllerPort.BoxStateError as error:
        raise http_exceptions.HttpBoxStateError(
            box_id=box_id, box_state=error.box_state
        ) from error
    except UploadControllerPort.FileUploadNotFound as error:
        raise http_exceptions.HttpFileUploadNotFoundError(file_id=file_id) from error
    except UploadControllerPort.FileUploadStateError as error:
        raise http_exceptions.HttpFileUploadStateError(file_id=file_id) from error
    except UploadControllerPort.S3ObjectMissingError as error:
        # The S3 adapter already logs the missing object at ERROR level
        raise http_exceptions.HttpRequeueError(file_id=file_id) from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error


@router.post(
    "/rpc/boxes/{box_id}/requeue",
    summary="Requeue all FileUploads in a box that failed interrogation",
    operation_id="requeueAllFailedFileUploads",
    status_code=status.HTTP_200_OK,
    response_model=rest_models.RequeueAllFailedResponse,
    response_description="The FileUploads that were requeued and the ones skipped",
    responses={
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["boxNotFound"],
        status.HTTP_409_CONFLICT: ERROR_RESPONSES["boxStateError"],
    },
)
@TRACER.start_as_current_span("routes.requeue_all_failed_file_uploads")
async def requeue_all_failed_file_uploads(
    box_id: UUID4,
    work_order: Annotated[
        rest_models.RequeueAllFailedWorkOrder,
        http_authorization.require_requeue_all_failed_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
) -> rest_models.RequeueAllFailedResponse:
    """Set every 'failed_interrogation' FileUpload in the box back to 'inbox'.

    Files that couldn't be requeued due to an error are reported in the `skipped` list
    instead of failing the whole operation.
    Requires a `RequeueAllFailedWorkOrder` token.
    """
    if work_order.box_id != box_id:
        raise http_exceptions.HttpNotAuthorizedError()

    try:
        results = await upload_controller.requeue_all_box_uploads(box_id=box_id)
        return rest_models.RequeueAllFailedResponse(
            requeued=results.requeued, skipped=results.skipped
        )
    except UploadControllerPort.BoxNotFoundError as error:
        raise http_exceptions.HttpBoxNotFoundError(box_id=box_id) from error
    except UploadControllerPort.BoxStateError as error:
        raise http_exceptions.HttpBoxStateError(
            box_id=box_id, box_state=error.box_state
        ) from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error


@router.delete(
    "/boxes/{box_id}/uploads/{file_id}",
    summary="Remove a FileUpload from the FileUploadBox",
    operation_id="removeFileUpload",
    status_code=status.HTTP_204_NO_CONTENT,
    response_description="FileUpload removed successfully",
    responses={
        status.HTTP_400_BAD_REQUEST: ERROR_RESPONSES["noSuchStorage"],
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["boxNotFound"]
        | ERROR_RESPONSES["fileUploadNotFound"],
        status.HTTP_409_CONFLICT: ERROR_RESPONSES["boxStateError"],
        status.HTTP_500_INTERNAL_SERVER_ERROR: ERROR_RESPONSES["uploadAbortError"],
        status.HTTP_503_SERVICE_UNAVAILABLE: ERROR_RESPONSES["boxStatsUnavailable"],
    },
)
@TRACER.start_as_current_span("routes.remove_file_upload")
async def remove_file_upload(
    box_id: UUID4,
    file_id: UUID4,
    work_order: Annotated[
        rest_models.DeleteFileWorkOrder,
        http_authorization.require_delete_file_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
) -> None:
    """Remove a FileUpload from the FileUploadBox.

    Deletes the FileUpload and tells S3 to cancel the multipart upload if applicable.
    Returns 404 if the FileUpload or box does not exist.
    Requires a DeleteFileWorkOrder token from the WPS.
    """
    if work_order.box_id != box_id or work_order.file_id != file_id:
        raise http_exceptions.HttpNotAuthorizedError()

    try:
        await upload_controller.remove_file_upload(
            box_id=box_id, file_id=file_id, require_unlocked=True
        )
    except UploadControllerPort.BoxNotFoundError as error:
        raise http_exceptions.HttpBoxNotFoundError(box_id=box_id) from error
    except UploadControllerPort.BoxStateError as error:
        raise http_exceptions.HttpBoxStateError(
            box_id=box_id, box_state=error.box_state
        ) from error
    except UploadControllerPort.FileUploadNotFound as error:
        raise http_exceptions.HttpFileUploadNotFoundError(file_id=file_id) from error
    except UploadControllerPort.UnknownStorageAliasError as error:
        raise http_exceptions.HttpUnknownStorageAliasError() from error
    except UploadControllerPort.UploadAbortError as error:
        raise http_exceptions.HttpUploadAbortError() from error
    except UploadControllerPort.BoxStatsError as error:
        # The controller already logs the underlying cause, so don't re-log here
        raise http_exceptions.HttpBoxStatsUnavailableError(box_id=box_id) from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error


@router.delete(
    "/boxes/{box_id}",
    summary="Remove a FileUploadBox and all its associated uploads",
    operation_id="removeFileUploadBox",
    status_code=status.HTTP_204_NO_CONTENT,
    response_description="FileUploadBox and all associated uploads removed successfully",
    responses={
        status.HTTP_404_NOT_FOUND: ERROR_RESPONSES["boxNotFound"],
        status.HTTP_409_CONFLICT: ERROR_RESPONSES["boxStateError"]
        | ERROR_RESPONSES["boxVersionOutdated"],
        status.HTTP_500_INTERNAL_SERVER_ERROR: ERROR_RESPONSES["uploadAbortError"],
    },
)
@TRACER.start_as_current_span("routes.remove_file_upload_box")
async def remove_file_upload_box(
    box_id: UUID4,
    work_order: Annotated[
        rest_models.DeleteFileBoxWorkOrder,
        http_authorization.require_delete_file_box_work_order,
    ],
    upload_controller: dummies.UploadControllerDummy,
    version: Annotated[
        int | None,
        Query(
            description="The expected current version of the box (optional optimistic"
            + " locking). If provided and outdated, the deletion is rejected."
        ),
    ] = None,
) -> None:
    """Remove a FileUploadBox and all its associated FileUploads.

    Cancels any in-progress S3 uploads, removes inbox objects from S3, then deletes
    the box and all its FileUploads from the database. Deletion is blocked if the box
    is archived, or if a `version` query parameter is supplied and doesn't match the
    current box version. Requires a DeleteFileBoxWorkOrder token from the RS.
    """
    if work_order.box_id != box_id:
        raise http_exceptions.HttpNotAuthorizedError()

    try:
        await upload_controller.remove_file_upload_box(box_id=box_id, version=version)
    except UploadControllerPort.BoxNotFoundError as error:
        raise http_exceptions.HttpBoxNotFoundError(box_id=box_id) from error
    except UploadControllerPort.BoxVersionError as error:
        raise http_exceptions.HttpBoxVersionError(box_id=box_id) from error
    except UploadControllerPort.BoxStateError as error:
        raise http_exceptions.HttpBoxStateError(
            box_id=box_id, box_state=error.box_state
        ) from error
    except UploadControllerPort.FileUploadStateError as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error
    except UploadControllerPort.UploadAbortError as error:
        raise http_exceptions.HttpUploadAbortError() from error
    except Exception as error:
        log.error(error, exc_info=True)
        raise http_exceptions.HttpInternalError() from error
