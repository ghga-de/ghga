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

"""The registry of contact e-mail addresses that users have verified with a code."""

import logging
from contextlib import suppress
from datetime import timedelta
from uuid import UUID, uuid5

from pydantic import Field
from pydantic_settings import BaseSettings

from ars.core.models import (
    ContactEmail,
    PendingContactEmailCode,
    SentContactEmailCode,
    VerifiedContactEmail,
)
from ars.ports.inbound.contact_emails import ContactEmailRegistryPort
from ars.ports.outbound.contact_email_codes import ContactEmailCodeNotifierPort
from ars.ports.outbound.daos import (
    PendingContactEmailCodeDaoPort,
    ResourceNotFoundError,
    SentContactEmailCodeDaoPort,
    VerifiedContactEmailDaoPort,
    race_condition_retries,
)
from ghga_service_commons.auth.ghga import AuthContext
from ghga_service_commons.utils.utc_dates import UTCDatetime
from ghga_service_commons.utils.verification_codes import (
    generate_code,
    hash_code,
    validate_code,
)
from hexkit.utils import now_utc_ms_prec

__all__ = ["SENT_CODES_WINDOW", "ContactEmailConfig", "ContactEmailRegistry"]

log = logging.getLogger(__name__)

# the rolling window in which the codes sent to a user are counted
SENT_CODES_WINDOW = timedelta(hours=24)


class ContactEmailConfig(BaseSettings):
    """Config parameters for verifying contact e-mail addresses."""

    contact_email_code_valid_minutes: int = Field(
        default=60,
        ge=1,
        description="How many minutes a verification code for a contact e-mail"
        " address stays valid",
    )
    contact_email_code_max_attempts: int = Field(
        default=5,
        ge=1,
        description="How many wrong codes can be entered before a verification"
        " code for a contact e-mail address is voided",
    )
    contact_email_codes_per_day: int = Field(
        default=5,
        ge=1,
        description="How many verification codes for contact e-mail addresses"
        " a user can request in 24 hours, across all addresses",
    )
    contact_email_valid_days: int = Field(
        default=365,
        ge=1,
        description="How many days the verification of a contact e-mail address"
        " is valid for new access requests",
    )
    contact_email_keep_expired_days: int = Field(
        default=90,
        ge=0,
        description="How many days the record of a contact e-mail address is kept"
        " after its verification expired, so that users can be told when it expired",
    )


def _normalize(email: str) -> str:
    """Normalize an e-mail address for comparing and storing it."""
    return email.strip().lower()


def _record_id(user_id: UUID, email: str) -> UUID:
    """Derive the ID of the records about an address of a user.

    One ID per user and address lets a new record replace the old one atomically.
    """
    return uuid5(user_id, email)


class ContactEmailRegistry(ContactEmailRegistryPort):
    """The contact e-mail addresses that users have verified with a code.

    No e-mail address and no code is logged: the addresses may belong to
    third persons, and a logged code could be used by whoever reads the log.
    """

    def __init__(
        self,
        *,
        config: ContactEmailConfig,
        verified_email_dao: VerifiedContactEmailDaoPort,
        pending_code_dao: PendingContactEmailCodeDaoPort,
        sent_code_dao: SentContactEmailCodeDaoPort,
        code_notifier: ContactEmailCodeNotifierPort,
    ):
        """Initialize with specific configuration and outbound adapters."""
        self._code_validity = timedelta(minutes=config.contact_email_code_valid_minutes)
        self._max_attempts = config.contact_email_code_max_attempts
        self._codes_per_day = config.contact_email_codes_per_day
        self._email_validity = timedelta(days=config.contact_email_valid_days)
        self._keep_expired = timedelta(days=config.contact_email_keep_expired_days)
        self._verified_email_dao = verified_email_dao
        self._pending_code_dao = pending_code_dao
        self._sent_code_dao = sent_code_dao
        self._code_notifier = code_notifier

    def _get_user_id(self, auth_context: AuthContext) -> UUID:
        """Get the ID of the authenticated user.

        Raises `ContactEmailAuthorizationError` if there is no valid user ID.
        """
        try:
            return UUID(auth_context.id)
        except (TypeError, ValueError) as error:
            authorization_error = self.ContactEmailAuthorizationError()
            log.error(authorization_error)
            raise authorization_error from error

    def _valid_until(self, verified_at: UTCDatetime) -> UTCDatetime:
        """Get the end of the validity of a verification made at the given time."""
        return verified_at + self._email_validity

    def _to_contact_email(self, verified: VerifiedContactEmail) -> ContactEmail:
        """Convert the record of a verified address for the user."""
        return ContactEmail(
            id=verified.id,
            email=verified.email,
            verified_at=verified.verified_at,
            valid_until=self._valid_until(verified.verified_at),
        )

    async def _get_valid_verification(
        self, user_id: UUID, email: str, now: UTCDatetime
    ) -> VerifiedContactEmail | None:
        """Get the verification of the address if it has not expired."""
        try:
            verified = await self._verified_email_dao.get_by_id(
                _record_id(user_id, email)
            )
        except ResourceNotFoundError:
            return None
        return verified if now < self._valid_until(verified.verified_at) else None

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
        user_id = self._get_user_id(auth_context)
        email = _normalize(email)
        now = now_utc_ms_prec()
        extra = {"user_id": user_id}

        if email == _normalize(auth_context.email) or (
            await self._get_valid_verification(user_id, email, now)
        ):
            needs_no_code_error = self.ContactEmailNeedsNoCodeError()
            log.info(needs_no_code_error, extra=extra)
            raise needs_no_code_error

        sent_code = await self._record_sent_code(user_id, now)

        code = generate_code()
        try:
            await self._pending_code_dao.upsert(
                PendingContactEmailCode(
                    id=_record_id(user_id, email),
                    user_id=user_id,
                    email=email,
                    code_hash=hash_code(code),
                    expires=now + self._code_validity,
                )
            )
            await self._code_notifier.send_code(user_id=user_id, email=email, code=code)
        except Exception:
            # The pending code stays: a newer code may have replaced it meanwhile,
            # and nobody knows a code that was not sent.
            await self._unrecord_sent_code(sent_code)
            raise
        log.info("Verification code for a contact e-mail address sent", extra=extra)

    async def _unrecord_sent_code(self, sent_code: SentContactEmailCode) -> None:
        """Remove the record of a code that could not be sent.

        An error here is logged, so that it does not hide why sending failed.
        """
        try:
            await self._sent_code_dao.delete(sent_code.id)
        except ResourceNotFoundError:
            pass
        except Exception as error:
            log.warning(
                "Could not remove the record of an unsent verification code: %s",
                type(error).__name__,
                extra={"user_id": sent_code.user_id},
            )

    async def _record_sent_code(
        self, user_id: UUID, now: UTCDatetime
    ) -> SentContactEmailCode:
        """Record that a code is sent to the user, if the limit allows it.

        The record is written before counting, and every record in the window
        counts, so that concurrent requests or clocks that differ between replicas
        cannot exceed the limit; at the limit, concurrent requests may all be refused.

        Raises `ContactEmailTooManyCodesError` if the limit is reached,
        and removes the record again, so that refused requests do not count.
        """
        record = SentContactEmailCode(user_id=user_id, sent=now)
        await self._sent_code_dao.insert(record)
        window_start = now - SENT_CODES_WINDOW
        sent_codes = await self._sent_code_dao.find_all(
            filter_={"user_id": user_id, "sent": {"$gt": window_start}}
        ).total_count()
        if sent_codes > self._codes_per_day:
            with suppress(ResourceNotFoundError):
                await self._sent_code_dao.delete(record.id)
            too_many_codes_error = self.ContactEmailTooManyCodesError()
            log.warning(too_many_codes_error, extra={"user_id": user_id})
            raise too_many_codes_error
        return record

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
        user_id = self._get_user_id(auth_context)
        email = _normalize(email)
        record_id = _record_id(user_id, email)
        extra = {"user_id": user_id}

        try:
            async for attempt in race_condition_retries(
                description="check a verification code for a contact e-mail address",
                error_on_failure=lambda: self.ContactEmailError(
                    "The verification code kept changing concurrently"
                ),
                logger=log,
            ):
                with attempt:
                    await self._use_code(record_id, code)
        except self.ContactEmailNoCodeError as no_code_error:
            verified = await self._get_valid_verification(
                user_id, email, now_utc_ms_prec()
            )
            if not verified:
                log.info(no_code_error, extra=extra)
                raise
            log.info("Contact e-mail address was already verified", extra=extra)
            return self._to_contact_email(verified)

        verified_at = now_utc_ms_prec()
        verified = VerifiedContactEmail(
            id=record_id,
            user_id=user_id,
            email=email,
            verified_at=verified_at,
            purge_at=self._valid_until(verified_at) + self._keep_expired,
        )
        await self._verified_email_dao.upsert(verified)
        log.info("Contact e-mail address verified", extra=extra)
        return self._to_contact_email(verified)

    async def _use_code(self, record_id: UUID, code: str) -> None:
        """Count an attempt on the pending code, then check the code against it.

        The attempt is counted before the check, with a precondition on the count
        and on the code, so that parallel attempts cannot check more codes than
        allowed, and an attempt that raced a new code is counted on that one.
        A `PreconditionFailedError` means another request came first, and the
        attempt is retried. Expired and voided codes are left for the database
        to purge, so that no code sent meanwhile is deleted with them.

        Raises:
        - `ContactEmailNoCodeError` if the address has no valid code.
        - `ContactEmailWrongCodeError` if the code is wrong.
        - `ContactEmailTooManyAttemptsError` if the code is wrong
          and this was the last allowed attempt.
        """
        no_code_error = self.ContactEmailNoCodeError()
        try:
            pending = await self._pending_code_dao.get_by_id(record_id)
        except ResourceNotFoundError as error:
            raise no_code_error from error
        if (
            pending.expires <= now_utc_ms_prec()
            or pending.attempts >= self._max_attempts
        ):
            raise no_code_error

        attempts = pending.attempts + 1
        try:
            await self._pending_code_dao.update(
                pending.model_copy(update={"attempts": attempts}),
                precondition={
                    "attempts": pending.attempts,
                    "code_hash": pending.code_hash,
                },
            )
        except ResourceNotFoundError as error:
            raise no_code_error from error

        if validate_code(code, pending.code_hash):
            try:
                await self._pending_code_dao.delete(record_id)
            except ResourceNotFoundError as error:
                # a concurrent request has used the code
                raise no_code_error from error
            return

        extra = {"user_id": pending.user_id}
        if attempts >= self._max_attempts:
            too_many_attempts_error = self.ContactEmailTooManyAttemptsError()
            log.warning(too_many_attempts_error, extra=extra)
            raise too_many_attempts_error
        wrong_code_error = self.ContactEmailWrongCodeError()
        log.info(wrong_code_error, extra=extra)
        raise wrong_code_error

    async def get_addresses(self, *, auth_context: AuthContext) -> list[ContactEmail]:
        """Get the addresses that the user has verified, expired ones included
        until they are purged.

        The most recently verified come first.

        Raises:
        - `ContactEmailAuthorizationError` if the user is not authorized.
        """
        user_id = self._get_user_id(auth_context)
        records = await self._verified_email_dao.find_all(
            filter_={"user_id": user_id}, sort=["-verified_at", "email"]
        ).to_list()
        return [self._to_contact_email(record) for record in records]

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
        user_id = self._get_user_id(auth_context)
        extra = {"user_id": user_id}
        # the pending code goes first, so that it cannot verify the address again;
        # a confirmation that has already used it still can, as the user's own act
        removed_code = await self._delete_own(
            self._pending_code_dao, contact_email_id, user_id
        )
        removed_address = await self._delete_own(
            self._verified_email_dao, contact_email_id, user_id
        )
        if not (removed_code or removed_address):
            not_found_error = self.ContactEmailNotFoundError()
            log.info(not_found_error, extra=extra)
            raise not_found_error
        log.info("Contact e-mail address removed", extra=extra)

    @staticmethod
    async def _delete_own(
        dao: PendingContactEmailCodeDaoPort | VerifiedContactEmailDaoPort,
        record_id: UUID,
        user_id: UUID,
    ) -> bool:
        """Delete the record with the given ID if it belongs to the user.

        Returns whether the user had such a record. A record that a concurrent
        request deleted counts as the user's.
        """
        try:
            record = await dao.get_by_id(record_id)
        except ResourceNotFoundError:
            return False
        if record.user_id != user_id:
            return False
        with suppress(ResourceNotFoundError):
            await dao.delete(record_id)
        return True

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
        user_id = self._get_user_id(auth_context)
        email = _normalize(email)
        if email == _normalize(auth_context.email):
            return None
        verified = await self._get_valid_verification(user_id, email, now_utc_ms_prec())
        if not verified:
            not_verified_error = self.ContactEmailNotVerifiedError()
            log.warning(not_verified_error, extra={"user_id": user_id})
            raise not_verified_error
        return verified.verified_at
