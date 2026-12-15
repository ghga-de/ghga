/**
 * Test the upload box models.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { describe, expect, it } from 'vitest';
import {
  fileStateCountsOf,
  matchesFileStatesFilter,
  needsFileStateCounts,
  UploadBoxFileStatesFilter,
  UploadBoxState,
} from './box';
import { FileUploadStateCounts } from './file-upload';

const BOX_ID = 'test-box';
const { open, locked, archived } = UploadBoxState;

/**
 * Check a condition against a box with the given state counts.
 * @param counts - the number of files per state
 * @param filter - the condition to check
 * @returns whether the condition is met
 */
function matches(
  counts: FileUploadStateCounts,
  filter: UploadBoxFileStatesFilter,
): boolean {
  const fileCount = Object.entries(counts)
    .filter(([state]) => !['init', 'failed', 'cancelled'].includes(state))
    .reduce((sum, [, n]) => sum + n, 0);
  return matchesFileStatesFilter(
    { id: BOX_ID, state: open, file_count: fileCount },
    { [BOX_ID]: counts },
    filter,
  );
}

describe('matchesFileStatesFilter', () => {
  it('should match no files yet only for an empty box', () => {
    expect(matches({}, 'no_files')).toBe(true);
    const emptyBox = { id: BOX_ID, state: open, file_count: 0 };
    const fullBox = { id: BOX_ID, state: open, file_count: 2 };
    expect(matchesFileStatesFilter(emptyBox, undefined, 'no_files')).toBe(true);
    expect(matchesFileStatesFilter(fullBox, undefined, 'no_files')).toBe(false);
  });

  it('should match all files ready only if every file is re-encrypted', () => {
    expect(matches({ interrogated: 3 }, 'all_ready')).toBe(true);
    expect(matches({ interrogated: 3, cancelled: 1 }, 'all_ready')).toBe(false);
    expect(matches({ interrogated: 3, init: 1 }, 'all_ready')).toBe(false);
    expect(matches({ interrogated: 3, failed: 1 }, 'all_ready')).toBe(false);
    expect(matches({ interrogated: 3, inbox: 1 }, 'all_ready')).toBe(false);
    expect(matches({ archived: 3 }, 'all_ready')).toBe(false);
    expect(matches({}, 'all_ready')).toBe(false);
  });

  it('should match some files not ready if the box waits for any file', () => {
    expect(matches({ interrogated: 3, inbox: 1 }, 'some_not_ready')).toBe(true);
    expect(matches({ interrogated: 3, init: 1 }, 'some_not_ready')).toBe(true);
    expect(
      matches({ interrogated: 3, failed_interrogation: 1 }, 'some_not_ready'),
    ).toBe(true);
    expect(matches({ interrogated: 3, failed: 1 }, 'some_not_ready')).toBe(true);
    expect(matches({ interrogated: 3, cancelled: 1 }, 'some_not_ready')).toBe(true);
    expect(matches({ failed: 2 }, 'some_not_ready')).toBe(true);
    expect(matches({ init: 1 }, 'some_not_ready')).toBe(true);
    expect(matches({ interrogated: 3, archived: 1 }, 'some_not_ready')).toBe(false);
    expect(matches({}, 'some_not_ready')).toBe(false);
  });

  it('should match files in progress and failed files separately', () => {
    const counts = { awaiting_archival: 1, failed_interrogation: 0 };
    expect(matches(counts, 'some_in_progress')).toBe(true);
    expect(matches(counts, 'some_failed')).toBe(false);
    expect(matches({ interrogated: 3, failed: 1 }, 'some_failed')).toBe(false);
  });

  it('should match files in progress if an upload is still running', () => {
    expect(matches({ interrogated: 3, init: 1 }, 'some_in_progress')).toBe(true);
    expect(matches({ init: 1 }, 'some_in_progress')).toBe(true);
    expect(matches({ interrogated: 3, failed: 1 }, 'some_in_progress')).toBe(false);
  });

  it('should match files not uploaded if any upload failed or was deleted', () => {
    expect(matches({ interrogated: 3, failed: 1 }, 'some_not_uploaded')).toBe(true);
    expect(matches({ interrogated: 3, cancelled: 1 }, 'some_not_uploaded')).toBe(true);
    expect(matches({ failed: 2 }, 'some_not_uploaded')).toBe(true);
    expect(matches({ init: 1, failed_interrogation: 1 }, 'some_not_uploaded')).toBe(
      false,
    );
  });

  it('should match no condition on the states without state counts', () => {
    const box = { id: BOX_ID, state: open, file_count: 2 };
    expect(matchesFileStatesFilter(box, undefined, 'some_in_progress')).toBe(false);
    expect(matchesFileStatesFilter(box, undefined, 'all_ready')).toBe(false);
  });

  it('should match no condition on the states for an archived box', () => {
    const box = { id: BOX_ID, state: archived, file_count: 2 };
    for (const filter of [
      'all_ready',
      'some_not_ready',
      'some_failed',
      'some_not_uploaded',
    ] as const) {
      expect(matchesFileStatesFilter(box, undefined, filter)).toBe(false);
    }
  });
});

describe('needsFileStateCounts', () => {
  it('should need the counts only for open and locked boxes', () => {
    expect(needsFileStateCounts({ state: open })).toBe(true);
    expect(needsFileStateCounts({ state: locked })).toBe(true);
    expect(needsFileStateCounts({ state: archived })).toBe(false);
  });
});

describe('fileStateCountsOf', () => {
  const countsByBox = { [BOX_ID]: { inbox: 1, interrogated: 2 } };

  it('should take the counts of an open or locked box from the loaded ones', () => {
    const box = { id: BOX_ID, state: locked, file_count: 3 };
    expect(fileStateCountsOf(box, countsByBox)).toEqual({ inbox: 1, interrogated: 2 });
    expect(fileStateCountsOf(box, undefined)).toBeUndefined();
    expect(fileStateCountsOf({ ...box, id: 'other-box' }, countsByBox)).toBeUndefined();
  });

  it('should count all files of an archived box as archived', () => {
    const box = { id: BOX_ID, state: archived, file_count: 3 };
    expect(fileStateCountsOf(box, undefined)).toEqual({ archived: 3 });
  });

  it('should take the counts of a box without files from the loaded ones', () => {
    const box = { id: BOX_ID, state: open, file_count: 0 };
    expect(fileStateCountsOf(box, { [BOX_ID]: { failed: 2 } })).toEqual({ failed: 2 });
    expect(fileStateCountsOf(box, {})).toBeUndefined();
  });
});
