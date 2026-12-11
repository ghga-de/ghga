/**
 * Type declarations for access requests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { Iva } from '@app/ivas/models/iva';
import { Institution } from '@app/shared/models/ror';

/**
 * The status of an access request.
 *
 * This is a terminal resolution of the request by a data steward: once a
 * request is allowed or denied it is never updated again. It is therefore
 * shown to users under the label "Resolution" (rather than "Status", which
 * would suggest a live state), to distinguish it from the access grant status,
 * which does reflect the current state. The internal values are kept as-is.
 */
export enum AccessRequestStatus {
  allowed = 'allowed',
  denied = 'denied',
  pending = 'pending',
}

export enum AccessGrantStatus {
  active = 'active',
  expired = 'expired',
  waiting = 'waiting',
}

export const AccessRequestStatusClass: Record<AccessRequestStatus, string> = {
  allowed: 'text-success',
  denied: 'text-error',
  pending: 'text-info',
};

export const AccessGrantStatusClass: Record<AccessGrantStatus, string> = {
  active: 'text-success',
  waiting: 'text-warning',
  expired: 'text-error',
};

/**
 * User-facing labels for the current (aggregated) access grant state, as shown
 * in the access request manager's "Access" column and on the request details
 * page. The grant's "waiting" state (access granted but not yet started) reads
 * better as "upcoming" in this context. The access grant manager itself keeps
 * its own raw wording.
 */
export const AccessGrantStateLabel: Record<AccessGrantStatus, string> = {
  [AccessGrantStatus.active]: 'active',
  [AccessGrantStatus.waiting]: 'upcoming',
  [AccessGrantStatus.expired]: 'expired',
};

/**
 * An SMS with a verification code for confirming the approval of an access request
 */
export interface VerificationSms {
  phone: string;
  text: string;
  code: string;
}

export interface AccessRequest {
  id: string;
  user_id: string;
  dataset_id: string;
  dataset_title: string;
  dac_alias: string;
  dac_email: string;
  full_user_name: string;
  email: string;
  request_text: string;
  access_starts: string;
  access_ends: string;
  request_created: string;
  status: AccessRequestStatus;
  status_changed: null | string;
  changed_by: null | string;
  iva_id: null | string;
  ticket_id: null | string;
  internal_note: null | string;
  note_to_requester: null | string;
  form?: AccessRequestForm | null;
  /**
   * When the requester verified the contact email with a code, as it was at submit time;
   * null for the LS Login email and for requests made before contact emails were verified
   */
  contact_email_verified_at?: null | string;
  /**
   * Whether the contact email was the LS Login email of the requester at submit time;
   * false for requests made before contact emails were verified
   */
  contact_email_is_login_email?: boolean;
}

/**
 * A contact email that the user has verified with a code
 */
export interface ContactEmail {
  /** The ID of the address, which removes it without putting it in the URL */
  id: string;
  /** The address, in lower case */
  email: string;
  verified_at: string;
  /** When the verification expires or has expired */
  valid_until: string;
}

/**
 * The primary purpose of the research, as a Data Use Ontology (DUO) code
 */
export enum ResearchPurpose {
  DS = 'DS',
  HMB = 'HMB',
  POA = 'POA',
  MDS = 'MDS',
  OTHER = 'OTHER',
}

export const ResearchPurposeLabel: Record<ResearchPurpose, string> = {
  [ResearchPurpose.DS]: 'Research on a specific disease',
  [ResearchPurpose.HMB]: 'Health, medical or biomedical research',
  [ResearchPurpose.POA]: 'Population or ancestry research',
  [ResearchPurpose.MDS]: 'Methods or tool development',
  [ResearchPurpose.OTHER]: 'Other',
};

/**
 * The status of the ethics approval of the project
 */
export enum EthicsStatus {
  approved = 'approved',
  applied = 'applied',
  not_required = 'not_required',
}

export const EthicsStatusLabel: Record<EthicsStatus, string> = {
  [EthicsStatus.approved]: 'Approved',
  [EthicsStatus.applied]: 'Applied for',
  [EthicsStatus.not_required]: 'Not required in my jurisdiction',
};

/**
 * Where the data will be stored, decrypted and analysed
 */
export enum DataLocation {
  hpc = 'hpc',
  workstation = 'workstation',
  cloud = 'cloud',
  other = 'other',
}

export const DataLocationLabel: Record<DataLocation, string> = {
  [DataLocation.hpc]: 'Institutional HPC or server',
  [DataLocation.workstation]: 'Workstation',
  [DataLocation.cloud]: 'Cloud',
  [DataLocation.other]: 'Other',
};

export interface ContactPerson {
  name: string;
  email: string;
}

export interface AccessRequestRequester {
  institution: Institution;
  department: string | null;
  street: string;
  postcode: string;
  city: string;
  country: string;
  is_responsible_investigator: boolean;
  responsible_investigator: ContactPerson | null;
  orcid: string | null;
}

export interface AccessRequestProject {
  title: string;
  aims: string;
  analysis: string;
  keywords: string[];
  lay_summary: string;
  purpose: ResearchPurpose;
  purpose_details: string | null;
  disease: string | null;
  commercial: boolean;
}

export interface AccessRequestEthics {
  status: EthicsStatus;
  committee: string | null;
  approval_date: string | null;
  reference: string | null;
  reason_not_required: string | null;
}

export interface AccessRequestDataHandling {
  location: DataLocation;
  cloud_provider: string | null;
  cloud_region: string | null;
  environment: string;
  security_confirmed: boolean;
  has_data_protection_concept: boolean;
  dpo: ContactPerson;
  it_security: { name: string | null; email: string };
}

/**
 * The answers to the access request form
 */
export interface AccessRequestForm {
  version: number;
  requester: AccessRequestRequester;
  project: AccessRequestProject;
  ethics: AccessRequestEthics;
  data_handling: AccessRequestDataHandling;
}

/**
 * The data sent to create an access request
 */
export interface AccessRequestCreationData {
  user_id: string;
  iva_id: string;
  dataset_id: string;
  email: string;
  request_text: string;
  access_starts: string;
  access_ends: string;
  form: AccessRequestForm;
}

export interface AccessRequestFilter {
  ticketId: string | undefined;
  dataset: string | undefined;
  requester: string | undefined;
  dac: string | undefined;
  fromDate: Date | undefined;
  toDate: Date | undefined;
  status: AccessRequestStatus | undefined;
  requestText: string | undefined;
  noteToRequester: string | undefined;
  internalNote: string | undefined;
}

export interface AccessGrant {
  id: string;
  user_id: string;
  created: string;
  dataset_id: string;
  dataset_title: string;
  valid_from: string;
  valid_until: string;
  user_email: string;
  user_name: string;
  user_title: string | null;
  dac_alias: string;
  dac_email: string;
  iva_id: string | null;
  status?: AccessGrantStatus;
  daysRemaining?: number;
}

export interface AccessGrantWithIva extends AccessGrant {
  iva?: Iva;
}

export interface AccessGrantFilter {
  status: AccessGrantStatus | undefined;
  user: string | undefined;
  dataset_id: string | undefined;
}
