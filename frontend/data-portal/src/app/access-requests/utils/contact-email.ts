/**
 * Helpers for the contact email of access requests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { AccessRequest } from '../models/access-requests';

/** Characters that a URL would treat as more than a host name */
const NOT_IN_HOST = /[\s/\\?#%:@[\]]/;

/**
 * Get an email address with its domain in ASCII. The access request service
 * gives an internationalized domain in Unicode, which the email check of the
 * forms rejects, so addresses are compared and offered in ASCII.
 * @param email - the address as entered or as the service gave it
 * @returns the address trimmed, with an internationalized domain in Punycode
 */
export function toAsciiEmail(email: string): string {
  const address = email.trim();
  const at = address.lastIndexOf('@');
  const domain = address.slice(at + 1);
  // only a domain with non-ASCII letters is converted, since a URL would also
  // turn digits into an IP address or drop what follows a slash
  if (at < 0 || /^[\x00-\x7f]*$/.test(domain) || NOT_IN_HOST.test(domain)) {
    return address;
  }
  try {
    return `${address.slice(0, at)}@${new URL(`http://${domain}`).hostname}`;
  } catch {
    return address;
  }
}

/**
 * Get an email address in the form in which the access request service compares it
 * @param email - the address as entered
 * @returns the address trimmed, with its domain in ASCII, and in lower case
 */
export function normalizeEmail(email: string): string {
  return toAsciiEmail(email).toLowerCase();
}

/**
 * Domains of common free-mail providers. Most DACs want an institutional
 * address, so the form points out an address at one of these. The list cannot
 * be complete, so an address not on it is not taken to be institutional.
 */
const PRIVATE_EMAIL_DOMAINS = new Set([
  '126.com',
  '163.com',
  'aol.com',
  'aol.de',
  'arcor.de',
  'btinternet.com',
  'email.de',
  'fastmail.com',
  'free.fr',
  'freenet.de',
  'gmail.com',
  'gmx.at',
  'gmx.ch',
  'gmx.com',
  'gmx.de',
  'gmx.net',
  'googlemail.com',
  'hotmail.co.uk',
  'hotmail.com',
  'hotmail.de',
  'icloud.com',
  'libero.it',
  'live.com',
  'live.de',
  'mac.com',
  'mail.de',
  'mail.ru',
  'mailbox.org',
  'me.com',
  'msn.com',
  'naver.com',
  'online.de',
  'orange.fr',
  'outlook.com',
  'outlook.de',
  'pm.me',
  'posteo.de',
  'posteo.net',
  'proton.me',
  'protonmail.com',
  'qq.com',
  'seznam.cz',
  't-online.de',
  'tuta.io',
  'tutanota.com',
  'vodafone.de',
  'web.de',
  'wp.pl',
  'yahoo.co.uk',
  'yahoo.com',
  'yahoo.de',
  'yandex.com',
  'yandex.ru',
  'ymail.com',
  'zoho.com',
]);

/**
 * Tell whether an email address is at a common free-mail provider
 * @param email - the address as entered
 * @returns true if its domain is that of a known free-mail provider
 */
export function isPrivateEmail(email: string): boolean {
  const address = normalizeEmail(email);
  const domain = address.slice(address.lastIndexOf('@') + 1);
  return address.includes('@') && PRIVATE_EMAIL_DOMAINS.has(domain);
}

/**
 * How the contact email of a request was confirmed, as data stewards see it:
 * verified with a code, the LS Login email, or neither (requests made before
 * contact emails were verified)
 */
export type ContactEmailState =
  { kind: 'verified'; verifiedAt: string } | { kind: 'login' } | { kind: 'unverified' };

/**
 * Tell how the contact email of a request was confirmed when it was made.
 * The LS Login email of the requester may have changed since, so the request
 * itself records whether it was the contact email.
 * @param request - the access request
 * @returns the state
 */
export function contactEmailState(
  request: Pick<
    AccessRequest,
    'contact_email_verified_at' | 'contact_email_is_login_email'
  >,
): ContactEmailState {
  const verifiedAt = request.contact_email_verified_at;
  if (verifiedAt) return { kind: 'verified', verifiedAt };
  return request.contact_email_is_login_email
    ? { kind: 'login' }
    : { kind: 'unverified' };
}
