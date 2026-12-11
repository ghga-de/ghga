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

"""Contains the implementation of the Orchestrator class"""

import logging
from collections.abc import Callable
from contextlib import suppress
from functools import partial

from pydantic import UUID4

from ghga_event_schemas import pydantic_ as event_schemas
from nos.config import Config
from nos.core import notifications
from nos.ports.inbound.orchestrator import OrchestratorPort
from nos.ports.outbound.dao import (
    AccessRequestDaoPort,
    ResourceNotFoundError,
    UserDaoPort,
)
from nos.ports.outbound.notification_emitter import NotificationEmitterPort

log = logging.getLogger(__name__)

DATA_STEWARD_NAME = "Data Steward"
# greets the recipient of a code email when the user is not known here yet
NEUTRAL_USER_NAME = "GHGA user"


def requester_email(
    *, user: event_schemas.User, access_request: event_schemas.AccessRequestDetails
) -> str:
    """Pick the email address for the requester notifications of a request.

    Only a verified contact email gets them, so no unverified address gets mail.
    Requests made with the LS Login email, and those made before contact emails were
    verified, have no verification date and use the LS Login email.
    """
    if access_request.contact_email and access_request.contact_email_verified_at:
        return access_request.contact_email
    return user.email


class Orchestrator(OrchestratorPort):
    """The Orchestrator class"""

    def __init__(
        self,
        *,
        config: Config,
        access_request_dao: AccessRequestDaoPort,
        user_dao: UserDaoPort,
        notification_emitter: NotificationEmitterPort,
    ):
        self._config = config
        self._user_dao = user_dao
        self._access_request_dao = access_request_dao
        self._notification_emitter = notification_emitter

    async def _process_access_request_notification(
        self, *, access_request: event_schemas.AccessRequestDetails
    ):
        """Handle notifications for access requests.

        Raises:
            - MissingUserError:
                When the provided user ID does not exist in the DB.
        """
        user_id = access_request.user_id
        dataset_id = access_request.dataset_id
        status = access_request.status
        event_type_assets: dict[str, tuple[str, Callable]] = {
            event_schemas.AccessRequestStatus.PENDING.value: (
                "Access Request Created",
                self._access_request_created,
            ),
            event_schemas.AccessRequestStatus.ALLOWED.value: (
                "Access Request Allowed",
                self._access_request_allowed,
            ),
            event_schemas.AccessRequestStatus.DENIED.value: (
                "Access Request Denied",
                self._access_request_denied,
            ),
        }
        notification_name, handler = event_type_assets[status]
        extra = {  # for error logging
            "user_id": user_id,
            "dataset_id": dataset_id,
            "notification_name": notification_name,
        }

        try:
            user = await self._user_dao.get_by_id(user_id)
        except ResourceNotFoundError as err:
            error = self.MissingUserError(
                user_id=user_id, notification_name=extra["notification_name"]
            )
            log.error(error, extra=extra)
            raise error from err

        await handler(user=user, access_request=access_request)

    async def _access_request_created(
        self,
        *,
        user: event_schemas.User,
        access_request: event_schemas.AccessRequestDetails,
    ):
        """Processes an Access Request Created event.

        If the DAC is to be notified and the request has a form, one notification is
        sent to the DAC, with the requester in copy and the helpdesk in blind copy.

        Otherwise one notification is sent to the data requester to confirm that their
        request was created, and another one to the data steward to inform them of the
        request. The latter lists the answers to the access request form, if the
        request has one.

        Raises:
            - NotificationInterpolationError:
                When there is a problem with the values used to perform the notification
                text interpolation.
        """
        form = access_request.form
        if form and self._config.notify_dac_on_access_request:
            await self._notify_dac_of_access_request(
                user=user, access_request=access_request, form=form
            )
            return

        # Requests made before the form existed keep the short emails
        form_answers = (
            notifications.form_answers(
                access_request=access_request,
                form=form,
                full_user_name=user.name,
                email=access_request.contact_email or user.email,
                ls_login_id=user.ext_id,
            )
            if form
            else None
        )

        # Send a confirmation email notification to the Data Requester
        user_notification = notifications.ACCESS_REQUEST_CREATED_TO_USER.formatted(
            dataset_id=access_request.dataset_id
        )
        await self._notification_emitter.email_notify(
            email=requester_email(user=user, access_request=access_request),
            full_name=user.name,
            notification=user_notification,
        )
        log.info(
            "Sent Access Request Created notification to user.",
            extra={
                "access_request_id": access_request.id,
                "dataset_id": access_request.dataset_id,
            },
        )

        request_url = (
            f"{self._config.portal_url}access-request-manager/{access_request.id}"
        )

        ds_kwargs = {
            "full_user_name": user.name,
            "requester_emails": notifications.requester_emails(
                contact_email=access_request.contact_email,
                ls_login_email=user.email,
                verified_at=access_request.contact_email_verified_at,
            ),
            "dataset_id": access_request.dataset_id,
            "dataset_title": access_request.dataset_title,
            "dac_alias": access_request.dac_alias,
            "dac_email": access_request.dac_email,
            "request_url": request_url,
        }
        ds_notification = (
            notifications.ACCESS_REQUEST_WITH_FORM_CREATED_TO_DS.formatted(
                **ds_kwargs, form_answers=form_answers
            )
            if form_answers
            else notifications.ACCESS_REQUEST_CREATED_TO_DS.formatted(
                **ds_kwargs, request_text=access_request.request_text
            )
        )

        # Send a notification to the data steward
        await self._notification_emitter.email_notify(
            email=self._config.central_data_stewardship_email,
            full_name=DATA_STEWARD_NAME,
            notification=ds_notification,
        )
        log.info(
            "Sent Access Request Created notification to data steward.",
            extra={
                "access_request_id": access_request.id,
                "dataset_id": access_request.dataset_id,
            },
        )

    async def _notify_dac_of_access_request(
        self,
        *,
        user: event_schemas.User,
        access_request: event_schemas.AccessRequestDetails,
        form: event_schemas.AccessRequestForm,
    ):
        """Send one notification about a new request to the DAC and the requester.

        The requester gets a copy at the verified contact email of the request, or
        else at the LS Login email, and the helpdesk gets a blind copy, from which it
        opens a ticket. Replies go to the helpdesk, whichever address the notification
        service sends from.
        """
        contact_email = access_request.contact_email or user.email
        email_status = notifications.contact_email_status(
            contact_email=access_request.contact_email,
            ls_login_email=user.email,
            verified_at=access_request.contact_email_verified_at,
        )
        # Addressed to the DAC, so the requester is named formally
        requester_name = notifications.name_with_title(name=user.name, title=user.title)
        notification = notifications.ACCESS_REQUEST_CREATED_TO_DAC.formatted(
            request_id=access_request.id,
            dataset_id=access_request.dataset_id,
            dataset_title=access_request.dataset_title,
            dac_alias=access_request.dac_alias,
            full_user_name=requester_name,
            helpdesk_email=self._config.helpdesk_email,
            form_answers=notifications.form_answers(
                access_request=access_request,
                form=form,
                full_user_name=requester_name,
                email=contact_email,
                ls_login_id=user.ext_id,
                email_status=email_status,
                requester_heading="Requester",
            ),
        )
        await self._notification_emitter.email_notify(
            email=access_request.dac_email,
            full_name=notifications.dac_email_greeting_name(
                full_user_name=requester_name, dac_alias=access_request.dac_alias
            ),
            notification=notification,
            cc=[requester_email(user=user, access_request=access_request)],
            bcc=[self._config.helpdesk_email],
            reply_to=self._config.helpdesk_email,
        )
        # The form holds personal data, so the log names only the request
        log.info(
            "Sent Access Request Created notification to the DAC.",
            extra={
                "access_request_id": access_request.id,
                "dataset_id": access_request.dataset_id,
            },
        )

    async def _access_request_allowed(
        self,
        *,
        user: event_schemas.User,
        access_request: event_schemas.AccessRequestDetails,
    ):
        """Process an Access Request Allowed event.

        One notification is sent to the data requester to inform them that the request
        has been approved/allowed.

        Another notification is sent to the data steward confirming that the request
        was allowed.

        Raises:
            - NotificationInterpolationError:
                When there is a problem with the values used to perform the notification
                text interpolation.
        """
        # Send a notification to the data requester
        note_to_requester = (
            (
                "\nThe Data Steward has also included the following note:\n"
                + access_request.note_to_requester
            )
            if access_request.note_to_requester
            else ""
        )

        await self._notification_emitter.email_notify(
            email=requester_email(user=user, access_request=access_request),
            full_name=user.name,
            notification=notifications.ACCESS_REQUEST_ALLOWED_TO_USER.formatted(
                dataset_id=access_request.dataset_id,
                note_to_requester=note_to_requester,
            ),
        )
        log.info(
            "Sent Access Request Allowed notification to user.",
            extra={
                "access_request_id": access_request.id,
                "dataset_id": access_request.dataset_id,
            },
        )

        # Send a confirmation email to the data steward
        ticket_id = access_request.ticket_id
        await self._notification_emitter.email_notify(
            email=self._config.central_data_stewardship_email,
            full_name=DATA_STEWARD_NAME,
            notification=notifications.ACCESS_REQUEST_ALLOWED_TO_DS.formatted(
                full_user_name=user.name,
                dataset_id=access_request.dataset_id,
                ticket_id=f"#{ticket_id}" if ticket_id else "Missing",
            ),
        )
        log.info(
            "Sent Access Request Allowed notification to data steward.",
            extra={
                "access_request_id": access_request.id,
                "dataset_id": access_request.dataset_id,
            },
        )

    async def _access_request_denied(
        self,
        *,
        user: event_schemas.User,
        access_request: event_schemas.AccessRequestDetails,
    ):
        """Process an Access Request Denied event.

        One notification is sent to the data requester telling them that the request
        was denied.

        Another confirmation notification is sent to the data steward.

        Raises:
            - NotificationInterpolationError:
                When there is a problem with the values used to perform the notification
                text interpolation.
        """
        # Send a notification to the data requester
        note_to_requester = (
            (
                "\nThe Data Steward has also included the following note:\n"
                + access_request.note_to_requester
            )
            if access_request.note_to_requester
            else ""
        )

        await self._notification_emitter.email_notify(
            email=requester_email(user=user, access_request=access_request),
            full_name=user.name,
            notification=notifications.ACCESS_REQUEST_DENIED_TO_USER.formatted(
                dataset_id=access_request.dataset_id,
                note_to_requester=note_to_requester,
            ),
        )
        log.info(
            "Sent Access Request Denied notification to user.",
            extra={
                "access_request_id": access_request.id,
                "dataset_id": access_request.dataset_id,
            },
        )

        # Send a confirmation email to the data steward
        ticket_id = access_request.ticket_id
        await self._notification_emitter.email_notify(
            email=self._config.central_data_stewardship_email,
            full_name=DATA_STEWARD_NAME,
            notification=notifications.ACCESS_REQUEST_DENIED_TO_DS.formatted(
                full_user_name=user.name,
                dataset_id=access_request.dataset_id,
                ticket_id=f"#{ticket_id}" if ticket_id else "Missing",
            ),
        )
        log.info(
            "Sent Access Request Denied notification to data steward.",
            extra={
                "access_request_id": access_request.id,
                "dataset_id": access_request.dataset_id,
            },
        )

    async def _iva_code_requested(self, *, user: event_schemas.User):
        """Send notifications relaying that an IVA code has been requested.

        One notification is sent to the user to confirm that their request was received.

        Another notification is sent to the data steward to inform them of the request.
        """
        # Send a notification to the user
        await self._notification_emitter.email_notify(
            email=user.email,
            full_name=user.name,
            notification=notifications.IVA_CODE_REQUESTED_TO_USER,
        )

        log.info("Sent IVA Code Requested notification to user.")

        # Send a notification to the data steward
        await self._notification_emitter.email_notify(
            email=self._config.central_data_stewardship_email,
            full_name=DATA_STEWARD_NAME,
            notification=notifications.IVA_CODE_REQUESTED_TO_DS.formatted(
                full_user_name=user.name, email=user.email
            ),
        )

        log.info("Sent IVA Code Requested notification to data steward.")

    async def _iva_code_transmitted(self, *, user: event_schemas.User):
        """Send a notification that an IVA code has been transmitted to the user."""
        await self._notification_emitter.email_notify(
            email=user.email,
            full_name=user.name,
            notification=notifications.IVA_CODE_TRANSMITTED_TO_USER,
        )

        log.info("Sent IVA Code Transmitted notification to user.")

    async def _iva_unverified(
        self,
        *,
        iva_type: str,
        user: event_schemas.User,
    ):
        """Send notifications for IVAs set to 'unverified'.

        This usually happens when the user exceeds the allotted time to submit their IVA
        code or exhausts all the allotted verification attempts.
        """
        # send a notification to the user
        await self._notification_emitter.email_notify(
            email=user.email,
            full_name=user.name,
            notification=notifications.IVA_UNVERIFIED_TO_USER.formatted(
                helpdesk_email=self._config.helpdesk_email
            ),
        )
        log.info("Sent IVA Unverified notification to user.")

        # send a notification to the data steward
        await self._notification_emitter.email_notify(
            email=self._config.central_data_stewardship_email,
            full_name=DATA_STEWARD_NAME,
            notification=notifications.IVA_UNVERIFIED_TO_DS.formatted(
                full_user_name=user.name, email=user.email, type=iva_type
            ),
        )

        log.info("Sent IVA Unverified notification to data steward.")

    async def process_all_ivas_invalidated(self, *, user_id: UUID4):
        """Send a notification to the user when all their IVAs are reset."""
        try:
            user = await self._user_dao.get_by_id(user_id)
        except ResourceNotFoundError as err:
            error = self.MissingUserError(
                user_id=user_id, notification_name="All IVAs Invalidated"
            )
            log.error(
                error,
                extra={"user_id": user_id, "notification_name": "All IVAs Invalidated"},
            )
            raise error from err

        await self._notification_emitter.email_notify(
            email=user.email,
            full_name=user.name,
            notification=notifications.ALL_IVAS_INVALIDATED_TO_USER.formatted(
                helpdesk_email=self._config.helpdesk_email
            ),
        )

        log.info("Sent All IVAs Invalidated notification to user.")

    async def process_iva_state_change(self, *, user_iva: event_schemas.UserIvaState):
        """Handle notifications for IVA state changes."""
        # Map IVA states to their corresponding notification methods and a name for logs
        method_map: dict[event_schemas.IvaState, tuple[Callable, str]] = {
            event_schemas.IvaState.CODE_REQUESTED: (
                self._iva_code_requested,
                "IVA Code Requested",
            ),
            event_schemas.IvaState.CODE_TRANSMITTED: (
                self._iva_code_transmitted,
                "IVA Code Transmitted",
            ),
            event_schemas.IvaState.UNVERIFIED: (
                partial(
                    self._iva_unverified,
                    iva_type=user_iva.type.value.lower() if user_iva.type else "N/A",
                ),
                "IVA Unverified",
            ),
        }

        if user_iva.state not in method_map:
            if user_iva.state == event_schemas.IvaState.VERIFIED:
                # If the state is 'verified', we do not send a notification.
                log.info(
                    "User IVA state is verified, no notification sent",
                    extra={"user_id": user_iva.user_id},
                )
                return
            unexpected_iva_state_error = self.UnexpectedIvaState(state=user_iva.state)
            log.error(
                unexpected_iva_state_error,
                extra={"user_id": user_iva.user_id},
            )
            raise unexpected_iva_state_error

        extra = {
            "user_id": user_iva.user_id,
            "notification_name": method_map[user_iva.state][1],
        }

        try:
            user = await self._user_dao.get_by_id(user_iva.user_id)
        except ResourceNotFoundError as err:
            error = self.MissingUserError(
                user_id=user_iva.user_id, notification_name=extra["notification_name"]
            )
            log.error(error, extra=extra)
            raise error from err

        await method_map[user_iva.state][0](user=user)

    def _changed_info(
        self, existing_user: event_schemas.User, new_user: event_schemas.User
    ) -> str:
        """Check what critical user information has changed (if any).

        Critical information includes the user's email address and name.
        """
        changed = [
            field
            for field in ["email", "name"]
            if getattr(existing_user, field) != getattr(new_user, field)
        ]
        return " and ".join(changed)

    async def upsert_access_request(
        self, *, access_request: event_schemas.AccessRequestDetails
    ) -> None:
        """Upsert an access request object and send out the appropriate notification."""
        # Publish a notification under two circumstances:
        # 1. We're seeing the notification for the first time
        # 2. We have a record of the request, but the inbound event's status differs
        should_notify = True
        with suppress(ResourceNotFoundError):
            existing_request = await self._access_request_dao.get_by_id(
                access_request.id
            )
            should_notify = existing_request.status != access_request.status

        if should_notify:
            await self._process_access_request_notification(
                access_request=access_request
            )

        await self._access_request_dao.upsert(access_request)

    async def delete_access_request(self, *, access_request_id: UUID4) -> None:
        """Delete an access request object."""
        with suppress(ResourceNotFoundError):
            await self._access_request_dao.delete(access_request_id)

    async def upsert_user_data(self, update: event_schemas.User) -> None:
        """Upsert the user data.

        This method will also examine the user data and send out notifications for
        user re-registration.
        """
        with suppress(ResourceNotFoundError):
            existing_user = await self._user_dao.get_by_id(update.user_id)
            if changed_details := self._changed_info(existing_user, update):
                await self._notification_emitter.email_notify(
                    email=existing_user.email,
                    full_name=update.name,
                    notification=notifications.USER_REREGISTERED_TO_USER.formatted(
                        helpdesk_email=self._config.helpdesk_email,
                        changed_details=changed_details,
                    ),
                )

                log.info("Sent User Re-registered notification to user.")

        await self._user_dao.upsert(dto=update)

    async def delete_user_data(self, user_id: UUID4) -> None:
        """Delete the user data.

        In the case that the user ID does not exist in the database, this method will
        log the fact but not raise an error.
        """
        try:
            await self._user_dao.delete(user_id)
        except ResourceNotFoundError:
            # do not raise an error if the user is not found, just log it.
            log.warning("User not found for deletion", extra={"user_id": user_id})

    async def process_second_factor_recreated(self, *, user_id: UUID4) -> None:
        """Send a notification to the user that their second factor has been recreated."""
        try:
            user = await self._user_dao.get_by_id(user_id)
        except ResourceNotFoundError as err:
            error = self.MissingUserError(
                user_id=user_id, notification_name="Second Factor Recreated"
            )
            log.error(
                error,
                extra={
                    "user_id": user_id,
                    "notification_name": "Second Factor Recreated",
                },
            )
            raise error from err

        await self._notification_emitter.email_notify(
            email=user.email,
            full_name=user.name,
            notification=notifications.SECOND_FACTOR_RECREATED_TO_USER.formatted(
                helpdesk_email=self._config.helpdesk_email
            ),
        )

        log.info("Sent Second Factor Recreated notification to user.")

    async def send_iva_sms_code(
        self,
        *,
        user_id: UUID4,
        phone: str,
        code: str,
    ):
        """Transmit IVA verification code to the requesting user via sms."""
        try:
            await self._user_dao.get_by_id(user_id)
        except ResourceNotFoundError:
            error = self.MissingUserError(
                user_id=user_id, notification_name="IVA Send Code"
            )
            log.warning(
                error,
                extra={
                    "user_id": user_id,
                    "notification_name": "IVA Send Code",
                },
            )

        await self._notification_emitter.sms_notify(
            user_id=user_id,
            phone=phone,
            notification=notifications.IVA_SEND_CODE_TRANSMISSION.formatted(
                code=code,
            ),
            contains_code=True,
        )

        log.info("IVA verification code transmission event has been created.")

    async def send_contact_email_code(
        self, *, user_id: UUID4, email: str, code: str
    ) -> None:
        """Send a verification code to a contact email that a user wants to give.

        The text is fixed, and neither the code nor the address is logged.
        The user's name is only needed for the greeting, so an unknown user, as
        when the user event has not arrived yet, gets a neutral one instead of
        losing the code.
        """
        try:
            full_name = (await self._user_dao.get_by_id(user_id)).name
        except ResourceNotFoundError:
            log.warning(
                "Unknown user gets the contact email code with a neutral greeting.",
                extra={"user_id": user_id, "notification_name": "Contact Email Code"},
            )
            full_name = NEUTRAL_USER_NAME

        await self._notification_emitter.email_notify(
            email=email,
            full_name=full_name,
            notification=notifications.CONTACT_EMAIL_CODE_TO_USER.formatted(
                code=code, helpdesk_email=self._config.helpdesk_email
            ),
            contains_code=True,
        )

        log.info("Sent Contact Email Code notification to user.")
