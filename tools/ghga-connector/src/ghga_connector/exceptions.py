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

"""Custom Exceptions."""

from pathlib import Path

import httpx2
from pydantic import UUID4
from tenacity import RetryError

from ghga_connector.constants import (
    MAX_PART_NUMBER,
)


def extract_reason(exception: BaseException) -> str:
    """Build a human-readable reason string from an exception.

    Fall back to a default message pointing to the qualified error type if there's no
    message from which the reason can be extracted.
    """
    message = str(exception).strip()
    if message:
        return message
    exc_type = type(exception)
    return (
        f"An exception of type '{exc_type.__module__}.{exc_type.__qualname__}'"
        " was raised without a message."
    )


class AbortBatchProcessError(RuntimeError):
    """Thrown when user selected to not proceed with batch processing"""

    def __init__(self):
        message = "Aborting batch process"
        super().__init__(message)


class ApiNotReachableError(RuntimeError):
    """Thrown when the api is not reachable."""

    def __init__(self, *, api_url: str):
        message = f"The url '{api_url}' is currently not reachable."
        super().__init__(message)


class AuthorizationError(RuntimeError):
    """Raised when a protected endpoint returns a 401 or 403"""

    def __init__(self):
        msg = "Your request did not include valid credentials."
        super().__init__(msg)


class BadResponseCodeError(RuntimeError):
    """Thrown when a request returns an unexpected response code (e.g. 500)"""

    def __init__(self, *, url: str, response_code: int):
        self.response_code = response_code
        message = f"The request to '{url}' failed with response code {response_code}."
        super().__init__(message)


class BoxStatsUnavailableError(RuntimeError):
    """Raised when the Upload API can't refresh a FileUploadBox's aggregate stats.

    The requested action (completing or deleting a file upload) already succeeded on
    the server; only the box's cached size/file-count totals failed to update after
    repeated attempts. Retrying the same request is safe.
    """

    def __init__(self, *, file_alias: str):
        msg = (
            f"'{file_alias}' was processed successfully, but the Upload API could not"
            " refresh the upload box's stats afterward. This does not affect the file"
            " itself; retry the request if the box's stats need to be current"
            " immediately."
        )
        super().__init__(msg)


class ChecksumMismatchError(RuntimeError):
    """Raised when the checksums provided for an upload don't match what S3 calculated."""

    def __init__(self):
        msg = (
            "The checksums provided for the uploaded file do not match the checksums"
            " calculated by S3."
        )
        super().__init__(msg)


class _FileUploadError(RuntimeError):
    """Base error class for top-level errors in file upload"""

    def __init__(
        self,
        *,
        action: str,
        file_alias: str,
        exception: BaseException,
        file_id: UUID4 | None = None,
    ):
        # Build a human-readable reason string from the exception
        reason = extract_reason(exception)

        # Make sure we only use one period at the end of the error message
        reason = reason.rstrip(". \n")

        # Make first character of 'reason' lowercase
        reason = reason[0].lower() + reason[1:]

        # Calculate whether to show the file ID and if so format it
        file_id_portion = f" ({file_id=})" if file_id else ""
        msg = (
            f"Failed to {action} upload for file with alias {file_alias}"
            + f"{file_id_portion} because {reason}."
        )
        super().__init__(msg)


class CompleteFileUploadError(_FileUploadError):
    """Raised when there's a problem trying to complete an upload."""

    def __init__(self, *, file_alias: str, exception: BaseException):
        super().__init__(action="complete", file_alias=file_alias, exception=exception)


class ConnectionFailedError(RuntimeError):
    """Thrown when a ConnectError or ConnectTimeout error is raised by httpx2"""

    def __init__(self, *, url: str, reason: str):
        message = f"Request to '{url}' failed to connect. Reason: {reason}"
        super().__init__(message)


class CreateFileUploadError(_FileUploadError):
    """Raised when there's a problem trying to create a new FileUpload."""

    def __init__(self, *, file_alias: str, exception: BaseException):
        super().__init__(action="initiate", file_alias=file_alias, exception=exception)


class DirectoryDoesNotExistError(RuntimeError):
    """Thrown when the specified directory does not exist."""

    def __init__(self, *, directory: Path):
        message = f"The directory '{directory}' does not exist."
        super().__init__(message)


class DownloadError(RuntimeError):
    """Raised when an error is encountered during file download"""

    def __init__(self, *, exception: BaseException):
        reason = extract_reason(exception)
        message = f"Download tasks did not complete successfully. Reason: {reason}"
        super().__init__(message)


class CiphertextSizeMismatch(RuntimeError):
    """Thrown when the encrypted file content length differs from the computed one."""

    def __init__(self, *, actual_ciphertext_size: int, expected_ciphertext_size: int):
        message = (
            "Mismatch between actual and calculated encrypted file size:\n"
            + f"Is: {actual_ciphertext_size}\n"
            + f"Should be: {expected_ciphertext_size}"
        )
        super().__init__(message)


class EnvelopeNotFoundError(RuntimeError):
    """Thrown when the envelope requested for a file could not be retrieved"""

    def __init__(self, *, file_id: str):
        message = (
            f"The request for an envelope for the file with ID '{file_id}' failed."
        )
        super().__init__(message)


class FileAlreadyEncryptedError(RuntimeError):
    """Thrown when the specified file is already encrypted."""

    def __init__(self, *, file_path: Path):
        message = (
            f"The file '{file_path}' is already Crypt4GH encrypted. Provide data "
            + "without Crypt4GH encryption."
        )
        super().__init__(message)


class FileAlreadyExistsError(RuntimeError):
    """Thrown when the specified file already exists."""

    def __init__(self, *, output_file: str):
        message = f"The file '{output_file}' already exists."
        super().__init__(message)


class DeleteFileUploadError(_FileUploadError):
    """Raised when there's a problem deleting a FileUpload in the Upload API"""

    def __init__(self, *, file_alias: str, file_id: UUID4, exception: BaseException):
        super().__init__(
            action="delete",
            file_alias=file_alias,
            file_id=file_id,
            exception=exception,
        )


class FileDoesNotExistError(RuntimeError):
    """Thrown when the specified file does not exist."""

    def __init__(self, *, file_path: Path):
        message = f"The file '{file_path}' does not exist."
        super().__init__(message)


class FileNotInBoxError(RuntimeError):
    """Raised when no upload with the given alias exists in the upload box."""

    def __init__(self, *, file_alias: str):
        message = f"No file with alias '{file_alias}' was found in the upload box."
        super().__init__(message)


class FileUploadStateError(RuntimeError):
    """Raised when the requested action is incompatible with the FileUpload's state.

    At the moment, this is only raised when trying to complete a failed or cancelled
    file upload.
    """

    def __init__(self, *, alias: str):
        msg = f"Cannot complete {alias} because it appears to be cancelled or failed."
        super().__init__(msg)


class FileNotRegisteredError(RuntimeError):
    """Thrown when a request for a file returns a 404 error."""

    def __init__(self, *, file_id: str):
        message = (
            f"The request for the file '{file_id}' failed, "
            "because this file id does not exist."
        )
        super().__init__(message)


class GetEnvelopeError(RuntimeError):
    """Raised when fetching a header envelope fails"""


class InvalidBoxError(RuntimeError):
    """Raised when receiving a 404 from the Upload API for a given box ID"""

    def __init__(self, *, work_package_id: UUID4):
        msg = f"The upload box associated with Work Package {work_package_id} doesn't exist."
        super().__init__(msg)


class InvalidFileUploadError(RuntimeError):
    """Raised when receiving a 404 from the Upload API for a given file ID"""

    def __init__(self, *, work_package_id: UUID4, file_id: UUID4):
        msg = (
            f"The upload box associated with Work Package {work_package_id} doesn't"
            + f" have any files with the given file ID ({file_id})"
        )
        super().__init__(msg)


class InvalidPartSize(RuntimeError):
    """Raised when the server rejects the upload initialization due to an invalid part size."""

    def __init__(self):
        message = (
            "The file upload could not be initialized because an acceptable part size"
            " could not be determined."
        )
        super().__init__(message)


class InvalidWorkPackageToken(RuntimeError):
    """Thrown when the work package string pasted by the user could not be parsed"""

    def __init__(self, *, tries: int):
        message = f"Parsing of the work package string failed ({tries}) times."
        super().__init__(message)


class InvalidWorkPackageResponseError(RuntimeError):
    """
    Thrown when communication with the Work Package Service returns an unexpected response.
    This should be used instead of BadResponseError when handling Work Package API results to differentiate.
    """

    def __init__(self, *, url: str, response_code: int):
        self.response_code = response_code
        message = (
            f"The request to the Work Package API at '{url}' failed with an unexpected response code "
            + f"of {response_code}."
        )
        super().__init__(message)


class MaxPartNoExceededError(RuntimeError):
    """
    Thrown when requesting a part number larger than the maximally possible number of parts.

    This exception should never be raised and indicates a bug.
    """

    def __init__(self):
        message = f"No more than ({MAX_PART_NUMBER}) file parts can be up-/downloaded."
        super().__init__(message)


class MaxWaitTimeExceededError(RuntimeError):
    """Thrown when the specified wait time for getting a download url has been exceeded."""

    def __init__(self, *, max_wait_time: int):
        message = f"Exceeded maximum wait time of ({max_wait_time}) seconds."
        super().__init__(message)


class NoS3AccessMethodError(RuntimeError):
    """Thrown when a request returns the desired response code, but no S3 Access Method"""

    def __init__(self, *, file_id: str):
        message = (
            f"DRS object for file ID '{file_id}' did not contain an S3 Access Method."
        )
        super().__init__(message)


class NoFileAccessError(RuntimeError):
    """
    Thrown when a user does not have the credentials to access metadata or start an
    upload for a specific file identified by the given file_id (response code 403)
    """

    def __init__(self, *, file_id: str):
        message = f"You are not registered as a data submitter for the file with the id '{file_id}'."
        super().__init__(message)


class NoUploadAccessError(RuntimeError):
    """
    Thrown when a user does not have the credentials to get or change details of an
    ongoing upload identified by the given upload_id (response code 403)
    """

    def __init__(self, *, upload_id: str):
        message = (
            "You are not registered as a data submitter "
            + f"for the file corresponding to the upload_id '{upload_id}'."
        )
        super().__init__(message)


class NoWorkPackageAccessError(RuntimeError):
    """
    Thrown when the given auth token does not provide access for
    a specific work package id (response code 403)
    """

    def __init__(self, *, work_package_id: UUID4):
        message = (
            "This auth token is not valid "
            f"for the work package with the id '{work_package_id}'."
        )
        super().__init__(message)


class OrphanedUploadError(RuntimeError):
    """Raised when a multipart upload is found to be already in progress for a file
    which we are trying to create. This is a rare situation that will have to be
    resolved by the GHGA dev team if it occurs.
    """

    def __init__(self, *, file_alias: str, file_upload_box_id: UUID4):
        msg = (
            "A multipart upload is already in progress for this file, but"
            + " cannot be aborted due to a system error. Please contact the GHGA Help"
            + " Desk and request manual abortion of any S3 uploads for file alias"
            + f" {file_alias} in FileUploadBox {file_upload_box_id}."
        )
        super().__init__(msg)


class OutputPathIsNotDirectory(RuntimeError):
    """Thrown when specified output path is not a directory"""

    def __init__(self, *, directory: Path):
        message = (
            f"Path of output directory '{directory}' exists, but is not a directory."
        )
        super().__init__(message)


class PrivateKeyFileDoesNotExistError(RuntimeError):
    """Thrown when the specified private key file does not exist."""

    def __init__(self, *, private_key_path: Path):
        message = (
            f"The private key file '{private_key_path}' does not exist. Pass"
            + " --my-private-key-path to use another file."
        )
        super().__init__(message)


class PubKeyFileDoesNotExistError(RuntimeError):
    """Thrown when the specified public key file does not exist."""

    def __init__(self, *, public_key_path: Path):
        message = (
            f"The public key file '{public_key_path}' does not exist. Pass"
            + " --my-public-key-path to use another file."
        )
        super().__init__(message)


class PubKeyMismatchError(RuntimeError):
    """
    Thrown when the user public key announced in the submission metadata retrieved from
    the work package service does not match the user public key provided to the connector
    """

    def __init__(self):
        message = "Provided public key does not match the public key from the metadata."
        super().__init__(message)


class RangeIgnoredError(RuntimeError):
    """Thrown when a request returns other bytes than specified by its header.

    Without a `content_range`, assume the storage returned the whole file.
    """

    def __init__(self, *, start: int, end: int, content_range: str | None = None):
        returned = (
            "the whole file"
            if content_range is None
            else f"Content-Range '{content_range}'"
        )
        message = f"The storage returned {returned} instead of bytes {start}-{end}."
        super().__init__(message)


class RenameDownloadedFileError(RuntimeError):
    """
    Thrown when a downloaded file cannot be moved to its final location, as another file
    already exists at that location that was not present at the beginning of the batch process
    """

    def __init__(self, *, file_path: Path):
        message = (
            "Cannot move downloaded file to its final location as another file "
            + f"unexpectedly exists at '{file_path}'"
        )
        super().__init__(message)


class RequestFailedError(RuntimeError):
    """Thrown when a request fails without returning a response code"""

    def __init__(self, *, url: str, reason: str = ""):
        message = f"The request to '{url}' failed."
        if reason:
            message += f" Reason: {reason}"
        super().__init__(message)


class RetryTimeExpectedError(RuntimeError):
    """Thrown when a request didn't contain a retry time even though it was expected."""

    def __init__(self, *, url: str):
        message = f"No `Retry-After` header in response from server following the url: '{url}'"
        super().__init__(message)


class S3StorageError(RuntimeError):
    """Raised when there's a problem in the Upload API related to the S3 storage."""

    def __init__(self, *, work_package_id: UUID4):
        msg = (
            "There was a problem with the S3 storage configuration for the upload box"
            + f" associated with Work Package {work_package_id}."
        )
        super().__init__(msg)


class S3UploadMissingError(RuntimeError):
    """Raised when the Upload API indicates that the S3 instance does not have record
    of a multipart upload with the ID that is stored in the Upload API's database.
    """

    def __init__(self):
        msg = "The expected multipart upload wasn't found in S3"
        super().__init__(msg)


class S3PartUploadError(RuntimeError):
    """Raised when S3 refuses a part upload for another reason than a missing upload."""

    def __init__(self, reason: str):
        super().__init__(f"S3 refused the part upload ({reason})")


class TooManyOpenUploadsError(RuntimeError):
    """Raised when the Upload API refuses a new upload because the box already holds
    the most open uploads it accepts.

    Unlike other 429 answers it is not retried: only an upload that ends frees room.
    """

    def __init__(self, *, file_alias: str | None):
        msg = (
            "The upload box holds the most open uploads it accepts, so the upload for"
            + f" {file_alias} cannot start until another one ends."
        )
        super().__init__(msg)


class TooManyRequestsError(RuntimeError):
    """Raised when the Upload API returns 429 Too Many Requests during file upload init.

    This should not normally occur since uploads are processed sequentially, and
    indicates (possibly) an issue in the central services.
    """

    def __init__(self):
        msg = (
            "The Upload API returned 429, indicating that at least one upload must"
            + " finish before you can start another upload."
        )
        super().__init__(msg)


class UnauthorizedAPICallError(RuntimeError):
    """Thrown when a 403 is returned from a call requiring authorization."""

    def __init__(self, *, url: str, cause: str):
        message = f"Could not authorize call to '{url}': {cause}"
        super().__init__(message)


class UnexpectedError(RuntimeError):
    """Raised as a catch-all when unexpected errors occur."""

    def __init__(self, info: str):
        msg = f"An unexpected error occurred: {info}"
        super().__init__(msg)


class UnexpectedRetryResponseError(RuntimeError):
    """
    Thrown when an unexpected RetryResponse was received while requesting URLs for a
    staged download
    """

    def __init__(self):
        message = (
            "An unexpected RetryResponse was received while requesting URLs for a"
            + " staged download"
        )
        super().__init__(message)


class UploadAlreadyExistsError(RuntimeError):
    """Raised when trying to create a duplicate file upload."""

    def __init__(self, *, work_package_id: UUID4):
        msg = (
            "An upload for this file alias already exists in the upload box associated"
            + f" with Work Package {work_package_id}"
        )
        super().__init__(msg)


class UploadBoxLockedError(RuntimeError):
    """Raised when trying to add/remove files for a locked FileUploadBox."""

    def __init__(self, *, work_package_id: UUID4):
        msg = (
            f"The upload box associated with work package {work_package_id} is locked."
        )
        super().__init__(msg)


class UploadBoxSizeExceededError(RuntimeError):
    """Raised when adding a file would exceed the box's maximum size limit."""

    def __init__(self, *, file_alias: str, file_upload_box_id: UUID4):
        msg = (
            f"Cannot add file '{file_alias}' to upload box {file_upload_box_id}"
            " because it would exceed the box's maximum total size limit."
        )
        super().__init__(msg)


class UploadFileError(_FileUploadError):
    """Raised when there's a problem trying to upload a file part."""

    def __init__(self, *, file_alias: str, exception: BaseException):
        super().__init__(action="perform", file_alias=file_alias, exception=exception)


class UploadIdUnsetError(RuntimeError):
    """Thrown when the upload ID was not set for operations requiring a valid upload ID."""

    def __init__(self):
        message = "Upload ID is not set, upload was not initialized correctly."
        super().__init__(message)


class UploadNotRegisteredError(RuntimeError):
    """Thrown when a request for a multipart upload returns a 404 error."""

    def __init__(self, *, upload_id: str):
        message = (
            f"The request for the upload with the id '{upload_id}' failed, "
            "because this upload does not exist."
        )
        super().__init__(message)


class UploadSizeMismatchError(RuntimeError):
    """Raised when the size of the uploaded file doesn't match the declared size."""

    def __init__(self):
        msg = (
            "The size of the uploaded file does not match the size declared when the"
            " upload was initiated."
        )
        super().__init__(msg)


class WellKnownValueNotFound(RuntimeError):
    """
    Thrown when a 404 is returned from a call to the well-known-value-service for a
    specific value name.
    """

    def __init__(self, *, value_name):
        message = (
            f"Unable to retrieve value of '{value_name}' from well-known-value-service"
        )
        super().__init__(message)


class WellKnownValuesKeyUnknownError(RuntimeError):
    """Raised when the WKVS signs its values with a key the Connector doesn't trust."""

    def __init__(self, *, url: str):
        message = (
            f"The WKVS at '{url}' signs its values with a key this Connector doesn't"
            + " know. Please install the latest version of the GHGA Connector. If you"
            + " changed `wkvs_public_key`, check that it belongs to this WKVS."
        )
        super().__init__(message)


class WellKnownValuesUntrustedError(RuntimeError):
    """Raised when the WKVS response lacks a valid signature."""

    def __init__(self, *, url: str, reason: str):
        message = (
            f"The response from '{url}' can't be trusted: {reason} Please check"
            + " `wkvs_api_url`, and contact the GHGA Help Desk if you use the default."
        )
        super().__init__(message)


def raise_if_connection_failed(request_error: httpx2.RequestError, url: str):
    """Check if request exception is caused by hitting max retries and raise accordingly"""
    if isinstance(request_error, (httpx2.ConnectError, httpx2.ConnectTimeout)):
        raise ConnectionFailedError(url=url, reason=extract_reason(request_error))


# What a request can fail with once the retry transport has given up. Kept beside the
#  handler so no call site can drift out of step.
REQUEST_FAILURES = (RetryError, httpx2.RequestError)


def handle_request_error(
    exc: RetryError | httpx2.RequestError, *, url: str
) -> httpx2.Response:
    """Translate a request that ran out of retries into a Connector exception.

    Tenacity reraises the original exception when the final attempt errored and only
    wraps it in a `RetryError` when that attempt produced a response, so both forms
    reach the call sites. Returns that response when there is one.
    """
    if isinstance(exc, RetryError):
        wrapped_exception = exc.last_attempt.exception()
        if wrapped_exception is None:
            return exc.last_attempt.result()
        if not isinstance(wrapped_exception, httpx2.RequestError):
            raise wrapped_exception from exc
        request_error = wrapped_exception
    else:
        request_error = exc

    # Raises the more specific ConnectionFailedError if the connection never stood up
    raise_if_connection_failed(request_error=request_error, url=url)
    raise RequestFailedError(url=url, reason=str(request_error)) from exc
