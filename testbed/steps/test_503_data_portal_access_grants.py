# Copyright 2021 - 2024 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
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

"""Step definitions for testing the data portal UI."""

import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from playwright.sync_api import Page, expect

from .conftest import (
    JointFixture,
    Notification,
    given,
    parse,
    scenarios,
    then,
    when,
)
from .utils import IVA_TYPE_NAMES, UI_TIMEOUT

scenarios("../features/503_data_portal_access_grants.feature")

ARS_UUID_FIELDS = ("_id", "user_id", "iva_id", "changed_by")
ARS_DATE_FIELDS = ("access_starts", "access_ends", "request_created", "status_changed")
PERIOD_ENDED_TEXT = "The requested access period ended on"

UI_APP_CONTEXT = {
    "access requests": {
        "list_component": "app-access-request-manager-list",
        "no_data_text": "No access requests found. Try removing some filter conditions.",
        "form_component": "app-access-request-manager-filter",
        "expected_num_of_filters": 10,
        "dataset_filter": "mat-form-field:has-text('Dataset title or ID')",
    },
    "access grants": {
        "list_component": "app-access-grant-manager-list",
        "no_data_text": "No access grants found. Try removing some filter conditions.",
        "form_component": "app-access-grant-manager-filter",
        "expected_num_of_filters": 3,
        "dataset_filter": "mat-form-field:has-text('Dataset ID')",
    },
}


# Answers typed into the access request form, by the label of their field
FORM_TEXT_ANSWERS = {
    "Street and number": "Teststraße 1",
    "Postcode": "12345",
    "City": "Teststadt",
    "Project title": "Test bed project",
    "Specific aims": "Check that the access request form works.",
    "Data and cohort": "The test datasets.",
    "Analysis plan and use of results": "None, the data is only downloaded.",
    "Lay summary": "We test the data portal.",
    "Location and specification of the environment": "The test bed cluster.",
    "Data protection officer: name": "Dr. Data Protector",
    "Data protection officer: email": "dpo@test-institute.de",
    "IT security officer: email": "it@test-institute.de",
}
FORM_PARAGRAPHS = {
    "Specific aims",
    "Data and cohort",
    "Analysis plan and use of results",
    "Lay summary",
    "Location and specification of the environment",
}
FORM_INSTITUTION = "Test Bed Institute"
FORM_CHOICES = {
    "Country": "Germany",
    "Primary purpose": "Methods or tool development",
    "Ethics approval for this project": "Not required in my jurisdiction",
    "Where will the data be stored, decrypted and analysed?": "Workstation",
}
FORM_ETHICS_REASON = "No personal data is analysed."


def fill_access_request_form(page: Page, iva_value: str, note: str):
    """Answer the questions of the access request form in the browser.

    The institution is used as typed, so that the test does not depend on ROR.
    """
    page.get_by_role("radio", name=re.compile(re.escape(iva_value))).check()
    institution = page.get_by_role("combobox", name="Institution")
    institution.fill(FORM_INSTITUTION)
    institution.press("Escape")
    for label, answer in FORM_TEXT_ANSWERS.items():
        page.get_by_role("textbox", name=label, exact=True).fill(answer)
    for label, option in FORM_CHOICES.items():
        page.get_by_role("combobox", name=label, exact=True).click()
        page.get_by_role("option", name=option, exact=True).click()
    page.get_by_role("textbox", name="Why not required?").fill(FORM_ETHICS_REASON)
    page.get_by_role("radiogroup", name=re.compile("for-profit")).get_by_role(
        "radio", name="No"
    ).check()
    page.get_by_role("checkbox", name=re.compile("stays encrypted at rest")).check()
    page.get_by_role(
        "radiogroup", name=re.compile("data protection concept")
    ).get_by_role("radio", name="Yes").check()
    page.get_by_role("textbox", name="Note to the DAC (optional)").fill(note)


@when(parse('I request access to the "{alias}" dataset'))
def create_access_request(fixtures: JointFixture, alias: str):
    """Create an access request for the given dataset alias with the form."""
    datasets = fixtures.state.get_state("all available datasets")
    page = fixtures.playwright.page
    assert alias in datasets, f"Dataset '{alias}' not found"
    accession = datasets[alias]["accession"]

    # User can create an access request without navigating to the details page
    if "/dataset/" in page.url:
        expect(page).to_have_url(re.compile(f".*/dataset/{accession}"))
    # The same button is available on both pages
    request_button = page.get_by_role("button", name="Request Access")
    request_button.click()

    expect(page).to_have_url(
        re.compile(f".*/dataset/{accession}/request-access"), timeout=UI_TIMEOUT
    )
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text(f"Request access to dataset {accession}")
    iva = fixtures.state.get_state("Phone iva")
    fill_access_request_form(page, iva["value"], f"Access request for {alias}")
    submit_button = page.get_by_role("button", name="Send request")
    with page.expect_response(
        lambda r: r.url.endswith("/access-requests") and r.request.method == "POST"
    ) as response_info:
        submit_button.click()
    assert response_info.value.ok, (
        f"Access request failed: {response_info.value.status}"
    )
    expect(page).not_to_have_url(re.compile("/request-access"), timeout=UI_TIMEOUT)


@then(parse('the email lists the answers given in the browser for "{alias}"'))
def check_browser_answers_in_email(
    fixtures: JointFixture, notification: Notification, alias: str
):
    """Check that the email lists the answers typed into the access request form."""
    text = notification.body_text
    iva = fixtures.state.get_state("Phone iva")
    # free text answers start on the line after their label
    expected_lines = [
        f"{label}:\n{answer}" if label in FORM_PARAGRAPHS else f"{label}: {answer}"
        for label, answer in FORM_TEXT_ANSWERS.items()
    ]
    expected_lines += [
        f"IVA ID: {iva['id']}",
        f"Institution: {FORM_INSTITUTION}",
        "Country: DE",
        "(responsible investigator)? Yes",
        f"Why not required?\n{FORM_ETHICS_REASON}",
        f"Note to the DAC:\nAccess request for {alias}",
    ]
    for line in expected_lines:
        assert line in text, f"{line!r} is missing in the email:\n{text}"


@then(parse('the table shows {num} "{status}" item for "{full_name}"'))
@then(parse('the table shows {num} "{status}" items for "{full_name}"'))
def check_admin_table(fixtures: JointFixture, num: str, status: str, full_name: str):
    """Check the admin table shows the expected number of items for the given user."""
    page = fixtures.playwright.page
    num_expected = {"no": 0, "one": 1, "two": 2}.get(
        num, int(num) if num.isdigit() else None
    )
    assert num_expected is not None, f"Invalid count: {num}"

    _, name = fixtures.auth.split_title(full_name)
    table = page.locator("table")
    expect(table).to_be_visible()
    if num_expected == 0:
        expect(table).to_contain_text(
            re.compile(r"No .* found\. Try removing some filter conditions\.")
        )
    else:
        assert name, "Name must be provided if num_expected > 0"
        rows = table.locator("tbody tr", has_text=name).filter(
            has_text=re.compile(status, re.IGNORECASE)
        )
        expect(rows).to_have_count(num_expected)


@when(parse('I filter "{app}" for dataset "{alias}"'))
def filter_admin_table_by_dataset(fixtures: JointFixture, app: str, alias: str):
    """Filter the given app by the dataset accession of the given alias."""
    app = app.lower()
    assert app in UI_APP_CONTEXT, f"Unknown app name: {app}"
    page = fixtures.playwright.page
    all_datasets = fixtures.state.get_state("dataset_accessions")
    dataset_accession = all_datasets[alias]["dataset_accession"]

    form_selector = UI_APP_CONTEXT[app]["form_component"]
    form = page.locator(form_selector)
    expect(form.locator("mat-form-field")).to_have_count(
        UI_APP_CONTEXT[app]["expected_num_of_filters"], timeout=UI_TIMEOUT
    )
    form.locator(UI_APP_CONTEXT[app]["dataset_filter"]).locator("input").fill(
        dataset_accession
    )


@when("I filter access requests by all statuses")
def filter_access_requests_all_statuses(fixtures: JointFixture):
    """Filter access requests by all statuses."""
    page = fixtures.playwright.page
    form_selector = "app-access-request-manager-filter"
    form = page.locator(form_selector)
    expect(form.locator("mat-form-field")).to_have_count(10, timeout=UI_TIMEOUT)

    form.locator("mat-form-field:has-text('Resolution')").click()
    page.get_by_role(
        "option", name=re.compile("All resolutions", re.IGNORECASE)
    ).first.click()


@when("I select the filtered item")
def open_filtered_item(fixtures: JointFixture):
    """Click and open the details of the only item in the filtered table."""
    page = fixtures.playwright.page
    table = page.locator("table")
    expect(table).to_be_visible()
    rows = table.locator("tbody tr")
    expect(rows).to_have_count(1, timeout=UI_TIMEOUT)  # Check there is only one item
    rows.first.click()
    page.wait_for_load_state()


@then(parse('I get the access request details on dataset "{alias}" for "{full_name}"'))
def check_access_request_detail_page(
    fixtures: JointFixture, alias: str, full_name: str
):
    """Check the access request detail page shows correct information."""
    page = fixtures.playwright.page
    all_datasets = fixtures.state.get_state("all available datasets")
    dataset = all_datasets[alias]
    dataset_accession = dataset["accession"]

    main = page.locator("main")

    expect(main).to_contain_text("Request & Dataset")
    expect(main).to_contain_text(f"Dataset ID:{dataset_accession}")

    expect(main).to_contain_text("DAC & Requester")
    expect(main).to_contain_text(f"Requester:{full_name}")
    dac = dataset["details"]["data_access_policy"]["data_access_committee"]
    expect(main).to_contain_text(f"DAC:{dac['alias']} - {dac['email']}")

    expect(main).to_contain_text("Verification Address")
    user_iva = fixtures.state.get_state("Phone iva")
    expect(main).to_contain_text(
        f"{IVA_TYPE_NAMES[user_iva['type']]}: {user_iva['value']} Verified"
    )

    expect(main).to_contain_text("Access Timeline & Details")
    expect(main).to_contain_text("Notes")


@when(parse('I set the ticket ID to "{ticket_id}"'))
def set_ticket_id(fixtures: JointFixture, ticket_id: str):
    """Fill and save the ticket ID field on the access request detail page.

    The edit and save controls are icon-only chips without an accessible name,
    so they are located by their component classes.
    """
    page = fixtures.playwright.page
    field = page.locator("app-access-request-field-edit").filter(has_text="Ticket ID")
    expect(field).to_be_visible(timeout=UI_TIMEOUT)
    field.locator("mat-chip.edit-button").click()
    field.locator("input").fill(ticket_id)
    save_chip = field.locator("mat-chip.save-edit-button")
    # The save chip stays disabled while the entered value fails validation
    # (the portal only accepts numeric ticket IDs with up to 9 digits)
    expect(save_chip).not_to_have_class(re.compile("chip-disabled"), timeout=UI_TIMEOUT)
    with page.expect_response(
        lambda response: (
            "/access-requests/" in response.url and response.request.method == "PATCH"
        )
    ) as response_info:
        save_chip.click()
    assert response_info.value.ok, (
        f"Saving the ticket ID failed: {response_info.value.status}"
    )


@then(parse('the ticket ID "{ticket_id}" is saved'))
def check_ticket_id_saved(fixtures: JointFixture, ticket_id: str):
    """Reload the detail page and check that the ticket ID was persisted."""
    page = fixtures.playwright.page
    page.reload()
    page.wait_for_load_state()
    field = page.locator("app-access-request-field-edit").filter(has_text="Ticket ID")
    expect(field).to_contain_text(ticket_id, timeout=UI_TIMEOUT)


@then(parse('the status of the access request is "{status}"'))
def check_access_request_status(fixtures: JointFixture, status: str):
    """Check the status of the access request on the detail page."""
    page = fixtures.playwright.page
    expect(page.locator("main")).to_contain_text(f"Resolution:{status.lower()}")


@when(parse('I "{action}" the access request'))
def deny_access_requests(fixtures: JointFixture, action: str):
    """Deny or allow the access request based on the action parameter."""
    page = fixtures.playwright.page

    assert "/access-request-manager/" in page.url, (
        f"Not on access request detail page. Current URL:{page.url}"
    )

    assert action in ("allow", "deny"), f"Unknown action: {action}"
    button_name = action.capitalize()
    action_button = page.get_by_role("button", name=button_name)
    action_button.click()

    confirm_dialog = page.locator("app-confirm-dialog")
    if action == "allow":
        expect(confirm_dialog).to_contain_text("Confirm approval of the access request")
        confirm_button = page.get_by_role("button", name="Confirm allowance")
    elif action == "deny":
        expect(confirm_dialog).to_contain_text("Confirm denial of the access request")
        confirm_button = page.get_by_role("button", name="Confirm denial")
    else:
        raise ValueError(f"Unknown action: {action}")

    with page.expect_response(
        lambda r: "/access-requests/" in r.url and r.request.method == "PATCH"
    ) as response_info:
        confirm_button.click()
    assert response_info.value.ok, f"Processing failed: {response_info.value.status}"


def _ars_request_to_extended_json(document: dict[str, Any]) -> dict[str, Any]:
    """Restore the UUID and date types that SMS hands out as plain strings.

    SMS replaces the whole document, and ARS cannot read it back with strings
    where it stored UUIDs and dates.
    """
    document = dict(document)
    for key in ARS_UUID_FIELDS:
        if document.get(key):
            document[key] = {"$uuid": document[key]}
    for key in ARS_DATE_FIELDS:
        value = document.get(key)
        if isinstance(value, datetime):
            value = value.isoformat()
        if value:
            document[key] = {"$date": value}
    metadata = document.get("__metadata__")
    if metadata and metadata.get("correlation_id"):
        document["__metadata__"] = {
            **metadata,
            "correlation_id": {"$uuid": metadata["correlation_id"]},
        }
    return document


@given(parse('the access period for "{alias}" has ended'))
def expire_access_period(fixtures: JointFixture, alias: str):
    """Move the access period of the pending request into the past.

    ARS refuses to create a request with a period in the past, so it is moved
    there in the database.
    """
    config, mongo = fixtures.config, fixtures.mongo
    accessions = fixtures.state.get_state("dataset_accessions")
    accession = accessions[alias]["dataset_accession"]
    query = {"dataset_id": accession, "status": "pending"}
    request = mongo.find_document(
        config.ars_db_name, config.ars_access_requests_collection, query
    )
    assert request, f"No pending access request for dataset {alias}"

    starts = datetime.now(UTC) - timedelta(days=30)
    ends = starts + timedelta(days=7)
    request.update(access_starts=starts, access_ends=ends)
    mongo.upsert_document(
        config.ars_db_name,
        config.ars_access_requests_collection,
        _ars_request_to_extended_json(request),
        extend_mapping=False,
    )

    request = mongo.find_document(
        config.ars_db_name, config.ars_access_requests_collection, query
    )
    assert request, f"The access request for dataset {alias} has gone"
    stored_ends = datetime.fromisoformat(request["access_ends"])
    assert stored_ends.replace(tzinfo=UTC) < datetime.now(UTC), (
        f"The access period was not moved into the past: {request['access_ends']}"
    )


@then("I am warned that the access period has ended")
def check_period_ended_warning(fixtures: JointFixture):
    """Check the warning next to the access duration on the detail page."""
    page = fixtures.playwright.page
    expect(page.locator("main")).to_contain_text(PERIOD_ENDED_TEXT, timeout=UI_TIMEOUT)


@then("I am no longer warned about the access period")
def check_no_period_warning(fixtures: JointFixture):
    """Check that the detail page shows no warning about the access period."""
    page = fixtures.playwright.page
    expect(page.locator("main")).not_to_contain_text(PERIOD_ENDED_TEXT)


@when("I try to allow the access request")
def try_to_allow_access_request(fixtures: JointFixture):
    """Click the Allow button on the detail page."""
    page = fixtures.playwright.page
    page.get_by_role("button", name="Allow", exact=True).click()


@then("a dialog tells me that the access period has ended")
def check_period_ended_dialog(fixtures: JointFixture):
    """Check the dialog that explains why the request cannot be allowed."""
    dialog = fixtures.playwright.page.get_by_role("dialog")
    expect(dialog).to_contain_text("The access period has ended", timeout=UI_TIMEOUT)
    expect(dialog).to_contain_text("Set a new end date")


@when("I choose to edit the access duration in the dialog")
def edit_duration_from_dialog(fixtures: JointFixture):
    """Open the duration editor with the button of the dialog."""
    page = fixtures.playwright.page
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Edit access duration").click()
    expect(dialog).to_have_count(0, timeout=UI_TIMEOUT)
    editor = page.locator("app-access-request-duration-edit")
    expect(editor.get_by_label("End date")).to_be_visible(timeout=UI_TIMEOUT)


@when(parse("I set the access end date to {days:d} days from today"))
def set_access_end_date(fixtures: JointFixture, days: int):
    """Open the duration editor if needed and save a new end date."""
    page = fixtures.playwright.page
    editor = page.locator("app-access-request-duration-edit")
    end_input = editor.get_by_label("End date")
    if not end_input.count():  # the dialog may have opened the editor already
        editor.locator("mat-chip.edit-button").click()
    expect(end_input).to_be_visible(timeout=UI_TIMEOUT)
    end_date = datetime.now(UTC).date() + timedelta(days=days)
    end_input.fill(end_date.isoformat())
    end_input.press("Tab")  # the date picker takes the date on change
    save_chip = editor.locator("mat-chip.save-edit-button")
    expect(save_chip).not_to_have_class(re.compile("chip-disabled"), timeout=UI_TIMEOUT)
    with page.expect_response(
        lambda r: "/access-requests/" in r.url and r.request.method == "PATCH"
    ) as response_info:
        save_chip.click()
    assert response_info.value.ok, (
        f"Saving the end date failed: {response_info.value.status}"
    )


@then(parse('the access grant for dataset "{alias}" ends {days:d} days from today'))
def check_access_grant_end(fixtures: JointFixture, alias: str, days: int):
    """Check the end of the access grant in the claims repository.

    The portal sets the end of the chosen day in the browser's time zone, so
    the check allows for a day either way.
    """
    config, mongo = fixtures.config, fixtures.mongo
    accessions = fixtures.state.get_state("dataset_accessions")
    accession = accessions[alias]["dataset_accession"]
    claims = mongo.wait_for_documents(
        config.ums_db_name,
        config.ums_claims_collection,
        {"visa_type": "ControlledAccessGrants"},
    )
    assert claims, "No access grants found in the claims repository"
    grants = [c for c in claims if c["visa_value"].endswith(f"/{accession}")]
    assert len(grants) == 1, f"Expected one grant for {alias}, got {grants}"
    valid_until = datetime.fromisoformat(grants[0]["valid_until"])
    expected = datetime.now(UTC) + timedelta(days=days)
    assert abs(valid_until.replace(tzinfo=UTC) - expected) < timedelta(days=1), (
        f"The grant for {alias} ends {valid_until}, not {days} days from today"
    )
