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

"""Interface for the work package repository."""

from abc import ABC, abstractmethod

from pydantic import UUID4

from ars.core.models import (
    AccessGrant,
    AccessRequest,
    AccessRequestCreationData,
    AccessRequestPatchData,
    AccessRequestStatus,
    Dataset,
    VerificationSmsData,
)
from ghga_service_commons.auth.ghga import AuthContext


class AccessRequestRepositoryPort(ABC):
    """A repository for access requests."""

    class AccessRequestError(RuntimeError):
        """Error that is raised when an access request cannot be processed."""

        def __init__(self, message: str = "Access request error"):
            super().__init__(message)
            self.message = message

    class AccessRequestAuthorizationError(AccessRequestError):
        """Error that is raised when the user is not authorized."""

        def __init__(self, message: str = "Not authorized"):
            super().__init__(message)
            self.message = message

    class AccessRequestMissingIva(AccessRequestError):
        """Error raised when an IVA is needed, but not provided."""

        def __init__(self, message: str = "Access request is missing an IVA"):
            super().__init__(message)
            self.message = message

    class AccessRequestInvalidIva(AccessRequestError):
        """Error raised when the IVA does not belong to the requester."""

        def __init__(self, message: str = "The IVA does not belong to the requester"):
            super().__init__(message)
            self.message = message

    class AccessRequestClosed(AccessRequestError):
        """Error raised when the access request was already processed."""

        def __init__(self, message: str = "Access request has already been processed"):
            super().__init__(message)
            self.message = message

    class AccessRequestInvalidDuration(AccessRequestError):
        """Error raised when the time frame for access is invalid."""

    class AccessRequestEmailNotVerified(AccessRequestError):
        """Error raised when the contact e-mail address is not verified.

        It is verified if it is the requester's LS Login e-mail address,
        or if the requester verified it with a code and that has not expired.
        """

        def __init__(self, message: str = "The contact e-mail address is not verified"):
            super().__init__(message)
            self.message = message

    class AccessRequestNotFoundError(AccessRequestError):
        """Error raised when an access request cannot be found."""

        def __init__(self, message: str = "Access request not found"):
            super().__init__(message)
            self.message = message

    class AccessRequestServerError(AccessRequestError):
        """Error raised when there was some kind of server error."""

    class DatasetNotFoundError(RuntimeError):
        """Error raised when a dataset cannot be found."""

        def __init__(self, message: str = "Dataset not found"):
            super().__init__(message)
            self.message = message

    class AccessGrantsError(RuntimeError):
        """Error that is raised when access grants cannot be processed."""

        def __init__(self, message: str = "Access grants error"):
            super().__init__(message)
            self.message = message

    class AccessGrantNotFoundError(AccessGrantsError):
        """Error raised when an access grant cannot be found."""

        def __init__(self, message: str = "Access grant not found"):
            super().__init__(message)
            self.message = message

    @abstractmethod
    async def create(
        self, creation_data: AccessRequestCreationData, *, auth_context: AuthContext
    ) -> AccessRequest:
        """Create an access request and store it in the repository.

        Returns the created access request object.

        Users may only create access requests for themselves.

        Raises:
        - `AccessRequestAuthorizationError` if the user is not authorized.
        - `AccessRequestInvalidDuration` error if the dates are invalid.
        - `AccessRequestEmailNotVerified` if the contact e-mail address is
          not verified.
        - `DatasetNotFoundError` if no dataset with given ID is found.
        """
        ...

    @abstractmethod
    async def get(
        self,
        access_request_id: UUID4,
        *,
        auth_context: AuthContext,
    ) -> AccessRequest:
        """Get the an existing access requests with the given ID.

        Only data stewards are able to get requests created by other users.

        Raises:
        - `AccessRequestNotFoundError` if the specified request was not found
        - `AccessRequestAuthorizationError` if the user is not authorized
        """
        ...

    @abstractmethod
    async def find_all(
        self,
        *,
        dataset_id: str | None = None,
        user_id: UUID4 | None = None,
        status: AccessRequestStatus | None = None,
        auth_context: AuthContext,
    ) -> list[AccessRequest]:
        """Get the list of all access requests with the given properties.

        Only data stewards may list requests created by other users.

        Raises an `AccessRequestAuthorizationError` if the user is not authorized.
        """
        ...

    @abstractmethod
    async def update(
        self,
        access_request_id: UUID4,
        *,
        patch_data: AccessRequestPatchData,
        auth_context: AuthContext,
    ) -> None:
        """Update the status or other fields of the access request.

        If the status is set to allowed, an IVA ID must be provided or already exist.
        The access period is only checked when it is changed or the request is allowed.

        Only data stewards may use this method.

        Raises:
        - `AccessRequestNotFoundError` if the specified request was not found
        - `AccessRequestAuthorizationError` if the user is not authorized
        - `AccessRequestClosed` if the access request was already processed
        - `AccessRequestMissingIva` if an IVA is needed but not provided
        - `AccessRequestInvalidDuration` if the end date isn't later than the start date
          or the access period has ended
        - `AccessRequestServerError` if the access grant could not be registered
        """
        ...

    @abstractmethod
    async def send_verification_sms(
        self,
        access_request_id: UUID4,
        *,
        sms_data: VerificationSmsData,
        auth_context: AuthContext,
    ) -> str:
        """Send an SMS with a verification code for the given access request.

        The recipient is a person authorized to act for the DAC, who confirms the
        approval by sending the code back via the helpdesk. The sending is recorded
        in the internal note of the access request.

        Only data stewards may use this method, and only for pending requests.

        Returns the new internal note.

        Raises:
        - `AccessRequestNotFoundError` if the specified request was not found
        - `AccessRequestAuthorizationError` if the user is not authorized
        - `AccessRequestClosed` if the access request was already processed
        """
        ...

    @abstractmethod
    async def register_dataset(self, dataset: Dataset) -> None:
        """Register a dataset in the repository.

        If the dataset already exists, it will be updated.
        """
        ...

    @abstractmethod
    async def delete_dataset(self, dataset_id: str) -> None:
        """Delete the registered dataset with the given ID.

        Raises a `DatasetNotFoundError` if the dataset was not found.
        """
        ...

    @abstractmethod
    async def get_dataset(self, dataset_id: str) -> Dataset:
        """Get the registered dataset with the given ID.

        Raises a `DatasetNotFoundError` if the dataset was not found.
        """
        ...

    @abstractmethod
    async def get_grants(
        self,
        *,
        user_id: UUID4 | None = None,
        iva_id: UUID4 | None = None,
        dataset_id: str | None = None,
        valid: bool | None = None,
        auth_context: AuthContext,
    ) -> list[AccessGrant]:
        """Get the list of all download access grants with the given properties.

        The list also contains information about the corresponding user and dataset.

        Only data stewards may list grants created by other users.

        Raises:
        - `AccessRequestAuthorizationError` if the user is not authorized
        - `AccessGrantsError` if the grants could not be fetched
        - `DatasetNotFoundError` if any of the corresponding datasets was not found
        """
        ...

    @abstractmethod
    async def revoke_grant(
        self,
        grant_id: UUID4,
        *,
        auth_context: AuthContext,
    ) -> None:
        """Revoke an existing download access grant.

        Only data stewards may use this method.

        Raises:
        - `AccessGrantNotFoundError` if the specified grant was not found
        - `AccessRequestAuthorizationError` if the user is not authorized
        - `AccessRequestServerError` if the access grant could not be registered
        """
        ...
