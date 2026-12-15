/**
 * Test presenting the data access policy of a dataset
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { DataAccessPolicy } from '../models/dataset-details';
import { describeDataAccessPolicy } from './data-access-policy';

const DAP: DataAccessPolicy = {
  name: 'Test policy',
  policy_text: 'Use it well.',
  data_use_permission_term: 'GENERAL_RESEARCH_USE',
  data_use_permission_id: 'DUO:0000042',
  data_access_committee: { alias: 'Test DAC', email: 'dac@example.org' },
};

describe('describeDataAccessPolicy', () => {
  it('makes the permission readable and links it', () => {
    const dap = describeDataAccessPolicy(DAP);
    expect(dap.data_use_permission_term).toBe('general research use');
    expect(dap.data_use_permission_url).toBe(
      'https://purl.obolibrary.org/obo/DUO_0000042',
    );
    expect(dap.data_use_modifiers).toBeUndefined();
    expect(dap.name).toBe('Test policy');
  });

  it('pairs the modifiers with their IDs and drops empty ones', () => {
    const dap = describeDataAccessPolicy({
      ...DAP,
      data_use_modifier_ids: ['DUO:0000043', 'DUO:0000044', ''],
      data_use_modifier_terms: ['CLINICAL_CARE_USE'],
    });
    expect(dap.data_use_modifiers).toEqual([
      {
        id: 'DUO:0000043',
        url: 'https://purl.obolibrary.org/obo/DUO_0000043',
        term: 'clinical care use',
      },
      { id: 'DUO:0000044', url: 'https://purl.obolibrary.org/obo/DUO_0000044' },
    ]);
  });
});
