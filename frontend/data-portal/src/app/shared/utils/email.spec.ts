/**
 * Test showing obscured email addresses
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { plainEmail } from './email';

describe('plainEmail', () => {
  it('replaces [at] and [dot]', () => {
    expect(plainEmail('dac[at]uni-example[dot]de')).toBe('dac@uni-example.de');
  });

  it('also replaces round brackets, other case and spaces around them', () => {
    expect(plainEmail('dac (AT) uni-example (dot) de')).toBe('dac@uni-example.de');
  });

  it('keeps a plain address', () => {
    expect(plainEmail('dac@uni-example.de')).toBe('dac@uni-example.de');
  });
});
