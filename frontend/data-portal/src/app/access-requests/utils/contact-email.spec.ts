/**
 * Test the helpers for the contact email of access requests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import {
  contactEmailState,
  isPrivateEmail,
  normalizeEmail,
  toAsciiEmail,
} from './contact-email';

describe('normalizeEmail', () => {
  it('trims the address and puts it in lower case', () => {
    expect(normalizeEmail('  John.Doe@Uni-Example.DE ')).toBe(
      'john.doe@uni-example.de',
    );
  });

  it('puts an internationalized domain in ASCII', () => {
    expect(normalizeEmail('Doe@Bücher.de')).toBe('doe@xn--bcher-kva.de');
    expect(normalizeEmail('doe@xn--bcher-kva.de')).toBe('doe@xn--bcher-kva.de');
  });
});

describe('toAsciiEmail', () => {
  it('converts only the domain, and only if it is not ASCII', () => {
    expect(toAsciiEmail(' Doe@Bücher.de ')).toBe('Doe@xn--bcher-kva.de');
    expect(toAsciiEmail('Jörg@Uni.de')).toBe('Jörg@Uni.de');
  });

  it('leaves an address alone that is no valid address', () => {
    for (const address of [
      'doe',
      'doe@123',
      'doe@b.de/x',
      'doe@bü.de/x',
      'doe@b ü.de',
    ]) {
      expect(toAsciiEmail(address)).toBe(address);
    }
  });
});

describe('contactEmailState', () => {
  it('gives the date of a verified contact email', () => {
    const request = { contact_email_verified_at: '2026-12-11T09:30:00Z' };
    expect(contactEmailState(request)).toEqual({
      kind: 'verified',
      verifiedAt: '2026-12-11T09:30:00Z',
    });
  });

  it('recognizes the LS Login email as recorded with the request', () => {
    const request = {
      contact_email_verified_at: null,
      contact_email_is_login_email: true,
    };
    expect(contactEmailState(request)).toEqual({ kind: 'login' });
  });

  it('says that a contact email of an old request is not verified', () => {
    expect(contactEmailState({})).toEqual({ kind: 'unverified' });
    expect(contactEmailState({ contact_email_verified_at: null })).toEqual({
      kind: 'unverified',
    });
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
