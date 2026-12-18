/**
 * Test the in-memory cache for the responses of GET requests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { retry } from 'rxjs';
import {
  CacheBucket,
  httpCacheInterceptor,
  HttpCacheManager,
  volatileCacheContext,
  withCache,
} from './http-cache';

const URL = '/things';

describe('HTTP cache', () => {
  let http: HttpClient;
  let backend: HttpTestingController;
  let cache: HttpCacheManager;

  beforeEach(() => {
    vitest.useFakeTimers();
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(withInterceptors([httpCacheInterceptor])),
        provideHttpClientTesting(),
      ],
    });
    http = TestBed.inject(HttpClient);
    backend = TestBed.inject(HttpTestingController);
    cache = TestBed.inject(HttpCacheManager);
  });

  afterEach(() => {
    vitest.useRealTimers();
    backend.verify();
  });

  /**
   * Request data and record what arrives
   * @param url - the URL to request
   * @param context - the cache settings, if any
   * @returns the list that the received bodies are added to
   */
  function get(url = URL, context = withCache({})): unknown[] {
    const received: unknown[] = [];
    http.get(url, { context }).subscribe((body) => received.push(body));
    return received;
  }

  it('should answer a repeated request from the cache', () => {
    get();
    backend.expectOne(URL).flush('first');
    expect(get()).toEqual(['first']);
  });

  it('should tell requests apart by their query parameters', () => {
    const received: unknown[] = [];
    const getPage = (page: number) =>
      http.get(URL, { params: { page } }).subscribe((body) => received.push(body));
    getPage(1);
    backend.expectOne(`${URL}?page=1`).flush('one');
    getPage(2);
    backend.expectOne(`${URL}?page=2`).flush('two');
    getPage(1);
    expect(received).toEqual(['one', 'two', 'one']);
  });

  it('should keep a response for an hour by default', () => {
    get();
    backend.expectOne(URL).flush('old');
    vitest.advanceTimersByTime(3_599_999);
    expect(get()).toEqual(['old']);
    vitest.advanceTimersByTime(1);
    const renewed = get();
    backend.expectOne(URL).flush('new');
    expect(renewed).toEqual(['new']);
  });

  it('should respect the time to live of a request', () => {
    get(URL, withCache({ ttl: 1000 }));
    backend.expectOne(URL).flush('old');
    vitest.advanceTimersByTime(1000);
    const renewed = get();
    backend.expectOne(URL).flush('new');
    expect(renewed).toEqual(['new']);
  });

  it('should count the time to live from the arrival of the response', () => {
    get(URL, withCache({ ttl: 1000 }));
    vitest.advanceTimersByTime(5000);
    backend.expectOne(URL).flush('slow');
    vitest.advanceTimersByTime(999);
    expect(get()).toEqual(['slow']);
  });

  it('should renew an expired response only once at a time', () => {
    get(URL, withCache({ ttl: 1000 }));
    backend.expectOne(URL).flush('old');
    vitest.advanceTimersByTime(1000);
    const first = get();
    const second = get();
    backend.expectOne(URL).flush('new');
    expect(first).toEqual(['new']);
    expect(second).toEqual(['new']);
  });

  it('should keep volatile data for a minute and collect it in the bucket', () => {
    const bucket = new CacheBucket();
    const context = volatileCacheContext(bucket);
    get(URL, context);
    backend.expectOne(URL).flush('old');
    expect([...bucket]).toEqual([URL]);
    vitest.advanceTimersByTime(59_999);
    expect(get(URL, context)).toEqual(['old']);
    vitest.advanceTimersByTime(1);
    const renewed = get(URL, context);
    backend.expectOne(URL).flush('new');
    expect(renewed).toEqual(['new']);
  });

  it('should send the same request only once at a time', () => {
    const first = get();
    const second = get();
    backend.expectOne(URL).flush('shared');
    expect(first).toEqual(['shared']);
    expect(second).toEqual(['shared']);
  });

  it('should answer a request repeated while the response is delivered', () => {
    let repeated: unknown[] = [];
    http.get(URL).subscribe(() => (repeated = get()));
    backend.expectOne(URL).flush('data');
    expect(repeated).toEqual(['data']);
  });

  it('should not cache errors', () => {
    let status = 0;
    http.get(URL).subscribe({ error: (error) => (status = error.status) });
    backend.expectOne(URL).flush(null, { status: 500, statusText: 'Failed' });
    expect(status).toBe(500);
    const retried = get();
    backend.expectOne(URL).flush('data');
    expect(retried).toEqual(['data']);
  });

  it('should share and cache a request repeated while the error is delivered', () => {
    const received: unknown[] = [];
    http
      .get(URL)
      .pipe(retry(1))
      .subscribe((body) => received.push(body));
    backend.expectOne(URL).flush(null, { status: 500, statusText: 'Failed' });
    const joined = get();
    backend.expectOne(URL).flush('data');
    expect(received).toEqual(['data']);
    expect(joined).toEqual(['data']);
    expect(get()).toEqual(['data']);
  });

  it('should cancel a request only when nobody waits for it any more', () => {
    const first = http.get(URL).subscribe();
    const second = http.get(URL).subscribe();
    const request = backend.expectOne(URL);
    first.unsubscribe();
    expect(request.cancelled).toBe(false);
    second.unsubscribe();
    expect(request.cancelled).toBe(true);
    const repeated = get();
    backend.expectOne(URL).flush('data');
    expect(repeated).toEqual(['data']);
  });

  it('should cache neither other methods nor other response types', () => {
    for (let i = 0; i < 2; i++) {
      http.post(URL, {}).subscribe();
      backend.expectOne({ method: 'POST', url: URL }).flush('data');
      http.get(URL, { responseType: 'text' }).subscribe();
      backend.expectOne({ method: 'GET', url: URL }).flush('data');
    }
  });

  it('should drop the response of a single URL', () => {
    get();
    backend.expectOne(URL).flush('old');
    get('/others');
    backend.expectOne('/others').flush('other');
    cache.delete(URL);
    const renewed = get();
    backend.expectOne(URL).flush('new');
    expect(renewed).toEqual(['new']);
    expect(get('/others')).toEqual(['other']);
  });

  it('should drop the responses of all URLs in a bucket', () => {
    const bucket = new CacheBucket();
    const urls = [`${URL}?page=1`, `${URL}?page=2`];
    urls.forEach((url) => {
      get(url, withCache({ bucket }));
      backend.expectOne(url).flush('old');
    });
    cache.delete(bucket);
    expect(bucket.size).toBe(0);
    urls.forEach((url) => {
      get(url);
      backend.expectOne(url).flush('new');
    });
  });

  it('should not cache a response that was dropped while in flight', () => {
    const waiting = get();
    const outdated = backend.expectOne(URL);
    cache.delete(URL);
    outdated.flush('old');
    expect(waiting).toEqual(['old']);
    const renewed = get();
    backend.expectOne(URL).flush('new');
    expect(renewed).toEqual(['new']);
  });

  it('should not cache a response whose bucket was dropped while in flight', () => {
    const bucket = new CacheBucket();
    get(URL, withCache({ bucket }));
    const outdated = backend.expectOne(URL);
    cache.delete(bucket);
    outdated.flush('old');
    const renewed = get();
    backend.expectOne(URL).flush('new');
    expect(renewed).toEqual(['new']);
  });

  it('should keep the newer response when a dropped one arrives later', () => {
    get();
    const outdated = backend.expectOne(URL);
    cache.delete(URL);
    get();
    backend.expectOne(URL).flush('new');
    outdated.flush('old');
    expect(get()).toEqual(['new']);
  });

  it('should keep waiting for the newer request when a dropped one arrives first', () => {
    get();
    const outdated = backend.expectOne(URL);
    cache.delete(URL);
    const renewed = get();
    const current = backend.expectOne(URL);
    outdated.flush('old');
    const joined = get();
    current.flush('new');
    expect(renewed).toEqual(['new']);
    expect(joined).toEqual(['new']);
  });

  it('should keep waiting for the newer request when a dropped one fails', () => {
    http.get(URL).subscribe({ error: () => undefined });
    const outdated = backend.expectOne(URL);
    cache.delete(URL);
    const renewed = get();
    const current = backend.expectOne(URL);
    outdated.flush(null, { status: 500, statusText: 'Failed' });
    const joined = get();
    current.flush('new');
    expect(renewed).toEqual(['new']);
    expect(joined).toEqual(['new']);
  });
});
