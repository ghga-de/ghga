/**
 * Helpers for the contact email of access requests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { AccessRequest } from '../models/access-requests';

/**
 * Get an email address in the form in which the access request service compares it
 * @param email - the address as entered
 * @returns the address trimmed and in lower case
 */
export function normalizeEmail(email: string): string {
  return email.trim().toLowerCase();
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
 * Tell how the contact email of a request was confirmed
 * @param request - the access request
 * @param loginEmail - the LS Login email of the requester, if it is known
 * @returns the state, or undefined if it depends on the LS Login email and that is not known
 */
export function contactEmailState(
  request: Pick<AccessRequest, 'email' | 'contact_email_verified_at'>,
  loginEmail: string | undefined,
): ContactEmailState | undefined {
  const verifiedAt = request.contact_email_verified_at;
  if (verifiedAt) return { kind: 'verified', verifiedAt };
  if (loginEmail === undefined) return undefined;
  return normalizeEmail(request.email) === normalizeEmail(loginEmail)
    ? { kind: 'login' }
    : { kind: 'unverified' };
}
