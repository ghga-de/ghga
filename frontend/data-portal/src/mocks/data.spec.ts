/**
 * Test the switches in the mock data
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { USE_REAL_ROR } from './data';

describe('mock data', () => {
  it('mocks ROR, which the Playwright tests rely on', () => {
    expect(USE_REAL_ROR).toBe(false);
  });
});
