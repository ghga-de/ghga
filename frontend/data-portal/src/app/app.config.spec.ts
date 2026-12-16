/**
 * Test the main app configuration
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { appConfig } from './app.config';

describe('appConfig', () => {
  // Without the cache the app still works, only with more requests, so nothing
  // else would fail if it were no longer registered.
  it('should answer repeated requests from the HTTP cache', () => {
    TestBed.configureTestingModule({
      providers: [...appConfig.providers, provideHttpClientTesting()],
    });
    const http = TestBed.inject(HttpClient);
    const backend = TestBed.inject(HttpTestingController);
    const received: unknown[] = [];

    http.get('/things').subscribe((body) => received.push(body));
    backend.expectOne('/things').flush('data');
    http.get('/things').subscribe((body) => received.push(body));

    backend.expectNone('/things');
    expect(received).toEqual(['data', 'data']);
  });
});
