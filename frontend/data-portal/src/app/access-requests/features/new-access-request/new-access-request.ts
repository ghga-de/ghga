/**
 * Page with the form for requesting access to a dataset
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { DatePipe, formatDate, Location } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  afterNextRender,
  Component,
  computed,
  effect,
  ElementRef,
  inject,
  Injector,
  input,
  LOCALE_ID,
  OnInit,
  signal,
  untracked,
  viewChild,
} from '@angular/core';
import { email, form, FormField, hidden, validate } from '@angular/forms/signals';
import { MatAutocompleteModule } from '@angular/material/autocomplete';
import { MatButtonModule } from '@angular/material/button';
import { MatCardModule } from '@angular/material/card';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { MatDatepickerModule } from '@angular/material/datepicker';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatIcon } from '@angular/material/icon';
import { MatInputModule } from '@angular/material/input';
import { MatProgressSpinner } from '@angular/material/progress-spinner';
import { MatRadioModule } from '@angular/material/radio';
import { MatSelectModule } from '@angular/material/select';
import { Router, RouterLink } from '@angular/router';
import {
  AccessRequest,
  AccessRequestCreationData,
  AccessRequestForm,
  ContactEmail,
  DataLocation,
  DataLocationLabel,
  EthicsStatus,
  EthicsStatusLabel,
  ResearchPurpose,
  ResearchPurposeLabel,
} from '@app/access-requests/models/access-requests';
import { AccessRequestService } from '@app/access-requests/services/access-request';
import { ContactEmailService } from '@app/access-requests/services/contact-email';
import {
  accessDays,
  earliestEnd,
  endOfDayAfter,
  latestEnd,
} from '@app/access-requests/utils/access-period';
import {
  isPrivateEmail,
  normalizeEmail,
  toAsciiEmail,
} from '@app/access-requests/utils/contact-email';
import { AuthService } from '@app/auth/services/auth';
import { IvaStatePipe } from '@app/ivas/pipes/iva-state-pipe';
import { IvaTypePipe } from '@app/ivas/pipes/iva-type-pipe';
import { IvaService } from '@app/ivas/services/iva';
import { MetadataService } from '@app/metadata/services/metadata';
import { describeDataAccessPolicy } from '@app/metadata/utils/data-access-policy';
import { InstitutionPicker } from '@app/shared/features/institution-picker/institution-picker';
import { HasPendingEdits } from '@app/shared/features/pending-edits';
import { Institution, RorOrganization } from '@app/shared/models/ror';
import { ConfigService } from '@app/shared/services/config';
import { Notifier } from '@app/shared/services/notification';
import { COUNTRIES } from '@app/shared/utils/countries';
import {
  DATE_INPUT_FORMAT_HINT,
  FRIENDLY_DATE_FORMAT,
  localDateToContractIsoUtc,
} from '@app/shared/utils/date-formats';
import { ExternalLink } from '@app/shared/ui/external-link/external-link';
import { FieldHelp } from '@app/shared/ui/field-help/field-help';
import { Paragraphs } from '@app/shared/ui/paragraphs/paragraphs';
import { plainEmail } from '@app/shared/utils/email';
import { checkOrcid } from '@app/shared/utils/orcid';
import { ContactEmailCode } from '../contact-email-code/contact-email-code';
import { EXAMPLES, fieldHelp, PUBLISHED_HINT } from './form-help';

/** The version of the form that the access request service expects */
const FORM_VERSION = 1;

/** The length limit of answers that take a single line */
const MAX_LINE = 150;

/** The most keywords a project can have */
const MAX_KEYWORDS = 5;

/** The longest answer for each text field, as the access request service checks it */
export const MAX_LENGTHS = {
  department: MAX_LINE,
  street: MAX_LINE,
  postcode: MAX_LINE,
  city: MAX_LINE,
  riName: MAX_LINE,
  title: MAX_LINE,
  aims: 1000,
  analysis: 1500,
  keywords: 200,
  laySummary: 1000,
  disease: MAX_LINE,
  purposeDetails: 300,
  ethicsCommittee: MAX_LINE,
  ethicsReference: MAX_LINE,
  ethicsReason: 300,
  cloudProvider: MAX_LINE,
  cloudRegion: MAX_LINE,
  environment: 500,
  dpoName: MAX_LINE,
  itName: MAX_LINE,
  noteToDac: 1000,
} as const;

const REQUIRED_MESSAGE = 'This answer is required.';

/** The messages for the error statuses of sending the request */
const SEND_ERRORS: Record<number, string> = {
  409: 'Your contact email is not verified. Please verify it with a code, or use your LS Login email.',
  422: 'Some answers were not accepted. Please check them and try again.',
};

type YesNo = '' | 'yes' | 'no';

/**
 * The answers as the page holds them, one field per control
 */
interface RequestModel {
  ivaId: string;
  email: string;
  institution: Institution;
  department: string;
  street: string;
  postcode: string;
  city: string;
  country: string;
  isResponsible: YesNo;
  riName: string;
  riEmail: string;
  orcid: string;
  title: string;
  aims: string;
  analysis: string;
  keywords: string;
  laySummary: string;
  purpose: ResearchPurpose | '';
  disease: string;
  purposeDetails: string;
  commercial: YesNo;
  ethicsStatus: EthicsStatus | '';
  ethicsCommittee: string;
  ethicsDate: Date | null;
  ethicsReference: string;
  ethicsReason: string;
  location: DataLocation | '';
  cloudProvider: string;
  cloudRegion: string;
  environment: string;
  securityConfirmed: boolean;
  protectionConcept: YesNo;
  dpoName: string;
  dpoEmail: string;
  itName: string;
  itEmail: string;
  accessStarts: Date | null;
  accessEnds: Date | null;
  noteToDac: string;
}

type FieldName = keyof RequestModel;

/**
 * Whether the contact email may be used for a request: the LS Login email and verified
 * addresses may, other addresses need a code first. Until the verified addresses
 * have been loaded, the status is not known.
 */
type ContactEmailStatus =
  | { kind: 'login' }
  | { kind: 'verified'; verifiedAt: string }
  | { kind: 'unverified'; expiredOn?: string }
  | { kind: 'loading' };

/** An address offered for the contact email: the LS Login email or a verified one */
interface ContactEmailSuggestion {
  email: string;
  /** When the verification expires, or undefined for the LS Login email */
  validUntil?: string;
}

/** The labels of the fields, as the error summary names them */
const FIELD_LABELS: Record<FieldName, string> = {
  ivaId: 'Verification address',
  email: 'Contact email',
  institution: 'Institution',
  department: 'Department or group',
  street: 'Street and number',
  postcode: 'Postcode',
  city: 'City',
  country: 'Country',
  isResponsible: 'Responsible investigator',
  riName: 'Responsible investigator: name',
  riEmail: 'Responsible investigator: email',
  orcid: 'ORCID',
  title: 'Project title',
  aims: 'Specific aims',
  analysis: 'Analysis plan and use of results',
  keywords: 'Keywords',
  laySummary: 'Lay summary',
  purpose: 'Primary purpose',
  disease: 'Disease',
  purposeDetails: 'Details on the purpose',
  commercial: 'Commercial use',
  ethicsStatus: 'Ethics approval',
  ethicsCommittee: 'Ethics committee',
  ethicsDate: 'Approval date',
  ethicsReference: 'Reference number',
  ethicsReason: 'Why ethics approval is not required',
  location: 'Where the data is processed',
  cloudProvider: 'Cloud provider',
  cloudRegion: 'Cloud region',
  environment: 'Location and specification of the environment',
  securityConfirmed: 'Data security',
  protectionConcept: 'Data protection concept',
  dpoName: 'Data protection officer: name',
  dpoEmail: 'Data protection officer: email',
  itName: 'IT security officer: name',
  itEmail: 'IT security officer: email',
  accessStarts: 'Project start',
  accessEnds: 'Project end',
  noteToDac: 'Note to the DAC',
};

/** The elements holding the radio buttons of a field, to focus them */
const CHOICE_GROUP_IDS: Partial<Record<FieldName, string>> = {
  ivaId: 'iva-group',
  isResponsible: 'responsible-group',
  commercial: 'commercial-group',
  protectionConcept: 'protection-concept-group',
};

/**
 * Make a validator for a text answer
 * @param maxLength - the most characters the answer may have
 * @param optional - whether the answer may be left empty
 */
function text(maxLength: number, optional = false) {
  return ({ value }: { value: () => string }) => {
    const answer = value();
    if (!optional && !answer.trim())
      return { kind: 'required', message: REQUIRED_MESSAGE };
    if (answer.length > maxLength) {
      return {
        kind: 'maxLength',
        message: `Please use at most ${maxLength} characters.`,
      };
    }
    return null;
  };
}

/**
 * Validator for a choice that must be made
 * @param context - the field context
 * @param context.value - the chosen value
 * @returns a required error if nothing has been chosen
 */
function chosen({ value }: { value: () => unknown }) {
  return value() ? null : { kind: 'required', message: REQUIRED_MESSAGE };
}

/**
 * Validator that requires a dot in the domain of an email address.
 * Angular's email rule accepts a domain without one, but the email type of the
 * access request service does not.
 * @param context - the field context
 * @param context.value - the email address
 * @returns an email error if the domain has no dot
 */
function dottedDomain({ value }: { value: () => string }) {
  const domain = value().split('@')[1];
  return !domain || /^[^.]+(\.[^.]+)+$/.test(domain)
    ? null
    : { kind: 'email', message: 'Please enter a valid email address.' };
}

/**
 * Take the answers that belong to the requester and their institution from an
 * earlier request, never those about the project. The confirmation of data
 * security is not taken either, since it must be given again for each request.
 * @param form - the answers to the earlier request
 * @returns the answers to copy into the new request
 */
function answersToCopy(form: AccessRequestForm): Partial<RequestModel> {
  const { requester, data_handling: handling } = form;
  const investigator = requester.responsible_investigator;
  return {
    institution: { ...requester.institution },
    department: requester.department ?? '',
    street: requester.street,
    postcode: requester.postcode,
    city: requester.city,
    country: COUNTRIES.some((c) => c.code === requester.country)
      ? requester.country
      : '',
    isResponsible: requester.is_responsible_investigator ? 'yes' : 'no',
    riName: investigator?.name ?? '',
    riEmail: investigator?.email ?? '',
    orcid: requester.orcid ?? '',
    location: handling.location,
    cloudProvider: handling.cloud_provider ?? '',
    cloudRegion: handling.cloud_region ?? '',
    environment: handling.environment,
    protectionConcept: handling.has_data_protection_concept ? 'yes' : 'no',
    dpoName: handling.dpo.name,
    dpoEmail: handling.dpo.email,
    itName: handling.it_security.name ?? '',
    itEmail: handling.it_security.email,
  };
}

/**
 * Check whether an answer is still the one copied from an earlier request
 * @param answer - the current answer
 * @param copied - the copied answer
 * @returns true if the copied answer is not empty and has not been changed
 */
function isCopied(answer: unknown, copied: unknown): boolean {
  if (answer && copied && typeof answer === 'object' && typeof copied === 'object') {
    const [a, b] = [answer as Institution, copied as Institution];
    return !!b.name && a.name === b.name && a.ror_id === b.ror_id;
  }
  return !!copied && answer === copied;
}

/**
 * Get the answer as text, or null if it is empty
 * @param answer - the answer as entered
 */
function optional(answer: string): string | null {
  return answer.trim() || null;
}

/**
 * Split the keywords as entered at their commas
 * @param keywords - the keywords as entered
 * @returns the non-empty keywords
 */
function splitKeywords(keywords: string): string[] {
  return keywords
    .split(',')
    .map((keyword) => keyword.trim())
    .filter(Boolean);
}

/**
 * The page on which a user requests access to a dataset, by filling in the access request form.
 * A user without an independent verification address (IVA) is asked to add one first.
 */
@Component({
  selector: 'app-new-access-request',
  imports: [
    ContactEmailCode,
    DatePipe,
    ExternalLink,
    FieldHelp,
    FormField,
    InstitutionPicker,
    IvaStatePipe,
    IvaTypePipe,
    MatAutocompleteModule,
    MatButtonModule,
    MatCardModule,
    MatCheckboxModule,
    MatDatepickerModule,
    MatFormFieldModule,
    MatIcon,
    MatInputModule,
    MatProgressSpinner,
    MatRadioModule,
    MatSelectModule,
    Paragraphs,
    RouterLink,
  ],
  providers: [MetadataService],
  templateUrl: './new-access-request.html',
  styleUrl: './new-access-request.scss',
})
export class NewAccessRequest implements OnInit, HasPendingEdits {
  #auth = inject(AuthService);
  #config = inject(ConfigService);
  #ivaService = inject(IvaService);
  #metadata = inject(MetadataService);
  #accessRequestService = inject(AccessRequestService);
  #contactEmails = inject(ContactEmailService);
  #notification = inject(Notifier);
  #router = inject(Router);
  #location = inject(Location);
  #host = inject<ElementRef<HTMLElement>>(ElementRef);
  #injector = inject(Injector);
  #locale = inject(LOCALE_ID);

  /** Whether the user came from another page of the portal, to which leaving returns */
  #cameFromPortal = !!this.#router.currentNavigation()?.previousNavigation;

  /** Route parameter: the ID of the dataset */
  id = input.required<string>();

  private errorBox = viewChild<ElementRef<HTMLElement>>('errorBox');
  private verifiedNoteElement = viewChild<ElementRef<HTMLElement>>('verifiedNote');

  protected readonly countries = COUNTRIES;
  protected readonly purposes = Object.entries(ResearchPurposeLabel);
  protected readonly ethicsStatuses = Object.entries(EthicsStatusLabel);
  protected readonly locations = Object.entries(DataLocationLabel);
  protected readonly maxLengths = MAX_LENGTHS;
  protected readonly dateInputFormatHint = DATE_INPUT_FORMAT_HINT;
  protected readonly friendlyDateFormat = FRIENDLY_DATE_FORMAT;
  protected readonly examples = EXAMPLES;
  protected readonly publishedHint = PUBLISHED_HINT;
  protected readonly ResearchPurpose = ResearchPurpose;
  protected readonly EthicsStatus = EthicsStatus;
  protected readonly DataLocation = DataLocation;

  protected fullName = this.#auth.fullName;

  /** The dataset that access is requested to, once it has been loaded */
  protected dataset = computed(() => {
    const details = this.#metadata.datasetDetails;
    if (details.error() || details.isLoading()) return undefined;
    const dataset = details.value();
    return dataset?.accession === this.id() ? dataset : undefined;
  });
  protected datasetLoading = computed(() => this.#metadata.datasetDetails.isLoading());

  /** The data access policy of the dataset, with its data use terms readable */
  protected dap = computed(() => {
    const dataset = this.dataset();
    return dataset ? describeDataAccessPolicy(dataset.data_access_policy) : undefined;
  });

  /** The email address of the data access committee, usable as written */
  protected dacEmail = computed(() => {
    const dap = this.dap();
    return dap ? plainEmail(dap.data_access_committee.email) : '';
  });

  /** The IVAs of the user, one of which must be chosen */
  protected ivas = computed(() =>
    this.#ivaService.userIvas.error() ? [] : this.#ivaService.userIvas.value(),
  );
  protected ivasLoading = computed(() => this.#ivaService.userIvas.isLoading());
  protected ivasError = computed(() => !!this.#ivaService.userIvas.error());

  /** Midnight at the start of today */
  protected readonly today = (() => {
    const date = new Date();
    date.setHours(0, 0, 0, 0);
    return date;
  })();

  /** The earliest start of the access */
  protected minStart = this.today;

  /** The latest start of the access */
  protected maxStart = endOfDayAfter(this.today, this.#config.accessUpfrontMaxDays - 1);

  protected model = signal<RequestModel>({
    ivaId: '',
    email: this.#auth.email() ?? '',
    institution: { name: '', ror_id: null },
    department: '',
    street: '',
    postcode: '',
    city: '',
    country: '',
    isResponsible: 'yes',
    riName: '',
    riEmail: '',
    orcid: '',
    title: '',
    aims: '',
    analysis: '',
    keywords: '',
    laySummary: '',
    purpose: '',
    disease: '',
    purposeDetails: '',
    commercial: '',
    ethicsStatus: '',
    ethicsCommittee: '',
    ethicsDate: null,
    ethicsReference: '',
    ethicsReason: '',
    location: '',
    cloudProvider: '',
    cloudRegion: '',
    environment: '',
    securityConfirmed: false,
    protectionConcept: '',
    dpoName: '',
    dpoEmail: '',
    itName: '',
    itEmail: '',
    accessStarts: this.today,
    accessEnds: endOfDayAfter(this.today, this.#config.defaultAccessDurationDays - 1),
    noteToDac: '',
  });

  /** The earliest end of the access, for the chosen start */
  protected minEnd = computed(() => {
    const start = this.model().accessStarts;
    if (!start) return undefined;
    return earliestEnd(start, this.#config.accessGrantMinDays);
  });

  /** The latest end of the access, for the chosen start */
  protected maxEnd = computed(() => {
    const start = this.model().accessStarts;
    if (!start) return undefined;
    return latestEnd(start, this.#config.accessGrantMaxDays);
  });

  /** The label of the button that sets the latest end */
  protected maxEndLabel =
    this.#config.accessGrantMaxDays === 730
      ? '2 years'
      : `${this.#config.accessGrantMaxDays} days`;

  /** The help text of each field */
  protected readonly help = fieldHelp(this.maxEndLabel);

  /** The newest earlier request of the user with answers to the form, which can be copied */
  protected earlierRequest = computed(() => {
    const requests = this.#accessRequestService.userAccessRequests;
    if (requests.error() || requests.isLoading()) return undefined;
    return requests
      .value()
      .filter((request) => request.form)
      .reduce<AccessRequest | undefined>(
        (newest, request) =>
          !newest ||
          Date.parse(request.request_created) > Date.parse(newest.request_created)
            ? request
            : newest,
        undefined,
      );
  });

  /** Whether the answers of the earlier request are offered, copied or declined */
  protected reuse = signal<'offered' | 'copied' | 'declined'>('offered');

  /** The answers copied from the earlier request */
  #copiedAnswers = signal<Partial<RequestModel>>({});

  /** The fields that still hold the answer copied from the earlier request */
  protected copied = computed(() => {
    const model = this.model();
    const copied: Partial<Record<FieldName, boolean>> = {};
    for (const [name, value] of Object.entries(this.#copiedAnswers())) {
      const field = name as FieldName;
      copied[field] = isCopied(model[field], value);
    }
    return copied;
  });

  /** The verified contact emails of the user, including expired ones */
  #verifiedEmails = computed(() => {
    const contactEmails = this.#contactEmails.contactEmails;
    return contactEmails.error() ? [] : contactEmails.value();
  });

  /** Whether the contact email may be used, or needs a code first */
  protected contactEmailStatus = computed<ContactEmailStatus>(() => {
    const email = normalizeEmail(this.model().email);
    if (email && email === normalizeEmail(this.#auth.email() ?? '')) {
      return { kind: 'login' };
    }
    const status = this.#contactEmails.contactEmails.status();
    if (status === 'idle' || status === 'loading') return { kind: 'loading' };
    const known = this.#verifiedEmails().find(
      (entry) => normalizeEmail(entry.email) === email,
    );
    if (!known) return { kind: 'unverified' };
    return Date.parse(known.valid_until) > Date.now()
      ? { kind: 'verified', verifiedAt: known.verified_at }
      : { kind: 'unverified', expiredOn: known.valid_until };
  });

  /** The LS Login email and the verified addresses that have not expired */
  #usableEmails = computed<ContactEmailSuggestion[]>(() => {
    // in ASCII, which the email check of the form accepts
    const login = this.#auth.email();
    const usable: ContactEmailSuggestion[] = login
      ? [{ email: toAsciiEmail(login) }]
      : [];
    const now = Date.now();
    for (const { email, valid_until } of this.#verifiedEmails()) {
      if (
        Date.parse(valid_until) > now &&
        normalizeEmail(email) !== normalizeEmail(login ?? '')
      ) {
        usable.push({ email: toAsciiEmail(email), validUntil: valid_until });
      }
    }
    return usable;
  });

  /** Whether the user has verified addresses that have not expired */
  protected hasVerifiedEmails = computed(() =>
    this.#usableEmails().some(({ validUntil }) => validUntil),
  );

  /**
   * The addresses offered for the contact email: all usable ones while the field
   * holds one of them, else those that contain what has been typed
   */
  protected contactEmailSuggestions = computed<ContactEmailSuggestion[]>(() => {
    const suggestions = this.#usableEmails();
    const typed = normalizeEmail(this.model().email);
    if (!typed || suggestions.some(({ email }) => normalizeEmail(email) === typed)) {
      return suggestions;
    }
    return suggestions.filter(({ email }) => normalizeEmail(email).includes(typed));
  });

  protected requestForm = form(this.model, (p) => {
    validate(p.ivaId, chosen);
    validate(p.email, text(MAX_LINE));
    email(p.email, { message: 'Please enter a valid email address.' });
    validate(p.email, dottedDomain);
    // the access request service rejects a request with an unverified contact email
    validate(p.email, () => {
      switch (this.contactEmailStatus().kind) {
        case 'unverified':
          return {
            kind: 'unverified',
            message:
              'Please verify this address with a code, or use your LS Login email.',
          };
        case 'loading':
          return {
            kind: 'unverified',
            message: 'Your verified addresses are still being loaded.',
          };
        default:
          return null;
      }
    });

    validate(p.institution, ({ value }) =>
      text(MAX_LINE)({ value: () => value().name }),
    );
    validate(p.department, text(MAX_LINE, true));
    validate(p.street, text(MAX_LINE));
    validate(p.postcode, text(MAX_LINE));
    validate(p.city, text(MAX_LINE));
    validate(p.country, chosen);
    validate(p.isResponsible, chosen);
    hidden(p.riName, { when: ({ valueOf }) => valueOf(p.isResponsible) !== 'no' });
    hidden(p.riEmail, { when: ({ valueOf }) => valueOf(p.isResponsible) !== 'no' });
    validate(p.riName, text(MAX_LINE));
    validate(p.riEmail, text(MAX_LINE));
    email(p.riEmail, { message: 'Please enter a valid email address.' });
    validate(p.riEmail, dottedDomain);
    validate(p.orcid, ({ value }) => {
      if (!value().trim()) return null;
      const check = checkOrcid(value());
      if (check.error === 'format') {
        return {
          kind: 'orcid',
          message: 'An ORCID has 16 digits, like 0000-0002-1825-0097.',
        };
      }
      if (check.error === 'checksum') {
        return {
          kind: 'orcid',
          message:
            "This ORCID has a typo somewhere: the last character doesn't match the others.",
        };
      }
      return null;
    });

    validate(p.title, text(MAX_LENGTHS.title));
    validate(p.aims, text(MAX_LENGTHS.aims));
    validate(p.analysis, text(MAX_LENGTHS.analysis));
    validate(p.keywords, ({ value }) => {
      if (splitKeywords(value()).length > MAX_KEYWORDS) {
        return {
          kind: 'maxKeywords',
          message: `Please give at most ${MAX_KEYWORDS} keywords.`,
        };
      }
      // the access request service limits the keywords as joined with commas
      return text(
        MAX_LENGTHS.keywords,
        true,
      )({
        value: () => splitKeywords(value()).join(', '),
      });
    });
    validate(p.laySummary, text(MAX_LENGTHS.laySummary));
    validate(p.purpose, chosen);
    hidden(p.disease, {
      when: ({ valueOf }) => valueOf(p.purpose) !== ResearchPurpose.DS,
    });
    validate(p.disease, text(MAX_LENGTHS.disease));
    // a purpose of Other says nothing on its own, so it needs the details
    validate(p.purposeDetails, (context) =>
      text(
        MAX_LENGTHS.purposeDetails,
        context.valueOf(p.purpose) !== ResearchPurpose.OTHER,
      )(context),
    );
    validate(p.commercial, chosen);

    validate(p.ethicsStatus, chosen);
    hidden(p.ethicsCommittee, {
      when: ({ valueOf }) => valueOf(p.ethicsStatus) !== EthicsStatus.approved,
    });
    hidden(p.ethicsDate, {
      when: ({ valueOf }) => valueOf(p.ethicsStatus) !== EthicsStatus.approved,
    });
    hidden(p.ethicsReference, {
      when: ({ valueOf }) => valueOf(p.ethicsStatus) !== EthicsStatus.approved,
    });
    validate(p.ethicsCommittee, text(MAX_LENGTHS.ethicsCommittee));
    validate(p.ethicsDate, ({ value }) => {
      const date = value();
      if (!date) return { kind: 'required', message: 'Please choose a valid date.' };
      if (date > new Date()) {
        return {
          kind: 'maxDate',
          message: 'The approval date cannot be in the future.',
        };
      }
      return null;
    });
    validate(p.ethicsReference, text(MAX_LENGTHS.ethicsReference));
    hidden(p.ethicsReason, {
      when: ({ valueOf }) => valueOf(p.ethicsStatus) !== EthicsStatus.not_required,
    });
    validate(p.ethicsReason, text(MAX_LENGTHS.ethicsReason));

    validate(p.location, chosen);
    hidden(p.cloudProvider, {
      when: ({ valueOf }) => valueOf(p.location) !== DataLocation.cloud,
    });
    hidden(p.cloudRegion, {
      when: ({ valueOf }) => valueOf(p.location) !== DataLocation.cloud,
    });
    validate(p.cloudProvider, text(MAX_LENGTHS.cloudProvider));
    validate(p.cloudRegion, text(MAX_LENGTHS.cloudRegion));
    validate(p.environment, text(MAX_LENGTHS.environment));
    validate(p.protectionConcept, chosen);
    validate(p.dpoName, text(MAX_LENGTHS.dpoName));
    validate(p.dpoEmail, text(MAX_LINE));
    email(p.dpoEmail, { message: 'Please enter a valid email address.' });
    validate(p.dpoEmail, dottedDomain);
    validate(p.itName, text(MAX_LENGTHS.itName, true));
    validate(p.itEmail, text(MAX_LINE));
    email(p.itEmail, { message: 'Please enter a valid email address.' });
    validate(p.itEmail, dottedDomain);

    validate(p.accessStarts, ({ value }) => {
      const date = value();
      if (!date)
        return { kind: 'required', message: 'Please choose a valid start date.' };
      if (date < this.minStart) {
        return { kind: 'minDate', message: 'The access cannot start in the past.' };
      }
      if (date > this.maxStart) {
        return { kind: 'maxDate', message: 'Please choose an earlier start date.' };
      }
      return null;
    });
    validate(p.accessEnds, ({ value, valueOf }) => {
      const date = value();
      const start = valueOf(p.accessStarts);
      if (!date)
        return { kind: 'required', message: 'Please choose a valid end date.' };
      if (!start) return null;
      const days = accessDays(start, date);
      if (days < this.#config.accessGrantMinDays) {
        return { kind: 'minDate', message: 'Please choose a later end date.' };
      }
      if (days > this.#config.accessGrantMaxDays) {
        return {
          kind: 'maxDate',
          message: `Access can last at most ${this.maxEndLabel}. Please choose an earlier end date.`,
        };
      }
      return null;
    });

    validate(p.noteToDac, text(MAX_LENGTHS.noteToDac, true));
  });

  /** Whether the page slides in or out, as detail pages do */
  protected showTransition = signal(false);

  /** Whether sending has been tried, after which the error summary is shown */
  protected sendTried = signal(false);

  /** Whether the request is being sent */
  protected isSending = signal(false);

  /** Whether the request has been sent */
  #sent = false;

  /**
   * The first problem of each field that needs attention, in the order of the form.
   * Errors without a message come from the controls themselves, such as the limits
   * of a date picker, and are covered by the rules of the form with a message.
   */
  protected problems = computed(() => {
    const seen = new Set<string>();
    return this.requestForm()
      .errorSummary()
      .flatMap((error) => {
        if (!error.message) return [];
        const field = error.fieldTree();
        const name = field.keyInParent() as FieldName;
        if (seen.has(name)) return [];
        seen.add(name);
        const label = FIELD_LABELS[name] ?? name;
        const summary =
          error.kind === 'required' ? label : `${label}: ${error.message}`;
        return [{ name, summary, message: error.message, field }];
      });
  });

  /** The error message to show at each touched field */
  protected errors = computed(() => {
    const messages: Partial<Record<FieldName, string>> = {};
    for (const { name, message, field } of this.problems()) {
      if (field.touched()) messages[name] = message;
    }
    return messages;
  });

  /** The heading of the error summary */
  protected problemsHeading = computed(() => {
    const count = this.problems().length;
    return `${count === 1 ? 'One answer needs' : `${count} answers need`} attention before you can send the request.`;
  });

  /**
   * The contact email to verify with a code, if it is a valid address
   * that is neither the LS Login email nor verified
   */
  protected emailToVerify = computed(() => {
    const status = this.contactEmailStatus();
    if (status.kind !== 'unverified') return undefined;
    const valid = this.requestForm
      .email()
      .errors()
      .every((error) => error.kind === 'unverified');
    return valid
      ? { email: this.model().email.trim(), expiredOn: status.expiredOn }
      : undefined;
  });

  /**
   * The hint under the contact email, saying why it may be used, and a warning
   * shown in its own colour if the address looks private
   */
  protected emailHint = computed(() => {
    const status = this.contactEmailStatus();
    const warning = isPrivateEmail(this.model().email)
      ? status.kind === 'login'
        ? 'It looks private; most DACs require an institutional address, which you can use instead.'
        : 'This looks like a private address; most DACs require an institutional one.'
      : '';
    let text: string;
    if (status.kind === 'login') {
      text = warning
        ? 'Your LS Login email.'
        : 'Your LS Login email. You can use another address instead; most DACs require an institutional one.';
    } else if (status.kind === 'verified') {
      const date = formatDate(status.verifiedAt, FRIENDLY_DATE_FORMAT, this.#locale);
      text = warning
        ? `Verified on ${date}.`
        : `Verified on ${date}. Most DACs require an institutional address.`;
    } else {
      text = warning
        ? ''
        : 'Most DACs require an institutional address rather than a private one.';
    }
    return { text, warning };
  });

  /** The address just verified with a code, in lower case */
  #justVerified = signal('');

  /** Says that the contact email has just been verified, while it is unchanged */
  protected verifiedNote = computed(() => {
    const email = this.model().email;
    const verified = this.#justVerified();
    return verified && verified === normalizeEmail(email)
      ? `Your contact email ${email.trim()} has been verified.`
      : '';
  });

  /** The ORCID in its canonical form, if it is valid */
  protected orcid = computed(() => checkOrcid(this.model().orcid).orcid);

  /** The planned length of the access in months, if both dates are valid */
  protected durationMonths = computed(() => {
    const { accessStarts, accessEnds } = this.model();
    if (!accessStarts || !accessEnds || this.requestForm.accessEnds().invalid()) {
      return undefined;
    }
    return Math.round((accessEnds.getTime() - accessStarts.getTime()) / 864e5 / 30.44);
  });

  /** An example of an ethics committee, based on the institution */
  protected ethicsCommitteeExample = computed(() => {
    const institution = this.model().institution.name.trim();
    return institution ? `e.g. Ethics committee of ${institution}` : '';
  });

  /** City and country as last filled in from a ROR record, to be replaced by the next one */
  #filledFromRor = { city: '', country: '' };

  /** Choose the IVA if the user has only one */
  #chooseOnlyIva = effect(() => {
    const ivas = this.ivas();
    if (ivas.length === 1 && !untracked(this.model).ivaId) {
      this.model.update((m) => ({ ...m, ivaId: ivas[0].id }));
    }
  });

  /** @inheritdoc */
  ngOnInit(): void {
    this.showTransition.set(true);
    setTimeout(() => this.showTransition.set(false), 300);
    this.#ivaService.loadUserIvas();
    this.#contactEmails.load();
    this.#metadata.loadDatasetDetails(this.id());
  }

  /** @inheritdoc */
  hasPendingEdits(): boolean {
    return !this.#sent && this.requestForm().dirty();
  }

  /**
   * Fill in city and country from the ROR record of the picked institution,
   * unless the user has entered other ones
   * @param org - the picked organization
   */
  protected institutionPicked(org: RorOrganization): void {
    const filled = this.#filledFromRor;
    const country = this.countries.some((c) => c.code === org.country)
      ? org.country
      : '';
    this.model.update((m) => ({
      ...m,
      city: org.city && (!m.city || m.city === filled.city) ? org.city : m.city,
      country:
        country && (!m.country || m.country === filled.country) ? country : m.country,
    }));
    this.#filledFromRor = { city: org.city, country };
  }

  /**
   * Confirm a verified contact email where the code entry was, and move the focus there
   * @param verified - the address as the access request service verified it
   */
  protected contactEmailVerified(verified: ContactEmail): void {
    this.#justVerified.set(normalizeEmail(verified.email));
    afterNextRender(() => this.verifiedNoteElement()?.nativeElement.focus(), {
      injector: this.#injector,
    });
  }

  /**
   * Fill in the answers about the requester and the data handling from the earlier request
   */
  protected copyAnswers(): void {
    const form = this.earlierRequest()?.form;
    if (!form) return;
    const answers = answersToCopy(form);
    this.model.update((m) => ({ ...m, ...answers }));
    this.#copiedAnswers.set(answers);
    // city and country belong to the copied institution, like those filled in from ROR
    this.#filledFromRor = { city: answers.city ?? '', country: answers.country ?? '' };
    this.reuse.set('copied');
  }

  /**
   * Let the access end some time after it starts
   * @param years - the number of years, or undefined for the longest access possible
   */
  protected setEnd(years?: number): void {
    const start = this.model().accessStarts;
    const maxEnd = this.maxEnd();
    if (!start || !maxEnd) return;
    let end = maxEnd;
    if (years) {
      end = new Date(start);
      end.setHours(23, 59, 59, 999);
      end.setFullYear(end.getFullYear() + years);
      end.setDate(end.getDate() - 1);
      if (end > maxEnd) end = maxEnd;
    }
    this.requestForm.accessEnds().value.set(end);
    this.requestForm.accessEnds().markAsTouched();
  }

  /**
   * Move the focus to a field named in the error summary
   * @param name - the name of the field
   */
  protected focusField(name: FieldName): void {
    const groupId = CHOICE_GROUP_IDS[name];
    if (!groupId) {
      this.requestForm[name]().focusBoundControl();
      return;
    }
    // radio groups and checkboxes register no focus handler with the form
    const host = this.#host.nativeElement;
    const input =
      host.querySelector<HTMLInputElement>(`#${groupId} input:checked`) ??
      host.querySelector<HTMLInputElement>(`#${groupId} input`);
    input?.focus();
  }

  /**
   * Leave the page, back to where the user came from or else to the dataset
   */
  #leave(): void {
    this.showTransition.set(true);
    setTimeout(() => {
      if (this.#cameFromPortal) {
        this.#location.back();
      } else {
        this.#router.navigate(['/dataset', this.id()], { replaceUrl: true });
      }
    });
  }

  /**
   * Send the request if every answer is valid, or else show what needs attention
   * @param event - the submit event of the form, whose default is prevented
   */
  protected send(event: Event): void {
    event.preventDefault();
    if (this.isSending()) return;
    this.sendTried.set(true);
    this.requestForm().markAsTouched();
    if (!this.requestForm().valid()) {
      afterNextRender(() => this.errorBox()?.nativeElement.focus(), {
        injector: this.#injector,
      });
      return;
    }
    const userId = this.#auth.user()?.id;
    if (!userId) {
      this.#notification.showError('Please log in again to send your request.');
      return;
    }
    this.isSending.set(true);
    this.#accessRequestService.performAccessRequest(this.#payload(userId)).subscribe({
      next: () => {
        this.#sent = true;
        this.#notification.showSuccess(
          'Your access request has been submitted successfully.',
        );
        this.#leave();
      },
      error: (err) => {
        console.error(err);
        this.isSending.set(false);
        const status = err instanceof HttpErrorResponse ? err.status : undefined;
        if (status === 409) {
          // the verification may have expired since the page was loaded
          this.#contactEmails.load();
        }
        this.#notification.showError(
          (status && SEND_ERRORS[status]) ||
            'Your access request could not be submitted. Please try again later.',
        );
      },
    });
  }

  /**
   * Leave the page without sending the request (the guard asks first if answers would be lost)
   */
  protected cancel(): void {
    this.#leave();
  }

  /**
   * Build the access request from the answers
   * @param userId - the ID of the current user
   */
  #payload(userId: string): AccessRequestCreationData {
    const m = this.model();
    const responsible = m.isResponsible === 'yes';
    const approved = m.ethicsStatus === EthicsStatus.approved;
    const cloud = m.location === DataLocation.cloud;
    const accessForm: AccessRequestForm = {
      version: FORM_VERSION,
      requester: {
        institution: { name: m.institution.name.trim(), ror_id: m.institution.ror_id },
        department: optional(m.department),
        street: m.street.trim(),
        postcode: m.postcode.trim(),
        city: m.city.trim(),
        country: m.country,
        is_responsible_investigator: responsible,
        responsible_investigator: responsible
          ? null
          : { name: m.riName.trim(), email: m.riEmail.trim() },
        orcid: checkOrcid(m.orcid).orcid ?? null,
      },
      project: {
        title: m.title.trim(),
        aims: m.aims.trim(),
        analysis: m.analysis.trim(),
        keywords: splitKeywords(m.keywords),
        lay_summary: m.laySummary.trim(),
        purpose: m.purpose as ResearchPurpose,
        purpose_details: m.purposeDetails.trim() || null,
        disease: m.purpose === ResearchPurpose.DS ? m.disease.trim() : null,
        commercial: m.commercial === 'yes',
      },
      ethics: {
        status: m.ethicsStatus as EthicsStatus,
        committee: approved ? m.ethicsCommittee.trim() : null,
        approval_date:
          approved && m.ethicsDate ? localDateToContractIsoUtc(m.ethicsDate) : null,
        reference: approved ? m.ethicsReference.trim() : null,
        reason_not_required:
          m.ethicsStatus === EthicsStatus.not_required ? m.ethicsReason.trim() : null,
      },
      data_handling: {
        location: m.location as DataLocation,
        cloud_provider: cloud ? m.cloudProvider.trim() : null,
        cloud_region: cloud ? m.cloudRegion.trim() : null,
        environment: m.environment.trim(),
        security_confirmed: m.securityConfirmed,
        has_data_protection_concept: m.protectionConcept === 'yes',
        dpo: { name: m.dpoName.trim(), email: m.dpoEmail.trim() },
        it_security: { name: optional(m.itName), email: m.itEmail.trim() },
      },
    };
    return {
      user_id: userId,
      iva_id: m.ivaId,
      dataset_id: this.id(),
      email: m.email.trim(),
      request_text: m.noteToDac.trim(),
      access_starts: localDateToContractIsoUtc(m.accessStarts!),
      access_ends: localDateToContractIsoUtc(m.accessEnds!, true),
      form: accessForm,
    };
  }
}
