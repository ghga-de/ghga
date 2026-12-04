/**
 * Test the list of countries
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { COUNTRIES, countryName } from './countries';

describe('COUNTRIES', () => {
  it('has English names sorted alphabetically', () => {
    const names = COUNTRIES.map((country) => country.name);
    expect(names).toEqual([...names].sort((a, b) => a.localeCompare(b)));
    expect(COUNTRIES).toContainEqual({ code: 'DE', name: 'Germany' });
  });

  it('names a country by its code', () => {
    expect(countryName('NL')).toBe('Netherlands');
    expect(countryName('ZZ')).toBe('ZZ');
  });
});
