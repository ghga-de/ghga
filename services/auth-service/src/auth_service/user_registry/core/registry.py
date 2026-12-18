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

"""Implementation of the core user registry."""

from __future__ import annotations

import logging
from contextlib import suppress
from datetime import timedelta
from typing import Any
from uuid import UUID

from pydantic import UUID4

from ghga_service_commons.utils.verification_codes import (
    generate_code,
    hash_code,
    validate_code,
)
from hexkit.protocols.dao import (
    Dao,
    NoHitsFoundError,
    PreconditionFailedError,
    ResourceNotFoundError,
    race_condition_retries,
)
from hexkit.utils import now_utc_ms_prec

from ...claims_repository.core.utils import get_active_roles, with_added_roles
from ...claims_repository.ports.dao import ClaimDto
from ..models.ivas import (
    Iva,
    IvaAndUserData,
    IvaBasicData,
    IvaData,
    IvaState,
)
from ..models.users import (
    PeriodCounter,
    StatusChange,
    User,
    UserBasicData,
    UserModifiableData,
    UserRegisteredData,
    UserStatus,
    UserWithRoles,
)
from ..ports.event_pub import EventPublisherPort
from ..ports.registry import UserRegistryPort
from ..translators.dao import DaoPublisher, IvaDto, UserDto
from .config import INITIAL_USER_STATUS, UserRegistryConfig

log = logging.getLogger(__name__)


def _unchanged_user(user: User) -> dict[str, Any]:
    """Get the precondition for writing back the given user.

    Users are written back as a whole, so the write must not undo concurrent
    changes of the status or of the daily IVA counter.
    """
    precondition: dict[str, Any] = {"status": user.status}
    counter = user.ivas_created_today
    if counter:
        precondition["ivas_created_today.date"] = counter.date
        precondition["ivas_created_today.count"] = counter.count
    else:
        precondition["ivas_created_today"] = None
    return precondition


__all__ = ["UserRegistry"]


class UserRegistry(UserRegistryPort):
    """Registry for users including their IVAs."""

    def __init__(
        self,
        *,
        config: UserRegistryConfig,
        user_dao: DaoPublisher[UserDto],
        iva_dao: DaoPublisher[IvaDto],
        claim_dao: Dao[ClaimDto],
        event_pub: EventPublisherPort,
    ):
        """Initialize the user registry."""
        self._max_ivas = config.max_ivas
        self._max_iva_verification_attempts = config.max_iva_verification_attempts
        self._max_iva_code_validity_days = config.max_iva_code_validity_days
        self._max_iva_codes_per_day = config.max_iva_codes_per_day
        self._auto_send_iva_code_for_types = set(config.auto_send_iva_code_for_types)
        self._user_dao = user_dao
        self._iva_dao = iva_dao
        self._claim_dao = claim_dao
        self._event_pub = event_pub

    @staticmethod
    def is_internal_user_id(id_: str) -> bool:
        """Check if the passed ID is an internal user id."""
        try:
            converted_id = UUID(id_)
        except Exception:
            return False
        # We only generate UUID4s for user IDs -- e.g. UUID1 would not be from us
        return converted_id.version == 4

    @staticmethod
    def is_external_user_id(id_: str) -> bool:
        """Check if the passed ID is an external user id."""
        if not (id_ and isinstance(id_, str)):
            return False
        return len(id_) > 8 and id_.count("@") == 1

    async def create_user(
        self,
        user_data: UserRegisteredData,
    ) -> UserWithRoles:
        """Create a user with the given registration data.

        May raise a UserAlreadyExistsError or a UserCreationError.
        """
        ext_id = user_data.ext_id
        try:
            if not self.is_external_user_id(ext_id):
                raise ValueError(f"Invalid user ID: {ext_id}")
            user = await self._user_dao.find_one(filter_={"ext_id": ext_id})
        except NoHitsFoundError:
            pass
        except Exception as error:
            log.error("Could not insert user: %s", error)
            raise self.UserCreationError(ext_id=ext_id) from error
        else:
            raise self.UserAlreadyExistsError(ext_id=ext_id)
        user = User(
            **user_data.model_dump(),
            status=INITIAL_USER_STATUS,
            registration_date=now_utc_ms_prec(),
        )
        try:
            await self._user_dao.insert(user)
        except Exception as error:
            log.error("Could not insert user: %s", error)
            raise self.UserCreationError(ext_id=ext_id) from error
        return UserWithRoles(**user.model_dump(), roles=[])

    async def get_user(self, user_id: UUID4) -> User:
        """Get user data.

        May raise a UserDoesNotExistError or a UserRetrievalError.
        """
        try:
            user = await self._user_dao.get_by_id(user_id)
        except ResourceNotFoundError as error:
            raise self.UserDoesNotExistError(user_id=user_id) from error
        except Exception as error:
            log.error("Could not request user: %s", error)
            raise self.UserRetrievalError(user_id=user_id) from error
        return user

    async def get_user_with_roles(self, user_id: UUID4) -> UserWithRoles:
        """Get user data including all roles, independent of IVAs.

        The roles are returned even if the user is inactive or has no IVAs.

        May raise a UserDoesNotExistError or a UserRetrievalError.
        """
        user = await self.get_user(user_id)
        roles = await get_active_roles(
            user_id=user.id,
            claim_dao=self._claim_dao,
        )
        return UserWithRoles(
            **user.model_dump(),
            roles=roles,
        )

    async def get_users(self, status: UserStatus | None = None) -> list[User]:
        """Get all users.

        The users can be filtered by a given status.

        May raise a UserRetrievalError.
        """
        filter_ = {}
        if status:
            filter_["status"] = status
        try:
            return await self._user_dao.find_all(filter_=filter_).to_list()
        except Exception as error:
            log.error("Could not retrieve users: %s", error)
            raise self.UserRetrievalError() from error

    async def get_users_with_roles(
        self, status: UserStatus | None = None
    ) -> list[UserWithRoles]:
        """Get all users with their roles.

        The users can be filtered by a given status.

        The roles are returned even if the users are inactive or have no IVAs.

        May raise a UserRetrievalError.
        """
        users = await self.get_users(status=status)
        try:
            return await with_added_roles(users, claim_dao=self._claim_dao)
        except Exception as error:
            log.error("Could not retrieve user roles: %s", error)
            raise self.UserRetrievalError() from error

    async def update_user(
        self,
        user_id: UUID4,
        user_data: UserBasicData | UserModifiableData,
        *,
        changed_by: UUID4 | None = None,
        context: str | None = None,
    ) -> None:
        """Update user data.

        Status change is allowed and recorded with the specified context.

        May raise UserDoesNotExistError or a UserUpdateError.
        """
        update_data = user_data.model_dump(exclude_unset=True)
        async for attempt in race_condition_retries(
            description=f"update user {user_id}",
            error_on_failure=lambda: self.UserUpdateError(user_id=user_id),
            logger=log,
        ):
            with attempt:
                try:
                    user = await self.get_user(user_id)
                except self.UserRetrievalError as error:
                    raise self.UserUpdateError(user_id=user_id) from error
                changes = dict(update_data)
                if "status" in changes and user.status != changes["status"]:
                    changes["status_change"] = StatusChange(
                        previous=user.status,
                        by=changed_by or None,
                        context=(context or "").strip() or None,
                        change_date=now_utc_ms_prec(),
                    )
                try:
                    await self._user_dao.update(
                        user.model_copy(update=changes),
                        precondition=_unchanged_user(user),
                    )
                except PreconditionFailedError:
                    raise
                except ResourceNotFoundError as error:
                    log.warning("User not found: %s", error)
                    raise self.UserDoesNotExistError(user_id=user_id) from error
                except Exception as error:
                    log.error("Could not update user: %s", error)
                    raise self.UserUpdateError(user_id=user_id) from error

    async def delete_user(self, user_id: UUID4) -> None:
        """Delete a user.

        This also deletes all IVAs and claims belonging to the user.

        May raise a UserDoesNotExistError or a UserDeletionError.
        """
        try:
            await self._user_dao.delete(user_id)
        except ResourceNotFoundError as error:
            raise self.UserDoesNotExistError(user_id=user_id) from error
        except Exception as error:
            log.error("Could not delete user: %s", error)
            raise self.UserDeletionError(user_id=user_id) from error
        try:
            async for iva in self._iva_dao.find_all(filter_={"user_id": user_id}):
                with suppress(ResourceNotFoundError):
                    await self._iva_dao.delete(iva.id)
        except Exception as error:
            log.error("Could not delete IVAs of user: %s", error)
            raise self.UserDeletionError(user_id=user_id) from error
        try:
            async for claim in self._claim_dao.find_all(filter_={"user_id": user_id}):
                with suppress(ResourceNotFoundError):
                    await self._claim_dao.delete(claim.id)
        except Exception as error:
            log.error("Could not delete claims of user: %s", error)
            raise self.UserDeletionError(user_id=user_id) from error

    async def _check_iva_limits(self, user_id: UUID4, data: IvaBasicData) -> None:
        """Check whether the user exists and has not exceeded IVA creation limits.

        Also updates the daily IVA creation counter.

        Will raise a UserDoesNotExistError if the user does not exist.
        May raise an IvaCreationError if the number of IVAs could not be checked
        or counted.
        Will raise an TooManyIVAsError if limits are exceeded or in case of duplicates.
        """
        async for attempt in race_condition_retries(
            description=f"count the IVAs created by user {user_id}",
            error_on_failure=lambda: self.IvaCreationError(user_id=user_id),
            logger=log,
        ):
            with attempt:
                await self._check_and_count_iva(user_id, data)

    async def _check_and_count_iva(self, user_id: UUID4, data: IvaBasicData) -> None:
        """Check the IVA limits once and count the new IVA.

        Raises a PreconditionFailedError if the user has changed concurrently.
        """
        # first check that the user actually exists
        try:
            user = await self.get_user(user_id)
        except self.UserRetrievalError as error:
            raise self.UserDoesNotExistError(user_id=user_id) from error
        # then first check the daily limit
        today = now_utc_ms_prec().replace(hour=0, minute=0, second=0, microsecond=0)
        created_today = user.ivas_created_today or PeriodCounter(date=today, count=0)
        iva_count_today = created_today.count if created_today.date == today else 0
        if iva_count_today >= self._max_ivas:
            raise self.TooManyIVAsError(user_id=user_id)
        # then also check the total limit
        try:
            ivas = await self._get_ivas(user_id=user_id)
        except self.IvaRetrievalError as error:
            raise self.IvaCreationError(user_id=user_id) from error
        if len(ivas) >= self._max_ivas:
            raise self.TooManyIVAsError(user_id=user_id)
        # also check if this is a duplicate
        if any(iva.type == data.type and iva.value == data.value for iva in ivas):
            raise self.TooManyIVAsError(user_id=user_id)
        # update the counter
        created_today = PeriodCounter(date=today, count=iva_count_today + 1)
        await self._user_dao.update(
            user.model_copy(update={"ivas_created_today": created_today}),
            precondition=_unchanged_user(user),
        )

    async def create_iva(self, user_id: UUID4, data: IvaBasicData) -> UUID4:
        """Create an IVA for the given user with the given basic data.

        Returns the internal ID of the newly createdIVA.

        May raise a UserDoesNotExistError, IvaCreationError or TooManyIVAsError
        in case too many IVAs have been created by the user today or in total.
        """
        await self._check_iva_limits(user_id, data)
        created = changed = now_utc_ms_prec()
        iva = Iva(
            **data.model_dump(), user_id=user_id, created=created, changed=changed
        )
        try:
            await self._iva_dao.insert(iva)
        except Exception as error:
            log.error("Could not create IVA: %s", error)
            raise self.IvaCreationError(user_id=user_id) from error
        return iva.id

    async def get_iva(self, iva_id: UUID4, *, user_id: UUID4 | None = None) -> Iva:
        """Get the IVA with the given ID.

        May raise a UserRegistryIvaError, which can be an IvaDoesNotExistError,
        or an IvaRetrievalError.
        """
        try:
            iva = await self._iva_dao.get_by_id(iva_id)
        except ResourceNotFoundError as error:
            raise self.IvaDoesNotExistError(iva_id=iva_id) from error
        if user_id and iva.user_id != user_id:
            raise self.IvaDoesNotExistError(iva_id=iva_id, user_id=user_id)
        return iva

    async def _get_ivas(
        self, *, user_id: UUID4 | None = None, state: IvaState | None = None
    ) -> list[Iva]:
        """Get all IVAs filtered by a given user or state.

        May raise an IvaRetrievalError.
        """
        try:
            filter_: dict[str, Any] = {}
            if user_id:
                filter_["user_id"] = user_id
            if state:
                filter_["state"] = state
            return await self._iva_dao.find_all(filter_=filter_).to_list()
        except Exception as error:
            log.error("Could not retrieve IVAs: %s", error)
            raise self.IvaRetrievalError(user_id=user_id, state=state) from error

    async def get_ivas(
        self, user_id: UUID4, *, state: IvaState | None = None
    ) -> list[IvaData]:
        """Get all IVAs for a given user with a given state.

        The internal data of the IVAs is not included in the result.

        May raise an IvaRetrievalError.
        """
        ivas = await self._get_ivas(user_id=user_id, state=state)
        external_fields = set(IvaData.model_fields)
        return [IvaData(**iva.model_dump(include=external_fields)) for iva in ivas]

    async def get_ivas_with_users(
        self, *, user_id: UUID4 | None = None, state: IvaState | None = None
    ) -> list[IvaAndUserData]:
        """Get all IVAs with user information filtered by the given parameters.

        May raise an IvaRetrievalError.
        """
        ivas = await self._get_ivas(user_id=user_id, state=state)
        user_ids = list({iva.user_id for iva in ivas})
        users: dict[UUID4, User] = {}
        try:
            # Note: Here we rely on "$in" being supported by the DAO.
            users = {
                user.id: user
                async for user in self._user_dao.find_all(
                    filter_={"id": {"$in": user_ids}}
                )
            }
        except Exception as error:
            log.error("Could not retrieve users for IVAs: %s", error)
            raise self.IvaRetrievalError(user_id=user_id, state=state) from error
        external_fields = set(IvaData.model_fields)
        ivas_with_users: list[IvaAndUserData] = []
        for iva in ivas:
            try:
                user = users[iva.user_id]
            except KeyError:
                pass  # corresponding user does not exist in the database
            else:
                ivas_with_users.append(
                    IvaAndUserData(
                        **iva.model_dump(include=external_fields),
                        user_id=user.id,
                        user_name=user.name,
                        user_title=user.title,
                        user_email=user.email,
                    )
                )
        return ivas_with_users

    async def update_iva(self, iva: Iva, **update: Any) -> Iva:
        """Update the IVA with the given data and return the updated IVA.

        May raise a UserRegistryIvaError, which can be an IvaDoesNotExistError
        or an IvaModificationError.
        """
        if "changed" not in update:
            update["changed"] = now_utc_ms_prec()
        iva = iva.model_copy(update=update)
        try:
            await self._iva_dao.update(iva)
        except ResourceNotFoundError as error:
            log.warning("IVA not found: %s", error)
            raise self.IvaDoesNotExistError(iva_id=iva.id) from error
        except Exception as error:
            log.error("Could not update IVA: %s", error)
            raise self.IvaModificationError(iva_id=iva.id) from error
        return iva

    async def delete_iva(self, iva_id: UUID4, *, user_id: UUID4 | None = None) -> None:
        """Delete the IVA with the ID.

        May raise a UserRegistryIvaError, which can be an IvaDoesNotExistError
        or an IvaDeletionError.

        If a user ID is specified, and the IVA does not belong to the user,
        then an IvaDoesNotExistError is raised.
        """
        if user_id:
            await self.get_iva(iva_id, user_id=user_id)
        try:
            await self._iva_dao.delete(iva_id)
        except ResourceNotFoundError as error:
            raise self.IvaDoesNotExistError(iva_id=iva_id) from error
        except Exception as error:
            log.error("Could not delete IVA: %s", error)
            raise self.IvaDeletionError(iva_id=iva_id) from error

    async def unverify_iva(self, iva_id: UUID4, *, notify: bool = True):
        """Reset an IVA as being unverified.

        Also notifies the user if not specified otherwise.

        May raise a UserRegistryIvaError, which can be an IvaDoesNotExistError,
        an IvaRetrievalError or an IvaModificationError.
        """
        iva = await self.get_iva(iva_id)
        iva = await self.update_iva(
            iva,
            state=IvaState.UNVERIFIED,
            verification_code_hash=None,
            verification_attempts=0,
            verification_until=None,
        )
        if notify:
            # send a notification to the user
            await self._event_pub.publish_iva_state_changed(iva=iva)

    async def request_iva_verification_code(
        self, iva_id: UUID4, *, user_id: UUID4 | None = None, notify: bool = True
    ):
        """Request a verification code for the IVA with the given ID.

        Also notifies the user and a data steward if not specified otherwise.

        May raise a UserRegistryIvaError, which can be an IvaDoesNotExistError,
        an IvaRetrievalError, an IvaUnexpectedStateError,
        an IvaTooManyCodesError, or an IvaModificationError.

        If a user ID is specified, and the IVA does not belong to the user,
        then an IvaDoesNotExistError is raised.
        """
        iva = await self.get_iva(iva_id, user_id=user_id)
        if iva.state is not IvaState.UNVERIFIED:
            raise self.IvaUnexpectedStateError(iva_id=iva_id, state=iva.state)
        today = now_utc_ms_prec().replace(hour=0, minute=0, second=0, microsecond=0)
        codes_created_today = iva.codes_created_today or PeriodCounter(
            date=today, count=0
        )
        code_requests = (
            codes_created_today.count if codes_created_today.date == today else 0
        )
        if code_requests >= self._max_iva_codes_per_day:
            raise self.IvaTooManyCodesError(iva_id=iva_id)
        iva = await self.update_iva(
            iva,
            state=IvaState.CODE_REQUESTED,
            codes_created_today=PeriodCounter(date=today, count=code_requests + 1),
        )
        if iva.type in self._auto_send_iva_code_for_types:
            code = await self.create_iva_verification_code(iva_id)
            await self._event_pub.publish_iva_send_code(iva=iva, code=code)
            log.info("Sent verification code for IVA %s to user %s", iva_id, user_id)
            await self.confirm_iva_code_transmission(iva_id, notify=notify)
        elif notify:
            # send a notification to the user and a data steward
            await self._event_pub.publish_iva_state_changed(iva=iva)

    async def create_iva_verification_code(self, iva_id: UUID4) -> str:
        """Create a verification code for the IVA with the given ID.

        The code is returned as a string and its hash is stored in the database.

        May raise a UserRegistryIvaError, which can be an IvaDoesNotExistError,
        an IvaRetrievalError, an IvaUnexpectedStateError or an IvaModificationError.
        """
        iva = await self.get_iva(iva_id)
        if iva.state not in (IvaState.CODE_REQUESTED, IvaState.CODE_CREATED):
            raise self.IvaUnexpectedStateError(iva_id=iva_id, state=iva.state)
        code = generate_code()
        # one clock reading, so the code is valid for exactly the configured days
        now = now_utc_ms_prec()
        await self.update_iva(
            iva,
            state=IvaState.CODE_CREATED,
            verification_code_hash=hash_code(code),
            verification_attempts=0,
            changed=now,
            verification_until=now + timedelta(days=self._max_iva_code_validity_days),
        )
        return code

    async def confirm_iva_code_transmission(
        self, iva_id: UUID4, *, notify: bool = True
    ) -> None:
        """Confirm the transmission of the verification code for the given IVA.

        Also notifies the user if not specified otherwise.

        May raise a UserRegistryIvaError, which can be an IvaDoesNotExistError,
        an IvaRetrievalError, an IvaUnexpectedStateError or an IvaModificationError.
        """
        iva = await self.get_iva(iva_id)
        if iva.state is not IvaState.CODE_CREATED:
            raise self.IvaUnexpectedStateError(iva_id=iva_id, state=iva.state)
        iva = await self.update_iva(iva, state=IvaState.CODE_TRANSMITTED)
        if notify:
            # send a notification to the user
            await self._event_pub.publish_iva_state_changed(iva=iva)

    async def validate_iva_verification_code(
        self,
        iva_id: UUID4,
        code: str,
        *,
        user_id: UUID4 | None = None,
        notify: bool = True,
    ) -> bool:
        """Validate a verification code for the given IVA.

        Also notifies the data steward if not specified otherwise.

        Checks whether the given verification code matches the stored hash.

        May raise a UserRegistryIvaError, which can be an IvaDoesNotExistError,
        an IvaRetrievalError, an IvaUnexpectedStateError,
        an IvaTooManyVerificationAttemptsError, an IvaVerificationTooLateError,
        or an IvaModificationError.

        If a user ID is specified, and the IVA does not belong to the user,
        then an IvaDoesNotExistError is raised.
        """
        iva = await self.get_iva(iva_id, user_id=user_id)
        if (
            iva.state not in (IvaState.CODE_CREATED, IvaState.CODE_TRANSMITTED)
            or not iva.verification_code_hash
        ):
            raise self.IvaUnexpectedStateError(iva_id=iva_id, state=iva.state)
        too_many = iva.verification_attempts >= self._max_iva_verification_attempts
        too_late = (
            iva.verification_until < now_utc_ms_prec()
            if iva.verification_until
            else False
        )
        validated = (
            not too_many
            and not too_late
            and validate_code(code, iva.verification_code_hash)
        )
        change: dict[str, Any] = {}
        if too_many or too_late:
            change.update(state=IvaState.UNVERIFIED)
        elif validated:
            change.update(state=IvaState.VERIFIED)
        if too_many or too_late or validated:
            change.update(
                verification_code_hash=None,
                verification_attempts=0,
                verification_until=None,
            )
        else:
            change.update(verification_attempts=iva.verification_attempts + 1)
        iva = await self.update_iva(iva, **change)
        if notify and (too_many or too_late or validated):
            # send a notification to the data steward
            await self._event_pub.publish_iva_state_changed(iva=iva)
        if too_many:
            raise self.IvaTooManyVerificationAttemptsError(iva_id=iva_id)
        if too_late:
            raise self.IvaVerificationTooLateError(iva_id=iva_id)
        return validated

    async def reset_verified_ivas(self, user_id: UUID4, *, notify: bool = True) -> None:
        """Reset all verified IVAs of the given user to the unverified state.

        Also notifies the user if needed and not specified otherwise.

        May raise an IvaRetrievalError or an IvaModificationError.
        """
        ivas = await self.get_ivas(user_id)
        needed_reset = False
        for iva in ivas:
            if iva.state is IvaState.VERIFIED:
                await self.unverify_iva(iva.id, notify=False)
                needed_reset = True

        if needed_reset and notify:
            # send a notification to the user
            await self._event_pub.publish_ivas_reset(user_id=user_id)

    async def notify_2fa_recreation(self, user_id: UUID4) -> None:
        """Notify the user that the 2nd factor for authentication was recreated."""
        await self._event_pub.publish_2fa_recreated(user_id=user_id)
