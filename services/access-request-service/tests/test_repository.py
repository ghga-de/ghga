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

"""Test the access request repository"""

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import suppress
from datetime import timedelta
from operator import attrgetter
from typing import Any, NamedTuple
from uuid import UUID, uuid4, uuid5

import pytest
import pytest_asyncio
from pydantic import UUID4

from ars.core.contact_emails import ContactEmailConfig, ContactEmailRegistry
from ars.core.models import (
    AccessGrant,
    AccessRequest,
    AccessRequestCreationData,
    AccessRequestPatchData,
    AccessRequestStatus,
    BaseAccessGrant,
    Dataset,
    IvaBasicData,
    PendingContactEmailCode,
    SentContactEmailCode,
    VerificationSmsData,
    VerifiedContactEmail,
)
from ars.core.repository import AccessRequestConfig, AccessRequestRepository
from ars.ports.outbound.access_grants import AccessGrantsPort
from ars.ports.outbound.contact_email_codes import ContactEmailCodeNotifierPort
from ars.ports.outbound.daos import (
    AccessRequestDaoPort,
    DatasetDaoPort,
    ResourceNotFoundError,
)
from ars.ports.outbound.sms import SmsNotifierPort
from ghga_event_schemas.pydantic_ import IvaType
from ghga_service_commons.auth.ghga import AcademicTitle, AuthContext
from ghga_service_commons.utils.utc_dates import UTCDatetime, utc_datetime
from hexkit.custom_types import ID
from hexkit.protocols.dao import (
    PreconditionFailedError,
    ResourceAlreadyExistsError,
)
from hexkit.providers.testing.dao import BaseInMemDao, new_mock_dao_class
from hexkit.utils import now_utc_ms_prec

from .fixtures.datasets import DATASET
from .fixtures.forms import FULL_FORM, MINIMAL_FORM

pytestmark = pytest.mark.asyncio()

ONE_HOUR = timedelta(seconds=60 * 60)
ONE_YEAR = timedelta(days=365)

IAT = now_utc_ms_prec()
EXP = IAT + ONE_HOUR

REQUEST_IDS = [
    UUID("154a00ee-2c0f-48b1-9c65-bc332c79a2f2"),
    UUID("59a531b2-81d0-48b9-847d-09025372b8ab"),
    UUID("15aee558-a6cd-4e25-827a-53d2f6010bf9"),
    UUID("b2274c22-4215-4fcd-8ec1-a79741d873a5"),
    UUID("2985ab03-bfa9-436f-9f72-e8b3ad9c4abb"),
    UUID("2aa16bdf-7f23-47ff-8a71-7c49287adfd1"),
]
GRANT_IDS = [
    UUID("ef8b230b-43b8-4042-a02a-c580ca03eec8"),
    UUID("ba7d703c-a042-46c5-bca5-ca745f67db7c"),
    UUID("421ac91b-1684-4398-a3f4-2f1578e50d06"),
    UUID("cb24f754-c537-41ee-8d49-3115f32bdc93"),
    UUID("2aed78c1-6390-484e-93e4-4764b1a1dcd1"),
    UUID("2a282d2e-0cfb-4647-925e-d72e9337ca24"),
]

ID_OF_JOHN_DOE = UUID("55203503-8b51-40db-957e-d1781c7fa8ab")
ID_OF_ROD_STEWARD = UUID("4de34d83-f07f-4a93-b3f2-2b0a2c6088ba")
ID_OF_JANE_ROE = UUID("2ad694b8-e469-4ed3-be97-2e2ceed5645b")
IVA_OF_JOHN = UUID("d72dac5d-9fd3-4d51-929b-deac5dde8cfb")
SOME_IVA_ID = UUID("fc273599-cac8-4573-81e7-acfad3bf55b8")

auth_context_doe = AuthContext(
    id=str(ID_OF_JOHN_DOE),
    name="John Doe",
    email="john@home.org",
    title=AcademicTitle.DR,
    roles=[],
    iat=IAT,
    exp=EXP,
)


auth_context_steward = AuthContext(
    id=str(ID_OF_ROD_STEWARD),
    name="Rod Steward",
    email="steward@ghga.de",
    title=None,
    roles=["data_steward@ghga.de"],
    iat=IAT,
    exp=EXP,
)


config = AccessRequestConfig(
    access_upfront_max_days=365,
    access_grant_min_days=30,
    access_grant_max_days=2 * 365,
)


ACCESS_REQUESTS = [
    AccessRequest(
        id=REQUEST_IDS[0],
        user_id=ID_OF_JOHN_DOE,
        dataset_id="DS001",
        dataset_title="Dataset1",
        dac_alias="Some DAC1",
        dac_email="dac1@org.dev",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=IAT + timedelta(days=30),
        access_ends=IAT + timedelta(days=180),
        full_user_name="Dr. John Doe",
        request_created=IAT,
        status=AccessRequestStatus.ALLOWED,
        status_changed=IAT + timedelta(days=1),
        changed_by=ID_OF_ROD_STEWARD,
    ),
    AccessRequest(
        id=REQUEST_IDS[1],
        user_id=ID_OF_JOHN_DOE,
        dataset_id="DS002",
        dataset_title="Dataset2",
        dac_alias="Some DAC2",
        dac_email="dac2@org.dev",
        email="me@john-doe.name",
        request_text="Can I access another dataset?",
        access_starts=IAT + timedelta(days=42),
        access_ends=IAT + timedelta(days=420),
        full_user_name="Dr. John Doe",
        request_created=IAT,
        status=AccessRequestStatus.ALLOWED,
        status_changed=IAT + timedelta(days=2),
        changed_by=ID_OF_ROD_STEWARD,
    ),
    AccessRequest(
        id=REQUEST_IDS[2],
        user_id=ID_OF_JOHN_DOE,
        dataset_id="DS003",
        dataset_title="Dataset3",
        dac_alias="Some DAC3",
        dac_email="dac3@org.dev",
        email="me@john-doe.name",
        request_text="Can I access yet another dataset?",
        access_starts=IAT + timedelta(days=1),
        access_ends=IAT + timedelta(days=90),
        full_user_name="Dr. John Doe",
        request_created=IAT,
        status=AccessRequestStatus.DENIED,
        status_changed=IAT + timedelta(days=3),
        changed_by=ID_OF_ROD_STEWARD,
    ),
    AccessRequest(
        id=REQUEST_IDS[3],
        user_id=ID_OF_JOHN_DOE,
        dataset_id="DS007",
        dataset_title="Dataset7",
        dac_alias="Some DAC7",
        dac_email="dac7@org.dev",
        email="me@john-doe.name",
        request_text="Can I access a new dataset?",
        access_starts=IAT + timedelta(days=50),
        access_ends=IAT + timedelta(days=500),
        full_user_name="Dr. John Doe",
        request_created=IAT,
        status=AccessRequestStatus.PENDING,
        status_changed=None,
        changed_by=None,
    ),
    AccessRequest(
        id=REQUEST_IDS[4],
        user_id=ID_OF_JANE_ROE,
        dataset_id="DS001",
        dataset_title="Dataset1",
        dac_alias="Some DAC",
        dac_email="dac@org.dev",
        email="me@jane-roe.name",
        request_text="Can I access the same dataset as Joe?",
        access_starts=IAT + timedelta(days=5),
        access_ends=IAT + timedelta(days=200),
        full_user_name="Dr. Jane Roe",
        request_created=IAT,
        status=AccessRequestStatus.ALLOWED,
        status_changed=IAT + timedelta(days=4),
        changed_by=ID_OF_ROD_STEWARD,
    ),
    AccessRequest(
        id=REQUEST_IDS[5],
        user_id=ID_OF_JOHN_DOE,
        iva_id=IVA_OF_JOHN,
        dataset_id="DS003",
        dataset_title="Dataset3",
        dac_alias="Some DAC3",
        dac_email="dac3@org.dev",
        email="me@john-doe.name",
        request_text="Can I access yet another dataset using this IVA?",
        access_starts=IAT + timedelta(days=5),
        access_ends=IAT + timedelta(days=250),
        full_user_name="Dr. John Doe",
        request_created=IAT,
        status=AccessRequestStatus.PENDING,
        status_changed=None,
        changed_by=None,
    ),
]


class AccessRequestDaoDummy(AccessRequestDaoPort):  # pyright: ignore
    """Dummy AccessRequest DAO for testing."""

    _requests: dict[ID, AccessRequest]

    def reset(self):
        """Reset the last recorded upsert."""
        self._requests = {request.id: request for request in ACCESS_REQUESTS}
        self.last_upsert = None
        self.simulate_error = False

    def find_all(  # type: ignore[override]
        self, *, filter_: Mapping[str, Any]
    ) -> AsyncIterator[AccessRequest]:
        """Find all records using a filter."""

        async def async_iterator():
            for request in self._requests.values():
                if all(
                    value is None or value == getattr(request, key)
                    for key, value in filter_.items()
                ):
                    yield request

        return async_iterator()

    async def get_by_id(self, id_: ID) -> AccessRequest:
        """Get a resource by providing its ID."""
        try:
            return self._requests[id_]
        except KeyError as error:
            raise ResourceNotFoundError(id_=id_) from error

    async def insert(self, dto: AccessRequest) -> None:
        """Create a new record."""
        if dto.id in self._requests:
            raise ResourceAlreadyExistsError(id_=dto.id)
        self.last_upsert = self._requests[dto.id] = dto

    async def update(
        self, dto: AccessRequest, *, precondition: Mapping[str, Any] | None = None
    ) -> None:
        """Update an existing resource."""
        if self.simulate_error:
            raise RuntimeError("Database not available")
        try:
            stored = self._requests[dto.id]
        except KeyError as error:
            raise ResourceNotFoundError(id_=dto.id) from error

        if precondition and any(
            getattr(stored, key) != value for key, value in precondition.items()
        ):
            raise PreconditionFailedError(id_=dto.id, precondition=precondition)

        self.last_upsert = self._requests[dto.id] = dto


class DatasetDaoDummy(DatasetDaoPort):  # pyright: ignore
    """Dummy Dataset DAO for testing."""

    _datasets: dict[ID, Dataset]
    last_upsert: Dataset | None

    def reset(self):
        """Reset the last recorded upsert."""
        self._datasets = {}

    async def upsert(self, dto: Dataset) -> None:
        """Update the dataset if it already exists, create it otherwise."""
        self.last_upsert = self._datasets[dto.id] = dto

    async def get_by_id(self, id_: ID) -> Dataset:
        """Get a dataset by providing its ID."""
        try:
            return self._datasets[id_]
        except KeyError as error:
            raise ResourceNotFoundError(id_=id_) from error

    async def delete(self, id_: ID) -> None:
        """Delete a dataset by providing its ID."""
        if id_ not in self._datasets:
            raise ResourceNotFoundError(id_=id_)
        del self._datasets[id_]


def iva_value(iva_id: UUID4) -> str:
    """Get the value of the phone IVA that the dummy reports for an IVA ID."""
    return f"+49 {iva_id.int % 10**9}"


class AccessGrantsDummy(AccessGrantsPort):
    """Dummy adapter for granting download access."""

    last_grant: str
    last_grant_id: UUID4 | None
    last_revoked_id: UUID4 | None
    simulate_error: bool
    revoke_calls: int
    revoke_failures: int
    foreign_ivas: set[UUID4]
    iva_error: Exception | None

    def reset(self) -> None:
        """Reset the recorded grant."""
        self.last_grant = "nothing granted so far"
        self.last_grant_id = self.last_revoked_id = None
        self.simulate_error = False
        self.foreign_ivas = set()
        self.iva_error = None
        self.revoke_calls = self.revoke_failures = 0
        self.revoke_error: Exception = self.AccessGrantsError("Service not available")

    async def get_iva(self, user_id: UUID4, iva_id: UUID4) -> IvaBasicData:
        """Get an IVA, which belongs to the user unless it was marked foreign."""
        if self.iva_error:
            raise self.iva_error
        if iva_id in self.foreign_ivas:
            raise self.IvaNotFoundError
        return IvaBasicData(type=IvaType.PHONE, value=iva_value(iva_id))

    async def grant_download_access(
        self,
        user_id: UUID4,
        iva_id: UUID4,
        dataset_id: str,
        valid_from: UTCDatetime,
        valid_until: UTCDatetime,
    ) -> UUID4:
        """Grant download access."""
        if self.simulate_error:
            self.last_grant = f"to {user_id} for {dataset_id} failed"
            raise self.AccessGrantsError
        self.last_grant = (
            f"to {user_id} with {iva_id}"
            f" for {dataset_id} from {valid_from} until {valid_until}"
        )
        self.last_grant_id = uuid4()
        return self.last_grant_id

    async def get_download_access_grants(
        self,
        user_id: UUID4 | None = None,
        iva_id: UUID4 | None = None,
        dataset_id: str | None = None,
        valid: bool | None = None,
    ) -> list[BaseAccessGrant]:
        """Get download access grants."""
        # The list is created based on the dummy access requests.
        return [
            BaseAccessGrant(
                id=GRANT_IDS[i],
                user_id=ar.user_id,
                iva_id=ar.iva_id or SOME_IVA_ID,
                dataset_id=ar.dataset_id,
                created=IAT,
                valid_from=ar.access_starts,
                valid_until=ar.access_ends,
                user_name=ar.full_user_name.removeprefix("Dr. "),
                user_email=ar.email,
                user_title="Dr." if ar.full_user_name.startswith("Dr.") else None,
            )
            for i, ar in enumerate(ACCESS_REQUESTS)
            if (user_id is None or user_id == ar.user_id)
            and (iva_id is None or iva_id == (ar.iva_id or SOME_IVA_ID))
            and (dataset_id is None or dataset_id == ar.dataset_id)
            and (valid is None or valid == (ar.status is AccessRequestStatus.ALLOWED))
        ]

    async def revoke_download_access_grant(self, grant_id: UUID4) -> None:
        """Revoke a download access grant.

        May raise an `AccessGrantNotFoundError` or a general `AccessGrantsError`.
        """
        self.revoke_calls += 1
        if self.revoke_failures:
            self.revoke_failures -= 1
            raise self.revoke_error
        if grant_id == self.last_grant_id:
            self.last_revoked_id = grant_id
            return
        for ar in ACCESS_REQUESTS:
            with suppress(ValueError):
                idx = REQUEST_IDS.index(ar.id)
                if GRANT_IDS[idx] == grant_id:
                    return
        raise self.AccessGrantNotFoundError(f"Grant with ID {grant_id} not found")


class SmsNotifierDummy(SmsNotifierPort):
    """Dummy SMS notifier that records the sent messages."""

    sent: list[tuple[str, str, str]]

    def reset(self):
        """Forget the sent messages."""
        self.sent = []

    async def send_sms(
        self, *, phone: str, text: str, key: str, contains_code: bool = False
    ) -> None:
        """Record the message instead of sending it."""
        assert contains_code, "a verification SMS always carries a code"
        self.sent.append((phone, text, key))


class ContactEmailCodeNotifierDummy(ContactEmailCodeNotifierPort):
    """Dummy notifier that records the sent codes."""

    sent: list[tuple[UUID4, str, str]]

    def __init__(self):
        self.sent = []

    async def send_code(self, *, user_id: UUID4, email: str, code: str) -> None:
        """Record the code instead of sending it."""
        self.sent.append((user_id, email, code))


InMemVerifiedContactEmailDao = new_mock_dao_class(
    dto_model=VerifiedContactEmail, id_field="id"
)
InMemPendingContactEmailCodeDao = new_mock_dao_class(
    dto_model=PendingContactEmailCode, id_field="id"
)
InMemSentContactEmailCodeDao = new_mock_dao_class(
    dto_model=SentContactEmailCode, id_field="id"
)


class ContactEmailRegistryWithMocks(NamedTuple):
    """A contact e-mail registry with in-memory DAOs and a dummy notifier."""

    registry: ContactEmailRegistry
    verified_email_dao: BaseInMemDao[VerifiedContactEmail]
    pending_code_dao: BaseInMemDao[PendingContactEmailCode]
    sent_code_dao: BaseInMemDao[SentContactEmailCode]
    code_notifier: ContactEmailCodeNotifierDummy


def new_contact_email_registry(
    config: ContactEmailConfig | None = None,
) -> ContactEmailRegistryWithMocks:
    """Create a contact e-mail registry with in-memory DAOs and a dummy notifier."""
    verified_email_dao = InMemVerifiedContactEmailDao()
    pending_code_dao = InMemPendingContactEmailCodeDao()
    sent_code_dao = InMemSentContactEmailCodeDao()
    code_notifier = ContactEmailCodeNotifierDummy()
    registry = ContactEmailRegistry(
        config=config or ContactEmailConfig(),
        verified_email_dao=verified_email_dao,
        pending_code_dao=pending_code_dao,
        sent_code_dao=sent_code_dao,
        code_notifier=code_notifier,
    )
    return ContactEmailRegistryWithMocks(
        registry=registry,
        verified_email_dao=verified_email_dao,
        pending_code_dao=pending_code_dao,
        sent_code_dao=sent_code_dao,
        code_notifier=code_notifier,
    )


def verified_contact_email(
    user_id: UUID, email: str, verified_at: UTCDatetime
) -> VerifiedContactEmail:
    """Build the record of a verified contact e-mail address as the registry does."""
    email = email.lower()
    return VerifiedContactEmail(
        id=uuid5(user_id, email),
        user_id=user_id,
        email=email,
        verified_at=verified_at,
        purge_at=verified_at + timedelta(days=1000),
    )


# John Doe verified the contact e-mail address of his requests 100 days ago
JOHNS_CONTACT_EMAIL = "me@john-doe.name"
JOHNS_CONTACT_EMAIL_VERIFIED_AT = IAT - timedelta(days=100)

access_request_dao = AccessRequestDaoDummy()  # type: ignore
dataset_dao = DatasetDaoDummy()  # type: ignore
access_grants = AccessGrantsDummy()
sms_notifier = SmsNotifierDummy()
contact_emails = new_contact_email_registry()


@pytest_asyncio.fixture(autouse=True)
async def reset():
    """Reset dummy components before each test."""
    access_request_dao.reset()
    dataset_dao.reset()
    access_grants.reset()
    sms_notifier.reset()
    contact_emails.verified_email_dao.resources.clear()
    await contact_emails.verified_email_dao.insert(
        verified_contact_email(
            ID_OF_JOHN_DOE, JOHNS_CONTACT_EMAIL, JOHNS_CONTACT_EMAIL_VERIFIED_AT
        )
    )


repository = AccessRequestRepository(
    config=config,
    access_request_dao=access_request_dao,
    dataset_dao=dataset_dao,
    access_grants=access_grants,
    sms_notifier=sms_notifier,
    contact_emails=contact_emails.registry,
)
repository._revoke_interval = 0


async def test_dao_dummy_honours_precondition():
    """Test that the dummy DAO's `update` honours a precondition like MongoDB."""
    request = ACCESS_REQUESTS[0]
    assert request.status == AccessRequestStatus.ALLOWED
    changed = request.model_copy(update={"request_text": "Changed"})

    with pytest.raises(PreconditionFailedError):
        await access_request_dao.update(
            changed, precondition={"status": AccessRequestStatus.DENIED}
        )
    assert await access_request_dao.get_by_id(request.id) == request

    await access_request_dao.update(
        changed, precondition={"status": AccessRequestStatus.ALLOWED}
    )
    assert await access_request_dao.get_by_id(request.id) == changed

    unknown = changed.model_copy(update={"id": UUID(int=0)})
    with pytest.raises(ResourceNotFoundError):
        await access_request_dao.update(unknown)


async def test_can_create_request():
    """Test that users can create an access request for themselves"""
    access_starts = now_utc_ms_prec()
    access_ends = access_starts + ONE_YEAR
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=SOME_IVA_ID,
        dataset_id="DS001",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=access_starts,
        access_ends=access_ends,
        form=MINIMAL_FORM,
    )
    creation_date = now_utc_ms_prec()

    # Seed dataset so `repository.create` doesn't fail when it retrieves the dataset
    await repository.register_dataset(
        Dataset(
            id="DS001",
            title="A Great Dataset",
            description="This is a good dataset",
            dac_alias="Some DAC",
            dac_email="dac@org.dev",
        )
    )
    request = await repository.create(creation_data, auth_context=auth_context_doe)

    assert request.user_id == ID_OF_JOHN_DOE
    assert request.iva_id == SOME_IVA_ID
    assert request.iva_type == IvaType.PHONE
    assert request.iva_value == iva_value(SOME_IVA_ID)
    assert request.dataset_id == "DS001"
    assert request.email == "me@john-doe.name"
    assert request.request_text == "Can I access some dataset?"
    assert request.access_starts == request.request_created
    assert request.access_ends == creation_data.access_ends
    assert request.full_user_name == "Dr. John Doe"
    assert request.status == AccessRequestStatus.PENDING
    assert 0 <= (request.request_created - creation_date).seconds < 5
    assert request.status_changed is None
    assert request.changed_by is None
    assert request.contact_email_verified_at == JOHNS_CONTACT_EMAIL_VERIFIED_AT

    assert access_request_dao.last_upsert == request
    assert access_grants.last_grant == "nothing granted so far"


async def test_creation_logs_no_form_answers(caplog: pytest.LogCaptureFixture):
    """Creating a request logs its ID and dataset, but none of the form answers."""
    access_starts = now_utc_ms_prec()
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=uuid4(),
        dataset_id="DS001",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=access_starts,
        access_ends=access_starts + ONE_YEAR,
        form=FULL_FORM,
    )
    await repository.register_dataset(
        Dataset(
            id="DS001",
            title="A Great Dataset",
            description="This is a good dataset",
            dac_alias="Some DAC",
            dac_email="dac@org.dev",
        )
    )
    caplog.set_level("DEBUG")
    request = await repository.create(creation_data, auth_context=auth_context_doe)

    created = [r for r in caplog.records if r.getMessage() == "Access request created"]
    assert len(created) == 1
    assert created[0].access_request_id == request.id  # type: ignore[attr-defined]
    assert created[0].dataset_id == "DS001"  # type: ignore[attr-defined]
    logged = " ".join(
        f"{record.getMessage()} {vars(record)}" for record in caplog.records
    )
    for answer in ("Erika Example", "erika.example@uni-example.de", "dpo@"):
        assert answer not in logged


async def _create_with_iva_of_john(iva_id: UUID4) -> AccessRequest:
    """Create a request of John Doe for DS001 that names the given IVA."""
    access_starts = now_utc_ms_prec()
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=iva_id,
        dataset_id="DS001",
        email="me@john-doe.name",
        access_starts=access_starts,
        access_ends=access_starts + ONE_YEAR,
        form=MINIMAL_FORM,
    )
    await repository.register_dataset(
        Dataset(
            id="DS001",
            title="A Great Dataset",
            description="This is a good dataset",
            dac_alias="Some DAC",
            dac_email="dac@org.dev",
        )
    )
    return await repository.create(creation_data, auth_context=auth_context_doe)


async def _create_with_contact_email_of_john(email: str) -> AccessRequest:
    """Create a request of John Doe for DS001 with the given contact e-mail."""
    access_starts = now_utc_ms_prec()
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=SOME_IVA_ID,
        dataset_id="DS001",
        email=email,
        access_starts=access_starts,
        access_ends=access_starts + ONE_YEAR,
        form=MINIMAL_FORM,
    )
    await repository.register_dataset(
        Dataset(
            id="DS001",
            title="A Great Dataset",
            description="This is a good dataset",
            dac_alias="Some DAC",
            dac_email="dac@org.dev",
        )
    )
    return await repository.create(creation_data, auth_context=auth_context_doe)


@pytest.mark.parametrize("email", ["john@home.org", "JOHN@Home.ORG"])
async def test_create_request_with_the_ls_login_email(email: str):
    """A request whose contact e-mail is the LS Login e-mail, in any case, needs
    no verification and gets no verification date.
    """
    request = await _create_with_contact_email_of_john(email)

    # the address is stored as entered, except for its domain
    assert request.email.lower() == email.lower()
    assert request.contact_email_verified_at is None
    assert request.contact_email_is_login_email
    assert access_request_dao.last_upsert == request


async def test_create_request_with_a_verified_email_in_another_case():
    """A verified contact e-mail is recognized in any letter case."""
    request = await _create_with_contact_email_of_john("ME@John-Doe.Name")

    assert request.email == "ME@john-doe.name"
    assert request.contact_email_verified_at == JOHNS_CONTACT_EMAIL_VERIFIED_AT
    assert not request.contact_email_is_login_email


async def test_create_request_with_an_email_that_is_about_to_expire():
    """A verification that has not expired yet counts, however close its end is."""
    verified_at = now_utc_ms_prec() - timedelta(days=365) + timedelta(minutes=1)
    await contact_emails.verified_email_dao.upsert(
        verified_contact_email(ID_OF_JOHN_DOE, JOHNS_CONTACT_EMAIL, verified_at)
    )

    request = await _create_with_contact_email_of_john(JOHNS_CONTACT_EMAIL)

    assert request.contact_email_verified_at == verified_at


@pytest.mark.parametrize(
    "email, verified_by, days_ago",
    [
        ("unknown@john-doe.name", None, 0),  # never verified
        (JOHNS_CONTACT_EMAIL, ID_OF_JOHN_DOE, 365),  # verification expired
        ("me@jane-roe.name", ID_OF_JANE_ROE, 1),  # verified by somebody else
    ],
)
async def test_cannot_create_request_with_an_unverified_email(
    email: str, verified_by: UUID | None, days_ago: int
):
    """A contact e-mail that is neither the LS Login e-mail nor verified by the
    requester, with a verification that has not expired, is rejected.
    """
    if verified_by:
        await contact_emails.verified_email_dao.upsert(
            verified_contact_email(
                verified_by, email, now_utc_ms_prec() - timedelta(days=days_ago)
            )
        )
    last_upsert = access_request_dao.last_upsert

    with pytest.raises(
        repository.AccessRequestEmailNotVerified,
        match="The contact e-mail address is not verified",
    ):
        await _create_with_contact_email_of_john(email)

    assert access_request_dao.last_upsert is last_upsert


async def test_cannot_create_request_with_an_iva_of_somebody_else():
    """Test that a request naming an IVA that is not the requester's is rejected."""
    access_grants.foreign_ivas.add(SOME_IVA_ID)
    last_upsert = access_request_dao.last_upsert

    with pytest.raises(
        repository.AccessRequestInvalidIva,
        match="The IVA does not belong to the requester",
    ):
        await _create_with_iva_of_john(SOME_IVA_ID)

    assert access_request_dao.last_upsert is last_upsert


async def test_cannot_create_request_when_the_iva_cannot_be_looked_up():
    """Test that no request is stored when the IVA cannot be checked."""
    access_grants.iva_error = access_grants.AccessGrantsError("Service not available")
    last_upsert = access_request_dao.last_upsert

    with pytest.raises(
        repository.AccessRequestServerError, match="Could not look up the IVA"
    ):
        await _create_with_iva_of_john(SOME_IVA_ID)

    assert access_request_dao.last_upsert is last_upsert


async def test_cannot_create_request_for_somebody_else():
    """Test that users cannot create an access request for somebody else"""
    access_starts = now_utc_ms_prec()
    access_ends = access_starts + ONE_YEAR
    creation_data = AccessRequestCreationData(
        user_id=uuid4(),
        iva_id=SOME_IVA_ID,
        dataset_id="DS001",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=access_starts,
        access_ends=access_ends,
        form=MINIMAL_FORM,
    )
    with pytest.raises(repository.AccessRequestError, match="Not authorized"):
        await repository.create(creation_data, auth_context=auth_context_doe)


async def test_silently_correct_request_that_is_too_early():
    """Test that requests that are too early are silently corrected"""
    creation_date = now_utc_ms_prec()
    access_starts = creation_date - 0.5 * ONE_YEAR
    access_ends = access_starts + 1.5 * ONE_YEAR
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=SOME_IVA_ID,
        dataset_id="DS001",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=access_starts,
        access_ends=access_ends,
        form=MINIMAL_FORM,
    )

    # Seed dataset so `repository.create` doesn't fail when it retrieves the dataset
    await repository.register_dataset(
        Dataset(
            id="DS001",
            title="A Great Dataset",
            description="This is a good dataset",
            dac_alias="Some DAC",
            dac_email="dac@org.dev",
        )
    )
    request = await repository.create(creation_data, auth_context=auth_context_doe)

    assert 0 <= (request.request_created - creation_date).seconds < 5
    assert request.access_starts != creation_data.access_starts
    assert request.access_starts == request.request_created
    assert request.access_ends == creation_data.access_ends
    assert access_request_dao.last_upsert == request


async def test_cannot_create_request_too_much_in_advance():
    """Test that users cannot create an access request too much in advance"""
    access_starts = now_utc_ms_prec() + 1.5 * ONE_YEAR
    access_ends = access_starts + ONE_YEAR
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=SOME_IVA_ID,
        dataset_id="DS001",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=access_starts,
        access_ends=access_ends,
        form=MINIMAL_FORM,
    )

    with pytest.raises(
        repository.AccessRequestInvalidDuration, match="Access start date is invalid"
    ):
        await repository.create(creation_data, auth_context=auth_context_doe)

    assert access_request_dao.last_upsert is None


async def test_cannot_create_request_too_short():
    """Test that users cannot create an access request that is too short"""
    access_starts = now_utc_ms_prec()
    access_ends = access_starts + timedelta(days=29)
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=SOME_IVA_ID,
        dataset_id="DS001",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=access_starts,
        access_ends=access_ends,
        form=MINIMAL_FORM,
    )

    with pytest.raises(
        repository.AccessRequestInvalidDuration, match="Access end date is invalid"
    ):
        await repository.create(creation_data, auth_context=auth_context_doe)

    assert access_request_dao.last_upsert is None


async def test_cannot_create_request_too_long():
    """Test that users cannot create an access request that is too long"""
    access_starts = now_utc_ms_prec()
    access_ends = access_starts + 2.5 * ONE_YEAR
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=SOME_IVA_ID,
        dataset_id="DS001",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=access_starts,
        access_ends=access_ends,
        form=MINIMAL_FORM,
    )

    with pytest.raises(
        repository.AccessRequestInvalidDuration, match="Access end date is invalid"
    ):
        await repository.create(creation_data, auth_context=auth_context_doe)

    assert access_request_dao.last_upsert is None


async def test_cannot_create_request_nonexistent_dataset():
    """Make sure we get a DatasetNotFoundError when the requested dataset ID doesn't exist."""
    access_starts = now_utc_ms_prec()
    access_ends = access_starts + ONE_YEAR
    creation_data = AccessRequestCreationData(
        user_id=ID_OF_JOHN_DOE,
        iva_id=SOME_IVA_ID,
        dataset_id="DS404",
        email="me@john-doe.name",
        request_text="Can I access some dataset?",
        access_starts=access_starts,
        access_ends=access_ends,
        form=MINIMAL_FORM,
    )

    with pytest.raises(repository.DatasetNotFoundError):
        _ = await repository.create(creation_data, auth_context=auth_context_doe)


async def test_can_get_own_request_as_requester():
    """Test that requesters can get their own request individually,
    but without the internal fields.
    """
    for request in ACCESS_REQUESTS:
        if str(request.user_id) == auth_context_doe.id and request.changed_by:
            break
    else:
        assert False, "Test request cannot be found"
    request = request.model_copy(update={"internal_note": "Steward only"})
    await access_request_dao.update(request)
    assert await repository.get(
        access_request_id=request.id, auth_context=auth_context_doe
    ) == request.model_copy(update={"changed_by": None, "internal_note": None})
    # the stored request keeps the internal fields
    assert (
        await repository.get(
            access_request_id=request.id, auth_context=auth_context_steward
        )
        == request
    )


async def test_users_cannot_get_request_of_other_user():
    """Test that non data stewards cannot get individual requests made by others."""
    for request in ACCESS_REQUESTS:
        if str(request.user_id) != auth_context_doe.id:
            break
    else:
        assert False, "Test request cannot be found"
    with pytest.raises(
        repository.AccessRequestNotFoundError, match="Access request not found"
    ):
        await repository.get(
            access_request_id=request.id, auth_context=auth_context_doe
        )


async def test_data_steward_can_get_request_of_other_user():
    """Test that data stewards can get individual requests made by others."""
    for request in ACCESS_REQUESTS:
        if str(request.user_id) != auth_context_steward.id:
            break
    else:
        assert False, "Test request cannot be found"
    assert (
        await repository.get(
            access_request_id=request.id, auth_context=auth_context_steward
        )
        == request
    )


async def test_data_steward_cannot_get_non_existing_requests():
    """Test that the proper error is raised when getting a non-existing request."""
    with pytest.raises(
        repository.AccessRequestNotFoundError, match="Access request not found"
    ):
        await repository.get(
            access_request_id=uuid4(), auth_context=auth_context_steward
        )


async def test_can_get_all_requests_as_data_steward():
    """Test that a data steward can get all requests."""
    requests = await repository.find_all(auth_context=auth_context_steward)
    assert requests == sorted(
        ACCESS_REQUESTS, key=attrgetter("request_created"), reverse=True
    )


async def test_can_get_all_own_requests_as_requester():
    """Test that requesters can get their own requests."""
    requests = await repository.find_all(auth_context=auth_context_doe)
    assert 0 < len(requests) < len(ACCESS_REQUESTS)
    assert requests == sorted(
        (
            request.model_copy(update={"changed_by": None})  # data steward is hidden
            for request in ACCESS_REQUESTS
            if request.full_user_name == "Dr. John Doe"
        ),
        key=attrgetter("request_created"),
        reverse=True,
    )


async def test_users_cannot_get_requests_of_other_users():
    """Test that non data stewards cannot get requests of others."""
    with pytest.raises(
        repository.AccessRequestAuthorizationError, match="Not authorized"
    ):
        await repository.find_all(auth_context=auth_context_doe, user_id=ID_OF_JANE_ROE)


async def test_data_steward_can_get_requests_of_specific_user():
    """Test that data stewards can get requests of specific users."""
    requests = await repository.find_all(
        auth_context=auth_context_steward, user_id=ID_OF_JANE_ROE
    )
    assert len(requests) == 1
    assert requests == [
        request
        for request in ACCESS_REQUESTS
        if request.full_user_name == "Dr. Jane Roe"
    ]


async def test_non_data_steward_can_get_requests_for_specific_dataset():
    """Test getting requests for a specific dataset."""
    requests = await repository.find_all(
        auth_context=auth_context_doe, dataset_id="DS002"
    )
    assert len(requests) == 1
    assert requests == [
        request.model_copy(update={"changed_by": None})  # data steward is hidden
        for request in ACCESS_REQUESTS
        if request.dataset_id == "DS002"
    ]


async def test_data_steward_can_get_pending_requests():
    """Test getting only the pending requests."""
    requests = await repository.find_all(
        auth_context=auth_context_steward, status=AccessRequestStatus.PENDING
    )
    assert len(requests) == 2
    requests.sort(key=lambda request: request.id)
    expected_requests = [
        request
        for request in ACCESS_REQUESTS
        if request.status == AccessRequestStatus.PENDING
    ]
    expected_requests.sort(key=lambda request: request.id)
    assert requests == expected_requests


async def test_filtering_using_multiple_criteria():
    """Test filtering using multiple criteria at the same time."""
    requests = await repository.find_all(
        auth_context=auth_context_steward,
        user_id=ID_OF_JOHN_DOE,
        dataset_id="DS001",
        status=AccessRequestStatus.ALLOWED,
    )
    assert len(requests) == 1
    assert requests == [
        request
        for request in ACCESS_REQUESTS
        if request.user_id == ID_OF_JOHN_DOE
        and request.dataset_id == "DS001"
        and request.status == AccessRequestStatus.ALLOWED
    ]


async def test_set_status_to_allowed():
    """Test updating the status of a request from pending to allowed."""
    original_request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    original_dict = original_request.model_dump()
    assert original_dict.pop("iva_id") is None
    assert original_dict.pop("iva_type") is None
    assert original_dict.pop("iva_value") is None
    assert original_dict.pop("status") == AccessRequestStatus.PENDING
    assert original_dict.pop("status_changed") is None
    assert original_dict.pop("changed_by") is None

    some_iva = uuid4()
    await repository.update(
        REQUEST_IDS[3],
        patch_data=AccessRequestPatchData(
            iva_id=some_iva, status=AccessRequestStatus.ALLOWED
        ),
        auth_context=auth_context_steward,
    )

    changed_request = access_request_dao.last_upsert
    assert changed_request is not None
    changed_dict = changed_request.model_dump()
    assert changed_dict.pop("status") == AccessRequestStatus.ALLOWED
    assert changed_dict.pop("iva_id") == some_iva
    assert changed_dict.pop("iva_type") == IvaType.PHONE
    assert changed_dict.pop("iva_value") == iva_value(some_iva)
    status_changed = changed_dict.pop("status_changed")
    assert status_changed is not None
    assert 0 <= (now_utc_ms_prec() - status_changed).seconds < 5
    assert changed_dict.pop("changed_by") == ID_OF_ROD_STEWARD
    assert changed_dict == original_dict

    from_date = changed_dict["access_starts"]
    to_date = changed_dict["access_ends"]
    assert access_grants.last_grant == (
        f"to {ID_OF_JOHN_DOE} with {some_iva} for DS007"
        f" from {from_date} until {to_date}"
    )


async def test_set_status_to_allowed_and_modify_duration():
    """Test allowing a request and modifying its duration at the same time."""
    original_request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    original_dict = original_request.model_dump()
    assert original_dict.pop("iva_id") is None
    assert original_dict.pop("iva_type") is None
    assert original_dict.pop("iva_value") is None
    assert original_dict.pop("status") == AccessRequestStatus.PENDING
    assert original_dict.pop("status_changed") is None
    assert original_dict.pop("changed_by") is None
    assert original_dict.pop("access_starts") == IAT + timedelta(days=50)
    assert original_dict.pop("access_ends") == IAT + timedelta(days=500)

    some_iva = uuid4()
    await repository.update(
        REQUEST_IDS[3],
        patch_data=AccessRequestPatchData(
            iva_id=some_iva,
            status=AccessRequestStatus.ALLOWED,
            access_starts=IAT + timedelta(days=60),
            access_ends=IAT + timedelta(days=360),
        ),
        auth_context=auth_context_steward,
    )

    changed_request = access_request_dao.last_upsert
    assert changed_request is not None
    changed_dict = changed_request.model_dump()
    assert changed_dict.pop("status") == AccessRequestStatus.ALLOWED
    assert changed_dict.pop("iva_id") == some_iva
    assert changed_dict.pop("iva_type") == IvaType.PHONE
    assert changed_dict.pop("iva_value") == iva_value(some_iva)
    access_starts = changed_dict.pop("access_starts")
    assert access_starts == IAT + timedelta(days=60)
    access_ends = changed_dict.pop("access_ends")
    assert access_ends == IAT + timedelta(days=360)
    status_changed = changed_dict.pop("status_changed")
    assert status_changed is not None
    assert 0 <= (now_utc_ms_prec() - status_changed).seconds < 5
    assert changed_dict.pop("changed_by") == ID_OF_ROD_STEWARD
    assert changed_dict == original_dict

    assert access_grants.last_grant == (
        f"to {ID_OF_JOHN_DOE} with {some_iva} for DS007"
        f" from {access_starts} until {access_ends}"
    )


async def test_set_status_to_allowed_reusing_iva():
    """Test setting the status of a request to allowed reusing the IVA."""
    original_request = await access_request_dao.get_by_id(REQUEST_IDS[5])
    original_dict = original_request.model_dump()
    assert original_dict["iva_id"] == IVA_OF_JOHN
    assert original_dict.pop("status") == AccessRequestStatus.PENDING
    assert original_dict.pop("status_changed") is None
    assert original_dict.pop("changed_by") is None

    await repository.update(
        REQUEST_IDS[5],
        patch_data=AccessRequestPatchData(status=AccessRequestStatus.ALLOWED),
        auth_context=auth_context_steward,
    )

    changed_request = access_request_dao.last_upsert
    assert changed_request is not None
    changed_dict = changed_request.model_dump()
    assert changed_dict.pop("status") == AccessRequestStatus.ALLOWED
    status_changed = changed_dict.pop("status_changed")
    assert status_changed is not None
    assert 0 <= (now_utc_ms_prec() - status_changed).seconds < 5
    assert changed_dict.pop("changed_by") == ID_OF_ROD_STEWARD
    assert changed_dict == original_dict

    from_date = changed_dict["access_starts"]
    to_date = changed_dict["access_ends"]
    assert access_grants.last_grant == (
        f"to {ID_OF_JOHN_DOE} with {IVA_OF_JOHN} for DS003"
        f" from {from_date} until {to_date}"
    )


async def test_set_status_to_allowed_overriding_iva():
    """Test setting the status of a request to allowed overriding the IVA."""
    original_request = await access_request_dao.get_by_id(REQUEST_IDS[5])
    original_dict = original_request.model_dump()
    assert original_dict.pop("iva_id") == IVA_OF_JOHN
    assert original_dict.pop("iva_type") is None
    assert original_dict.pop("iva_value") is None
    assert original_dict.pop("status") == AccessRequestStatus.PENDING
    assert original_dict.pop("status_changed") is None
    assert original_dict.pop("changed_by") is None

    some_other_iva = uuid4()
    await repository.update(
        REQUEST_IDS[5],
        patch_data=AccessRequestPatchData(
            iva_id=some_other_iva, status=AccessRequestStatus.ALLOWED
        ),
        auth_context=auth_context_steward,
    )

    changed_request = access_request_dao.last_upsert
    assert changed_request is not None
    changed_dict = changed_request.model_dump()
    assert changed_dict.pop("iva_id") == some_other_iva
    assert changed_dict.pop("iva_type") == IvaType.PHONE
    assert changed_dict.pop("iva_value") == iva_value(some_other_iva)
    assert changed_dict.pop("status") == AccessRequestStatus.ALLOWED
    status_changed = changed_dict.pop("status_changed")
    assert status_changed is not None
    assert 0 <= (now_utc_ms_prec() - status_changed).seconds < 5
    assert changed_dict.pop("changed_by") == ID_OF_ROD_STEWARD
    assert changed_dict == original_dict

    from_date = changed_dict["access_starts"]
    to_date = changed_dict["access_ends"]
    assert access_grants.last_grant == (
        f"to {ID_OF_JOHN_DOE} with {some_other_iva} for DS003"
        f" from {from_date} until {to_date}"
    )


async def test_cannot_set_an_iva_of_somebody_else():
    """Test that a data steward cannot set an IVA that is not the requester's."""
    some_other_iva = uuid4()
    access_grants.foreign_ivas.add(some_other_iva)

    with pytest.raises(repository.AccessRequestInvalidIva):
        await repository.update(
            REQUEST_IDS[5],
            patch_data=AccessRequestPatchData(
                iva_id=some_other_iva, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant == "nothing granted so far"
    request = await access_request_dao.get_by_id(REQUEST_IDS[5])
    assert request.iva_id == IVA_OF_JOHN
    assert request.status == AccessRequestStatus.PENDING


async def test_set_status_to_allowed_without_iva():
    """Test setting the status of a request from pending to allowed without any IVA."""
    original_request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    original_dict = original_request.model_dump()
    assert original_dict.pop("iva_id") is None
    assert original_dict.pop("iva_type") is None
    assert original_dict.pop("iva_value") is None
    assert original_dict.pop("status") == AccessRequestStatus.PENDING
    assert original_dict.pop("status_changed") is None
    assert original_dict.pop("changed_by") is None

    with pytest.raises(
        repository.AccessRequestMissingIva, match="Access request is missing an IVA"
    ):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(status=AccessRequestStatus.ALLOWED),
            auth_context=auth_context_steward,
        )


async def test_set_status_to_allowed_with_error_when_granting_access():
    """Test setting the status of a request when granting fails."""
    original_request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    access_grants.simulate_error = True

    with pytest.raises(
        repository.AccessRequestServerError,
        match="Could not register the download access grant",
    ):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant == f"to {ID_OF_JOHN_DOE} for DS007 failed"

    # nothing is stored, so no status change is published and no mails are sent out
    assert access_request_dao.last_upsert is None
    assert await access_request_dao.get_by_id(REQUEST_IDS[3]) == original_request


async def test_set_status_to_allowed_with_error_when_storing_request():
    """Test that the access grant is revoked when the allowed request is not stored."""
    original_request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    access_request_dao.simulate_error = True

    with pytest.raises(RuntimeError, match="Database not available"):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant_id is not None
    assert access_grants.last_revoked_id == access_grants.last_grant_id
    assert await access_request_dao.get_by_id(REQUEST_IDS[3]) == original_request


def change_concurrently(
    monkeypatch: pytest.MonkeyPatch, request_id: UUID4, **changes: Any
) -> AccessRequest:
    """Store the request with the given changes, but serve the first read of it
    in its old state, as if another write happened right after that read.

    Returns the stored request.
    """
    stale = access_request_dao._requests[request_id]
    changed = stale.model_copy(update=changes)
    access_request_dao._requests[request_id] = changed
    stale_reads = [stale]
    get_by_id, find_all = access_request_dao.get_by_id, access_request_dao.find_all

    def read(request: AccessRequest) -> AccessRequest:
        if request.id == request_id and stale_reads:
            return stale_reads.pop()
        return request

    async def get_stale_by_id(id_: ID) -> AccessRequest:
        return read(await get_by_id(id_))

    async def find_all_stale(*, filter_: Mapping[str, Any]):
        async for request in find_all(filter_=filter_):
            yield read(request)

    monkeypatch.setattr(access_request_dao, "get_by_id", get_stale_by_id)
    monkeypatch.setattr(access_request_dao, "find_all", find_all_stale)
    return changed


def close_concurrently(
    monkeypatch: pytest.MonkeyPatch, request_id: UUID4, status: AccessRequestStatus
) -> AccessRequest:
    """Close the request right after its first read, see `change_concurrently`."""
    return change_concurrently(
        monkeypatch, request_id, status=status, status_changed=now_utc_ms_prec()
    )


async def test_allow_request_denied_concurrently(monkeypatch: pytest.MonkeyPatch):
    """Test that allowing a request that has been denied meanwhile fails
    and revokes the access grant.
    """
    closed = close_concurrently(monkeypatch, REQUEST_IDS[3], AccessRequestStatus.DENIED)

    with pytest.raises(repository.AccessRequestClosed):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant_id is not None
    assert access_grants.last_revoked_id == access_grants.last_grant_id
    assert await access_request_dao.get_by_id(REQUEST_IDS[3]) == closed


async def test_deny_request_allowed_concurrently(monkeypatch: pytest.MonkeyPatch):
    """Test that denying a request that has been allowed meanwhile fails."""
    closed = close_concurrently(
        monkeypatch, REQUEST_IDS[3], AccessRequestStatus.ALLOWED
    )

    with pytest.raises(repository.AccessRequestClosed):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(status=AccessRequestStatus.DENIED),
            auth_context=auth_context_steward,
        )

    assert await access_request_dao.get_by_id(REQUEST_IDS[3]) == closed


async def test_allow_request_changed_concurrently(monkeypatch: pytest.MonkeyPatch):
    """Test that allowing a request uses its access period as changed meanwhile."""
    request = ACCESS_REQUESTS[3]
    access_ends = request.access_ends - timedelta(days=100)
    change_concurrently(monkeypatch, request.id, access_ends=access_ends)

    await repository.update(
        request.id,
        patch_data=AccessRequestPatchData(
            iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
        ),
        auth_context=auth_context_steward,
    )

    # the grant from the stale read has been revoked and a new one registered
    assert access_grants.last_revoked_id is not None
    assert access_grants.last_grant_id != access_grants.last_revoked_id
    assert access_grants.last_grant.endswith(f"until {access_ends}")
    stored = await access_request_dao.get_by_id(request.id)
    assert stored.status == AccessRequestStatus.ALLOWED
    assert stored.access_ends == access_ends


async def test_revoke_unused_grant_is_retried(caplog: pytest.LogCaptureFixture):
    """Test that revoking the grant of a request that was not stored is retried."""
    access_request_dao.simulate_error = True
    access_grants.revoke_failures = 2

    with pytest.raises(RuntimeError, match="Database not available"):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.revoke_calls == 3
    assert access_grants.last_revoked_id == access_grants.last_grant_id
    assert not any(record.levelname == "CRITICAL" for record in caplog.records)


@pytest.mark.parametrize(
    "revoke_error",
    [AccessGrantsPort.AccessGrantsError("Not available"), RuntimeError("Closed")],
    ids=["grants_error", "other_error"],
)
async def test_revoke_unused_grant_fails(
    revoke_error: Exception, caplog: pytest.LogCaptureFixture
):
    """Test that a grant that cannot be revoked is logged as critical."""
    access_request_dao.simulate_error = True
    access_grants.revoke_failures = 3
    access_grants.revoke_error = revoke_error

    with pytest.raises(RuntimeError, match="Database not available"):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.revoke_calls == 3
    assert access_grants.last_revoked_id is None
    critical = [r for r in caplog.records if r.levelname == "CRITICAL"]
    assert len(critical) == 1
    assert str(access_grants.last_grant_id) in critical[0].getMessage()


async def test_revoke_unused_grant_when_cancelled(monkeypatch: pytest.MonkeyPatch):
    """Test that the grant is revoked when the request is cancelled while storing,
    even if it is cancelled again while revoking.
    """
    storing, revoking, may_revoke = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def update(*args, **kwargs):
        storing.set()
        await asyncio.sleep(10)

    revoke = access_grants.revoke_download_access_grant

    async def revoke_later(grant_id: UUID4) -> None:
        revoking.set()
        await may_revoke.wait()
        await revoke(grant_id)

    monkeypatch.setattr(access_request_dao, "update", update)
    monkeypatch.setattr(access_grants, "revoke_download_access_grant", revoke_later)
    task = asyncio.create_task(
        repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )
    )
    # fail instead of hanging if the cancellation is not handled
    async with asyncio.timeout(5):
        await storing.wait()
        task.cancel()
        await revoking.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert access_grants.last_revoked_id is None
        may_revoke.set()
        await repository.wait_for_discarded_grants()
    assert access_grants.last_grant_id is not None
    assert access_grants.last_revoked_id == access_grants.last_grant_id


async def test_revoke_grant_when_another_change_was_stored(
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that the grant is revoked when the request has been allowed by another
    change, while storing this one failed.
    """
    request = ACCESS_REQUESTS[3]
    other_change = request.model_copy(
        update={
            "status": AccessRequestStatus.ALLOWED,
            "status_changed": now_utc_ms_prec() - timedelta(seconds=1),
        }
    )

    async def store_other_change(*args, **kwargs):
        access_request_dao._requests[request.id] = other_change
        raise RuntimeError("Database not available")

    monkeypatch.setattr(access_request_dao, "update", store_other_change)

    with pytest.raises(RuntimeError, match="Database not available"):
        await repository.update(
            request.id,
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant_id is not None
    assert access_grants.last_revoked_id == access_grants.last_grant_id


@pytest.mark.parametrize("hanging", [False, True], ids=["error", "hanging"])
async def test_revoke_grant_when_read_back_fails(
    hanging: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """Test that the grant is revoked when it is unknown whether the request
    has been stored.
    """
    access_request_dao.simulate_error = True
    get_by_id = access_request_dao.get_by_id
    reads = 0

    async def fail_to_read_back(id_: ID) -> AccessRequest:
        nonlocal reads
        reads += 1
        if reads > 1:
            if hanging:
                await asyncio.sleep(3600)
            raise RuntimeError("Database not available")
        return await get_by_id(id_)

    monkeypatch.setattr(access_request_dao, "get_by_id", fail_to_read_back)
    monkeypatch.setattr(repository, "_read_back_timeout", 0.01)

    with pytest.raises(RuntimeError, match="Database not available"):
        async with asyncio.timeout(5):
            await repository.update(
                REQUEST_IDS[3],
                patch_data=AccessRequestPatchData(
                    iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
                ),
                auth_context=auth_context_steward,
            )

    assert reads == 2
    assert access_grants.last_grant_id is not None
    assert access_grants.last_revoked_id == access_grants.last_grant_id
    assert any(
        message.startswith(f"Could not check whether access request {REQUEST_IDS[3]}")
        for message in caplog.messages
    )


@pytest.mark.parametrize("cancelled", [False, True], ids=["error", "cancelled"])
async def test_keep_grant_when_request_was_stored(
    cancelled: bool, monkeypatch: pytest.MonkeyPatch
):
    """Test that the grant is kept when the request has been stored as allowed,
    but publishing the change failed or was cancelled.
    """
    store = access_request_dao.update

    async def store_but_fail_to_publish(*args, **kwargs):
        await store(*args, **kwargs)
        if cancelled:
            raise asyncio.CancelledError
        raise RuntimeError("Cannot publish")

    monkeypatch.setattr(access_request_dao, "update", store_but_fail_to_publish)

    with pytest.raises(asyncio.CancelledError if cancelled else RuntimeError):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    stored = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert stored.status == AccessRequestStatus.ALLOWED
    assert access_grants.last_grant_id is not None
    assert access_grants.revoke_calls == 0


async def test_set_status_to_allowed_when_it_is_already_allowed():
    """Test setting the status of a request to the same state."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[0])
    assert request.status == AccessRequestStatus.ALLOWED

    with pytest.raises(
        repository.AccessRequestError, match="Access request has already been processed"
    ):
        await repository.update(
            REQUEST_IDS[0],
            patch_data=AccessRequestPatchData(
                iva_id=SOME_IVA_ID, status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert access_request_dao.last_upsert is None

    assert access_grants.last_grant == "nothing granted so far"


async def test_set_status_to_allowed_when_it_is_already_denied():
    """Test setting the status of a request to allowed that has already been denied."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[2])
    assert request.status == AccessRequestStatus.DENIED

    with pytest.raises(
        repository.AccessRequestError, match="Access request has already been processed"
    ):
        await repository.update(
            REQUEST_IDS[2],
            patch_data=AccessRequestPatchData(status=AccessRequestStatus.ALLOWED),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant == "nothing granted so far"


async def test_set_status_of_non_existing_request():
    """Test setting the status of a request that does not exist."""
    with pytest.raises(
        repository.AccessRequestNotFoundError, match="Access request not found"
    ):
        await repository.update(
            uuid4(),
            patch_data=AccessRequestPatchData(status=AccessRequestStatus.ALLOWED),
            auth_context=auth_context_steward,
        )

    assert access_request_dao.last_upsert is None
    assert access_grants.last_grant == "nothing granted so far"


async def test_set_status_when_not_a_data_steward():
    """Test setting the status of a request when not being a data steward."""
    with pytest.raises(
        repository.AccessRequestAuthorizationError, match="Not authorized"
    ):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(status=AccessRequestStatus.ALLOWED),
            auth_context=auth_context_doe,
        )

    assert access_request_dao.last_upsert is None
    assert access_grants.last_grant == "nothing granted so far"


async def test_set_access_date_when_request_is_already_allowed():
    """Test setting the access duration when request was already allowed."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[0])
    assert request.status == AccessRequestStatus.ALLOWED

    with pytest.raises(
        repository.AccessRequestError,
        match="Access request has already been processed",
    ):
        await repository.update(
            REQUEST_IDS[0],
            patch_data=AccessRequestPatchData(
                access_starts=IAT + timedelta(days=7),
                access_ends=IAT + timedelta(days=100),
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant == "nothing granted so far"


async def test_set_invalid_access_duration():
    """Test setting an invalid access duration."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert request.status == AccessRequestStatus.PENDING

    with pytest.raises(
        repository.AccessRequestInvalidDuration,
        match="Access end date must be later than access start date",
    ):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                access_starts=IAT + timedelta(days=30),
                access_ends=IAT + timedelta(days=29),
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant == "nothing granted so far"


async def test_set_invalid_access_start_date():
    """Test setting an invalid access start date."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert request.status == AccessRequestStatus.PENDING

    with pytest.raises(
        repository.AccessRequestInvalidDuration,
        match="Access end date must be later than access start date",
    ):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                access_starts=IAT + timedelta(days=500),
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant == "nothing granted so far"


async def test_set_invalid_access_end_date():
    """Test setting an invalid end date."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert request.status == AccessRequestStatus.PENDING

    with pytest.raises(
        repository.AccessRequestInvalidDuration,
        match="Access end date must be later than access start date",
    ):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                access_ends=utc_datetime(2020, 12, 31, 23, 59),
            ),
            auth_context=auth_context_steward,
        )

    assert access_grants.last_grant == "nothing granted so far"


async def expire_access_period(request_id: UUID4) -> AccessRequest:
    """Move the access period of the given request into the past."""
    request = await access_request_dao.get_by_id(request_id)
    past = now_utc_ms_prec() - timedelta(days=30)
    expired_request = request.model_copy(
        update={"access_starts": past, "access_ends": past + timedelta(days=7)}
    )
    await access_request_dao.update(expired_request)
    return expired_request


@pytest.mark.parametrize(
    "patch_data",
    [
        AccessRequestPatchData(status=AccessRequestStatus.DENIED),
        AccessRequestPatchData(iva_id=uuid4()),
        AccessRequestPatchData(ticket_id="GSI-1234"),
        AccessRequestPatchData(internal_note="Some internal note"),
        AccessRequestPatchData(note_to_requester="Some note to the requester"),
    ],
    ids=["deny", "iva", "ticket", "internal_note", "note_to_requester"],
)
async def test_change_request_whose_access_period_has_passed(
    patch_data: AccessRequestPatchData,
):
    """Test that a request whose access period has passed can still be changed."""
    expired_request = await expire_access_period(REQUEST_IDS[3])

    await repository.update(
        REQUEST_IDS[3], patch_data=patch_data, auth_context=auth_context_steward
    )

    changed_request = access_request_dao.last_upsert
    assert changed_request is not None
    patched = patch_data.model_dump(exclude_none=True)
    assert changed_request.model_dump(include=set(patched)) == patched
    assert changed_request.access_starts == expired_request.access_starts
    assert changed_request.access_ends == expired_request.access_ends


async def test_allow_request_whose_access_period_has_passed(
    caplog: pytest.LogCaptureFixture,
):
    """Test that a request cannot be allowed when its access period has passed."""
    await expire_access_period(REQUEST_IDS[3])
    message = "The access period has ended; set a new end date before allowing"

    with pytest.raises(repository.AccessRequestInvalidDuration, match=message):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=uuid4(), status=AccessRequestStatus.ALLOWED
            ),
            auth_context=auth_context_steward,
        )

    assert message in caplog.messages
    assert access_grants.last_grant == "nothing granted so far"


async def test_allow_request_with_past_end_date(caplog: pytest.LogCaptureFixture):
    """Test that allowing with a new end date in the past blames that date."""
    await expire_access_period(REQUEST_IDS[3])
    message = "Access end date must be later than access start date"

    with pytest.raises(repository.AccessRequestInvalidDuration, match=message):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                iva_id=uuid4(),
                status=AccessRequestStatus.ALLOWED,
                access_ends=now_utc_ms_prec() - timedelta(days=1),
            ),
            auth_context=auth_context_steward,
        )

    assert message in caplog.messages
    assert access_grants.last_grant == "nothing granted so far"


async def test_allow_request_whose_access_period_has_passed_with_new_end():
    """Test that a request whose period has passed can be allowed with a new end."""
    await expire_access_period(REQUEST_IDS[3])
    access_ends = now_utc_ms_prec() + timedelta(days=30)

    await repository.update(
        REQUEST_IDS[3],
        patch_data=AccessRequestPatchData(
            iva_id=SOME_IVA_ID,
            status=AccessRequestStatus.ALLOWED,
            access_ends=access_ends,
        ),
        auth_context=auth_context_steward,
    )

    changed_request = access_request_dao.last_upsert
    assert changed_request is not None
    assert changed_request.status == AccessRequestStatus.ALLOWED
    assert changed_request.access_ends == access_ends
    assert access_grants.last_grant.endswith(f" until {access_ends}")


async def test_set_past_access_start_date():
    """Test setting an invalid access start date."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert request.status == AccessRequestStatus.PENDING

    now = now_utc_ms_prec()

    await repository.update(
        REQUEST_IDS[3],
        patch_data=AccessRequestPatchData(
            access_starts=now - timedelta(days=30),
            access_ends=now + timedelta(days=180),
        ),
        auth_context=auth_context_steward,
    )

    request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert request.status == AccessRequestStatus.PENDING
    assert now <= request.access_starts <= now + timedelta(seconds=5)
    assert request.access_ends == now + timedelta(days=180)

    assert access_grants.last_grant == "nothing granted so far"


async def test_extend_access_end_too_much():
    """Test setting an invalid access end date."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert request.status == AccessRequestStatus.PENDING

    now = now_utc_ms_prec()

    with pytest.raises(
        repository.AccessRequestInvalidDuration,
        match="Access duration is too long",
    ):
        await repository.update(
            REQUEST_IDS[3],
            patch_data=AccessRequestPatchData(
                access_starts=now + timedelta(days=30),
                access_ends=now + timedelta(days=9999),
            ),
            auth_context=auth_context_steward,
        )


async def test_set_ticket_id_and_notes():
    """Test setting the ticket ID and notes of a request."""
    request = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert request.status == AccessRequestStatus.PENDING

    # set ticket ID and internal note

    await repository.update(
        REQUEST_IDS[3],
        patch_data=AccessRequestPatchData(
            ticket_id="ticket-id-4", internal_note="some internal note"
        ),
        auth_context=auth_context_steward,
    )

    changed_request = access_request_dao.last_upsert
    assert changed_request is not None
    changed_dict = changed_request.model_dump()
    assert changed_dict["ticket_id"] == "ticket-id-4"
    assert changed_dict["internal_note"] == "some internal note"
    assert changed_dict["note_to_requester"] is None

    # remove internal note and set note to requester

    await repository.update(
        REQUEST_IDS[3],
        patch_data=AccessRequestPatchData(
            internal_note="", note_to_requester="some note to requester"
        ),
        auth_context=auth_context_steward,
    )

    changed_request = access_request_dao.last_upsert
    assert changed_request is not None
    changed_dict = changed_request.model_dump()
    assert changed_dict["ticket_id"] == "ticket-id-4"
    assert changed_dict["internal_note"] is None
    assert changed_dict["note_to_requester"] == "some note to requester"

    # status should not have changed

    assert changed_dict["status"] == AccessRequestStatus.PENDING.value


async def test_can_register_a_dataset():
    """Test that a dataset can be registered."""
    with pytest.raises(ResourceNotFoundError):
        await dataset_dao.get_by_id("some-dataset-id")
    await repository.register_dataset(DATASET)
    assert await dataset_dao.get_by_id("some-dataset-id") is DATASET


async def test_can_get_an_existing_dataset():
    """Test that an existing dataset can be fetched."""
    with pytest.raises(ResourceNotFoundError):
        await dataset_dao.get_by_id("some-dataset-id")
    await dataset_dao.upsert(DATASET)
    assert await repository.get_dataset("some-dataset-id") is DATASET


async def test_raises_error_when_getting_non_existing_dataset():
    """Test that getting a non-existing dataset raises an error."""
    with pytest.raises(repository.DatasetNotFoundError):
        await repository.get_dataset("some-dataset-id")
    await dataset_dao.upsert(DATASET)
    with pytest.raises(repository.DatasetNotFoundError):
        await repository.get_dataset("another-dataset-id")


async def test_can_update_dataset():
    """Test that an existing dataset can be updated."""
    original_dataset = DATASET.model_copy()
    await repository.register_dataset(original_dataset)
    dataset = await dataset_dao.get_by_id("some-dataset-id")
    assert dataset.title == "Some dataset"
    changed_dataset = original_dataset.model_copy(update={"title": "New title"})
    await repository.register_dataset(changed_dataset)
    dataset = await dataset_dao.get_by_id("some-dataset-id")
    assert dataset.title == "New title"


async def test_can_delete_an_existing_dataset():
    """Test that an existing dataset can be deleted."""
    await dataset_dao.upsert(DATASET)
    await repository.delete_dataset(dataset_id="some-dataset-id")
    with pytest.raises(ResourceNotFoundError):
        await dataset_dao.get_by_id("some-dataset-id")


async def test_raises_an_error_when_deleting_a_non_existing_dataset():
    """Test that deleting a non-existing dataset raises an error."""
    with pytest.raises(repository.DatasetNotFoundError):
        await repository.delete_dataset("some-dataset-id")


async def test_updates_pending_request_when_updating_its_dataset():
    """Test that updating a dataset updates pending access requests for it."""
    request = ACCESS_REQUESTS[3]
    assert request.status == AccessRequestStatus.PENDING
    assert request.status_changed is None

    dataset = DATASET.model_copy(update={"id": request.dataset_id})
    await dataset_dao.upsert(dataset)

    assert request.dataset_title != dataset.title
    assert request.dataset_description != dataset.description
    assert request.dac_alias != dataset.dac_alias
    assert request.dac_email != dataset.dac_email

    await repository.register_dataset(dataset)

    request = await access_request_dao.get_by_id(request.id)
    assert request.dataset_title == dataset.title
    assert request.dataset_description == dataset.description
    assert request.dac_alias == dataset.dac_alias
    assert request.dac_email == dataset.dac_email


@pytest.mark.parametrize(
    "status", [AccessRequestStatus.ALLOWED, AccessRequestStatus.DENIED]
)
async def test_does_not_alter_processed_request_when_updating_its_dataset(
    status: AccessRequestStatus,
):
    """Test that updating a dataset does not update processed access requests for it."""
    for request in ACCESS_REQUESTS:
        if request.status == status:
            break
    else:
        pytest.fail(f"No {status} access request found")
    status_changed = request.status_changed
    assert status_changed is not None

    dataset = DATASET.model_copy(update={"id": request.dataset_id})
    await dataset_dao.upsert(dataset)

    dataset_title = request.dataset_title
    assert dataset_title != dataset.title
    dataset_description = request.dataset_description
    assert dataset_description != dataset.description
    dac_alias = request.dac_alias
    assert dac_alias != dataset.dac_alias
    dac_email = request.dac_email
    assert dac_email != dataset.dac_email

    await repository.register_dataset(dataset)

    request = await access_request_dao.get_by_id(request.id)
    assert request.status == status
    assert request.status_changed == status_changed
    assert request.dataset_title == dataset_title
    assert request.dataset_description == dataset_description
    assert request.dac_alias == dac_alias
    assert request.dac_email == dac_email


async def test_denies_pending_request_when_deleting_its_dataset():
    """Test that deleting a dataset denies pending access requests for it."""
    request = ACCESS_REQUESTS[3]
    assert request.status == AccessRequestStatus.PENDING
    assert request.status_changed is None

    dataset = DATASET.model_copy(update={"id": request.dataset_id})
    await dataset_dao.upsert(dataset)

    await repository.delete_dataset(dataset_id=dataset.id)
    request = await access_request_dao.get_by_id(request.id)
    assert request.status == AccessRequestStatus.DENIED
    assert request.status_changed is not None
    assert request.note_to_requester == "This dataset has been deleted"
    assert request.changed_by is None


@pytest.mark.parametrize(
    "status", [AccessRequestStatus.ALLOWED, AccessRequestStatus.DENIED]
)
async def test_keeps_processed_request_when_deleting_its_dataset(
    status: AccessRequestStatus,
):
    """Test that deleting a dataset does not change processed access requests for it."""
    for request in ACCESS_REQUESTS:
        if request.status == status:
            break
    else:
        pytest.fail(f"No {status} access request found")
    status_changed = request.status_changed
    assert status_changed is not None

    dataset = DATASET.model_copy(update={"id": request.dataset_id})
    await dataset_dao.upsert(dataset)
    await repository.delete_dataset(dataset_id=dataset.id)
    request = await access_request_dao.get_by_id(request.id)
    assert request.status == status
    assert request.status_changed == status_changed


@pytest.mark.parametrize("deleted", [False, True], ids=["updated", "deleted"])
async def test_keeps_concurrent_changes_when_changing_a_dataset(
    deleted: bool, monkeypatch: pytest.MonkeyPatch
):
    """Test that changing a dataset keeps changes made to a pending request
    while the change was processed.
    """
    request = ACCESS_REQUESTS[3]
    dataset = DATASET.model_copy(update={"id": request.dataset_id})
    await dataset_dao.upsert(dataset)
    access_ends = request.access_ends - timedelta(days=100)
    change_concurrently(monkeypatch, request.id, access_ends=access_ends)

    if deleted:
        await repository.delete_dataset(dataset_id=dataset.id)
    else:
        await repository.register_dataset(dataset)

    stored = await access_request_dao.get_by_id(request.id)
    assert stored.access_ends == access_ends
    if deleted:
        assert stored.status == AccessRequestStatus.DENIED
    else:
        assert stored.dataset_title == dataset.title


@pytest.mark.parametrize("deleted", [False, True], ids=["updated", "deleted"])
async def test_keeps_request_allowed_concurrently_when_changing_its_dataset(
    deleted: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """Test that changing a dataset keeps a request that has been allowed
    while the change was processed.
    """
    request = ACCESS_REQUESTS[3]
    dataset = DATASET.model_copy(update={"id": request.dataset_id})
    await dataset_dao.upsert(dataset)
    closed = close_concurrently(monkeypatch, request.id, AccessRequestStatus.ALLOWED)

    if deleted:
        await repository.delete_dataset(dataset_id=dataset.id)
    else:
        await repository.register_dataset(dataset)

    assert await access_request_dao.get_by_id(request.id) == closed
    assert any(
        message.startswith(f"A valid access request with ID {request.id}")
        for message in caplog.messages
    )


async def test_can_get_all_access_grants():
    """Test that all access grants can be retrieved."""
    # first register all datasets
    for ar in ACCESS_REQUESTS:
        await repository.register_dataset(
            Dataset(
                id=ar.dataset_id,
                title=ar.dataset_title,
                description=None,
                dac_alias=ar.dac_alias,
                dac_email=ar.dac_email,
            )
        )
    # then fetch all access grants as data steward
    grants = await repository.get_grants(auth_context=auth_context_steward)
    assert isinstance(grants, list)
    assert len(grants) == len(ACCESS_REQUESTS)
    assert all(isinstance(grant, AccessGrant) for grant in grants)

    # check that as a normal user we get only our own access grants
    grants = await repository.get_grants(auth_context=auth_context_doe)
    assert isinstance(grants, list)
    assert len(grants) < len(ACCESS_REQUESTS)
    assert all(isinstance(grant, AccessGrant) for grant in grants)
    assert all(str(grant.user_id) == auth_context_doe.id for grant in grants)
    # it also works when specifying the own user ID
    assert grants == await repository.get_grants(
        user_id=UUID(auth_context_doe.id), auth_context=auth_context_doe
    )


async def test_can_get_filtered_access_grants():
    """Test that access grants can be filtered."""
    # first register the dataset
    ar = ACCESS_REQUESTS[0]
    await repository.register_dataset(
        Dataset(
            id=ar.dataset_id,
            title=ar.dataset_title,
            description=None,
            dac_alias=ar.dac_alias,
            dac_email=ar.dac_email,
        )
    )
    # then fetch only the first access grant using filter parameters
    grants = await repository.get_grants(
        user_id=ar.user_id,
        iva_id=SOME_IVA_ID,
        dataset_id=ar.dataset_id,
        valid=True,
        auth_context=auth_context_steward,
    )
    assert isinstance(grants, list)
    assert len(grants) == 1
    grant = grants[0]
    # test that the returned info is correct and complete
    assert grant == AccessGrant(
        id=GRANT_IDS[0],
        user_id=ar.user_id,
        user_title="Dr.",
        user_name="John Doe",
        user_email=ar.email,
        dataset_id=ar.dataset_id,
        iva_id=SOME_IVA_ID,
        created=ar.request_created,
        valid_from=ar.access_starts,
        valid_until=ar.access_ends,
        dataset_title=ar.dataset_title,
        dac_alias=ar.dac_alias,
        dac_email=ar.dac_email,
    )


async def test_get_access_grants_with_missing_dataset():
    """Test that getting grants raises the proper error if a dataset is missing."""
    # fetch the first access grant without registering the dataset
    ar = ACCESS_REQUESTS[0]
    with pytest.raises(repository.DatasetNotFoundError):
        await repository.get_grants(
            user_id=ar.user_id,
            iva_id=SOME_IVA_ID,
            dataset_id=ar.dataset_id,
            valid=True,
            auth_context=auth_context_steward,
        )


async def test_get_access_grants_without_authorization():
    """Test that getting an access grant of another user needs proper authorization."""
    with pytest.raises(repository.AccessRequestAuthorizationError):
        await repository.get_grants(user_id=uuid4(), auth_context=auth_context_doe)


async def test_revoke_an_existing_access_grant():
    """Test that an existing access grant can be revoked."""
    await repository.revoke_grant(GRANT_IDS[0], auth_context=auth_context_steward)


async def test_revoke_an_access_grant_without_authorization():
    """Test that revoking an access grant needs proper authorization."""
    with pytest.raises(repository.AccessRequestAuthorizationError):
        await repository.revoke_grant(GRANT_IDS[0], auth_context=auth_context_doe)


SMS_DATA = VerificationSmsData(
    phone="+49 1512 3456789",
    text="Please send the code AB23CD to the GHGA helpdesk.",
    code="AB23CD",
)


async def test_send_verification_sms():
    """Test that a data steward can send a verification SMS and it is recorded."""
    ar = ACCESS_REQUESTS[3]
    assert ar.status == AccessRequestStatus.PENDING
    assert not ar.internal_note
    note = await repository.send_verification_sms(
        ar.id, sms_data=SMS_DATA, auth_context=auth_context_steward
    )
    assert sms_notifier.sent == [("+4915123456789", SMS_DATA.text, str(ar.id))]
    updated = access_request_dao.last_upsert
    assert updated is not None
    assert updated.id == ar.id
    today = now_utc_ms_prec().date().isoformat()
    assert note == updated.internal_note
    assert note == f"{today}: Verification code AB23CD sent to +49…6789 by Rod Steward."
    assert updated.status == AccessRequestStatus.PENDING


async def test_send_verification_sms_is_recorded_before_sending(monkeypatch):
    """Test that the SMS is recorded in the note even when sending it fails."""

    async def fail(**kwargs):
        raise RuntimeError("Cannot publish")

    monkeypatch.setattr(sms_notifier, "send_sms", fail)
    ar = ACCESS_REQUESTS[3]
    with pytest.raises(RuntimeError, match="Cannot publish"):
        await repository.send_verification_sms(
            ar.id, sms_data=SMS_DATA, auth_context=auth_context_steward
        )
    updated = access_request_dao.last_upsert
    assert updated is not None
    assert updated.id == ar.id
    assert updated.internal_note
    assert updated.internal_note.endswith("AB23CD sent to +49…6789 by Rod Steward.")


async def test_send_verification_sms_appends_to_note():
    """Test that the record of a sent SMS is appended to an existing note."""
    ar = ACCESS_REQUESTS[3]
    await access_request_dao.update(ar.model_copy(update={"internal_note": "Hello"}))
    await repository.send_verification_sms(
        ar.id, sms_data=SMS_DATA, auth_context=auth_context_steward
    )
    updated = access_request_dao.last_upsert
    assert updated is not None
    note = updated.internal_note
    assert note
    assert note.startswith("Hello\n")
    assert note.endswith(": Verification code AB23CD sent to +49…6789 by Rod Steward.")


async def test_send_verification_sms_without_authorization():
    """Test that only data stewards can send a verification SMS."""
    with pytest.raises(repository.AccessRequestAuthorizationError):
        await repository.send_verification_sms(
            ACCESS_REQUESTS[3].id, sms_data=SMS_DATA, auth_context=auth_context_doe
        )
    assert not sms_notifier.sent
    assert access_request_dao.last_upsert is None


async def test_send_verification_sms_for_processed_request():
    """Test that no verification SMS can be sent for a processed request."""
    ar = ACCESS_REQUESTS[0]
    assert ar.status == AccessRequestStatus.ALLOWED
    with pytest.raises(repository.AccessRequestClosed):
        await repository.send_verification_sms(
            ar.id, sms_data=SMS_DATA, auth_context=auth_context_steward
        )
    assert not sms_notifier.sent


async def test_send_verification_sms_for_request_closed_concurrently(
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that no SMS is sent for a request that has been denied meanwhile."""
    closed = close_concurrently(monkeypatch, REQUEST_IDS[3], AccessRequestStatus.DENIED)

    with pytest.raises(repository.AccessRequestClosed):
        await repository.send_verification_sms(
            REQUEST_IDS[3], sms_data=SMS_DATA, auth_context=auth_context_steward
        )

    assert not sms_notifier.sent
    assert await access_request_dao.get_by_id(REQUEST_IDS[3]) == closed


async def test_send_verification_sms_keeps_concurrent_note(
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that the record of an SMS is appended to a note changed meanwhile."""
    change_concurrently(monkeypatch, REQUEST_IDS[3], internal_note="Hello")

    note = await repository.send_verification_sms(
        REQUEST_IDS[3], sms_data=SMS_DATA, auth_context=auth_context_steward
    )

    assert note.startswith("Hello\n")
    assert note.endswith("AB23CD sent to +49…6789 by Rod Steward.")
    stored = await access_request_dao.get_by_id(REQUEST_IDS[3])
    assert stored.internal_note == note
    assert len(sms_notifier.sent) == 1


async def test_send_verification_sms_for_non_existing_request():
    """Test that sending a verification SMS for an unknown request fails."""
    with pytest.raises(repository.AccessRequestNotFoundError):
        await repository.send_verification_sms(
            uuid4(), sms_data=SMS_DATA, auth_context=auth_context_steward
        )
    assert not sms_notifier.sent


@pytest.mark.parametrize("phone", ["01512 3456789", "+49 6221 42 4242"])
async def test_verification_sms_with_invalid_phone(phone: str):
    """Test that the phone number is validated."""
    with pytest.raises(ValueError, match="Invalid phone number"):
        VerificationSmsData(phone=phone, text="Code AB23CD", code="AB23CD")


async def test_verification_sms_with_code_missing_in_text():
    """Test that a code that is not contained in the text is rejected."""
    with pytest.raises(ValueError, match="must contain the verification code"):
        VerificationSmsData(phone="+49 1512 3456789", text="Some text", code="AB23CD")


async def test_verification_sms_without_code():
    """Test that an SMS without a verification code is rejected."""
    with pytest.raises(ValueError, match="code"):
        VerificationSmsData(phone="+49 1512 3456789", text="Some text")  # type: ignore[call-arg]
