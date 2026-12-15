/**
 * Test the service for the contact emails that the user verifies with a code
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { provideHttpClient, withInterceptors } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { ConfigService } from '@app/shared/services/config';
import { provideHttpCache, withHttpCacheInterceptor } from '@ngneat/cashew';
import { ContactEmail } from '../models/access-requests';
import { ContactEmailService } from './contact-email';

const URL = 'http://mock.dev/ars/contact-emails';

const VERIFIED: ContactEmail = {
  id: 'a1b2c3d4-0000-5000-8000-000000000001',
  email: 'john@uni.de',
  verified_at: '2026-12-01T10:00:00Z',
  valid_until: '2027-12-01T10:00:00Z',
};

const EXPIRED: ContactEmail = {
  id: 'a1b2c3d4-0000-5000-8000-000000000002',
  email: 'john@old-uni.de',
  verified_at: '2025-10-01T10:00:00Z',
  valid_until: '2026-10-01T10:00:00Z',
};

describe('ContactEmailService', () => {
  let service: ContactEmailService;
  let httpMock: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        // the cache interceptor is part of the chain, as it is in the app,
        // so a response served from the cache never reaches the backend
        provideHttpClient(withInterceptors([withHttpCacheInterceptor()])),
        provideHttpClientTesting(),
        provideHttpCache({ strategy: 'implicit' }),
        { provide: ConfigService, useValue: { arsUrl: 'http://mock.dev/ars' } },
      ],
    });
    service = TestBed.inject(ContactEmailService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => httpMock.verify());

  /**
   * Load the verified contact emails and answer with the given ones
   * @param emails - the verified contact emails
   */
  async function load(emails: ContactEmail[]): Promise<void> {
    service.load();
    TestBed.tick();
    const req = httpMock.expectOne(URL);
    expect(req.request.method).toBe('GET');
    req.flush(emails);
    await Promise.resolve(); // wait for the loader to return
  }

  it('loads the verified contact emails only when asked', async () => {
    TestBed.tick();
    httpMock.expectNone(URL);
    await load([VERIFIED, EXPIRED]);
    expect(service.contactEmails.value()).toEqual([VERIFIED, EXPIRED]);
  });

  it('fetches them again when loaded again', async () => {
    await load([EXPIRED]);
    await load([VERIFIED, EXPIRED]);
    expect(service.contactEmails.value()).toEqual([VERIFIED, EXPIRED]);
  });

  it('asks for a code for the address without blanks around it', async () => {
    let done = false;
    service.sendCode(' john@uni.de ').subscribe(() => (done = true));
    const req = httpMock.expectOne(`${URL}/codes`);
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({ email: 'john@uni.de' });
    req.flush(null, { status: 204, statusText: 'No Content' });
    expect(done).toBe(true);
  });

  it('remembers when a code was sent to an address, in any letter case', () => {
    expect(service.codeSentAt('john@uni.de')).toBeUndefined();
    const before = Date.now();
    service.sendCode(' John@Uni.de ').subscribe();
    httpMock
      .expectOne(`${URL}/codes`)
      .flush(null, { status: 204, statusText: 'No Content' });
    const sentAt = service.codeSentAt('john@uni.de');
    expect(sentAt).toBeGreaterThanOrEqual(before);
    expect(sentAt).toBeLessThanOrEqual(Date.now());
    expect(service.codeSentAt('john@other-uni.de')).toBeUndefined();
    service.forgetCode('JOHN@uni.de');
    expect(service.codeSentAt('john@uni.de')).toBeUndefined();
  });

  it('does not remember a code that could not be sent', () => {
    service.sendCode('john@uni.de').subscribe({ error: () => undefined });
    httpMock
      .expectOne(`${URL}/codes`)
      .flush(null, { status: 429, statusText: 'Too Many' });
    expect(service.codeSentAt('john@uni.de')).toBeUndefined();
  });

  it('forgets the code sent to an address once it is verified', () => {
    service.sendCode('john@uni.de').subscribe();
    httpMock
      .expectOne(`${URL}/codes`)
      .flush(null, { status: 204, statusText: 'No Content' });
    service.verify('john@uni.de', 'ABC234').subscribe();
    httpMock.expectOne(URL).flush(VERIFIED, { status: 201, statusText: 'Created' });
    expect(service.codeSentAt('john@uni.de')).toBeUndefined();
  });

  it('verifies an address with the trimmed code and puts it first', async () => {
    await load([EXPIRED]);
    const renewed = { ...EXPIRED, valid_until: '2027-12-11T10:00:00Z' };
    let result: ContactEmail | undefined;
    service.verify('John@Old-Uni.de', ' abc234 ').subscribe((r) => (result = r));
    const req = httpMock.expectOne(URL);
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({ email: 'John@Old-Uni.de', code: 'abc234' });
    req.flush(renewed, { status: 201, statusText: 'Created' });
    expect(result).toEqual(renewed);
    expect(service.contactEmails.value()).toEqual([renewed]);
  });

  it('keeps the other verified addresses after a verification', async () => {
    await load([EXPIRED]);
    service.verify(VERIFIED.email, 'ABC234').subscribe();
    httpMock.expectOne(URL).flush(VERIFIED, { status: 201, statusText: 'Created' });
    expect(service.contactEmails.value()).toEqual([VERIFIED, EXPIRED]);
  });

  it('knows a verified address even if the list could not be loaded', async () => {
    service.load();
    TestBed.tick();
    httpMock.expectOne(URL).flush(null, { status: 500, statusText: 'Error' });
    await Promise.resolve();
    expect(service.contactEmails.error()).toBeTruthy();
    service.verify(VERIFIED.email, 'ABC234').subscribe();
    httpMock.expectOne(URL).flush(VERIFIED, { status: 201, statusText: 'Created' });
    expect(service.contactEmails.value()).toEqual([VERIFIED]);
  });

  it('leaves the list as it is if the code is wrong', async () => {
    await load([EXPIRED]);
    let failed = false;
    service
      .verify(VERIFIED.email, 'ABC234')
      .subscribe({ error: () => (failed = true) });
    httpMock.expectOne(URL).flush(null, { status: 403, statusText: 'Forbidden' });
    expect(failed).toBe(true);
    expect(service.contactEmails.value()).toEqual([EXPIRED]);
  });

  it('removes an address by its ID and drops it from the list', async () => {
    await load([VERIFIED, EXPIRED]);
    let done = false;
    service.remove(VERIFIED.id).subscribe({ complete: () => (done = true) });
    const req = httpMock.expectOne(`${URL}/${VERIFIED.id}`);
    expect(req.request.method).toBe('DELETE');
    expect(req.request.body).toBeNull();
    req.flush(null, { status: 204, statusText: 'No Content' });
    expect(done).toBe(true);
    expect(service.contactEmails.value()).toEqual([EXPIRED]);
  });

  it('drops an address from the list that is already gone', async () => {
    await load([VERIFIED, EXPIRED]);
    let done = false;
    service.remove(EXPIRED.id).subscribe({ complete: () => (done = true) });
    httpMock
      .expectOne(`${URL}/${EXPIRED.id}`)
      .flush(null, { status: 404, statusText: 'Not Found' });
    expect(done).toBe(true);
    expect(service.contactEmails.value()).toEqual([VERIFIED]);
  });

  it('keeps an address in the list that could not be removed', async () => {
    await load([VERIFIED]);
    let failed = false;
    service.remove(VERIFIED.id).subscribe({ error: () => (failed = true) });
    httpMock
      .expectOne(`${URL}/${VERIFIED.id}`)
      .flush(null, { status: 500, statusText: 'Error' });
    expect(failed).toBe(true);
    expect(service.contactEmails.value()).toEqual([VERIFIED]);
  });
});
