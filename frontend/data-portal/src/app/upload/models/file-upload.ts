/**
 * File upload related models
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

/** All possible file upload states */
export type FileUploadState =
  | 'init'
  | 'inbox'
  | 'failed'
  | 'cancelled'
  | 'interrogated'
  | 'failed_interrogation'
  | 'awaiting_archival'
  | 'archived';

/** User-friendly display names for file upload states */
export const FileUploadStatePrintable: Record<FileUploadState, string> = {
  init: 'uploading…',
  inbox: 're-encrypting…',
  interrogated: 're-encrypted',
  failed_interrogation: 're-encryption failed',
  awaiting_archival: 'awaiting archival…',
  archived: 'archived',
  failed: 'failed',
  cancelled: 'deleted',
};

/** State-specific text classes for file upload states */
export const FileUploadStateClass: Record<FileUploadState, string> = {
  init: 'text-warning',
  inbox: 'text-warning',
  interrogated: 'text-success',
  failed_interrogation: 'text-error',
  awaiting_archival: 'text-warning',
  archived: 'text-gray-600',
  failed: 'text-error',
  cancelled: 'text-error',
};

/** Number of file uploads per state in an upload box; absent states count zero */
export type FileUploadStateCounts = Partial<Record<FileUploadState, number>>;

/** Coarse groups of file upload states, used where the eight states take too much room */
export type FileUploadStateGroup = 'archived' | 'ready' | 'in_progress' | 'failed';

/** A group of file upload states with how it is displayed */
export interface FileUploadStateGroupInfo {
  group: FileUploadStateGroup;
  label: string;
  /** The states in the group, in the order of the upload lifecycle */
  states: FileUploadState[];
  /** Background class of the group's segment in a stacked bar */
  barClass: string;
}

/**
 * The state groups from the most to the least finished. Uploads that are still
 * running (`init`), failed or were deleted (`cancelled`) belong to no group, since
 * they are no files of the box, so the groups add up to its file count.
 */
export const FILE_UPLOAD_STATE_GROUPS: FileUploadStateGroupInfo[] = [
  {
    group: 'archived',
    label: 'archived',
    states: ['archived'],
    barClass: 'bg-gray-400',
  },
  { group: 'ready', label: 'ready', states: ['interrogated'], barClass: 'bg-success' },
  {
    group: 'in_progress',
    label: 'in progress',
    states: ['inbox', 'awaiting_archival'],
    barClass: 'bg-warning',
  },
  {
    group: 'failed',
    label: 'failed',
    states: ['failed_interrogation'],
    barClass: 'bg-error',
  },
];

/**
 * Count the file uploads in a group of states.
 * @param counts - the number of file uploads per state
 * @param group - the group of states to count
 * @returns the number of file uploads in any state of the group
 */
export function countFileUploadStateGroup(
  counts: FileUploadStateCounts,
  group: FileUploadStateGroup,
): number {
  const states = FILE_UPLOAD_STATE_GROUPS.find((info) => info.group === group)!.states;
  return states.reduce((sum, state) => sum + (counts[state] ?? 0), 0);
}

/**
 * The states of uploads that left no file in the box. Uploading the file again
 * under the same name replaces such an upload, so each one that is left stands
 * for a file that is missing, unless it was deleted on purpose.
 */
export const NOT_UPLOADED_STATES: FileUploadState[] = ['failed', 'cancelled'];

/**
 * Count the uploads that failed or were deleted and not uploaded again.
 * @param counts - the number of file uploads per state
 * @returns the number of file uploads that left no file in the box
 */
export function countNotUploaded(counts: FileUploadStateCounts): number {
  return NOT_UPLOADED_STATES.reduce((sum, state) => sum + (counts[state] ?? 0), 0);
}

/** A file upload with its accession number */
export interface FileUploadWithAccession {
  /** Unique identifier for the file upload */
  id: string;
  /** ID of the underlying file upload box this file belongs to */
  box_id: string;
  /** The alias (filename) of the uploaded file */
  alias: string;
  /** The state of the file upload */
  state: FileUploadState;
  /** Timestamp of when state was updated */
  state_updated: string;
  /** The storage alias of the Data Hub housing the file */
  storage_alias: string;
  /** The name of the bucket where the file is currently stored */
  bucket_id: string;
  /** SHA-256 checksum of the entire unencrypted file content */
  decrypted_sha256: string | null;
  /** The size of the unencrypted file in bytes */
  decrypted_size: number;
  /** The encrypted size of the file before re-encryption */
  encrypted_size: number;
  /** The number of bytes in each file part (last part is likely smaller) */
  part_size: number;
  /** The accession number assigned to this file */
  accession: string | null;
}

/**
 * A page of file uploads for an upload box, plus the total unpaginated count,
 * as returned by the paginated `/upload-boxes/{id}/uploads` endpoint of the RS.
 */
export interface BoxUploadsPage {
  /** The file uploads on this page, in the requested sort order */
  items: FileUploadWithAccession[];
  /** The total number of file uploads in the box (unpaginated) */
  total_count: number;
}

/** An empty page of file uploads, used as default value for the resources */
export const emptyBoxUploadsPage: BoxUploadsPage = { items: [], total_count: 0 };

/** Default number of file uploads requested per page (the backend default) */
export const DEFAULT_UPLOADS_PAGE_SIZE = 10;

/**
 * The largest page size the RS accepts for the file uploads endpoint. Also used
 * as the page size when the complete file list of a box is requested at once.
 */
export const MAX_UPLOADS_PAGE_SIZE = 1000;

/**
 * Mapping from the columns of the file uploads table to the field names the RS
 * accepts in the `sort` query parameter. Columns absent here are not sortable on
 * the server and must not offer a sort header, since sorting a single page in the
 * browser would order only the visible rows while looking authoritative.
 */
export const FileUploadSortFields: Record<string, string> = {
  alias: 'alias',
  status: 'state',
  size: 'decrypted_size',
  uploaded: 'state_updated',
  accession: 'accession',
};

/** Sort direction of the file uploads table (matches Material's SortDirection) */
export type FileUploadSortDirection = 'asc' | 'desc' | '';

/** The order the RS falls back to when no sort parameter is given */
const DEFAULT_UPLOADS_SORT_COLUMN = 'alias';

/**
 * Translate a sorted table column into the `sort` query parameter of the RS.
 * @param column - the sorted column of the file uploads table
 * @param direction - the direction the column is sorted in
 * @returns the sort specification, or undefined for the default server order
 */
export function fileUploadSortSpec(
  column: string,
  direction: FileUploadSortDirection,
): string | undefined {
  const field = FileUploadSortFields[column];
  if (!field || !direction) return undefined;
  return direction === 'desc' ? `-${field}` : field;
}

/**
 * Translate a `sort` query parameter back into the table column and direction,
 * so the sort headers reflect the order the server actually applied.
 * @param spec - the sort specification, or undefined for the default server order
 * @returns the sorted column and its direction
 */
export function fileUploadSortState(spec: string | undefined): {
  column: string;
  direction: FileUploadSortDirection;
} {
  const direction: FileUploadSortDirection = spec?.startsWith('-') ? 'desc' : 'asc';
  const field = spec?.replace(/^-/, '');
  const column = field
    ? Object.keys(FileUploadSortFields).find(
        (key) => FileUploadSortFields[key] === field,
      )
    : undefined;
  return column
    ? { column, direction }
    : { column: DEFAULT_UPLOADS_SORT_COLUMN, direction: 'asc' };
}
