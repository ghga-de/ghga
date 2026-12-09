/**
 * Models for institutions and their records in the Research Organization Registry (ROR)
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

/**
 * An institution as entered in a form, linked to its ROR record if it has been picked from ROR
 */
export interface Institution {
  name: string;
  ror_id: string | null;
}

/**
 * An organization suggested by ROR
 */
export interface RorOrganization {
  /** The ROR ID, a URL like https://ror.org/04cdgtt98 */
  id: string;
  /** The display name in ROR */
  name: string;
  /** Another name of the organization that matches the query better, if any */
  alias: string;
  city: string;
  /** The ISO 3166-1 alpha-2 code of the country */
  country: string;
  countryName: string;
}

/**
 * A name of an organization in a response of the ROR API (v2)
 */
export interface RorName {
  value: string;
  types?: string[];
}

/**
 * An organization in a response of the ROR API (v2), with only the fields used here
 */
export interface RorItem {
  id: string;
  names?: RorName[];
  locations?: {
    geonames_details?: { name?: string; country_code?: string; country_name?: string };
  }[];
  /** The kinds of organization this is, such as "education", "facility" or "company" */
  types?: string[];
  /** The related organizations, such as the institutes and hospitals of a university */
  relationships?: unknown[];
  /** The identifiers of the organization in other registries, such as ISNI or Wikidata */
  external_ids?: unknown[];
}

/**
 * A search response of the ROR API (v2), with only the fields used here
 */
export interface RorSearchResponse {
  items?: RorItem[];
}
