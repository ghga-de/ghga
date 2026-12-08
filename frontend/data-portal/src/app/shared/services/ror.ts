/**
 * Service that searches the Research Organization Registry (ROR)
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpClient, HttpHeaders } from '@angular/common/http';
import { inject, Service } from '@angular/core';
import { map, Observable, of, switchMap } from 'rxjs';
import { RorItem, RorName, RorOrganization, RorSearchResponse } from '../models/ror';
import { ConfigService } from './config';

/** The number of suggestions shown at most, which is all that ROR returns for a request */
export const MAX_ROR_SUGGESTIONS = 20;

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
 * What marks an organization as large and well known, since ROR records no size
 *
 * ROR returns 20 organizations in the order of its score, and all names that start with
 * a typed word score alike. Each of these adds to the score, without excluding anything,
 * so that the large organizations are among the 20 that are sorted here.
 */
const SIGNS_OF_SIZE = [
  'types:education',
  'types:funder',
  'external_ids.type:fundref',
  'external_ids.type:wikidata',
  'external_ids.type:isni',
  'links.type:wikipedia',
];

/**
 * Build the query for the organizations whose names have a word starting with each typed word
 *
 * The plain `query` of ROR matches whole words only, so it finds nothing while a word is
 * still being typed, and it takes any one of the words as a match.
 * @param cleaned - the text as typed, without the characters of the query syntax
 * @returns the query in the syntax of the `query.advanced` parameter
 */
export function rorNameQuery(cleaned: string): string {
  // in lower case no word reads as one of the operators AND, OR and NOT
  const words = cleaned.toLowerCase().split(' ');
  // the whole word next to the prefix makes ROR list the names with exactly that word first
  const names = words.map((word) => `(${word} OR ${word}*)`).join(' AND ');
  // naming the status in a query lifts the limit of ROR to active organizations, so set it
  // again; the first alternative holds for all of them, which keeps the rest optional
  const size = ['status:active', ...SIGNS_OF_SIZE].join(' OR ');
  return `names.value:(${names}) AND status:active AND (${size})`;
}

/**
 * Estimate how large an organization is
 *
 * A large organization has more related organizations, such as institutes and hospitals,
 * and more identifiers in other registries.
 * @param item - the organization as returned by ROR
 * @returns a number that is higher for a larger organization
 */
function prominence(item: RorItem): number {
  return (item.relationships?.length ?? 0) + (item.external_ids?.length ?? 0);
}

/**
 * Compare two organizations for the order of the suggestions
 *
 * Companies come last, however large, since requesters mostly work at research
 * organizations; within both groups the larger ones come first.
 * @param a - an organization as returned by ROR
 * @param b - another one
 * @returns a negative number if the first one comes first
 */
function bySuggestionOrder(a: RorItem, b: RorItem): number {
  const company = (item: RorItem) => Number(item.types?.includes('company') ?? false);
  return company(a) - company(b) || prominence(b) - prominence(a);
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
   *
   * The organizations whose names have a word starting with each typed word come with
   * the larger ones first and companies last. If there are none, as for a name typed
   * together with its city or misspelled, the plain search of ROR decides, in its own order.
   * @param query - the text as typed
   * @returns the best matches, none if the query is too short
   */
  search(query: string): Observable<RorOrganization[]> {
    const cleaned = cleanRorQuery(query);
    if (cleaned.length < MIN_ROR_QUERY_LENGTH) return of([]);
    return this.#fetch({ 'query.advanced': rorNameQuery(cleaned) }).pipe(
      // the sort is stable, so the order of ROR decides between equally large ones
      map((items) => [...items].sort(bySuggestionOrder)),
      switchMap((items) =>
        items.length ? of(items) : this.#fetch({ query: cleaned }),
      ),
      map((items) =>
        items
          .slice(0, MAX_ROR_SUGGESTIONS)
          .map((item) => rorItemToOrganization(item, cleaned)),
      ),
    );
  }

  /**
   * Fetch the first page of organizations that ROR finds
   * @param params - the query parameters
   * @returns the organizations in the order of ROR
   */
  #fetch(params: Record<string, string>): Observable<RorItem[]> {
    const clientId = this.#config.rorClientId;
    const headers = clientId ? new HttpHeaders({ 'Client-Id': clientId }) : undefined;
    return this.#http
      .get<RorSearchResponse>(`${this.#config.rorUrl}/organizations`, {
        params,
        headers,
      })
      .pipe(map((response) => response.items ?? []));
  }
}
