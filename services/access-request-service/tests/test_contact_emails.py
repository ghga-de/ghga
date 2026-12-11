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

"""Test the registry of verified contact e-mail addresses"""

import asyncio
from contextlib import suppress
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

import pytest

from ars.core import contact_emails
from ars.core.contact_emails import ContactEmailConfig
from ars.core.models import SentContactEmailCode
from ghga_service_commons.auth.ghga import AuthContext
from hexkit.protocols.dao import PreconditionFailedError
from hexkit.utils import now_utc_ms_prec

from .test_repository import (
    ID_OF_JANE_ROE,
    ID_OF_JOHN_DOE,
    ContactEmailRegistryWithMocks,
    new_contact_email_registry,
    verified_contact_email,
)

pytestmark = pytest.mark.asyncio()


CONFIG = ContactEmailConfig(
    contact_email_code_valid_minutes=30,
    contact_email_code_max_attempts=3,
    contact_email_codes_per_day=4,
    contact_email_valid_days=100,
    contact_email_keep_expired_days=10,
)

LOGIN_EMAIL = "john@home.org"
CONTACT_EMAIL = "john.doe@institute.org"


def auth_context_for(user_id: UUID, email: str = LOGIN_EMAIL) -> AuthContext:
    """Get an auth context for the given user."""
    now = now_utc_ms_prec()
    return AuthContext(
        id=str(user_id),
        name="John Doe",
        email=email,
        iat=now,
        exp=now + timedelta(hours=1),
    )


JOHN = auth_context_for(ID_OF_JOHN_DOE)
JANE = auth_context_for(ID_OF_JANE_ROE, "jane@home.org")


@pytest.fixture(name="mocks")
def mocks_fixture() -> ContactEmailRegistryWithMocks:
    """Get a fresh registry with in-memory DAOs and a dummy notifier."""
    return new_contact_email_registry(CONFIG)


async def send_code(
    mocks: ContactEmailRegistryWithMocks,
    email: str = CONTACT_EMAIL,
    auth_context: AuthContext = JOHN,
) -> str:
    """Send a code and return it as the notifier got it."""
    sent_before = len(mocks.code_notifier.sent)
    await mocks.registry.send_code(email, auth_context=auth_context)
    assert len(mocks.code_notifier.sent) == sent_before + 1
    return mocks.code_notifier.sent[-1][2]


async def test_send_code(mocks: ContactEmailRegistryWithMocks):
    """A code goes to the lowercased address, and only its hash is stored."""
    before = now_utc_ms_prec()
    await mocks.registry.send_code(" John.Doe@Institute.ORG ", auth_context=JOHN)

    assert len(mocks.code_notifier.sent) == 1
    user_id, email, code = mocks.code_notifier.sent[0]
    assert user_id == ID_OF_JOHN_DOE
    assert email == CONTACT_EMAIL
    assert len(code) == 6

    pending = mocks.pending_code_dao.latest
    assert pending.user_id == ID_OF_JOHN_DOE
    assert pending.email == CONTACT_EMAIL
    assert pending.attempts == 0
    assert code not in pending.code_hash
    validity = pending.expires - before
    assert timedelta(minutes=30) <= validity < timedelta(minutes=30, seconds=5)

    sent = mocks.sent_code_dao.latest
    assert sent.user_id == ID_OF_JOHN_DOE
    assert "email" not in sent.model_dump()


@pytest.mark.parametrize("email", [LOGIN_EMAIL, "JOHN@Home.org"])
async def test_send_no_code_to_the_ls_login_email(
    mocks: ContactEmailRegistryWithMocks, email: str
):
    """The LS Login e-mail needs no code, in any letter case."""
    with pytest.raises(mocks.registry.ContactEmailNeedsNoCodeError):
        await mocks.registry.send_code(email, auth_context=JOHN)
    assert mocks.code_notifier.sent == []
    assert not mocks.sent_code_dao.resources


async def test_send_code_only_when_the_verification_expired(
    mocks: ContactEmailRegistryWithMocks,
):
    """A verified address needs no code until its verification has expired."""
    now = now_utc_ms_prec()
    await mocks.verified_email_dao.insert(
        verified_contact_email(ID_OF_JOHN_DOE, CONTACT_EMAIL, now - timedelta(days=99))
    )
    with pytest.raises(mocks.registry.ContactEmailNeedsNoCodeError):
        await mocks.registry.send_code(CONTACT_EMAIL.upper(), auth_context=JOHN)

    await mocks.verified_email_dao.upsert(
        verified_contact_email(ID_OF_JOHN_DOE, CONTACT_EMAIL, now - timedelta(days=100))
    )
    await send_code(mocks)


async def test_address_verified_by_somebody_else_needs_a_code(
    mocks: ContactEmailRegistryWithMocks,
):
    """A verification counts only for the user who made it."""
    await mocks.verified_email_dao.insert(
        verified_contact_email(ID_OF_JANE_ROE, CONTACT_EMAIL, now_utc_ms_prec())
    )
    await send_code(mocks)


async def test_new_code_replaces_the_old_one_for_the_same_address(
    mocks: ContactEmailRegistryWithMocks,
):
    """A new code voids the old one sent to the same address, but not the codes
    sent to other addresses.
    """
    other_email = "john@other-institute.org"
    first_code = await send_code(mocks)
    other_code = await send_code(mocks, other_email)
    second_code = await send_code(mocks)
    assert len(mocks.pending_code_dao.resources) == 2

    if first_code != second_code:
        with pytest.raises(mocks.registry.ContactEmailWrongCodeError):
            await mocks.registry.confirm_code(
                CONTACT_EMAIL, first_code, auth_context=JOHN
            )
    await mocks.registry.confirm_code(CONTACT_EMAIL, second_code, auth_context=JOHN)
    await mocks.registry.confirm_code(other_email, other_code, auth_context=JOHN)
    assert not mocks.pending_code_dao.resources


@pytest.mark.parametrize("same_millisecond", [False, True])
async def test_send_too_many_codes(
    mocks: ContactEmailRegistryWithMocks,
    same_millisecond: bool,
    monkeypatch: pytest.MonkeyPatch,
):
    """Only the configured number of codes per user can be sent in 24 hours,
    across all addresses, and refused requests do not count.

    This holds even for requests made in the same millisecond.
    """
    if same_millisecond:
        now = now_utc_ms_prec()
        monkeypatch.setattr(contact_emails, "now_utc_ms_prec", lambda: now)
    for n in range(4):
        await send_code(mocks, f"address{n}@example.org")
    for _ in range(2):
        with pytest.raises(mocks.registry.ContactEmailTooManyCodesError):
            await mocks.registry.send_code("one-more@example.org", auth_context=JOHN)
    assert len(mocks.code_notifier.sent) == 4
    assert len(mocks.sent_code_dao.resources) == 4
    assert len(mocks.pending_code_dao.resources) == 4

    # other users are not affected
    await send_code(mocks, auth_context=JANE)


async def test_codes_that_could_not_be_sent_do_not_count(
    mocks: ContactEmailRegistryWithMocks,
):
    """Failed sends leave the limit as it was, and the earlier code is replaced."""
    first_code = await send_code(mocks)

    class SendError(RuntimeError):
        """The event could not be published."""

    async def failing_send_code(**kwargs: Any) -> None:
        raise SendError()

    working_send_code = mocks.code_notifier.send_code
    mocks.code_notifier.send_code = failing_send_code
    for _ in range(CONFIG.contact_email_codes_per_day + 1):
        with pytest.raises(SendError):
            await mocks.registry.send_code(CONTACT_EMAIL, auth_context=JOHN)
    assert len(mocks.sent_code_dao.resources) == 1

    # nobody knows the code that was not sent, so the earlier one is void
    with pytest.raises(mocks.registry.ContactEmailWrongCodeError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, first_code, auth_context=JOHN)

    mocks.code_notifier.send_code = working_send_code
    code = await send_code(mocks)
    await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)


async def test_send_codes_after_24_hours(mocks: ContactEmailRegistryWithMocks):
    """Codes sent more than 24 hours ago do not count, even if not purged yet."""
    long_ago = now_utc_ms_prec() - timedelta(hours=24, seconds=1)
    for _ in range(4):
        await mocks.sent_code_dao.insert(
            SentContactEmailCode(user_id=ID_OF_JOHN_DOE, sent=long_ago)
        )
    await send_code(mocks)


async def test_concurrent_sends_count(mocks: ContactEmailRegistryWithMocks):
    """Records of concurrent requests count, even if made later, so that the limit
    holds; refused requests remove their record.
    """
    later = now_utc_ms_prec() + timedelta(seconds=1)
    for _ in range(4):
        await mocks.sent_code_dao.insert(
            SentContactEmailCode(user_id=ID_OF_JOHN_DOE, sent=later)
        )
    with pytest.raises(mocks.registry.ContactEmailTooManyCodesError):
        await mocks.registry.send_code(CONTACT_EMAIL, auth_context=JOHN)
    assert len(mocks.sent_code_dao.resources) == 4
    assert mocks.code_notifier.sent == []


async def test_sends_whose_records_land_in_reverse_order(
    mocks: ContactEmailRegistryWithMocks,
):
    """The limit holds when a request writes its record only after later requests
    have counted theirs.
    """
    dao = mocks.sent_code_dao
    original_insert = dao.insert
    nested = 0

    async def delayed_insert(dto: Any) -> None:
        """Let a later request run before the record of this one is written."""
        nonlocal nested
        if nested < 9:
            nested += 1
            with suppress(mocks.registry.ContactEmailTooManyCodesError):
                await mocks.registry.send_code(
                    f"address{nested}@example.org", auth_context=JOHN
                )
        await original_insert(dto)

    dao.insert = delayed_insert
    with suppress(mocks.registry.ContactEmailTooManyCodesError):
        await mocks.registry.send_code("address0@example.org", auth_context=JOHN)
    assert len(mocks.code_notifier.sent) <= 4


async def test_confirm_code(mocks: ContactEmailRegistryWithMocks):
    """A correct code verifies the address, in any letter case and with blanks."""
    code = await send_code(mocks)
    before = now_utc_ms_prec()
    verified = await mocks.registry.confirm_code(
        "John.Doe@institute.org", f" {code.lower()}\n", auth_context=JOHN
    )

    assert verified.email == CONTACT_EMAIL
    assert before <= verified.verified_at <= now_utc_ms_prec()
    assert verified.valid_until == verified.verified_at + timedelta(days=100)
    assert not mocks.pending_code_dao.resources
    stored = mocks.verified_email_dao.latest
    assert stored.user_id == ID_OF_JOHN_DOE
    assert stored.email == CONTACT_EMAIL
    assert stored.verified_at == verified.verified_at
    assert stored.purge_at == verified.valid_until + timedelta(days=10)

    # the code is used up, but sending it again, as by a double click, succeeds
    again = await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)
    assert again == verified
    assert mocks.verified_email_dao.latest == stored


async def test_confirm_no_code_after_the_verification_expired(
    mocks: ContactEmailRegistryWithMocks,
):
    """Without a code, only an address whose verification is valid succeeds."""
    now = now_utc_ms_prec()
    await mocks.verified_email_dao.insert(
        verified_contact_email(ID_OF_JOHN_DOE, CONTACT_EMAIL, now - timedelta(days=99))
    )
    verified = await mocks.registry.confirm_code(
        CONTACT_EMAIL, "AB23CD", auth_context=JOHN
    )
    assert verified.verified_at == now - timedelta(days=99)

    await mocks.verified_email_dao.upsert(
        verified_contact_email(ID_OF_JOHN_DOE, CONTACT_EMAIL, now - timedelta(days=100))
    )
    with pytest.raises(mocks.registry.ContactEmailNoCodeError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, "AB23CD", auth_context=JOHN)


async def test_confirm_code_again_after_expiry(mocks: ContactEmailRegistryWithMocks):
    """Verifying an expired address again gives the same record a new date."""
    long_ago = now_utc_ms_prec() - timedelta(days=200)
    await mocks.verified_email_dao.insert(
        verified_contact_email(ID_OF_JOHN_DOE, CONTACT_EMAIL, long_ago)
    )
    code = await send_code(mocks)
    verified = await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)

    assert len(mocks.verified_email_dao.resources) == 1
    assert mocks.verified_email_dao.latest.verified_at == verified.verified_at
    assert verified.verified_at > long_ago


async def test_confirm_without_code(mocks: ContactEmailRegistryWithMocks):
    """An address to which no code was sent cannot be verified."""
    with pytest.raises(mocks.registry.ContactEmailNoCodeError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, "AB23CD", auth_context=JOHN)
    assert not mocks.verified_email_dao.resources


async def test_confirm_the_code_of_somebody_else(
    mocks: ContactEmailRegistryWithMocks,
):
    """A code sent to the same address for another user does not count."""
    code = await send_code(mocks, auth_context=JANE)
    with pytest.raises(mocks.registry.ContactEmailNoCodeError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)
    assert not mocks.verified_email_dao.resources


async def test_confirm_an_expired_code(mocks: ContactEmailRegistryWithMocks):
    """An expired code is refused, even if the database has not purged it yet."""
    code = await send_code(mocks)
    pending = mocks.pending_code_dao.latest
    await mocks.pending_code_dao.update(
        pending.model_copy(update={"expires": now_utc_ms_prec()})
    )
    with pytest.raises(mocks.registry.ContactEmailNoCodeError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)
    assert not mocks.verified_email_dao.resources
    # the database purges the code; no new code may be deleted with it
    assert mocks.pending_code_dao.latest.attempts == 0


def wrong(code: str) -> str:
    """Get a valid code that differs from the given one."""
    return "AB23CD" if code != "AB23CD" else "AB23CE"


async def test_confirm_wrong_codes(mocks: ContactEmailRegistryWithMocks):
    """Wrong codes are counted, and the last allowed attempt voids the code."""
    code = await send_code(mocks)
    for attempts in (1, 2):
        with pytest.raises(mocks.registry.ContactEmailWrongCodeError):
            await mocks.registry.confirm_code(
                CONTACT_EMAIL, wrong(code), auth_context=JOHN
            )
        assert mocks.pending_code_dao.latest.attempts == attempts
    with pytest.raises(mocks.registry.ContactEmailTooManyAttemptsError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, wrong(code), auth_context=JOHN)
    assert mocks.pending_code_dao.latest.attempts == 3

    with pytest.raises(mocks.registry.ContactEmailNoCodeError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)
    assert not mocks.verified_email_dao.resources
    assert mocks.pending_code_dao.latest.attempts == 3

    # a new code replaces the voided one
    code = await send_code(mocks)
    await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)


async def test_right_code_on_the_last_attempt(mocks: ContactEmailRegistryWithMocks):
    """The last allowed attempt can still verify the address."""
    code = await send_code(mocks)
    for _ in range(2):
        with pytest.raises(mocks.registry.ContactEmailWrongCodeError):
            await mocks.registry.confirm_code(
                CONTACT_EMAIL, wrong(code), auth_context=JOHN
            )
    await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)
    assert not mocks.pending_code_dao.resources


async def test_concurrent_attempt_counts(mocks: ContactEmailRegistryWithMocks):
    """An attempt that loses a race against another one is counted again,
    so that concurrent attempts cannot exceed the limit.
    """
    code = await send_code(mocks)
    for _ in range(2):
        with pytest.raises(mocks.registry.ContactEmailWrongCodeError):
            await mocks.registry.confirm_code(
                CONTACT_EMAIL, wrong(code), auth_context=JOHN
            )

    dao = mocks.pending_code_dao
    original_update = dao.update
    preconditions_failed = 0

    async def update_after_concurrent_attempt(dto: Any, **kwargs: Any) -> None:
        """Count another attempt just before this one is written, once."""
        nonlocal preconditions_failed
        dao.update = original_update
        stored = dao.latest
        await original_update(
            stored.model_copy(update={"attempts": stored.attempts + 1})
        )
        try:
            await original_update(dto, **kwargs)
        except PreconditionFailedError:
            preconditions_failed += 1
            raise

    dao.update = update_after_concurrent_attempt
    # the right code, but the retried attempt is the fourth
    with pytest.raises(mocks.registry.ContactEmailNoCodeError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)
    assert preconditions_failed == 1
    assert dao.latest.attempts == 3
    assert not mocks.verified_email_dao.resources


async def test_parallel_guesses_check_no_more_codes_than_allowed(
    mocks: ContactEmailRegistryWithMocks, monkeypatch: pytest.MonkeyPatch
):
    """Of many parallel guesses, only as many as allowed are checked."""
    code = await send_code(mocks)
    dao = mocks.pending_code_dao
    original_get = dao.get_by_id
    original_validate = contact_emails.validate_code
    checked: list[str] = []

    def counting_validate(guess: str, code_hash: str) -> bool:
        """Count the codes that are checked."""
        checked.append(guess)
        return original_validate(guess, code_hash)

    monkeypatch.setattr(contact_emails, "validate_code", counting_validate)

    async def slow_get(id_: Any) -> Any:
        """Read the code, then let the other requests read it too."""
        result = await original_get(id_)
        await asyncio.sleep(0.01)
        return result

    dao.get_by_id = slow_get
    guesses = [f"AB23C{c}" for c in "DEFGHJKLMN" if f"AB23C{c}" != code][:8]
    # guesses after the right code succeed without a check, as the address
    # is verified then
    await asyncio.gather(
        *(
            mocks.registry.confirm_code(CONTACT_EMAIL, guess, auth_context=JOHN)
            for guess in [*guesses, code]
        ),
        return_exceptions=True,
    )
    assert len(checked) <= 3
    assert not dao.resources or dao.latest.attempts == 3


async def test_attempt_racing_a_new_code(mocks: ContactEmailRegistryWithMocks):
    """An attempt that races a new code does not bring back the old one."""
    old_code = await send_code(mocks)
    dao = mocks.pending_code_dao
    original_update = dao.update

    async def update_after_resend(dto: Any, **kwargs: Any) -> None:
        """Send a new code between the read and the write of the attempt."""
        dao.update = original_update
        await mocks.registry.send_code(CONTACT_EMAIL, auth_context=JOHN)
        await original_update(dto, **kwargs)

    dao.update = update_after_resend
    with pytest.raises(mocks.registry.ContactEmailWrongCodeError):
        await mocks.registry.confirm_code(
            CONTACT_EMAIL, wrong(old_code), auth_context=JOHN
        )
    new_code = mocks.code_notifier.sent[-1][2]
    # the attempt was counted on the new code
    assert dao.latest.attempts == 1
    await mocks.registry.confirm_code(CONTACT_EMAIL, new_code, auth_context=JOHN)


async def test_get_addresses(mocks: ContactEmailRegistryWithMocks):
    """The user's own addresses are listed, the expired ones included,
    the most recently verified first.
    """
    now = now_utc_ms_prec()
    dates = {
        "old@example.org": now - timedelta(days=300),
        "new@example.org": now - timedelta(days=1),
        "mid@example.org": now - timedelta(days=50),
    }
    for email, verified_at in dates.items():
        await mocks.verified_email_dao.insert(
            verified_contact_email(ID_OF_JOHN_DOE, email, verified_at)
        )
    await mocks.verified_email_dao.insert(
        verified_contact_email(ID_OF_JANE_ROE, "jane@example.org", now)
    )

    addresses = await mocks.registry.get_addresses(auth_context=JOHN)

    assert [address.email for address in addresses] == [
        "new@example.org",
        "mid@example.org",
        "old@example.org",
    ]
    for address in addresses:
        assert address.id == uuid5(ID_OF_JOHN_DOE, address.email)
        assert address.verified_at == dates[address.email]
        assert address.valid_until == address.verified_at + timedelta(days=100)


async def test_get_verification_date(mocks: ContactEmailRegistryWithMocks):
    """The date counts while the verification has not expired."""
    registry = mocks.registry
    assert (
        await registry.get_verification_date("JOHN@home.org", auth_context=JOHN) is None
    )

    with pytest.raises(registry.ContactEmailNotVerifiedError):
        await registry.get_verification_date(CONTACT_EMAIL, auth_context=JOHN)

    verified_at = now_utc_ms_prec() - timedelta(days=99, hours=23)
    await mocks.verified_email_dao.insert(
        verified_contact_email(ID_OF_JOHN_DOE, CONTACT_EMAIL, verified_at)
    )
    assert (
        await registry.get_verification_date(CONTACT_EMAIL.upper(), auth_context=JOHN)
        == verified_at
    )
    with pytest.raises(registry.ContactEmailNotVerifiedError):
        await registry.get_verification_date(CONTACT_EMAIL, auth_context=JANE)

    await mocks.verified_email_dao.upsert(
        verified_contact_email(
            ID_OF_JOHN_DOE, CONTACT_EMAIL, verified_at - timedelta(hours=1)
        )
    )
    with pytest.raises(registry.ContactEmailNotVerifiedError):
        await registry.get_verification_date(CONTACT_EMAIL, auth_context=JOHN)


@pytest.mark.parametrize("user_id", ["", "not-a-uuid"])
async def test_needs_a_user_id(mocks: ContactEmailRegistryWithMocks, user_id: str):
    """Every operation needs a valid user ID in the auth context."""
    auth_context = JOHN.model_copy(update={"id": user_id})
    registry = mocks.registry
    with pytest.raises(registry.ContactEmailAuthorizationError):
        await registry.send_code(CONTACT_EMAIL, auth_context=auth_context)
    with pytest.raises(registry.ContactEmailAuthorizationError):
        await registry.confirm_code(CONTACT_EMAIL, "AB23CD", auth_context=auth_context)
    with pytest.raises(registry.ContactEmailAuthorizationError):
        await registry.get_addresses(auth_context=auth_context)
    with pytest.raises(registry.ContactEmailAuthorizationError):
        await registry.get_verification_date(CONTACT_EMAIL, auth_context=auth_context)


async def test_logs_neither_addresses_nor_codes(
    mocks: ContactEmailRegistryWithMocks, caplog: pytest.LogCaptureFixture
):
    """The logs hold neither the address nor the code, but the user ID."""
    caplog.set_level("DEBUG")
    code = await send_code(mocks)
    with pytest.raises(mocks.registry.ContactEmailWrongCodeError):
        await mocks.registry.confirm_code(CONTACT_EMAIL, wrong(code), auth_context=JOHN)
    await mocks.registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)
    with pytest.raises(mocks.registry.ContactEmailNoCodeError):
        await mocks.registry.confirm_code("other@example.org", code, auth_context=JOHN)
    with pytest.raises(mocks.registry.ContactEmailNotVerifiedError):
        await mocks.registry.get_verification_date(
            "other@example.org", auth_context=JOHN
        )
    await mocks.registry.remove_address(
        uuid5(ID_OF_JOHN_DOE, CONTACT_EMAIL), auth_context=JOHN
    )

    assert len(caplog.records) >= 6
    logged = " ".join(
        f"{record.getMessage()} {vars(record)}" for record in caplog.records
    )
    assert str(ID_OF_JOHN_DOE) in logged
    for secret in (CONTACT_EMAIL, "other@example.org", code, wrong(code)):
        assert secret not in logged


async def test_unknown_user_has_no_addresses(mocks: ContactEmailRegistryWithMocks):
    """A user who never verified an address gets an empty list."""
    assert (
        await mocks.registry.get_addresses(auth_context=auth_context_for(uuid4())) == []
    )


async def verify(
    mocks: ContactEmailRegistryWithMocks, email: str = CONTACT_EMAIL
) -> UUID:
    """Verify an address of John with a code and return its ID."""
    code = await send_code(mocks, email)
    verified = await mocks.registry.confirm_code(email, code, auth_context=JOHN)
    return verified.id


async def test_remove_address(mocks: ContactEmailRegistryWithMocks):
    """A removed address is no longer listed, nor verified, and needs a new code."""
    registry = mocks.registry
    contact_email_id = await verify(mocks)
    other_id = await verify(mocks, "other@example.org")

    await registry.remove_address(contact_email_id, auth_context=JOHN)

    addresses = await registry.get_addresses(auth_context=JOHN)
    assert [address.id for address in addresses] == [other_id]
    with pytest.raises(registry.ContactEmailNotVerifiedError):
        await registry.get_verification_date(CONTACT_EMAIL, auth_context=JOHN)

    # removing it again finds nothing
    with pytest.raises(registry.ContactEmailNotFoundError):
        await registry.remove_address(contact_email_id, auth_context=JOHN)
    await send_code(mocks)


async def test_remove_address_with_its_pending_code(
    mocks: ContactEmailRegistryWithMocks,
):
    """Removing an address voids a code sent to it after its verification expired."""
    registry = mocks.registry
    await mocks.verified_email_dao.insert(
        verified_contact_email(
            ID_OF_JOHN_DOE, CONTACT_EMAIL, now_utc_ms_prec() - timedelta(days=200)
        )
    )
    code = await send_code(mocks)
    contact_email_id = uuid5(ID_OF_JOHN_DOE, CONTACT_EMAIL)

    await registry.remove_address(contact_email_id, auth_context=JOHN)

    assert await registry.get_addresses(auth_context=JOHN) == []
    with pytest.raises(registry.ContactEmailNoCodeError):
        await registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)


async def test_remove_an_address_removed_concurrently(
    mocks: ContactEmailRegistryWithMocks, monkeypatch: pytest.MonkeyPatch
):
    """An address that a concurrent request removes after it was found counts
    as removed, so that both requests succeed.
    """
    registry = mocks.registry
    contact_email_id = await verify(mocks)
    dao = mocks.verified_email_dao
    delete = dao.delete

    async def delete_twice(id_: Any) -> None:
        await delete(id_)  # the concurrent request
        await delete(id_)

    monkeypatch.setattr(dao, "delete", delete_twice)

    await registry.remove_address(contact_email_id, auth_context=JOHN)

    assert await registry.get_addresses(auth_context=JOHN) == []


async def test_remove_a_pending_code_alone(mocks: ContactEmailRegistryWithMocks):
    """An address that only has a pending code can be removed too."""
    registry = mocks.registry
    code = await send_code(mocks)

    await registry.remove_address(
        uuid5(ID_OF_JOHN_DOE, CONTACT_EMAIL), auth_context=JOHN
    )

    with pytest.raises(registry.ContactEmailNoCodeError):
        await registry.confirm_code(CONTACT_EMAIL, code, auth_context=JOHN)


async def test_remove_the_address_of_somebody_else(
    mocks: ContactEmailRegistryWithMocks,
):
    """Another user's ID is treated as unknown, and nothing of it is removed."""
    registry = mocks.registry
    contact_email_id = await verify(mocks)
    code = await send_code(mocks, "jane@example.org", JANE)
    jane_code_id = uuid5(ID_OF_JANE_ROE, "jane@example.org")

    # the error is the same as for an unknown ID, so that IDs cannot be probed
    with pytest.raises(registry.ContactEmailNotFoundError):
        await registry.remove_address(contact_email_id, auth_context=JANE)
    with pytest.raises(registry.ContactEmailNotFoundError):
        await registry.remove_address(jane_code_id, auth_context=JOHN)

    assert [
        address.id for address in await registry.get_addresses(auth_context=JOHN)
    ] == [contact_email_id]
    await registry.confirm_code("jane@example.org", code, auth_context=JANE)


async def test_remove_an_unknown_address(mocks: ContactEmailRegistryWithMocks):
    """An ID that the user never had raises the same error."""
    registry = mocks.registry
    with pytest.raises(registry.ContactEmailNotFoundError):
        await registry.remove_address(uuid4(), auth_context=JOHN)
