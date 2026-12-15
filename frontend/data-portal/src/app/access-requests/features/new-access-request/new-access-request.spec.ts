/**
 * Test the page with the access request form
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpErrorResponse } from '@angular/common/http';
import { ResourceStatus, signal } from '@angular/core';
import { provideNativeDateAdapter } from '@angular/material/core';
import { provideRouter, Router } from '@angular/router';
import { accessRequestForm, accessRequests } from '@app/../mocks/data';
import {
  AccessRequest,
  ContactEmail,
} from '@app/access-requests/models/access-requests';
import { AccessRequestService } from '@app/access-requests/services/access-request';
import { ContactEmailService } from '@app/access-requests/services/contact-email';
import { AuthService } from '@app/auth/services/auth';
import { Iva, IvaState, IvaType } from '@app/ivas/models/iva';
import { IvaService } from '@app/ivas/services/iva';
import { MetadataService } from '@app/metadata/services/metadata';
import { RorOrganization } from '@app/shared/models/ror';
import { ConfigService } from '@app/shared/services/config';
import { Notifier } from '@app/shared/services/notification';
import { RorService } from '@app/shared/services/ror';
import { localDateToContractIsoUtc } from '@app/shared/utils/date-formats';
import { TestBed } from '@angular/core/testing';
import { render, screen, waitFor, within } from '@testing-library/angular';
import userEvent, { UserEvent } from '@testing-library/user-event';
import { of, throwError } from 'rxjs';
import type { MockInstance } from 'vitest';
import { NewAccessRequest } from './new-access-request';

const DATASET_ID = 'GHGAD12345678901234';
const REQUIRED = 'This answer is required.';

const PHONE_IVA: Iva = {
  id: 'iva-phone',
  type: IvaType.Phone,
  value: '+49 1512 3456789',
  changed: '2026-01-01T00:00:00Z',
  state: IvaState.Verified,
};

const POSTAL_IVA: Iva = {
  id: 'iva-postal',
  type: IvaType.PostalAddress,
  value: 'Im Neuenheimer Feld 280, Heidelberg',
  changed: '2026-01-01T00:00:00Z',
  state: IvaState.Unverified,
};

const DKFZ: RorOrganization = {
  id: 'https://ror.org/04cdgtt98',
  name: 'German Cancer Research Center',
  alias: '',
  city: 'Heidelberg',
  country: 'DE',
  countryName: 'Germany',
};

const config = {
  accessUpfrontMaxDays: 180,
  accessGrantMinDays: 7,
  accessGrantMaxDays: 730,
  defaultAccessDurationDays: 365,
};

const ivas = signal<Iva[]>([PHONE_IVA]);
const ivaService = {
  loadUserIvas: vitest.fn(),
  userIvas: { value: ivas, isLoading: () => false, error: () => undefined },
};
const userRequests = signal<AccessRequest[]>([]);
const accessRequestService = {
  performAccessRequest: vitest.fn(),
  userAccessRequests: {
    value: userRequests,
    isLoading: () => false,
    error: () => undefined,
  },
};

/** A contact email verified until next year */
const VERIFIED_EMAIL: ContactEmail = {
  id: 'a1b2c3d4-0000-5000-8000-000000000001',
  email: 'john.doe@uni-example.de',
  verified_at: '2026-03-02T12:00:00Z',
  valid_until: '2099-03-02T12:00:00Z',
};

/** A contact email whose verification has expired */
const EXPIRED_EMAIL: ContactEmail = {
  id: 'a1b2c3d4-0000-5000-8000-000000000002',
  email: 'john.doe@old-uni.de',
  verified_at: '2025-11-06T12:00:00Z',
  valid_until: '2026-11-06T12:00:00Z',
};

const contactEmailList = signal<ContactEmail[]>([]);
const contactEmailStatus = signal<ResourceStatus>('resolved');
const contactEmailError = signal<Error | undefined>(undefined);
const contactEmailService = {
  load: vitest.fn(),
  sendCode: vitest.fn(() => of(undefined)),
  verify: vitest.fn(),
  codeSentAt: vitest.fn(() => undefined),
  forgetCode: vitest.fn(),
  contactEmails: {
    value: contactEmailList,
    status: contactEmailStatus,
    error: contactEmailError,
  },
};

/** An earlier request of the user, with answers to the form */
const EARLIER_REQUEST = {
  ...accessRequests[3],
  dataset_id: 'GHGAD12345678901235',
  request_created: '2026-03-12T10:00:00Z',
  form: accessRequestForm,
} as AccessRequest;
const datasetLoading = signal(false);
const metadataService = {
  loadDatasetDetails: vitest.fn(),
  datasetDetails: {
    value: () => ({
      accession: DATASET_ID,
      title: 'Germline variants in breast cancer',
      description: 'Whole genomes of 100 patients.',
      data_access_policy: {
        name: 'Controlled access policy',
        policy_text: 'Use the data for research only.',
        policy_url: 'https://example.org/policy',
        data_use_permission_term: 'GENERAL_RESEARCH_USE',
        data_use_permission_id: 'DUO:0000042',
        data_access_committee: { alias: 'Test DAC', email: 'dac[at]example[dot]org' },
      },
    }),
    isLoading: datasetLoading,
    error: () => undefined,
  },
};
const notifier = { showSuccess: vitest.fn(), showError: vitest.fn() };
const auth = {
  user: () => ({ id: 'user-1' }),
  email: vitest.fn(() => 'doe@home.org'),
  fullName: () => 'Dr. John Doe',
};

/**
 * Get a date a number of days after today, at the start or the end of that day
 * @param days - the number of days after today
 * @param end - whether to take the end of the day
 * @returns the date
 */
function daysFromToday(days: number, end = false): Date {
  const date = new Date();
  date.setHours(0, 0, 0, 0);
  date.setDate(date.getDate() + days);
  if (end) date.setHours(23, 59, 59, 999);
  return date;
}

describe('NewAccessRequest', () => {
  let user: UserEvent;
  let navigate: MockInstance<Router['navigate']>;

  /**
   * Render the page
   */
  async function setup() {
    user = userEvent.setup();
    await render(NewAccessRequest, {
      inputs: { id: DATASET_ID },
      providers: [
        provideNativeDateAdapter(),
        provideRouter([]),
        { provide: AccessRequestService, useValue: accessRequestService },
        { provide: AuthService, useValue: auth },
        { provide: ContactEmailService, useValue: contactEmailService },
        { provide: ConfigService, useValue: config },
        { provide: IvaService, useValue: ivaService },
        { provide: Notifier, useValue: notifier },
        { provide: RorService, useValue: { search: () => of([DKFZ]) } },
      ],
      componentProviders: [{ provide: MetadataService, useValue: metadataService }],
    });
    navigate = vitest.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
  }

  /**
   * Type into a text field
   * @param label - the label of the field
   * @param text - the text to type
   */
  async function fill(label: string, text: string) {
    await user.click(screen.getByRole('textbox', { name: label }));
    await user.paste(text);
  }

  /**
   * Choose an option of a select field
   * @param label - the label of the field
   * @param option - the name of the option
   */
  async function choose(label: string, option: string) {
    await user.click(screen.getByRole('combobox', { name: label }));
    await user.click(await screen.findByRole('option', { name: option }));
  }

  /**
   * Choose a radio button in a group
   * @param group - the label of the group
   * @param option - the name of the radio button
   */
  async function check(group: RegExp, option: string) {
    const radioGroup = screen.getByRole('radiogroup', { name: group });
    await user.click(within(radioGroup).getByRole('radio', { name: option }));
  }

  /**
   * Answer every question with the shortest valid answers that trigger no follow-up
   */
  async function fillRequiredAnswers() {
    await user.type(screen.getByRole('combobox', { name: 'Institution' }), 'cancer');
    await user.click(
      await screen.findByRole('option', { name: new RegExp(DKFZ.name) }),
    );
    await fill('Street and number', 'Im Neuenheimer Feld 280');
    await fill('Postcode', '69120');
    await fill('Project title', 'Germline variants');
    await fill('Specific aims', 'Find germline variants.');
    await fill('Analysis plan and use of results', 'Association tests.');
    await fill('Lay summary', 'We look for inherited differences.');
    await choose('Primary purpose', 'Health, medical or biomedical research');
    await check(/for-profit/, 'No');
    await choose('Ethics approval for this project', 'Applied for');
    await choose(
      'Where will the data be stored, decrypted and analysed?',
      'Institutional HPC or server',
    );
    await fill('Location and specification of the environment', 'Our HPC cluster.');
    await check(/data protection concept/, 'Yes');
    await fill('Data protection officer: name', 'Dr. Data Protector');
    await fill('Data protection officer: email', 'dpo@uni-example.de');
    await fill('IT security officer: email', 'it@uni-example.de');
  }

  beforeEach(() => {
    ivas.set([PHONE_IVA]);
    userRequests.set([]);
    accessRequestService.performAccessRequest.mockReset();
    accessRequestService.performAccessRequest.mockReturnValue(of(undefined));
    notifier.showSuccess.mockReset();
    notifier.showError.mockReset();
    contactEmailList.set([VERIFIED_EMAIL, EXPIRED_EMAIL]);
    contactEmailStatus.set('resolved');
    contactEmailError.set(undefined);
    contactEmailService.load.mockReset();
    contactEmailService.sendCode.mockClear();
    contactEmailService.verify.mockReset();
    auth.email.mockImplementation(() => 'doe@home.org');
  });

  it('shows the dataset with its data access committee and policy', async () => {
    await setup();
    expect(metadataService.loadDatasetDetails).toHaveBeenCalledWith(DATASET_ID);
    expect(
      screen.getByRole('link', { name: `${DATASET_ID} (new tab)` }),
    ).toHaveAttribute('href', `/dataset/${DATASET_ID}`);
    expect(screen.getByText('Germline variants in breast cancer')).toBeVisible();
    expect(screen.getByRole('link', { name: 'dac@example.org' })).toHaveAttribute(
      'href',
      'mailto:dac@example.org',
    );
    expect(
      screen.getByRole('link', { name: 'general research use (new tab)' }),
    ).toHaveAttribute('href', 'https://purl.obolibrary.org/obo/DUO_0000042');
    expect(screen.getByText('Whole genomes of 100 patients.')).not.toBeVisible();
    await user.click(screen.getByText('Read the dataset description'));
    expect(screen.getByText('Whole genomes of 100 patients.')).toBeVisible();
    expect(screen.getByText(/Controlled access policy/)).toBeVisible();
    expect(screen.getByText('Use the data for research only.')).not.toBeVisible();
    await user.click(screen.getByText('Read the data access policy'));
    expect(screen.getByText('Use the data for research only.')).toBeVisible();
  });

  it('shows that the dataset is loading', async () => {
    datasetLoading.set(true);
    await setup();
    expect(screen.getByRole('status')).toHaveTextContent('Loading the dataset…');
    datasetLoading.set(false);
  });

  it('asks a user without an IVA to add one first', async () => {
    ivas.set([]);
    await setup();

    expect(screen.getByText('You need a verification address first.')).toBeVisible();
    expect(screen.getByRole('link', { name: 'your account page' })).toHaveAttribute(
      'href',
      '/account',
    );
    expect(screen.queryByRole('button', { name: 'Send request' })).toBeNull();
  });

  it('goes back to the dataset when there is no previous page', async () => {
    await setup();
    await user.click(screen.getByRole('button', { name: 'Go back to previous page' }));
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith(['/dataset', DATASET_ID], {
        replaceUrl: true,
      }),
    );
  });

  it('lets a user with several IVAs choose one', async () => {
    ivas.set([PHONE_IVA, POSTAL_IVA]);
    await setup();

    const group = screen.getByRole('radiogroup', { name: /verification address/ });
    const radios = within(group).getAllByRole('radio');
    expect(radios).toHaveLength(2);
    expect(radios[0]).not.toBeChecked();
    expect(radios[0]).toHaveAccessibleName('SMS: +49 1512 3456789 (Verified)');
    expect(radios[1]).toHaveAccessibleName(
      'Postal Address: Im Neuenheimer Feld 280, Heidelberg (Unverified)',
    );
  });

  it('sends the answers of a minimal request', async () => {
    await setup();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      `Request access to dataset ${DATASET_ID}`,
    );
    expect(screen.getByText('Dr. John Doe')).toBeVisible();

    await fillRequiredAnswers();
    // picking the institution from ROR fills in city and country
    expect(screen.getByRole('textbox', { name: 'City' })).toHaveValue('Heidelberg');
    expect(screen.getByRole('combobox', { name: 'Country' })).toHaveTextContent(
      'Germany',
    );
    await user.click(screen.getByRole('button', { name: 'Send request' }));

    expect(accessRequestService.performAccessRequest).toHaveBeenCalledWith({
      user_id: 'user-1',
      iva_id: PHONE_IVA.id,
      dataset_id: DATASET_ID,
      email: 'doe@home.org',
      request_text: '',
      access_starts: localDateToContractIsoUtc(daysFromToday(0)),
      access_ends: localDateToContractIsoUtc(daysFromToday(364, true), true),
      form: {
        version: 1,
        requester: {
          institution: { name: DKFZ.name, ror_id: DKFZ.id },
          department: null,
          street: 'Im Neuenheimer Feld 280',
          postcode: '69120',
          city: 'Heidelberg',
          country: 'DE',
          is_responsible_investigator: true,
          responsible_investigator: null,
          orcid: null,
        },
        project: {
          title: 'Germline variants',
          aims: 'Find germline variants.',
          analysis: 'Association tests.',
          keywords: [],
          lay_summary: 'We look for inherited differences.',
          purpose: 'HMB',
          purpose_details: null,
          disease: null,
          commercial: false,
        },
        ethics: {
          status: 'applied',
          committee: null,
          approval_date: null,
          reference: null,
          reason_not_required: null,
        },
        data_handling: {
          location: 'hpc',
          cloud_provider: null,
          cloud_region: null,
          environment: 'Our HPC cluster.',
          security_confirmed: false,
          has_data_protection_concept: true,
          dpo: { name: 'Dr. Data Protector', email: 'dpo@uni-example.de' },
          it_security: { name: null, email: 'it@uni-example.de' },
        },
      },
    });
    expect(notifier.showSuccess).toHaveBeenCalled();
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith(['/dataset', DATASET_ID], {
        replaceUrl: true,
      }),
    );
  });

  it('sends the answers to the follow-up questions', async () => {
    await setup();
    await fillRequiredAnswers();

    await check(/legally responsible/, 'No, I work under a responsible investigator');
    await fill('Responsible investigator: name', 'Prof. Dr. Erika Example');
    await fill('Responsible investigator: email', 'erika@uni-example.de');
    await fill('ORCID (optional)', 'https://orcid.org/0000-0002-1825-0097');
    const orcidField = screen
      .getByRole('textbox', { name: 'ORCID (optional)' })
      .closest('mat-form-field') as HTMLElement;
    expect(
      within(orcidField).getByRole('link', { name: 'Open the record (new tab)' }),
    ).toHaveAttribute('href', 'https://orcid.org/0000-0002-1825-0097');
    await fill('Keywords (optional)', 'germline, chemotherapy, ');
    await choose('Primary purpose', 'Research on a specific disease');
    await fill('Disease', 'breast cancer');
    await choose('Ethics approval for this project', 'Approved');
    expect(screen.getByRole('textbox', { name: 'Ethics committee' })).toHaveAttribute(
      'placeholder',
      `e.g. Ethics committee of ${DKFZ.name}`,
    );
    await fill('Ethics committee', 'Ethics Committee Heidelberg');
    await fill('Approval date', '2026-03-15');
    await fill('Reference number', 'S-123/2026');
    await choose('Where will the data be stored, decrypted and analysed?', 'Cloud');
    await fill('Cloud provider', 'de.NBI Cloud');
    await fill('Region', 'Heidelberg');
    await fill('Note to the DAC (optional)', 'Please hurry.');
    await user.click(screen.getByRole('button', { name: '2 years' }));
    await user.click(screen.getByRole('button', { name: 'Send request' }));

    const data = accessRequestService.performAccessRequest.mock.calls[0][0];
    expect(data.request_text).toBe('Please hurry.');
    expect(data.access_ends).toBe(
      localDateToContractIsoUtc(daysFromToday(729, true), true),
    );
    const form = data.form;
    expect(form.requester.is_responsible_investigator).toBe(false);
    expect(form.requester.responsible_investigator).toEqual({
      name: 'Prof. Dr. Erika Example',
      email: 'erika@uni-example.de',
    });
    expect(form.requester.orcid).toBe('0000-0002-1825-0097');
    expect(form.project.keywords).toEqual(['germline', 'chemotherapy']);
    expect(form.project.disease).toBe('breast cancer');
    expect(form.ethics).toEqual({
      status: 'approved',
      committee: 'Ethics Committee Heidelberg',
      approval_date: localDateToContractIsoUtc(new Date(2026, 2, 15)),
      reference: 'S-123/2026',
      reason_not_required: null,
    });
    expect(form.data_handling.cloud_provider).toBe('de.NBI Cloud');
    expect(form.data_handling.cloud_region).toBe('Heidelberg');
  });

  it('requires details on the purpose only for the purpose Other', async () => {
    await setup();
    await fillRequiredAnswers();
    await fill('Details on the purpose (optional)', '  ');
    await choose('Primary purpose', 'Other');
    await user.click(screen.getByRole('button', { name: 'Send request' }));

    expect(accessRequestService.performAccessRequest).not.toHaveBeenCalled();
    const summary = screen.getByRole('region', { name: /attention/ });
    expect(summary).toHaveTextContent('One answer needs attention');
    expect(
      within(summary).getByRole('button', { name: 'Details on the purpose' }),
    ).toBeVisible();

    await fill('Details on the purpose', 'Teaching a course on variant calling.');
    await user.click(screen.getByRole('button', { name: 'Send request' }));
    const project =
      accessRequestService.performAccessRequest.mock.calls[0][0].form.project;
    expect(project.purpose).toBe('OTHER');
    expect(project.purpose_details).toBe('Teaching a course on variant calling.');
  });

  it('lists the answers that need attention instead of sending', async () => {
    await setup();
    await fill('ORCID (optional)', '0000-0002-1825-0098');
    await user.click(screen.getByRole('button', { name: 'Send request' }));

    expect(accessRequestService.performAccessRequest).not.toHaveBeenCalled();
    const summary = screen.getByRole('region', { name: /attention/ });
    expect(summary).toHaveTextContent(
      '19 answers need attention before you can send the request.',
    );
    const problems = within(summary).getAllByRole('button');
    expect(problems.map((problem) => problem.textContent?.trim())).toContain(
      "ORCID: This ORCID has a typo somewhere: the last character doesn't match the others.",
    );
    expect(problems[0]).toHaveTextContent('Institution');
    await user.click(
      within(summary).getByRole('button', { name: 'Street and number' }),
    );
    expect(screen.getByRole('textbox', { name: 'Street and number' })).toHaveFocus();
    expect(screen.getAllByText('This answer is required.').length).toBeGreaterThan(10);
  });

  it('keeps the answers if the request cannot be sent', async () => {
    accessRequestService.performAccessRequest.mockReturnValue(
      throwError(() => new Error('failed')),
    );
    vitest.spyOn(console, 'error').mockImplementation(() => undefined);
    await setup();
    await fillRequiredAnswers();
    await user.click(screen.getByRole('button', { name: 'Send request' }));

    expect(notifier.showError).toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: 'Postcode' })).toHaveValue('69120');
    expect(screen.getByRole('button', { name: 'Send request' })).toBeEnabled();
  });

  it('rejects answers that the access request service would reject', async () => {
    await setup();
    await fill('Data protection officer: email', 'dpo@uni-heidelberg');
    // five keywords of 39 characters fit raw, but not joined with ", "
    await fill('Keywords (optional)', Array(5).fill('k'.repeat(39)).join(','));
    await user.click(screen.getByRole('button', { name: 'Send request' }));

    const summary = screen.getByRole('region', { name: /attention/ });
    expect(summary).toHaveTextContent(
      'Data protection officer: email: Please enter a valid email address.',
    );
    expect(summary).toHaveTextContent('Keywords: Please use at most 200 characters.');
  });

  it('moves the focus to a radio group from the error summary', async () => {
    await setup();
    await user.click(screen.getByRole('button', { name: 'Send request' }));
    const summary = screen.getByRole('region', { name: /attention/ });

    await user.click(within(summary).getByRole('button', { name: 'Commercial use' }));
    const group = screen.getByRole('radiogroup', { name: /for-profit/ });
    expect(within(group).getAllByRole('radio')[0]).toHaveFocus();
    expect(group).toHaveAttribute('aria-invalid', 'true');
    expect(group).toHaveAccessibleDescription(REQUIRED);
  });

  it('says so when the access request service rejects the answers', async () => {
    accessRequestService.performAccessRequest.mockReturnValue(
      throwError(() => new HttpErrorResponse({ status: 422 })),
    );
    vitest.spyOn(console, 'error').mockImplementation(() => undefined);
    await setup();
    await fillRequiredAnswers();
    await user.click(screen.getByRole('button', { name: 'Send request' }));

    expect(notifier.showError).toHaveBeenCalledWith(
      'Some answers were not accepted. Please check them and try again.',
    );
  });

  it('keeps the end date within the longest access', async () => {
    await setup();
    const end = screen.getByRole('textbox', {
      name: 'Project end (access until then)',
    });
    await user.clear(end);
    await user.type(end, localDateToContractIsoUtc(daysFromToday(800)).slice(0, 10));
    await user.tab();

    expect(
      screen.getByText(
        /Access can last at most 2 years\. Please choose an earlier end date\./,
      ),
    ).toBeVisible();

    await user.click(screen.getByRole('button', { name: '1 year' }));
    expect(screen.queryByText(/Access can last at most/)).toBeNull();
    expect(screen.getByText(/Access for about 12 months\./)).toBeVisible();
  });

  it('explains a field in a popover', async () => {
    await setup();
    const button = screen.getByRole('button', {
      name: 'About this field: Street and number',
    });
    expect(button).toHaveAttribute('aria-expanded', 'false');

    await user.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
    expect(
      await screen.findByText(/official address, not your home address/),
    ).toBeVisible();
    expect(
      screen.getByRole('textbox', { name: 'Street and number' }),
    ).not.toHaveFocus();

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByText(/official address, not your home address/),
      ).not.toBeInTheDocument(),
    );
    expect(button).toHaveFocus();
  });

  it('gives the longest access in the help of the end date', async () => {
    await setup();
    await user.click(
      screen.getByRole('button', { name: /About this field: Project end/ }),
    );
    expect(await screen.findByText(/can last at most 2 years/)).toBeVisible();
  });

  it('marks the three answers that GHGA publishes', async () => {
    await setup();
    const published = /Published by GHGA if access is granted\./;
    expect(screen.getAllByText(published)).toHaveLength(3);
    for (const name of ['Institution', 'Project title', 'Lay summary']) {
      expect(screen.getByLabelText(name)).toHaveAccessibleDescription(published);
    }

    await user.click(
      screen.getByRole('button', { name: 'About this field: Project title' }),
    );
    expect(
      await screen.findByText(
        /Your name and the rest of the request are not published/,
      ),
    ).toBeVisible();
  });

  it('shows examples of the free text answers', async () => {
    await setup();
    expect(screen.getAllByText('See an example')).toHaveLength(3);
    expect(screen.getByText(/Build and validate a polygenic score/)).not.toBeVisible();
    await user.click(screen.getAllByText('See an example')[0]);
    expect(screen.getByText(/Build and validate a polygenic score/)).toBeVisible();
  });

  it('offers no answers to copy without an earlier request with a form', async () => {
    userRequests.set([{ ...EARLIER_REQUEST, form: null }]);
    await setup();
    expect(screen.queryByRole('region', { name: /earlier request/ })).toBeNull();
  });

  it('copies the answers of the newest earlier request except the project', async () => {
    const older = {
      ...EARLIER_REQUEST,
      id: 'older',
      dataset_id: 'GHGAD12345678901236',
      request_created: '2025-01-01T10:00:00Z',
    };
    userRequests.set([older, EARLIER_REQUEST]);
    await setup();
    const banner = screen.getByRole('region', { name: 'Reuse an earlier request' });
    expect(banner).toHaveTextContent(
      'You asked for GHGAD12345678901235 on 12 March 2026.',
    );

    await user.click(within(banner).getByRole('button', { name: 'Copy answers' }));
    expect(banner).toHaveTextContent('Copied from your request of 12 March 2026.');
    const street = screen.getByRole('textbox', { name: 'Street and number' });
    expect(street).toHaveValue('Im Neuenheimer Feld 280');
    expect(street.closest('mat-form-field')).toHaveClass('copied');
    expect(screen.getByRole('combobox', { name: 'Institution' })).toHaveValue(
      'German Cancer Research Center',
    );
    expect(
      screen.getByRole('textbox', { name: 'Responsible investigator: name' }),
    ).toHaveValue('Prof. Dr. Erika Example');
    expect(screen.getByRole('textbox', { name: 'Cloud provider' })).toHaveValue(
      'de.NBI Cloud',
    );
    expect(screen.getByRole('textbox', { name: 'Project title' })).toHaveValue('');
    expect(
      screen.getByRole('checkbox', { name: /stays encrypted at rest/ }),
    ).not.toBeChecked();

    await user.clear(street);
    await user.type(street, 'Berliner Straße 41');
    expect(street.closest('mat-form-field')).not.toHaveClass('copied');
    expect(
      screen.getByRole('textbox', { name: 'Postcode' }).closest('mat-form-field'),
    ).toHaveClass('copied');
  });

  it('sends the copied answers with the new ones', async () => {
    userRequests.set([EARLIER_REQUEST]);
    await setup();
    await user.click(screen.getByRole('button', { name: 'Copy answers' }));
    await fill('Project title', 'Germline variants');
    await fill('Specific aims', 'Find germline variants.');
    await fill('Analysis plan and use of results', 'Association tests.');
    await fill('Lay summary', 'We look for inherited differences.');
    await choose('Primary purpose', 'Health, medical or biomedical research');
    await check(/for-profit/, 'No');
    await choose('Ethics approval for this project', 'Applied for');
    await user.click(screen.getByRole('checkbox', { name: /stays encrypted at rest/ }));
    await user.click(screen.getByRole('button', { name: 'Send request' }));

    expect(accessRequestService.performAccessRequest).toHaveBeenCalledTimes(1);
    const form = accessRequestService.performAccessRequest.mock.calls[0][0].form;
    expect(form.requester).toEqual(accessRequestForm.requester);
    expect(form.data_handling).toEqual(accessRequestForm.data_handling);
  });

  it('starts empty if the user declines to copy the answers', async () => {
    userRequests.set([EARLIER_REQUEST]);
    await setup();
    await user.click(screen.getByRole('button', { name: 'Start empty' }));
    expect(screen.queryByRole('region', { name: /earlier request/ })).toBeNull();
    expect(screen.getByRole('textbox', { name: 'Street and number' })).toHaveValue('');
  });

  describe('the contact email', () => {
    const NEW_EMAIL = 'john.doe@new-uni.de';
    const UNVERIFIED =
      'Please verify this address with a code, or use your LS Login email.';

    /**
     * Get the field of the contact email
     * @returns the field
     */
    function emailField(): HTMLElement {
      return screen.getByRole('combobox', { name: /contact you/ });
    }

    /**
     * Get the hint under the contact email
     * @returns the hint element
     */
    function emailHint(): HTMLElement | null {
      return emailField().closest('mat-form-field')!.querySelector('mat-hint');
    }

    /**
     * Replace the contact email
     * @param email - the new address
     */
    async function enterEmail(email: string) {
      await user.clear(emailField());
      await user.type(emailField(), email);
    }

    /**
     * Get the code entry, if it is shown
     * @returns the group with the code entry
     */
    function codeEntry(): HTMLElement | null {
      return screen.queryByRole('group', { name: 'Verify the contact email' });
    }

    it('is the LS Login email at first, which needs no code', async () => {
      await setup();
      expect(contactEmailService.load).toHaveBeenCalled();
      expect(emailField()).toHaveValue('doe@home.org');
      expect(
        screen.getByText(
          'Your LS Login email. You can use another address instead; most DACs require an institutional one.',
        ),
      ).toBeVisible();
      expect(codeEntry()).toBeNull();
    });

    it('says when the LS Login email looks private', async () => {
      auth.email.mockImplementation(() => 'john.doe@gmail.com');
      await setup();
      expect(emailField()).toHaveValue('john.doe@gmail.com');
      expect(
        screen.getByText(
          'It looks private; most DACs require an institutional address, which you can use instead.',
        ),
      ).toBeVisible();
      expect(emailHint()).toHaveTextContent(/^Your LS Login email\. It looks private/);
    });

    it('says when another address looks private', async () => {
      await setup();
      await enterEmail(NEW_EMAIL);
      expect(
        screen.getByText(
          'Most DACs require an institutional address rather than a private one.',
        ),
      ).toBeVisible();
      expect(emailHint()!.querySelector('mat-icon')).toBeNull();
      await enterEmail('John.Doe@GMX.de');
      expect(
        screen.getByText(
          'This looks like a private address; most DACs require an institutional one.',
        ),
      ).toBeVisible();
      expect(emailHint()!.querySelector('mat-icon')).not.toBeNull();
    });

    it('says when a verified address looks private', async () => {
      contactEmailList.set([{ ...VERIFIED_EMAIL, email: 'john.doe@web.de' }]);
      await setup();
      await enterEmail('john.doe@web.de');
      expect(codeEntry()).toBeNull();
      expect(emailHint()).toHaveTextContent(
        'Verified on 2 March 2026. This looks like a private address; most DACs require an institutional one.',
      );
      expect(emailHint()!.querySelector('mat-icon')).not.toBeNull();
    });

    it('suggests the LS Login email and the addresses still verified', async () => {
      await setup();
      await user.click(emailField());
      const options = await screen.findAllByRole('option');
      expect(options.map((option) => option.textContent?.trim())).toEqual([
        expect.stringMatching(/^doe@home\.org\s+LS Login email$/),
        expect.stringMatching(
          /^john\.doe@uni-example\.de\s+Verified until 2 March 2099$/,
        ),
      ]);
    });

    it('suggests only the addresses that contain what is typed', async () => {
      await setup();
      await enterEmail('uni');
      const options = await screen.findAllByRole('option');
      expect(options).toHaveLength(1);
      expect(options[0]).toHaveTextContent(VERIFIED_EMAIL.email);
    });

    it('needs no code for an address picked from the suggestions', async () => {
      await setup();
      await user.clear(emailField());
      await user.click(await screen.findByRole('option', { name: /uni-example/ }));
      expect(emailField()).toHaveValue(VERIFIED_EMAIL.email);
      expect(screen.getByText(/Verified on 2 March 2026\./)).toBeVisible();
      expect(codeEntry()).toBeNull();
    });

    it('suggests and accepts an address with a Unicode domain in ASCII', async () => {
      // the access request service gives an internationalized domain in Unicode
      contactEmailList.set([{ ...VERIFIED_EMAIL, email: 'doe@bücher.de' }]);
      await setup();
      await user.clear(emailField());
      await user.click(await screen.findByRole('option', { name: /bcher/ }));
      expect(emailField()).toHaveValue('doe@xn--bcher-kva.de');
      expect(screen.getByText(/Verified on 2 March 2026\./)).toBeVisible();
      expect(codeEntry()).toBeNull();
    });

    it('needs no code for a known address typed in another letter case', async () => {
      await setup();
      await enterEmail('Doe@Home.org');
      expect(codeEntry()).toBeNull();
      await enterEmail('John.Doe@Uni-Example.de ');
      expect(codeEntry()).toBeNull();
    });

    it('asks for a code for another address', async () => {
      await setup();
      await enterEmail(NEW_EMAIL);
      expect(codeEntry()).toBeVisible();
      expect(screen.queryByText(/expired/)).toBeNull();
      await user.click(screen.getByRole('button', { name: 'Send a code' }));
      expect(contactEmailService.sendCode).toHaveBeenCalledWith(NEW_EMAIL);
    });

    it('says when the verification of an address expired', async () => {
      await setup();
      await enterEmail(EXPIRED_EMAIL.email);
      expect(codeEntry()).toBeVisible();
      expect(
        screen.getByText(
          'The verification of this address expired on 6 November 2026.',
        ),
      ).toBeVisible();
    });

    it('asks for a code for every other address if none could be loaded', async () => {
      contactEmailStatus.set('error');
      contactEmailError.set(new Error('not loaded'));
      await setup();
      await enterEmail(VERIFIED_EMAIL.email);
      expect(codeEntry()).toBeVisible();
      await enterEmail('doe@home.org');
      expect(codeEntry()).toBeNull();
    });

    it('keeps the verified addresses while they are fetched again', async () => {
      contactEmailStatus.set('reloading');
      await setup();
      await enterEmail(VERIFIED_EMAIL.email);
      expect(codeEntry()).toBeNull();
      expect(screen.getByText(/Verified on 2 March 2026\./)).toBeVisible();
    });

    it('drops the confirmation of a verified address when it is edited', async () => {
      const verified = { ...VERIFIED_EMAIL, email: NEW_EMAIL };
      contactEmailService.verify.mockImplementation(() => {
        contactEmailList.update((list) => [verified, ...list]);
        return of(verified);
      });
      await setup();
      await enterEmail(NEW_EMAIL);
      await user.click(screen.getByRole('button', { name: 'Send a code' }));
      await user.type(
        screen.getByRole('textbox', { name: 'Code from the email' }),
        'ABC234',
      );
      expect(
        screen.getByText(`Your contact email ${NEW_EMAIL} has been verified.`),
      ).toBeVisible();
      await enterEmail(VERIFIED_EMAIL.email);
      expect(screen.queryByText(/has been verified/)).toBeNull();
    });

    it('confirms no verification while none has been made', async () => {
      await setup();
      await user.clear(emailField());
      expect(screen.queryByText(/has been verified/)).toBeNull();
    });

    it('keeps the autofill of the browser', async () => {
      await setup();
      expect(emailField()).toHaveAttribute('autocomplete', 'email');
    });

    it('offers the verified addresses instead of a code, if there are any', async () => {
      await setup();
      await enterEmail(NEW_EMAIL);
      expect(codeEntry()).toHaveTextContent('one of your verified addresses');
    });

    it('offers only the LS Login email instead of a code without verified addresses', async () => {
      contactEmailList.set([EXPIRED_EMAIL]);
      await setup();
      await enterEmail(NEW_EMAIL);
      expect(codeEntry()).toHaveTextContent('Or use your LS Login email');
      expect(codeEntry()).not.toHaveTextContent('verified addresses');
    });

    it('asks for no code before the address is valid', async () => {
      await setup();
      await enterEmail('john.doe@new-uni');
      expect(codeEntry()).toBeNull();
    });

    it('asks for no code until the verified addresses are known', async () => {
      contactEmailStatus.set('loading');
      await setup();
      await enterEmail(NEW_EMAIL);
      expect(codeEntry()).toBeNull();
    });

    it('starts over when the address is edited', async () => {
      await setup();
      await enterEmail(NEW_EMAIL);
      await user.click(screen.getByRole('button', { name: 'Send a code' }));
      expect(
        screen.getByRole('textbox', { name: 'Code from the email' }),
      ).toBeVisible();
      await user.type(emailField(), 'x');
      expect(screen.queryByRole('textbox', { name: 'Code from the email' })).toBeNull();
      expect(screen.getByRole('button', { name: 'Send a code' })).toBeVisible();
    });

    it('does not send the request with an address that is not verified', async () => {
      await setup();
      await fillRequiredAnswers();
      await enterEmail(NEW_EMAIL);
      await user.click(screen.getByRole('button', { name: 'Send request' }));
      expect(accessRequestService.performAccessRequest).not.toHaveBeenCalled();
      const problems = screen.getByRole('region', { name: /needs attention/ });
      expect(problems).toHaveTextContent(`Contact email: ${UNVERIFIED}`);
    });

    it('does not send the request before the verified addresses are known', async () => {
      contactEmailStatus.set('loading');
      await setup();
      await fillRequiredAnswers();
      await enterEmail(VERIFIED_EMAIL.email);
      await user.click(screen.getByRole('button', { name: 'Send request' }));
      expect(accessRequestService.performAccessRequest).not.toHaveBeenCalled();
      expect(screen.getByRole('region', { name: /needs attention/ })).toHaveTextContent(
        'Your verified addresses are still being loaded.',
      );
    });

    it('sends the request once the address has been verified', async () => {
      const verified = { ...VERIFIED_EMAIL, email: NEW_EMAIL };
      contactEmailService.verify.mockImplementation(() => {
        contactEmailList.update((list) => [verified, ...list]);
        return of(verified);
      });
      await setup();
      await fillRequiredAnswers();
      await enterEmail(NEW_EMAIL);
      await user.click(screen.getByRole('button', { name: 'Send a code' }));
      await user.type(
        screen.getByRole('textbox', { name: 'Code from the email' }),
        'abc234',
      );
      // a complete code is verified at once, upper-cased
      expect(contactEmailService.verify).toHaveBeenCalledWith(NEW_EMAIL, 'ABC234');
      expect(codeEntry()).toBeNull();
      expect(screen.getByText(/Verified on 2 March 2026\./)).toBeVisible();
      // the confirmation takes the focus from the code entry that is gone
      const note = screen.getByRole('status');
      expect(note).toHaveTextContent(
        `Your contact email ${NEW_EMAIL} has been verified.`,
      );
      await waitFor(() => expect(note).toHaveFocus());
      await user.click(screen.getByRole('button', { name: 'Send request' }));
      expect(accessRequestService.performAccessRequest).toHaveBeenCalledWith(
        expect.objectContaining({ email: NEW_EMAIL }),
      );
    });

    it('says so when the access request service finds the address not verified', async () => {
      accessRequestService.performAccessRequest.mockReturnValue(
        throwError(() => new HttpErrorResponse({ status: 409 })),
      );
      vitest.spyOn(console, 'error').mockImplementation(() => undefined);
      await setup();
      await fillRequiredAnswers();
      await enterEmail(VERIFIED_EMAIL.email);
      contactEmailService.load.mockClear();
      await user.click(screen.getByRole('button', { name: 'Send request' }));
      expect(notifier.showError).toHaveBeenCalledWith(
        'Your contact email is not verified. Please verify it with a code, or use your LS Login email.',
      );
      // the verification may have expired meanwhile, as the list fetched again shows
      expect(contactEmailService.load).toHaveBeenCalled();
      expect(screen.getByRole('button', { name: 'Send request' })).toBeEnabled();
    });
  });
});
