/**
 * The answers to an access request form, arranged for reading
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import {
  AccessRequestForm,
  DataLocationLabel,
  EthicsStatusLabel,
  ResearchPurposeLabel,
} from '@app/access-requests/models/access-requests';
import { countryName } from '@app/shared/utils/countries';

/**
 * One answer, under the label of its question
 */
export interface FormAnswer {
  label: string;
  value: string;
  /** Whether the answer is a free text that may take several lines */
  paragraph?: boolean;
  /** Whether the answer is a timestamp that stands for a day */
  date?: boolean;
  /** An email address, shown in parentheses after the value, or alone without one */
  email?: string;
  /** A web page about the answer, such as its registry record */
  link?: string;
}

/**
 * The answers of one section of the form
 */
export interface FormAnswerSection {
  title: string;
  answers: FormAnswer[];
}

/** The statement that the requester confirms about data security */
export const SECURITY_STATEMENT =
  "The data stays encrypted at rest, is processed only on systems under my institution's IT security policy, and is accessible only to me.";

/**
 * Show a yes/no answer
 * @param value - the answer
 * @returns "Yes" or "No"
 */
function yesNo(value: boolean): string {
  return value ? 'Yes' : 'No';
}

/**
 * Make one answer of the name and email address of a person
 * @param label - the label of the answer
 * @param contact - the name and email address, either of which may be missing
 * @returns the answer
 */
function person(
  label: string,
  contact: { name: string | null; email: string } | null,
): { label: string; value: string | null; email?: string } {
  return { label, value: contact?.name ?? null, email: contact?.email || undefined };
}

/**
 * Make a section, leaving out the questions that have no answer
 * @param title - the title of the section
 * @param answers - the answers, with an empty value where there is no answer
 */
function section(
  title: string,
  answers: (Omit<FormAnswer, 'value'> & { value: string | null | undefined })[],
): FormAnswerSection {
  return {
    title,
    answers: answers
      .filter((answer) => answer.value?.trim() || answer.email)
      .map((answer) => ({
        ...answer,
        value: answer.value?.trim() ? answer.value : '',
      })),
  };
}

/**
 * Arrange the answers of an access request form in the sections and with the labels
 * of the form, as the data steward's email lists them.
 * The contact data and the access period are fields of the access request that
 * are shown with it, and so is the note to the DAC unless it is passed here.
 * @param form - the answers to the form
 * @param noteToDac - the note to the DAC, to be shown with the answers
 * @returns the sections that have answers
 */
export function formAnswerSections(
  form: AccessRequestForm,
  noteToDac?: string,
): FormAnswerSection[] {
  const { requester, project, ethics, data_handling: handling } = form;
  const investigator = requester.responsible_investigator;
  return [
    section('You', [
      {
        label: 'Institution',
        value: requester.institution.name,
        link: requester.institution.ror_id ?? undefined,
      },
      { label: 'Department or group', value: requester.department },
      { label: 'Street and number', value: requester.street },
      { label: 'Postcode', value: requester.postcode },
      { label: 'City', value: requester.city },
      { label: 'Country', value: countryName(requester.country) },
      {
        label:
          'Are you legally responsible for this project (responsible investigator)?',
        value: requester.is_responsible_investigator
          ? 'Yes'
          : 'No, I work under a responsible investigator',
      },
      person('Responsible investigator', investigator),
      {
        label: 'ORCID',
        value: requester.orcid,
        link: requester.orcid ? `https://orcid.org/${requester.orcid}` : undefined,
      },
    ]),
    section('Project', [
      { label: 'Project title', value: project.title },
      { label: 'Specific aims', value: project.aims, paragraph: true },
      {
        label: 'Analysis plan and use of results',
        value: project.analysis,
        paragraph: true,
      },
      { label: 'Keywords', value: project.keywords.join(', ') },
      { label: 'Lay summary', value: project.lay_summary, paragraph: true },
      {
        label:
          'GHGA may use the title, my institution and the lay summary for reporting purposes.',
        value: yesNo(project.reporting_consent),
      },
      {
        label: 'Primary purpose',
        value: `${ResearchPurposeLabel[project.purpose] ?? project.purpose} (${project.purpose})`,
      },
      { label: 'Disease', value: project.disease },
      {
        label: 'Details on the purpose',
        value: project.purpose_details,
        paragraph: true,
      },
      {
        label:
          'Is the project for-profit, or funded or carried out with a commercial partner?',
        value: yesNo(project.commercial),
      },
    ]),
    section('Ethics', [
      {
        label: 'Ethics approval for this project',
        value: EthicsStatusLabel[ethics.status] ?? ethics.status,
      },
      { label: 'Ethics committee', value: ethics.committee },
      { label: 'Approval date', value: ethics.approval_date, date: true },
      { label: 'Reference number', value: ethics.reference },
      {
        label: 'Why not required?',
        value: ethics.reason_not_required,
        paragraph: true,
      },
    ]),
    section('Data handling and data protection', [
      {
        label: 'Where will the data be stored, decrypted and analysed?',
        value: DataLocationLabel[handling.location] ?? handling.location,
      },
      { label: 'Cloud provider', value: handling.cloud_provider },
      { label: 'Region', value: handling.cloud_region },
      {
        label: 'Location and specification of the environment',
        value: handling.environment,
        paragraph: true,
      },
      {
        label: SECURITY_STATEMENT,
        value: handling.security_confirmed ? 'Confirmed' : 'Not confirmed',
      },
      {
        label:
          'Is there a data protection concept for this processing at your institution?',
        value: yesNo(handling.has_data_protection_concept),
      },
      person('Data protection officer', handling.dpo),
      person('IT security officer', handling.it_security),
    ]),
    section('Additional information', [
      { label: 'Note to the DAC', value: noteToDac, paragraph: true },
    ]),
  ].filter((s) => s.answers.length);
}
