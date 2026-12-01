/**
 * Service that searches the Research Organization Registry (ROR)
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpClient, HttpHeaders } from '@angular/common/http';
import { inject, Service } from '@angular/core';
import { map, Observable, of } from 'rxjs';
import { RorItem, RorName, RorOrganization, RorSearchResponse } from '../models/ror';
import { ConfigService } from './config';

/** The number of suggestions shown at most */
export const MAX_ROR_SUGGESTIONS = 8;

/** Queries shorter than this are not sent */
export const MIN_ROR_QUERY_LENGTH = 2;

/**
 * Remove the characters that have a meaning in the query syntax of ROR
 * @param query - the text as typed
 * @returns the text to send as query
 */
export function cleanRorQuery(query: string): string {
  return query
    .replace(/[+\-=&|<>!(){}[\]^"~*?:\\/]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * Fold a text for a comparison that ignores case and accents
 * @param text - the text to fold
 * @returns the folded text
 */
function fold(text: string): string {
  return text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
}

/**
 * Check whether a name contains all words of a query
 * @param name - the name to check
 * @param query - the query
 * @returns whether every word of the query occurs in the name
 */
function matches(name: string, query: string): boolean {
  const folded = fold(name);
  return fold(query)
    .split(' ')
    .every((word) => folded.includes(word));
}

/**
 * Convert an organization in a ROR response to a suggestion
 * @param item - the organization as returned by ROR
 * @param query - the query, to find the name the user typed
 * @returns the suggestion
 */
export function rorItemToOrganization(item: RorItem, query: string): RorOrganization {
  const names: RorName[] = item.names ?? [];
  const name =
    (names.find((n) => n.types?.includes('ror_display')) ?? names[0])?.value ?? item.id;
  // display names are often English; show the name that was actually typed as well
  const alias = matches(name, query)
    ? undefined
    : names.find((n) => n.value !== name && matches(n.value, query));
  const geo = item.locations?.[0]?.geonames_details ?? {};
  return {
    id: item.id,
    name,
    alias: alias?.value ?? '',
    city: geo.name ?? '',
    country: geo.country_code ?? '',
    countryName: geo.country_name ?? '',
  };
}

/**
 * This service suggests institutions from ROR
 */
@Service()
export class RorService {
  #http = inject(HttpClient);
  #config = inject(ConfigService);

  /**
   * Search ROR for organizations matching the query
   * @param query - the text as typed
   * @returns the best matches, none if the query is too short
   */
  search(query: string): Observable<RorOrganization[]> {
    const cleaned = cleanRorQuery(query);
    if (cleaned.length < MIN_ROR_QUERY_LENGTH) return of([]);
    const clientId = this.#config.rorClientId;
    const headers = clientId ? new HttpHeaders({ 'Client-Id': clientId }) : undefined;
    return this.#http
      .get<RorSearchResponse>(`${this.#config.rorUrl}/organizations`, {
        params: { query: cleaned },
        headers,
      })
      .pipe(
        map((response) =>
          (response.items ?? [])
            .slice(0, MAX_ROR_SUGGESTIONS)
            .map((item) => rorItemToOrganization(item, cleaned)),
        ),
      );
  }
}
