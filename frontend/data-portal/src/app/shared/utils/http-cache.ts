/**
 * In-memory cache for the responses of GET requests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import {
  HttpContext,
  HttpContextToken,
  HttpEvent,
  HttpInterceptorFn,
  HttpResponse,
} from '@angular/common/http';
import { inject, Service } from '@angular/core';
import { finalize, Observable, of, share, tap } from 'rxjs';

/** How long a response may be reused by default, in milliseconds: one hour. */
const DEFAULT_CACHE_TTL = 3_600_000;

/** Collects the cache keys of requests that are invalidated together. */
export class CacheBucket extends Set<string> {}

/** The cache settings of a single request. */
interface CacheOptions {
  /** Collects the cache key of the request */
  bucket?: CacheBucket;
  /** How long the response may be reused, in milliseconds */
  ttl?: number;
}

/** A response together with the time until which it may be reused. */
interface CacheEntry {
  response: HttpResponse<unknown>;
  expires: number;
}

const CACHE_OPTIONS = new HttpContextToken<CacheOptions>(() => ({}));

/**
 * Build the request context that carries the cache settings of a request.
 * @param options - the cache settings
 * @returns the HTTP context to pass along with the request
 */
export function withCache(options: CacheOptions): HttpContext {
  return new HttpContext().set(CACHE_OPTIONS, options);
}

/**
 * Holds the cached responses and the requests in flight.
 *
 * The cache key is the URL including the query parameters. All users of a cached
 * response share the same body, so they must not modify it.
 */
@Service()
export class HttpCacheManager {
  #entries = new Map<string, CacheEntry>();
  #pending = new Map<string, Observable<HttpEvent<unknown>>>();

  /**
   * Make sure that the next request is sent to the backend again.
   *
   * This also covers a request in flight: its response still reaches those who
   * are waiting for it, but is not cached, since it may already be outdated.
   * @param key - a URL including the query parameters, or a bucket of them
   */
  delete(key: string | CacheBucket): void {
    if (typeof key === 'string') {
      this.#entries.delete(key);
      this.#pending.delete(key);
    } else {
      key.forEach((url) => this.delete(url));
      key.clear();
    }
  }

  /**
   * Answer a request from the cache, join the same request in flight or send it.
   * @param key - the URL including the query parameters
   * @param ttl - how long the response may be reused, in milliseconds
   * @param send - sends the request to the backend
   * @returns the events of the request
   */
  fetch(
    key: string,
    ttl: number,
    send: () => Observable<HttpEvent<unknown>>,
  ): Observable<HttpEvent<unknown>> {
    const pending = this.#pending.get(key);
    if (pending) return pending;

    const entry = this.#entries.get(key);
    if (entry && entry.expires > Date.now()) return of(entry.response);

    // `delete` may have removed this request, or a newer one may have replaced it
    const isPending = () => this.#pending.get(key) === request;
    const request: Observable<HttpEvent<unknown>> = send().pipe(
      // The request stops being pending before its response or error is delivered.
      // Otherwise a subscriber that repeats the request right then would join the
      // finished one. `finalize` runs too late for that and only covers cancellation.
      tap({
        next: (event) => {
          if (event instanceof HttpResponse && isPending()) {
            this.#entries.set(key, { response: event, expires: Date.now() + ttl });
            this.#pending.delete(key);
          }
        },
        error: () => {
          if (isPending()) this.#pending.delete(key);
        },
      }),
      finalize(() => {
        if (isPending()) this.#pending.delete(key);
      }),
      share(),
    );
    this.#pending.set(key, request);
    return request;
  }
}

/**
 * Cache all GET requests for JSON data.
 *
 * Use `withCache` to change the time to live or to collect the key in a bucket.
 * @param request - the outgoing request
 * @param next - the next handler in the interceptor chain
 * @returns the events of the request
 */
export const httpCacheInterceptor: HttpInterceptorFn = (request, next) => {
  if (request.method !== 'GET' || request.responseType !== 'json') return next(request);
  const { bucket, ttl = DEFAULT_CACHE_TTL } = request.context.get(CACHE_OPTIONS);
  const key = request.urlWithParams;
  bucket?.add(key);
  return inject(HttpCacheManager).fetch(key, ttl, () => next(request));
};

/**
 * How long a response may be reused for data that goes stale on its own.
 *
 * Most cached responses in this application are metadata that changes only with
 * an archive release, and they keep the long default time to live of the
 * `httpCacheInterceptor`. Upload boxes, grants, access requests and the like are
 * different: they are changed by other users, and files are uploaded with the
 * GHGA Connector entirely outside the portal. The services drop the affected
 * cache entries themselves whenever they change data or fetch it again, so this
 * is only a backstop for an invalidation that was overlooked — short enough to
 * heal on its own, long enough to still collapse a burst of identical requests.
 */
export const VOLATILE_CACHE_TTL = 60_000;

/**
 * Build the request context for an endpoint whose data changes on its own.
 * @param bucket - collects the cache keys of this endpoint, so that all of its
 *   variants (pages, sort orders, filters) can be invalidated together
 * @returns the HTTP context to pass along with the request
 */
export function volatileCacheContext(bucket: CacheBucket): HttpContext {
  return withCache({ bucket, ttl: VOLATILE_CACHE_TTL });
}
