/**
 * Helpers for upload box conflicts caused by unsettled file uploads
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { MaybeBackendError } from '@app/shared/utils/errors';

/**
 * The file uploads that block locking, submitting or archiving an upload box, as
 * reported by a 409 `incompleteOrFailed` response of the RS.
 */
export interface IncompleteOrFailedConflict {
  /** IDs of file uploads that are still uploading (or not re-encrypted yet when archiving) */
  incompleteUploads: string[];
  /** IDs of file uploads whose re-encryption failed ('failed_interrogation') */
  needAttention: string[];
  /**
   * IDs of file uploads that failed or were deleted and were not uploaded again.
   * They block locking and submitting, but not archiving.
   */
  notUploaded: string[];
}

/** The upload box action that was prevented by a conflict */
export type BoxConflictAction = 'Locking' | 'Submission' | 'Archival';

/**
 * Read a list of file upload IDs from a conflict payload.
 * @param value - the value found in the payload
 * @returns the IDs, or an empty list if the value is not a list
 */
function idList(value: unknown): string[] {
  return Array.isArray(value) ? value.map(String) : [];
}

/**
 * Extract the blocking file uploads from a 409 response of the RS.
 * @param err - the error thrown by the request
 * @returns the conflict, or null if the error is not a conflict caused by file uploads
 */
export function parseIncompleteOrFailedConflict(
  err: unknown,
): IncompleteOrFailedConflict | null {
  const response = err as MaybeBackendError | undefined;
  const data = response?.error?.data;
  if (response?.status !== 409 || !data || typeof data !== 'object') return null;
  const payload = data as {
    incomplete_uploads?: unknown;
    need_attention?: unknown;
    not_uploaded?: unknown;
  };
  const conflict: IncompleteOrFailedConflict = {
    incompleteUploads: idList(payload.incomplete_uploads),
    needAttention: idList(payload.need_attention),
    notUploaded: idList(payload.not_uploaded),
  };
  return Object.values(conflict).some((ids) => ids.length) ? conflict : null;
}

/**
 * Describe which file uploads keep an upload box from being locked or archived.
 * @param conflict - the file uploads that block the action
 * @returns a clause naming the number of file uploads of each kind
 */
export function describeUnsettledFiles(conflict: IncompleteOrFailedConflict): string {
  const incomplete = conflict.incompleteUploads.length;
  const failed = conflict.needAttention.length;
  const notUploaded = conflict.notUploaded.length;
  // After "there are still …", the other kinds continue as relative clauses
  const that = incomplete ? 'that ' : '';
  const parts: string[] = [];
  if (incomplete) {
    const [are, uploads] = incomplete === 1 ? ['is', 'upload'] : ['are', 'uploads'];
    parts.push(`there ${are} still ${incomplete} incomplete file ${uploads}`);
  }
  if (failed) {
    const files = failed === 1 ? 'file' : 'files';
    parts.push(`${failed} ${files} ${that}failed re-encryption`);
  }
  if (notUploaded) {
    const [uploads, were] = notUploaded === 1 ? ['upload', 'was'] : ['uploads', 'were'];
    parts.push(`${notUploaded} file ${uploads} ${that}failed or ${were} deleted`);
  }
  const last = parts.pop() ?? '';
  return parts.length ? `${parts.join(', ')} and ${last}` : last;
}

/**
 * Describe why an upload box action was prevented. Failed and deleted uploads are
 * easily overlooked, so for these also say where to find them.
 * @param conflict - the file uploads that blocked the action
 * @param action - the action that was prevented
 * @returns the number of file uploads of each kind in one or two sentences
 */
export function describeIncompleteOrFailedConflict(
  conflict: IncompleteOrFailedConflict,
  action: BoxConflictAction,
): string {
  const reason = `${action} failed because ${describeUnsettledFiles(conflict)}.`;
  if (!conflict.notUploaded.length) return reason;
  // Submitters start from their list of boxes, where the files are not in view
  const where =
    action === 'Submission' ? 'The box details show' : 'The file list shows';
  return `${reason} ${where} which files are affected.`;
}

/**
 * Pick the dialog title for an upload box conflict.
 * @param conflict - the file uploads that blocked the action
 * @returns the title for the most severe kind of file upload in the conflict
 */
export function incompleteOrFailedConflictTitle(
  conflict: IncompleteOrFailedConflict,
): string {
  if (conflict.needAttention.length) return 'Unresolved files detected!';
  if (conflict.notUploaded.length) return 'Failed or deleted uploads detected!';
  return 'Incomplete uploads detected!';
}
