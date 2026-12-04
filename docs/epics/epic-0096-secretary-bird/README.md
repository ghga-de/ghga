# Data Access Request Form and Notifications (Secretary Bird)

**Epic Type:** Implementation Epic

Epic planning and implementation follow the Epic Planning and Marathon SOP.

**Attention: Please do not put any confidential content here.**

## Scope

### Outline

A data access request (DAR) in the Data Portal currently collects only a free text, an access period and a contact email.
NOS sends these to the data stewards by email, which creates a ticket in the Zammad helpdesk.
A data steward then looks up the email address of the Data Access Committee (DAC) and an independent verification address (IVA) of the requester, for example a phone number.
The steward forwards the request and the IVA to the DAC by hand, so the DAC can verify the requester through it, and copies the ticket ID into the request in the Data Portal.
The DAC often has to ask the requester for details that the request lacks.

This epic removes these manual steps in three stages:

1. The Data Portal collects the details a DAC needs, and the IVA the requester will use, in a new request form.
   The email to the helpdesk carries all of it.
2. NOS sends the request and the IVA to the DAC and the requester in one message, with a blind copy to the helpdesk.
3. ARS creates the helpdesk ticket through the Zammad API and stores its ticket ID in the request.
   The blind copy is then no longer needed.

Stages 1 and 2 are required; stage 3 is optional, because it depends on API access to the helpdesk.
Each stage can be released on its own.

![The three stages of this epic, between today's process and later epics](./images/dar-stages.svg)

### Included/Required

Stage 1, the new form:

- **Data Portal** must replace the access request dialog with a form page that collects the fields listed under [Form fields](#form-fields).
  The [prototype](./prototype.html) shows the form with its help texts, conditional fields and validation messages.
- The form must let the requester choose one of their IVAs, in any state.
  If the requester has no IVA, the form must link to the account page, where they add one, and must block submission until one exists.
- The form must offer institutions as a type-ahead search against the Research Organization Registry (ROR), and accept a name that is not listed (see [Institution search](#institution-search)).
- **ARS** must accept, validate and store the form data and the IVA with the request (see [API definitions](#api-definitions)).
  It must reject a request whose IVA does not belong to the requester.
- ARS must still serve requests created before this epic, which have no form data.
- **ghga-event-schemas** must add the form data, the IVA type and the IVA value to `AccessRequestDetails` as optional fields.
- **NOS** must list all form answers and the IVA (type and value) in the email to the data stewards.
- The Access Request Manager must show the form answers on the detail page of a request.
  The requester must see their own answers in the list of their requests on the account page.

Stage 2, the notifications:

- NOS must send one email to the DAC and the requester when a request is created, as described under [Notifications](#notifications).
  It replaces today's confirmation to the requester.
- The email must carry the IVA the requester chose, so the DAC can verify the requester without a data steward looking the IVA up.
- The email must name the requester's LS Login ID.
  The auth service must add it to the `User` event, which NOS already stores (see [Payload Schemas for Events](#payload-schemas-for-events)).
- NOS must send the helpdesk a blind copy (`email_bcc`), so Zammad still opens a ticket for each request.
  The DAC and the requester must not see from the email that GHGA tracks the request in a ticket.
- A reply to the email must reach the helpdesk.
- NOS must send to DACs only when a new config option enables it, which is off by default.
  Otherwise a test or staging deployment that holds real dataset metadata emails real DACs.
- **Testbed** must submit the new form in `testbed/features/400_access_request.feature` and assert the notifications of both stages.

### Optional

Stage 3, the helpdesk ticket:

- ARS may create the ticket through the Zammad API when a request is created, write the request details into it, and store the returned ID in `ticket_id` (see [Helpdesk ticket](#helpdesk-ticket)).
  NOS then sends no blind copy to the helpdesk.
- NOS may attach the form answers to the email as a CSV file.
  This needs an optional `attachments` field in `EmailNotification` and support for it in the notification service.
- ARS may assign each request a short, readable number for email subjects, in place of the UUID.
- The form may offer to copy the answers about the requester, the institution and the data handling from the requester's latest request, as the prototype shows.
  It never copies the project answers.
- The Access Request Manager may export the form answers of a request as a CSV file.

### Not included

- A DAC dashboard, in which members of a DAC view and decide requests in the Data Portal, and the DAC manager role it needs.
  The DAC still answers by email, and a data steward still allows or denies the request in the Access Request Manager.
- Requests for several datasets, and requests on behalf of several requesters.
- Reminders, and closing requests that see no activity.
- Messages between data stewards and DACs inside the Data Portal.
- Listing granted requests in reports about GHGA, with their project title, institution and lay summary.
  The form only records the consent.
- Uploading documents, such as the ethics approval letter.
- Changing the form answers after submission.

## User Journeys

### Stage 2, without the Zammad API

```mermaid
sequenceDiagram
    actor R as Requester
    participant DP as Data Portal
    participant ARS
    participant NOS
    participant NS as Notification service
    actor DAC
    participant HD as Helpdesk (Zammad)
    actor DS as Data steward

    R->>DP: fill in the form, choose an IVA
    DP->>ARS: POST /access-requests
    ARS-->>NOS: AccessRequestDetails (upserted)
    NOS-->>NS: EmailNotification
    NS->>DAC: request (To)
    NS->>R: request (Cc)
    NS->>HD: request (Bcc), creates the ticket
    DS->>DP: enter the ticket ID
    DAC->>HD: decision, by reply
    DS->>DP: allow or deny the request
```

With stage 3, ARS creates the ticket itself: the blind copy and the manual entry of the ticket ID both go away.

## API Definitions

### RESTful/Synchronous

ARS, changed:

- `POST /access-requests`: requires the new property `form` and `iva_id`.
  ARS and the Data Portal are released together, so ARS needs no phase in which it accepts new requests without `form`.
- `GET /access-requests` and `GET /access-requests/{access_request_id}`: return `form`, `iva_type` and `iva_value`; all three are `null` for older requests.

`PATCH /access-requests/{access_request_id}` keeps its schema, and `form` cannot be patched.

Example body for `POST /access-requests`:

```json
{
  "user_id": "0a8a5ac9-6e0b-4d4e-9d4c-6f1f1c9a5b11",
  "dataset_id": "GHGAD00000000004",
  "iva_id": "5f1b6f5e-7a1c-4a52-8f0e-1d2c3b4a5e6f",
  "email": "anna.beispiel@uni-musterstadt.de",
  "access_starts": "2027-01-01T00:00:00Z",
  "access_ends": "2027-12-31T23:59:59Z",
  "request_text": "An earlier request came from my personal account.",
  "form": {
    "version": 1,
    "requester": {
      "institution": {
        "name": "Musterstadt University Hospital",
        "ror_id": "https://ror.org/0abcdef12"
      },
      "department": "Department of Gynaecology and Obstetrics",
      "street": "Musterstraße 1",
      "postcode": "12345",
      "city": "Musterstadt",
      "country": "DE",
      "is_responsible_investigator": false,
      "responsible_investigator": {
        "name": "Prof. Dr. Max Mustermann",
        "email": "max.mustermann@uni-musterstadt.de"
      },
      "orcid": "0000-0002-1825-0097"
    },
    "project": {
      "title": "Germline modifiers of response to neoadjuvant chemotherapy",
      "aims": "...",
      "analysis": "...",
      "keywords": ["breast cancer", "polygenic score"],
      "lay_summary": "...",
      "reporting_consent": true,
      "purpose": "DS",
      "purpose_details": null,
      "disease": "breast cancer (MONDO:0007254)",
      "commercial": false
    },
    "ethics": {
      "status": "approved",
      "committee": "Ethics Committee, University of Musterstadt",
      "approval_date": "2026-03-11T23:00:00Z",
      "reference": "123/2026BO2",
      "reason_not_required": null
    },
    "data_handling": {
      "location": "hpc",
      "cloud_provider": null,
      "cloud_region": null,
      "environment": "Institute HPC cluster, ISO 27001, Crypt4GH at rest, 2FA.",
      "security_confirmed": true,
      "has_data_protection_concept": true,
      "dpo": {
        "name": "Dr. Petra Datenschutz",
        "email": "datenschutz@uni-musterstadt.de"
      },
      "it_security": {
        "name": "Tom Sicherheit",
        "email": "it-security@uni-musterstadt.de"
      }
    }
  }
}
```

Three fields of the prototype map to existing properties: project start and end to `access_starts` and `access_ends`, and the note to the DAC to `request_text`.
`request_text` therefore becomes optional and may be empty.
Name and account email still come from the auth context.

### Payload Schemas for Events

`AccessRequestDetails` in `ghga-event-schemas` gains optional fields, all `None` by default, so existing consumers and stored events stay valid:

- `form`: the form data, with the schema of the REST API.
  The model moves to `ghga-event-schemas`, and ARS imports it from there.
  It is frozen there, but ignores unknown keys, so that a consumer that is older than ARS during a rollout still reads the event.
- `iva_type` (`IvaType`) and `iva_value` (`str`): the IVA the requester chose.

In stage 2, `User` gains the optional field `ext_id` (`str`), the LS Login ID, under the name the auth service uses.
Users that NOS stored before stay valid and have no `ext_id` until the auth service publishes them again.

If the reply address has to be set per email, `EmailNotification` gains an optional `reply_to` field (see [Notifications](#notifications)).

## Additional Implementation Details

### Form fields

The field IDs are those of the prototype.
"Changed" marks where this epic departs from it, following the review of the prototype.
A property in the table is relative to the section of `form` its ID letter maps to: `requester` (A), `project` (B), `ethics` (C) and `data_handling` (D).
The contact email, the project start and end and the note to the DAC are properties of the request itself.

| ID | Field | Property | Rule |
|---|---|---|---|
| A1 | Name | from the account | read-only |
| A2 | Contact email | `email` | required; changed: filled in from the account, but editable |
| A3 | Institution | `institution.name`, `institution.ror_id` | required; ROR ID only if picked from the list |
| A4 | Department or group | `department` | optional |
| A5–A8 | Street, postcode, city, country | `street`, `postcode`, `city`, `country` | required; country as ISO 3166-1 alpha-2 code |
| A9 | Responsible investigator | `is_responsible_investigator` | required |
| A9a, A9b | Their name and email | `responsible_investigator.name`, `responsible_investigator.email` | required if A9 is "no" |
| A10 | ORCID iD | `orcid` | optional; check digit validated |
| new | IVA | `iva_id` | required; one of the requester's IVAs |
| B1 | Project title | `title` | required; 150 characters |
| B2 | Specific aims | `aims` | required; 1000 characters |
| B3 | Analysis plan and use of results | `analysis` | required; 1500 characters |
| B4 | Keywords | `keywords` | optional; up to 5 |
| B5 | Lay summary | `lay_summary` | required; 1000 characters |
| B6 | Use of title, institution and lay summary for reporting | `reporting_consent` | optional |
| B7 | Primary purpose | `purpose` | required; one of `DS`, `HMB`, `POA`, `MDS`, `OTHER` |
| B7a | Disease | `disease` | shown if B7 is `DS` |
| new | Details on the purpose | `purpose_details` | changed: required if B7 is `OTHER`, optional otherwise; 300 characters |
| B8 | Commercial involvement | `commercial` | required |
| C1 | Ethics approval | `status` | required; `approved`, `applied` or `not_required` |
| C1a–C1c | Committee, approval date, reference | `committee`, `approval_date`, `reference` | shown if C1 is `approved`; the date as a UTC datetime at the start of that day in Europe/Berlin |
| C1d | Why not required | `reason_not_required` | shown if C1 is `not_required`; 300 characters |
| D1 | Where the data is stored and analysed | `location` | required; `hpc`, `workstation`, `cloud` or `other` |
| D1a, D1b | Cloud provider, region | `cloud_provider`, `cloud_region` | shown if D1 is `cloud` |
| D2 | Environment | `environment` | required; 500 characters |
| D3 | Confirmation of encryption and access limits | `security_confirmed` | optional |
| D4 | Data protection concept exists | `has_data_protection_concept` | required |
| D5, D6 | Data protection officer, name and email | `dpo.name`, `dpo.email` | required |
| D7, D8 | IT security officer, name and email | `it_security.name`, `it_security.email` | changed: name optional, since a team address often has none; email required |
| D9, D10 | Project start and end | `access_starts`, `access_ends` | required |
| E1 | Note to the DAC | `request_text` | optional; 1000 characters |

ARS must enforce every rule in the table, because the form's own validation does not bind other clients.
The access period keeps its limits from the ARS config (`access_upfront_max_days`, `access_grant_min_days`, `access_grant_max_days`); the form must read the two-year limit of the prototype from the portal config.

### ARS

- Add the `form` property to `AccessRequestCreationData` and `AccessRequest`, with the frozen model from `ghga-event-schemas`.
  ARS rejects unknown keys in the form when it accepts a request, by validating it with `extra="forbid"`, as its other models do.
  `form.version` is `1`; a later change to the fields increments it, so stored requests stay readable.
- No database migration is needed, since requests stored before this epic read `form` as `None`.
- ARS knows only the ID of an IVA, and the event has to carry its type and value.
  At creation, ARS must read the IVA from the auth service, check that it belongs to the requester, and store its type and value with the request.
  If the auth service has no internal endpoint for this, add one.
- The form data holds personal data of third parties: the responsible investigator, the data protection officer and the IT security officer.
  ARS must return it only to the requester and to data stewards, as it does for the request today, and must not log it.

### Data Portal

- The form has about 40 fields, so it becomes a routed page, reached from the access request button on the dataset.
  Build it with signal forms, like the dialog it replaces.
- The help texts, examples, error summary and conditional fields follow the prototype.
  The prototype's controls at the top, its demo institutions and its JSON preview are not part of the form.
- The IVA field lists the requester's IVAs with type, value and state, using the IVA service that the account page uses.
- The contact email field tells the requester to give an institutional address, since the DAC receives the request directly and judges the requester by it.
- Cover the form with Vitest unit tests and a mocked Playwright test, and add the new properties to the mock data.

### Institution search

The prototype queries `https://api.ror.org/v2/organizations?query=` from the browser.
The Data Portal must do the same and send a ROR client ID registered for GHGA, as the prototype's code notes.
Picking an entry stores its ROR ID and fills in city and country.
If ROR does not answer, the field stays a plain text field, and the requester is never blocked.
If the Data Portal's content security policy limits outgoing connections, allow `api.ror.org`.

### Notifications

Stage 1 changes only `ACCESS_REQUEST_CREATED_TO_DS` in NOS: it lists every answer, grouped as in the form, and the IVA.
For a request without form data, NOS sends today's text.

Stage 2 adds a notification with the DAC as recipient, the requester's contact email in copy (`email_cc`) and `helpdesk_email` in blind copy (`email_bcc`).
`EmailNotification` and the notification service already support both.
The text must not mention the ticket.
The text follows the draft that the data stewards prepared:

```text
Subject: New Data Access Request for {dataset_id} – {full_user_name} (DAR-ID: {request_id})

Dear {full_user_name},
Dear members of the {dac_alias},

A new Data Access Request has been submitted in the GHGA Data Portal for the dataset {dataset_id}.
This message is addressed to both the requester and the responsible Data Access Committee (DAC),
so that all further communication about the request can take place directly between you.

Information for the requester
  (the DAC may contact you; allow at least four weeks; GHGA is not involved in the evaluation)

Information for the DAC
  (please evaluate the request and reply to this email with: decision, expiration date of the
  approval, name of the approved requester, and confirmation of the IVA given below)

Access Request Details
  (dataset, requester, LS Login ID, contact email, IVA, access period, all form answers)
```

- The data stewards own the final wording.
- The notification service greets one `recipient_name`, so NOS must send this email without the standard greeting, or the email template must allow that.
- The notification service sends from one configured `from_address`.
  If that address is not the helpdesk, add `reply_to` to `EmailNotification` and set it to `helpdesk_email`.
- The new NOS config option, e.g. `notify_dac_on_access_request`, defaults to `false`.
  While it is off, NOS sends the notifications of stage 1.
- A second option, e.g. `bcc_helpdesk_on_access_request`, defaults to `true`; operations turn it off once ARS creates the tickets.
- The emails for allowed and denied requests stay as they are.

### Helpdesk ticket

This part is optional.
The API facts below are from the Zammad REST API documentation (docs.zammad.org, "API" section) and must be checked against the GHGA Zammad instance first.

Authentication:

- ARS authenticates with a Zammad access token, sent as `Authorization: Bearer <token>`.
  Zammad accepts an access token in this form and as `Token token=<token>`; no OAuth2 setup is needed.
- The token belongs to a dedicated Zammad user for the Data Portal, not to a person.
  That user needs the `ticket.agent` permission, which creating a ticket for another customer requires, and access to the one group that receives access requests.
- The token is a secret and comes from the secret store, like the other service credentials.
- A Zammad administrator can disable token access for an instance, so check that it is enabled.

Creating the ticket:

- ARS gets an outbound port for the helpdesk, with a Zammad adapter next to the existing HTTP adapters.
  Its config holds the base URL, the token, the group name and a timeout of a few seconds.
  Without a base URL, ARS creates no ticket, which is the default and the case in the test bed.
- When a request is created, ARS calls `POST /api/v1/tickets`:

  ```json
  {
    "title": "GHGAD00000000004 - Data Access Request by Dr. Anna Beispiel",
    "group": "Data Access Requests",
    "customer_id": "guess:anna.beispiel@uni-musterstadt.de",
    "article": {
      "subject": "Access request details",
      "body": "<dataset, DAC, requester, LS Login ID, IVA, access period, all form answers, link to the request>",
      "content_type": "text/plain",
      "type": "note",
      "internal": true,
      "sender": "Customer"
    }
  }
  ```

  `guess:<email>` selects the Zammad user with that email and creates one if there is none.
  The article is an internal note, so Zammad sends it to nobody.
- Zammad answers `201` with the ticket, including `id` and `number`.
  ARS stores `id` in `ticket_id`, from which the Data Portal already builds the ticket link (`helpdesk_ticket_url`, `/#ticket/zoom/`).
- ARS creates the ticket before it stores the request, so the first `AccessRequestDetails` event already carries `ticket_id`.
- If the call fails or times out, ARS must still create the request, log the error and leave `ticket_id` empty.
  A data steward then creates the ticket and enters its ID by hand, as today.
- An article accepts `attachments` as base64 content with a file name and MIME type, so ARS may attach the form answers as a CSV file.
- ARS may later add an article to the ticket when a data steward allows or denies the request (`POST /api/v1/ticket_articles`).

To check on the instance:

- A new ticket must not send an automatic reply to the requester.
  Zammad sends these through triggers, so the trigger for new tickets must leave out this group, or ARS sets a technical user as customer.
- The DAC answers by email, and Zammad adds an incoming email to an existing ticket only if the subject holds the ticket number.
  Without the number, the reply opens a second ticket, which a data steward merges into the first.
  With the number, the email shows the DAC and the requester that a ticket exists.

### Rollout

1. Release the changes to ghga-event-schemas, ARS, NOS and the Data Portal of stage 1 together, in one GHGA release.
   ARS and NOS still read stored requests without form data.
2. Release stage 2, then let the auth service publish all users again (`publish-events --all`), so NOS has the LS Login ID of existing users.
   Enable `notify_dac_on_access_request` in production once the data stewards have agreed on the email text.
3. With stage 3: configure the Zammad access in ARS, then turn off `bcc_helpdesk_on_access_request` in NOS.

Regenerate the ARS and NOS service docs with `just service-docs`, and add the changed cascade to `docs/architecture/kafka-cascades.yaml`.

## Open Questions

- Does Zammad open a ticket from an email that reaches it in blind copy, and which customer does it assign?
- With stage 3, who is the customer of the ticket: the requester, or a technical user?
- With stage 3, does the email subject carry the ticket number, so Zammad files the DAC's reply with the ticket?

## Related Epics

- [Sugar Ant](../epic-0046-sugar-ant/README.md): IVAs.
- [Kori Bustard](../epic-0048-kori-bustard.md) and [Scissor Grinder Cicada](../epic-0082-scissor-grinder-cicada.md): NOS and the notification service.
- [Ballan Wrasse](../epic-0073-ballan-wrasse.md): ticket ID and notes on access requests; it left the additional request data to a later epic.
- [Royal Angelfish](../epic-0078-royal-angelfish/README.md): Access Request Manager and access grants.

## Human Resource/Time Estimation

Number of sprints required: 2

Number of developers required: 2
