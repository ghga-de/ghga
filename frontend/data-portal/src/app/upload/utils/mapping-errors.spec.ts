/**
 * Tests for the file mapping error helpers
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpErrorResponse } from '@angular/common/http';
import { describeMappingError } from './mapping-errors';

describe('describeMappingError', () => {
  it('should explain a conflict with existing mappings or another study', () => {
    const err = new HttpErrorResponse({
      status: 409,
      error: {
        exception_id: 'accessionMapError',
        data: { error_type: 'accession_conflict', conflicting_accessions: ['meta-1'] },
      },
    });
    expect(describeMappingError(err)).toMatch(/belong to a different study/);
  });

  it.each([
    new HttpErrorResponse({
      status: 409,
      error: { exception_id: 'accessionMapError', data: { error_type: 'archived' } },
    }),
    new HttpErrorResponse({ status: 500, error: null }),
    new Error('failed'),
    undefined,
  ])('should fall back to a general message for other errors', (err) => {
    expect(describeMappingError(err)).toBe('Failed to submit the file mapping.');
  });
});
