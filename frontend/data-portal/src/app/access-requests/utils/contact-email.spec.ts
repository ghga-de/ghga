/**
 * Test the helpers for the contact email of access requests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { contactEmailState, isPrivateEmail, normalizeEmail } from './contact-email';

describe('normalizeEmail', () => {
  it('trims the address and puts it in lower case', () => {
    expect(normalizeEmail('  John.Doe@Uni-Example.DE ')).toBe(
      'john.doe@uni-example.de',
    );
  });
});

describe('contactEmailState', () => {
  it('gives the date of a verified contact email', () => {
    const request = {
      email: 'john@uni.de',
      contact_email_verified_at: '2026-12-11T09:30:00Z',
    };
    expect(contactEmailState(request, 'john@home.org')).toEqual({
      kind: 'verified',
      verifiedAt: '2026-12-11T09:30:00Z',
    });
    expect(contactEmailState(request, undefined)).toEqual({
      kind: 'verified',
      verifiedAt: '2026-12-11T09:30:00Z',
    });
  });

  it('recognizes the LS Login email in any letter case', () => {
    const request = { email: 'John@Home.org', contact_email_verified_at: null };
    expect(contactEmailState(request, 'john@home.org ')).toEqual({ kind: 'login' });
  });

  it('says that another contact email without a date is not verified', () => {
    const request = { email: 'john@uni.de' };
    expect(contactEmailState(request, 'john@home.org')).toEqual({
      kind: 'unverified',
    });
  });

  it('cannot tell without a date and without the LS Login email', () => {
    const request = { email: 'john@uni.de', contact_email_verified_at: null };
    expect(contactEmailState(request, undefined)).toBeUndefined();
  });
});

describe('isPrivateEmail', () => {
  it('recognizes an address at a free-mail provider in any letter case', () => {
    expect(isPrivateEmail('jane.doe@gmail.com')).toBe(true);
    expect(isPrivateEmail(' Jane.Doe@GMX.de ')).toBe(true);
  });

  it('does not take other addresses for private ones', () => {
    expect(isPrivateEmail('jane.doe@uni-example.de')).toBe(false);
    expect(isPrivateEmail('jane.doe@gmail.com.example.org')).toBe(false);
    expect(isPrivateEmail('mail.gmail.com')).toBe(false);
    expect(isPrivateEmail('')).toBe(false);
  });
});
