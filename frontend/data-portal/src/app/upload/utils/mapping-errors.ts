/**
 * Helpers for errors when submitting a file mapping
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { MaybeBackendError } from '@app/shared/utils/errors';

/**
 * Describe why submitting a file mapping failed, based on the RS response.
 * @param err - the error thrown by the request
 * @returns the message to show
 */
export function describeMappingError(err: unknown): string {
  const response = err as MaybeBackendError | undefined;
  const data = response?.error?.data as { error_type?: unknown } | null | undefined;
  if (response?.status === 409 && data?.error_type === 'accession_conflict') {
    return (
      'Failed to submit the file mapping because some files in the study are' +
      ' already mapped to other files or belong to a different study.'
    );
  }
  return 'Failed to submit the file mapping.';
}
