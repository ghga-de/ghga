/**
 * Tests for the data access service.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { provideHttpClient, withInterceptors } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { accessRequestForm } from '@app/../mocks/data';
import { AuthService } from '@app/auth/services/auth';
import { ConfigService } from '@app/shared/services/config';
import { httpCacheInterceptor } from '@app/shared/utils/http-cache';
import {
  AccessGrant,
  AccessGrantStatus,
  AccessRequestStatus,
} from '../models/access-requests';
import { AccessRequestService } from './access-request';

/**
 * Mock the config service as needed by the auth service
 */
class MockConfigService {
  authUrl = 'http://mock.dev/auth';
  arsUrl = 'http://mock.dev/ars';
}

/**
 * Build a minimal access grant for the given user, dataset and validity period.
 * @param overrides - the distinguishing fields of the grant
 * @returns a fully populated access grant
 */
function makeGrant(overrides: Partial<AccessGrant> & { id: string }): AccessGrant {
  return {
    user_id: 'doe@test.dev',
    dataset_id: 'DS-1',
    created: '2025-01-01T00:00:00Z',
    valid_from: '2025-01-01T00:00:00Z',
    valid_until: '2025-12-31T00:00:00Z',
    dataset_title: 'Test dataset',
    user_email: 'doe@home.org',
    user_name: 'John Doe',
    user_title: 'Dr.',
    dac_alias: 'SOME-DAC',
    dac_email: 'dac@some.org',
    iva_id: null,
    ...overrides,
  };
}

describe('AccessRequestService', () => {
  let service: AccessRequestService;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: ConfigService, useClass: MockConfigService },
      ],
    });
    service = TestBed.inject(AccessRequestService);
  });

  it('should be created', () => {
    expect(service).toBeTruthy();
  });

  describe('aggregating the current access state of grants', () => {
    const day = 24 * 60 * 60 * 1000;
    const iso = (offsetDays: number): string =>
      new Date(Date.now() + offsetDays * day).toISOString();

    beforeEach(() => {
      service.allAccessGrantsResource.value.set([
        // DS-1: a renewal — an expired grant plus a currently active one
        makeGrant({
          id: 'g-expired',
          dataset_id: 'DS-1',
          created: iso(-400),
          valid_from: iso(-380),
          valid_until: iso(-20),
        }),
        makeGrant({
          id: 'g-active',
          dataset_id: 'DS-1',
          created: iso(-20),
          valid_from: iso(-10),
          valid_until: iso(355),
        }),
        // DS-2: a grant that has not started yet
        makeGrant({
          id: 'g-waiting',
          dataset_id: 'DS-2',
          created: iso(-5),
          valid_from: iso(10),
          valid_until: iso(375),
        }),
        // DS-3: a grant that has fully ended
        makeGrant({
          id: 'g-gone',
          dataset_id: 'DS-3',
          created: iso(-400),
          valid_from: iso(-380),
          valid_until: iso(-20),
        }),
      ]);
    });

    it('lets the most permissive state win across grants', () => {
      // active wins over the co-existing expired grant of the same dataset
      expect(service.grantStateFor('doe@test.dev', 'DS-1')).toBe(
        AccessGrantStatus.active,
      );
      expect(service.grantStateFor('doe@test.dev', 'DS-2')).toBe(
        AccessGrantStatus.waiting,
      );
      expect(service.grantStateFor('doe@test.dev', 'DS-3')).toBe(
        AccessGrantStatus.expired,
      );
    });

    it('returns no state when there is no matching grant', () => {
      expect(service.grantStateFor('doe@test.dev', 'DS-unknown')).toBeUndefined();
      expect(service.grantStateFor('other@test.dev', 'DS-1')).toBeUndefined();
    });

    it('returns all matching grants with their status, ordered by creation', () => {
      const grants = service.grantsFor('doe@test.dev', 'DS-1');
      expect(grants.map((g) => g.id)).toEqual(['g-expired', 'g-active']);
      expect(grants.map((g) => g.status)).toEqual([
        AccessGrantStatus.expired,
        AccessGrantStatus.active,
      ]);
    });
  });

  describe('sending an access request', () => {
    it('posts the request and reloads the requests of the user', () => {
      const httpMock = TestBed.inject(HttpTestingController);
      const reload = vitest.spyOn(service, 'reloadUserAccessRequests');
      const data = {
        user_id: 'doe@test.dev',
        iva_id: 'iva-1',
        dataset_id: 'DS-1',
        email: 'doe@home.org',
        request_text: '',
        access_starts: '2026-01-01T00:00:00.000Z',
        access_ends: '2026-12-31T22:59:59.999Z',
        form: accessRequestForm,
      };
      let done = false;
      service.performAccessRequest(data).subscribe({ complete: () => (done = true) });

      const post = httpMock.expectOne('http://mock.dev/ars/access-requests');
      expect(post.request.method).toBe('POST');
      expect(post.request.body).toEqual(data);
      expect(reload).not.toHaveBeenCalled();
      post.flush(null, { status: 201, statusText: 'Created' });

      expect(done).toBe(true);
      expect(reload).toHaveBeenCalled();
    });
  });

  describe('sending a verification SMS', () => {
    it('posts the SMS and returns the new internal note', () => {
      const httpMock = TestBed.inject(HttpTestingController);
      const sms = { phone: '+49 1512 3456789', text: 'Code AB23CD', code: 'AB23CD' };
      let note: string | undefined;
      service.sendVerificationSms('ar-1', sms).subscribe((n) => (note = n));

      const post = httpMock.expectOne(
        'http://mock.dev/ars/access-requests/ar-1/verification-sms',
      );
      expect(post.request.method).toBe('POST');
      expect(post.request.body).toEqual(sms);
      post.flush({ internal_note: 'Code AB23CD sent' });

      expect(note).toBe('Code AB23CD sent');
    });
  });
});

describe('AccessRequestService with the HTTP cache in place', () => {
  const REQUESTS_URL = 'http://mock.dev/ars/access-requests';
  const GRANTS_URL = 'http://mock.dev/ars/access-grants';
  const USER_REQUESTS_URL = `${REQUESTS_URL}?user_id=doe@test.dev`;
  const USER_GRANTS_URL = `${GRANTS_URL}?user_id=doe@test.dev`;

  let service: AccessRequestService;
  let httpMock: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(withInterceptors([httpCacheInterceptor])),
        provideHttpClientTesting(),
        { provide: ConfigService, useClass: MockConfigService },
        { provide: AuthService, useValue: { user: () => ({ id: 'doe@test.dev' }) } },
      ],
    });
    service = TestBed.inject(AccessRequestService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => httpMock.verify());

  /**
   * Answer exactly one request for each of the given URLs
   * @param urls - the URLs that must be requested
   */
  async function flush(...urls: string[]): Promise<void> {
    TestBed.tick();
    for (const url of urls) httpMock.expectOne(url).flush([]);
    await Promise.resolve();
  }

  /**
   * Load all lists, so that each of them is cached
   */
  async function loadLists(): Promise<void> {
    service.loadAllAccessRequests();
    service.loadAllAccessGrants();
    await flush(REQUESTS_URL, GRANTS_URL, USER_REQUESTS_URL, USER_GRANTS_URL);
  }

  it('should fetch each list again when reloaded', async () => {
    await loadLists();
    service.reloadAllAccessRequests();
    await flush(REQUESTS_URL);
    service.reloadAllAccessGrants();
    await flush(GRANTS_URL);
    service.reloadUserAccessRequests();
    await flush(USER_REQUESTS_URL);
    service.reloadUserAccessGrants();
    await flush(USER_GRANTS_URL);
  });

  it('should fetch an individual request again when reloaded', async () => {
    await loadLists();
    service.loadAccessRequest('ar-1');
    await flush(`${REQUESTS_URL}/ar-1`);
    service.reloadAccessRequest('ar-1');
    await flush(`${REQUESTS_URL}/ar-1`);
  });

  it('should drop all cached requests and grants when a request is changed', async () => {
    await loadLists();
    service.loadAccessRequest('ar-1');
    await flush(`${REQUESTS_URL}/ar-1`);

    service.updateRequest('ar-1', { status: AccessRequestStatus.allowed }).subscribe();
    httpMock.expectOne(`${REQUESTS_URL}/ar-1`).flush(null);

    // plain reloads would replay whatever is still cached
    service.allAccessRequests.reload();
    service.allAccessGrantsResource.reload();
    service.userAccessRequests.reload();
    service.userAccessGrants.reload();
    service.loadAccessRequest('ar-2');
    await flush(
      REQUESTS_URL,
      GRANTS_URL,
      USER_REQUESTS_URL,
      USER_GRANTS_URL,
      `${REQUESTS_URL}/ar-2`,
    );
    service.loadAccessRequest('ar-1');
    await flush(`${REQUESTS_URL}/ar-1`);
  });

  it('should drop all cached requests and grants when a grant is revoked', async () => {
    await loadLists();

    service.revokeAccessGrant('grant-1').subscribe();
    httpMock.expectOne(`${GRANTS_URL}/grant-1`).flush(null);

    service.allAccessRequests.reload();
    service.allAccessGrantsResource.reload();
    service.userAccessRequests.reload();
    service.userAccessGrants.reload();
    await flush(REQUESTS_URL, GRANTS_URL, USER_REQUESTS_URL, USER_GRANTS_URL);
  });
});
