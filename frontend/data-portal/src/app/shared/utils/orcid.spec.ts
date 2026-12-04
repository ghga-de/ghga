/**
 * Test checking ORCID iDs
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { checkOrcid } from './orcid';

describe('checkOrcid', () => {
  it('accepts a valid ORCID', () => {
    expect(checkOrcid('0000-0002-1825-0097')).toEqual({ orcid: '0000-0002-1825-0097' });
  });

  it('accepts a check digit X', () => {
    expect(checkOrcid('0000-0002-1694-233X')).toEqual({ orcid: '0000-0002-1694-233X' });
  });

  it('normalizes a pasted URL, spaces, missing hyphens and a lowercase x', () => {
    expect(checkOrcid(' https://orcid.org/0000-0002-1825-0097 ')).toEqual({
      orcid: '0000-0002-1825-0097',
    });
    expect(checkOrcid('000000021694233x')).toEqual({ orcid: '0000-0002-1694-233X' });
    expect(checkOrcid('0000 0002 1825 0097')).toEqual({ orcid: '0000-0002-1825-0097' });
    expect(checkOrcid('0000-0002 18250097')).toEqual({ orcid: '0000-0002-1825-0097' });
  });

  it('reports a wrong check digit', () => {
    expect(checkOrcid('0000-0002-1825-0098')).toEqual({ error: 'checksum' });
  });

  it('reports a wrong format', () => {
    expect(checkOrcid('0000-0002-1825')).toEqual({ error: 'format' });
    expect(checkOrcid('abcd-0002-1825-0097')).toEqual({ error: 'format' });
  });
});
