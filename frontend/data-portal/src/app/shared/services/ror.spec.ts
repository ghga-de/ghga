/**
 * Test the ROR service
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { rorOrganizations } from '@app/../mocks/data';
import { firstValueFrom } from 'rxjs';
import { ConfigService } from './config';
import { cleanRorQuery, RorService } from './ror';

describe('RorService', () => {
  let service: RorService;
  let httpMock: HttpTestingController;
  const config = { rorUrl: 'https://ror.test/v2', rorClientId: undefined as unknown };

  beforeEach(() => {
    config.rorClientId = undefined;
    TestBed.configureTestingModule({
      providers: [
        { provide: ConfigService, useValue: config },
        provideHttpClient(),
        provideHttpClientTesting(),
      ],
    });
    service = TestBed.inject(RorService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => httpMock.verify());

  it('removes the characters of the query syntax', () => {
    expect(cleanRorQuery('  Max-Planck (Berlin)?  ')).toBe('Max Planck Berlin');
  });

  it('turns the ROR response into suggestions', async () => {
    const result = firstValueFrom(service.search('Krebsforschung'));
    const request = httpMock.expectOne(
      'https://ror.test/v2/organizations?query=Krebsforschung',
    );
    expect(request.request.headers.has('Client-Id')).toBe(false);
    request.flush(rorOrganizations);
    expect(await result).toEqual([
      {
        id: 'https://ror.org/04cdgtt98',
        name: 'German Cancer Research Center',
        alias: 'Deutsches Krebsforschungszentrum',
        city: 'Heidelberg',
        country: 'DE',
        countryName: 'Germany',
      },
      {
        id: 'https://ror.org/038t36y30',
        name: 'Heidelberg University',
        alias: '',
        city: 'Heidelberg',
        country: 'DE',
        countryName: 'Germany',
      },
      {
        id: 'https://ror.org/03a1kwz48',
        name: 'University of Tübingen',
        alias: '',
        city: 'Tübingen',
        country: 'DE',
        countryName: 'Germany',
      },
    ]);
  });

  it('sends the configured client ID', () => {
    config.rorClientId = 'test-client';
    service.search('Heidelberg').subscribe();
    const request = httpMock.expectOne(
      'https://ror.test/v2/organizations?query=Heidelberg',
    );
    expect(request.request.headers.get('Client-Id')).toBe('test-client');
    request.flush({ items: [] });
  });

  it('sends no request for a query that is too short', async () => {
    expect(await firstValueFrom(service.search(' a '))).toEqual([]);
  });
});
