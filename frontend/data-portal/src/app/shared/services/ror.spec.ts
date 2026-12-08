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
import { cleanRorQuery, rorNameQuery, RorService } from './ror';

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

  /**
   * Expect one pending request to ROR
   * @returns the request
   */
  function expectRequest() {
    return httpMock.expectOne((req) => req.url === 'https://ror.test/v2/organizations');
  }

  it('removes the characters of the query syntax', () => {
    expect(cleanRorQuery('  Max-Planck (Berlin)?  ')).toBe('Max Planck Berlin');
  });

  it('asks for the active organizations with a word starting with each typed word', () => {
    const rest =
      ' AND status:active AND (status:active OR types:education OR types:funder OR external_ids.type:fundref OR external_ids.type:wikidata OR external_ids.type:isni OR links.type:wikipedia)';
    expect(rorNameQuery('Uni Heid')).toBe(
      `names.value:((uni OR uni*) AND (heid OR heid*))${rest}`,
    );
    expect(rorNameQuery('OR Tambo')).toBe(
      `names.value:((or OR or*) AND (tambo OR tambo*))${rest}`,
    );
  });

  it('turns the ROR response into suggestions', async () => {
    const result = firstValueFrom(service.search('Krebsforschung'));
    const request = expectRequest();
    expect(request.request.params.get('query.advanced')).toBe(
      rorNameQuery('Krebsforschung'),
    );
    expect(request.request.params.has('query')).toBe(false);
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

  it('puts the larger organizations first and keeps the order of ROR otherwise', async () => {
    const result = firstValueFrom(service.search('heid'));
    expectRequest().flush({
      items: [
        { id: 'clinic', external_ids: [{}] },
        { id: 'institute', external_ids: [{}] },
        { id: 'university', relationships: [{}, {}], external_ids: [{}, {}] },
        { id: 'hospital', relationships: [{}], external_ids: [{}] },
        { id: 'unknown' },
      ],
    });
    expect((await result).map((org) => org.id)).toEqual([
      'university',
      'hospital',
      'clinic',
      'institute',
      'unknown',
    ]);
  });

  it('puts companies last, however large', async () => {
    const result = firstValueFrom(service.search('heid'));
    expectRequest().flush({
      items: [
        { id: 'group', types: ['company', 'funder'], relationships: [{}, {}, {}] },
        { id: 'subsidiary', types: ['company'] },
        { id: 'clinic', types: ['healthcare'] },
        { id: 'university', types: ['education'], relationships: [{}] },
      ],
    });
    expect((await result).map((org) => org.id)).toEqual([
      'university',
      'clinic',
      'group',
      'subsidiary',
    ]);
  });

  it('shows at most eight suggestions, chosen after sorting', async () => {
    const result = firstValueFrom(service.search('heid'));
    const items = Array.from({ length: 20 }, (_, i) => ({
      id: `org-${i}`,
      relationships: i === 19 ? [{}] : [],
    }));
    expectRequest().flush({ items });
    const ids = (await result).map((org) => org.id);
    expect(ids).toHaveLength(8);
    expect(ids[0]).toBe('org-19');
  });

  it('asks the plain search of ROR if no name matches', async () => {
    const result = firstValueFrom(service.search('DKFZ Heidelberg'));
    expectRequest().flush({ items: [] });
    const request = expectRequest();
    expect(request.request.params.get('query')).toBe('DKFZ Heidelberg');
    expect(request.request.params.has('query.advanced')).toBe(false);
    request.flush({
      items: [{ id: 'small' }, { id: 'large', relationships: [{}] }],
    });
    expect((await result).map((org) => org.id)).toEqual(['small', 'large']);
  });

  it('sends the configured client ID with both searches', () => {
    config.rorClientId = 'test-client';
    service.search('Heidelberg').subscribe();
    const first = expectRequest();
    expect(first.request.headers.get('Client-Id')).toBe('test-client');
    first.flush({ items: [] });
    const second = expectRequest();
    expect(second.request.headers.get('Client-Id')).toBe('test-client');
    second.flush({ items: [] });
  });

  it('sends no request for a query that is too short', async () => {
    expect(await firstValueFrom(service.search(' a '))).toEqual([]);
  });
});
