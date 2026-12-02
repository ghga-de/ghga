/**
 * Test arranging the answers to an access request form
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { accessRequestForm } from '@app/../mocks/data';
import {
  AccessRequestForm,
  DataLocation,
  EthicsStatus,
  ResearchPurpose,
} from '@app/access-requests/models/access-requests';
import { formAnswerSections } from './form-answers';

/** A form without any of the optional or follow-up answers */
const MINIMAL_FORM: AccessRequestForm = {
  ...accessRequestForm,
  requester: {
    ...accessRequestForm.requester,
    institution: { name: 'University of Example', ror_id: null },
    department: null,
    is_responsible_investigator: true,
    responsible_investigator: null,
    orcid: null,
  },
  project: {
    ...accessRequestForm.project,
    keywords: [],
    publication_consent: false,
    purpose: ResearchPurpose.HMB,
    purpose_details: null,
    disease: null,
  },
  ethics: {
    status: EthicsStatus.applied,
    committee: null,
    approval_date: null,
    reference: null,
    reason_not_required: null,
  },
  data_handling: {
    ...accessRequestForm.data_handling,
    location: DataLocation.hpc,
    cloud_provider: null,
    cloud_region: null,
    it_security: { name: null, email: 'it@uni-example.de' },
  },
};

/**
 * Get the answers of a section by their labels
 * @param form - the answers to the form
 * @param title - the title of the section
 * @returns the answers by label
 */
function answers(form: AccessRequestForm, title: string) {
  const section = formAnswerSections(form).find((s) => s.title === title);
  return Object.fromEntries((section?.answers ?? []).map((a) => [a.label, a]));
}

describe('formAnswerSections', () => {
  it('arranges the answers in the sections of the form', () => {
    expect(formAnswerSections(accessRequestForm).map((s) => s.title)).toEqual([
      'You',
      'Project',
      'Ethics',
      'Data handling and data protection',
    ]);
  });

  it('links the institution, the ORCID and the email addresses', () => {
    const you = answers(accessRequestForm, 'You');
    expect(you['Institution']).toEqual({
      label: 'Institution',
      value: 'German Cancer Research Center',
      link: 'https://ror.org/04cdgtt98',
    });
    expect(you['ORCID'].link).toBe('https://orcid.org/0000-0002-1825-0097');
    expect(you['Responsible investigator']).toEqual({
      label: 'Responsible investigator',
      value: 'Prof. Dr. Erika Example',
      email: 'erika.example@uni-example.de',
    });
    expect(you['Country'].value).toBe('Germany');
  });

  it('shows the choices with the wording of the form', () => {
    const project = answers(accessRequestForm, 'Project');
    expect(project['Primary purpose'].value).toBe(
      'Research on a specific disease (DS)',
    );
    expect(project['Keywords'].value).toBe('germline variants, chemotherapy');
    expect(project['Details on the purpose']).toEqual({
      label: 'Details on the purpose',
      value: accessRequestForm.project.purpose_details,
      paragraph: true,
    });
    expect(project['Specific aims'].paragraph).toBe(true);
    expect(answers(accessRequestForm, 'Ethics')['Approval date']).toMatchObject({
      value: accessRequestForm.ethics.approval_date,
      date: true,
    });
    const handling = answers(accessRequestForm, 'Data handling and data protection');
    expect(
      handling['Where will the data be stored, decrypted and analysed?'].value,
    ).toBe('Cloud');
  });

  it('leaves out the questions without an answer', () => {
    const you = answers(MINIMAL_FORM, 'You');
    expect(you['Institution'].link).toBeUndefined();
    expect(you['Department or group']).toBeUndefined();
    expect(you['Responsible investigator']).toBeUndefined();
    expect(you['ORCID']).toBeUndefined();
    expect(answers(MINIMAL_FORM, 'Project')['Disease']).toBeUndefined();
    expect(answers(MINIMAL_FORM, 'Project')['Details on the purpose']).toBeUndefined();
    expect(answers(MINIMAL_FORM, 'Project')['Keywords']).toBeUndefined();
    expect(Object.keys(answers(MINIMAL_FORM, 'Ethics'))).toEqual([
      'Ethics approval for this project',
    ]);
    const handling = answers(MINIMAL_FORM, 'Data handling and data protection');
    expect(handling['Cloud provider']).toBeUndefined();
    expect(handling['IT security officer']).toEqual({
      label: 'IT security officer',
      value: '',
      email: 'it@uni-example.de',
    });
  });

  it('adds the note to the DAC if it is given', () => {
    expect(formAnswerSections(accessRequestForm, '').map((s) => s.title)).not.toContain(
      'Additional information',
    );
    expect(answers(accessRequestForm, 'Additional information')).toEqual({});
    const sections = formAnswerSections(accessRequestForm, 'Please hurry.');
    expect(sections.at(-1)).toEqual({
      title: 'Additional information',
      answers: [{ label: 'Note to the DAC', value: 'Please hurry.', paragraph: true }],
    });
  });
});
