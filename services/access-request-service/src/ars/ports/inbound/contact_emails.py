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

"""Interface for the registry of verified contact e-mail addresses."""

from abc import ABC, abstractmethod
from uuid import UUID

from ars.core.models import ContactEmail
from ghga_service_commons.auth.ghga import AuthContext
from ghga_service_commons.utils.utc_dates import UTCDatetime

__all__ = ["ContactEmailRegistryPort"]


class ContactEmailRegistryPort(ABC):
    """The contact e-mail addresses that users have verified with a code."""

    class ContactEmailError(RuntimeError):
        """Error that is raised when a contact e-mail address cannot be processed."""

        def __init__(self, message: str = "Contact e-mail error"):
            super().__init__(message)
            self.message = message

    class ContactEmailAuthorizationError(ContactEmailError):
        """Error raised when the user is not authorized."""

        def __init__(self, message: str = "Not authorized"):
            super().__init__(message)

    class ContactEmailNeedsNoCodeError(ContactEmailError):
        """Error raised when a code is requested for an address that needs none."""

        def __init__(
            self,
            message: str = "The e-mail address is your LS Login e-mail address"
            " or has already been verified",
        ):
            super().__init__(message)

    class ContactEmailTooManyCodesError(ContactEmailError):
        """Error raised when the user has requested too many codes recently."""

        def __init__(
            self,
            message: str = "Too many verification codes have been requested,"
            " please try again later",
        ):
            super().__init__(message)

    class ContactEmailNoCodeError(ContactEmailError):
        """Error raised when the address has no valid code.

        Either no code was sent to it, or the code has expired, was replaced
        by a newer one, or was voided after too many wrong attempts.
        """

        def __init__(
            self,
            message: str = "There is no valid verification code for this"
            " e-mail address, please request a new one",
        ):
            super().__init__(message)

    class ContactEmailWrongCodeError(ContactEmailError):
        """Error raised when the code is wrong, but more attempts are left."""

        def __init__(self, message: str = "The verification code is not correct"):
            super().__init__(message)

    class ContactEmailTooManyAttemptsError(ContactEmailError):
        """Error raised when the last allowed attempt failed and voided the code."""

        def __init__(
            self,
            message: str = "Too many wrong verification codes,"
            " please request a new one",
        ):
            super().__init__(message)

    class ContactEmailNotVerifiedError(ContactEmailError):
        """Error raised when an address is not verified, or its verification expired."""

        def __init__(self, message: str = "The contact e-mail address is not verified"):
            super().__init__(message)

    class ContactEmailNotFoundError(ContactEmailError):
        """Error raised when the user has no address with the given ID.

        Another user's ID raises it too, so that IDs cannot be probed.
        """

        def __init__(self, message: str = "The contact e-mail address was not found"):
            super().__init__(message)

    @abstractmethod
    async def send_code(self, email: str, *, auth_context: AuthContext) -> None:
        """Send a verification code to the given e-mail address of the user.

        A new code replaces the one sent to the same address before.
        A code that could not be sent does not count against the limit.

        Raises:
        - `ContactEmailAuthorizationError` if the user is not authorized.
        - `ContactEmailNeedsNoCodeError` if the address is the user's LS Login
          e-mail address or has a verification that has not expired.
        - `ContactEmailTooManyCodesError` if the user has reached the number
          of codes allowed in 24 hours.
        """
        ...

    @abstractmethod
    async def confirm_code(
        self, email: str, code: str, *, auth_context: AuthContext
    ) -> ContactEmail:
        """Verify the given e-mail address of the user with the code sent to it.

        Returns the verified address. An address whose verification has not
        expired is returned as it is when it has no valid code, so that a code
        sent twice, as by a double click, succeeds the second time too.

        Raises:
        - `ContactEmailAuthorizationError` if the user is not authorized.
        - `ContactEmailNoCodeError` if the address has no valid code.
        - `ContactEmailWrongCodeError` if the code is wrong.
        - `ContactEmailTooManyAttemptsError` if the code is wrong
          and this was the last allowed attempt.
        """
        ...

    @abstractmethod
    async def get_addresses(self, *, auth_context: AuthContext) -> list[ContactEmail]:
        """Get the addresses that the user has verified, expired ones included
        until they are purged.

        The most recently verified come first.

        Raises:
        - `ContactEmailAuthorizationError` if the user is not authorized.
        """
        ...

    @abstractmethod
    async def remove_address(
        self, contact_email_id: UUID, *, auth_context: AuthContext
    ) -> None:
        """Remove the verified address with the given ID, and its pending code.

        Requests made with the address keep it.

        Raises:
        - `ContactEmailAuthorizationError` if the user is not authorized.
        - `ContactEmailNotFoundError` if the user has neither a verified address
          nor a pending code with this ID.
        """
        ...

    @abstractmethod
    async def get_verification_date(
        self, email: str, *, auth_context: AuthContext
    ) -> UTCDatetime | None:
        """Get the date of the verification that the address has now.

        Returns None if the address is the user's LS Login e-mail address,
        which needs no verification.

        Raises:
        - `ContactEmailAuthorizationError` if the user is not authorized.
        - `ContactEmailNotVerifiedError` if the address is not verified,
          or its verification has expired.
        """
        ...
