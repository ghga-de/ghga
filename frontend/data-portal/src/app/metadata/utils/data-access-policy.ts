/**
 * Presenting the data access policy of a dataset
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { DataAccessPolicy } from '../models/dataset-details';

/** Where the terms of the Data Use Ontology (DUO) are described */
const BASE_DUO_URL = 'https://purl.obolibrary.org/obo/';

/**
 * A data use term with a link to its description, if it has an ID
 */
export interface DataUseTerm {
  id?: string;
  url?: string;
  term?: string;
}

/**
 * A data access policy with its data use terms readable and linked
 */
export interface DescribedDataAccessPolicy extends DataAccessPolicy {
  data_use_permission_url: string;
  data_use_modifiers: DataUseTerm[] | undefined;
}

/**
 * Get the link to the description of a DUO term
 * @param id - the ID of the term, like DUO:0000042
 */
function duoUrl(id: string): string {
  return `${BASE_DUO_URL}${id.replace(':', '_')}`;
}

/**
 * Turn a DUO term like GENERAL_RESEARCH_USE into readable text
 * @param term - the term as submitted
 */
function readableTerm(term: string): string {
  return term.toLowerCase().replaceAll('_', ' ');
}

/**
 * Make the data use terms of a data access policy readable and link them to their descriptions
 * @param dap - the data access policy as submitted
 * @returns the policy with readable, linked data use terms
 */
export function describeDataAccessPolicy(
  dap: DataAccessPolicy,
): DescribedDataAccessPolicy {
  const modifierIds = dap.data_use_modifier_ids || [];
  const modifierTerms = dap.data_use_modifier_terms || [];
  const numModifiers = Math.max(modifierIds.length, modifierTerms.length);
  // A trailing separator in the submitted id list yields an empty id with no term.
  const modifiers = Array.from({ length: numModifiers }, (_, idx) => ({
    id: modifierIds[idx],
    url: modifierIds[idx] ? duoUrl(modifierIds[idx]) : undefined,
    term: modifierTerms[idx] ? readableTerm(modifierTerms[idx]) : undefined,
  })).filter((modifier) => modifier.id || modifier.term);
  return {
    ...dap,
    data_use_permission_term: readableTerm(dap.data_use_permission_term),
    data_use_permission_url: duoUrl(dap.data_use_permission_id),
    data_use_modifiers: modifiers.length ? modifiers : undefined,
  };
}
