/**
 * User service tests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { users } from '@app/../mocks/data';
import { ConfigService } from '@app/shared/services/config';
import { httpCacheInterceptor } from '@app/shared/utils/http-cache';
import { UserService } from './user';

/**
 * Mock ConfigService for testing
 */
class MockConfigService {
  authUrl = 'http://mock.dev/auth';
}

const USERS_URL = 'http://mock.dev/auth/users';

describe('UserService', () => {
  let service: UserService;
  let httpMock: HttpTestingController;
  let testBed: TestBed;

  beforeEach(() => {
    testBed = TestBed.configureTestingModule({
      providers: [
        UserService,
        { provide: ConfigService, useClass: MockConfigService },
        // the cache interceptor is part of the chain, as it is in the app,
        // so a response served from the cache never reaches the backend
        provideHttpClient(withInterceptors([httpCacheInterceptor])),
        provideHttpClientTesting(),
      ],
      teardown: { destroyAfterEach: false },
    });
    service = TestBed.inject(UserService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  it('should be created', () => {
    expect(service).toBeTruthy();
  });

  it('should have users resource with default empty array', () => {
    expect(service.users.value()).toEqual([]);
  });

  it('should not request the users before they are loaded', () => {
    testBed.tick();
    httpMock.expectNone(USERS_URL);
    expect(service.users.isLoading()).toBe(false);
  });

  it('should request the users when they are loaded', async () => {
    service.loadUsers();
    expect(service.users.isLoading()).toBe(true);
    testBed.tick();
    const req = httpMock.expectOne(USERS_URL);
    expect(req.request.method).toBe('GET');
    req.flush(users);
    await Promise.resolve(); // wait for loader to return
    expect(service.users.isLoading()).toBe(false);
    expect(service.users.error()).toBeUndefined();
    expect(service.users.value().length).toBe(users.length);
    expect(service.users.value()[0].displayName).toBe('Dr. John Doe');
  });

  it('should request the users when reloading before the first load', async () => {
    // Reloading is what the User Manager does on initialization, so it must
    // start the first load instead of reloading a still idle resource.
    // Another route's UserService may have cached the users already.
    TestBed.inject(HttpClient).get(USERS_URL).subscribe();
    httpMock.expectOne(USERS_URL).flush([]);
    service.reloadUsers();
    expect(service.users.isLoading()).toBe(true);
    testBed.tick();
    const req = httpMock.expectOne(USERS_URL);
    expect(req.request.method).toBe('GET');
    req.flush(users);
    await Promise.resolve(); // wait for loader to return
    expect(service.users.isLoading()).toBe(false);
    expect(service.users.error()).toBeUndefined();
    expect(service.users.value().length).toBe(users.length);
  });

  it('should request the users again when reloading after the first load', async () => {
    service.loadUsers();
    testBed.tick();
    httpMock.expectOne(USERS_URL).flush(users.slice(0, 1));
    await Promise.resolve(); // wait for loader to return
    expect(service.users.value().length).toBe(1);

    service.reloadUsers();
    testBed.tick();
    httpMock.expectOne(USERS_URL).flush(users);
    await Promise.resolve(); // wait for loader to return
    expect(service.users.value().length).toBe(users.length);
  });

  it.each([
    ['changed', 'PATCH', () => service.updateUser(users[0].id, {})],
    ['deleted', 'DELETE', () => service.deleteUser(users[0].id)],
  ])('should drop the cached data of a user who is %s', async (_, method, change) => {
    const [user, otherUser] = users;
    const load = async ({ id }: { id: string }) => {
      service.loadUser(id);
      testBed.tick();
      httpMock.expectOne(`${USERS_URL}/${id}`).flush(user);
      await Promise.resolve(); // wait for loader to return
    };
    const loadList = async () => {
      testBed.tick();
      httpMock.expectOne(USERS_URL).flush(users);
      await Promise.resolve(); // wait for loader to return
    };
    service.loadUsers();
    await loadList();
    await load(user);

    change().subscribe();
    httpMock.expectOne({ method, url: `${USERS_URL}/${user.id}` }).flush(null);

    service.users.reload();
    await loadList();
    await load(otherUser);
    await load(user);
  });
});
