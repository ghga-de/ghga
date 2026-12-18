/**
 * Test the upload box service.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import {
  HttpErrorResponse,
  provideHttpClient,
  withInterceptors,
} from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { AuthService } from '@app/auth/services/auth';
import { ConfigService } from '@app/shared/services/config';
import { httpCacheInterceptor } from '@app/shared/utils/http-cache';
import { Observable } from 'rxjs';
import {
  BoxRetrievalResults,
  FileStateCountsByBox,
  MAX_FILE_STATE_COUNTS_BOXES,
  ResearchDataUploadBoxBase,
  ResearchDataUploadBoxUpdate,
  UploadBoxState,
  UploadBoxVirtualFilter,
} from '../models/box';
import { UploadBoxPriority } from '../models/box-priority';
import {
  BoxUploadsPage,
  DEFAULT_UPLOADS_PAGE_SIZE,
  FileUploadWithAccession,
  MAX_UPLOADS_PAGE_SIZE,
} from '../models/file-upload';
import { GrantWithBoxInfo, UploadGrant } from '../models/grant';
import { UploadBoxService } from './upload-box';

const TEST_BOX_RETRIEVAL_RESULTS: BoxRetrievalResults = {
  count: 3,
  boxes: [
    {
      id: '0a36607a-b53f-49ed-bf3e-a5f2dbc68001',
      version: 1,
      state: UploadBoxState.open,
      title: 'Upload Box Alpha',
      description: 'First upload box for stewardship tests',
      last_changed: '2025-02-01T09:00:00Z',
      changed_by: 'doe@test.dev',
      file_count: 3,
      size: 123456789,
      storage_alias: 'TUE01',
      max_size: 10_000_000_000_000,
    },
    {
      id: '0a36607a-b53f-49ed-bf3e-a5f2dbc68002',
      version: 4,
      state: UploadBoxState.locked,
      title: 'Upload Box Beta',
      description: 'Second upload box for stewardship tests',
      last_changed: '2025-02-02T10:00:00Z',
      changed_by: 'roe@test.dev',
      file_count: 12,
      size: 987654321,
      storage_alias: 'HD02',
      max_size: 15_000_000_000_000,
    },
    {
      id: '0a36607a-b53f-49ed-bf3e-a5f2dbc68003',
      version: 2,
      state: UploadBoxState.archived,
      title: 'Upload Box Gamma',
      description: 'Third upload box, archived',
      last_changed: '2025-03-01T12:00:00Z',
      changed_by: 'doe@test.dev',
      file_count: 0,
      size: 0,
      storage_alias: 'TUE01',
      max_size: 7_500_000_000_000,
    },
  ],
};

// Gamma is archived, so the RS counts only Alpha and Beta
const TEST_FILE_STATE_COUNTS: FileStateCountsByBox = {
  '0a36607a-b53f-49ed-bf3e-a5f2dbc68001': { interrogated: 2, failed_interrogation: 1 },
  '0a36607a-b53f-49ed-bf3e-a5f2dbc68002': { interrogated: 10, inbox: 2 },
};

const FILE_STATE_COUNTS_URL = 'http://mock.dev/rs/upload-boxes/file-state-counts';
const ALPHA_AND_BETA_COUNTS_URL =
  FILE_STATE_COUNTS_URL +
  '?box_id=0a36607a-b53f-49ed-bf3e-a5f2dbc68001&box_id=0a36607a-b53f-49ed-bf3e-a5f2dbc68002';

const PRIORITY_URL = 'http://mock.dev/rs/upload-box-priority';

// Beta comes before Alpha, and Gamma is archived, so the RS has dropped it
const TEST_PRIORITY: UploadBoxPriority = {
  version: 2,
  entries: [
    {
      research_data_upload_box_id: '0a36607a-b53f-49ed-bf3e-a5f2dbc68002',
      file_upload_box_id: 'b0f11e00-0000-4000-8000-a5f2dbc68002',
    },
    {
      research_data_upload_box_id: '0a36607a-b53f-49ed-bf3e-a5f2dbc68001',
      file_upload_box_id: 'b0f11e00-0000-4000-8000-a5f2dbc68001',
    },
  ],
  changed_by: 'doe@test.dev',
  last_changed: '2025-03-02T09:00:00Z',
  reordered_by: 'doe@test.dev',
  reordered_at: '2025-03-02T09:00:00Z',
};

/**
 * Mock the config service as needed for the upload box service.
 */
class MockConfigService {
  rsUrl = 'http://mock.dev/rs';
  wkvsUrl = 'http://mock.dev/.well-known';
}

/**
 * Mock auth service exposing a current authenticated user.
 */
class MockAuthService {
  user = () => ({ id: 'doe@test.dev' });
}

describe('UploadBoxService', () => {
  let service: UploadBoxService;
  let httpMock: HttpTestingController;
  let testBed: TestBed;

  beforeEach(() => {
    testBed = TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: AuthService, useClass: MockAuthService },
        { provide: ConfigService, useClass: MockConfigService },
      ],
    });
    service = TestBed.inject(UploadBoxService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    // userGrants now loads reactively from auth state; drain any unmatched requests
    // so tests that don't care about this resource can keep focused assertions.
    httpMock
      .match((req) =>
        req.urlWithParams ===
        'http://mock.dev/rs/upload-grants?user_id=doe%40test.dev&valid=true'
          ? true
          : false,
      )
      .forEach((req) => req.flush([]));
    // Drain the file state counts of any boxes likewise.
    httpMock
      .match((req) => req.url === FILE_STATE_COUNTS_URL)
      .forEach((req) => req.flush({}));
    // And the priority order, which loads together with the boxes.
    httpMock
      .match((req) => req.url === PRIORITY_URL)
      .forEach((req) => req.flush(TEST_PRIORITY));

    httpMock.verify();
  });

  it('should be created', () => {
    expect(service).toBeTruthy();
  });

  it('should fetch all upload boxes', async () => {
    expect(service.boxRetrievalResults.isLoading()).toBe(false);
    expect(service.boxRetrievalResults.error()).toBeUndefined();
    expect(service.boxRetrievalResults.value()).toEqual({ count: 0, boxes: [] });

    service.loadAllUploadBoxes();
    testBed.tick();

    expect(service.boxRetrievalResults.isLoading()).toBe(true);

    const req = httpMock.expectOne('http://mock.dev/rs/upload-boxes');
    expect(req.request.method).toBe('GET');
    req.flush(TEST_BOX_RETRIEVAL_RESULTS);

    const labelsReq = httpMock.expectOne(
      'http://mock.dev/.well-known/values/storage_labels',
    );
    expect(labelsReq.request.method).toBe('GET');
    labelsReq.flush({
      storage_labels: { TUE01: 'Tübingen 1', HD02: 'Heidelberg 2' },
    });

    await Promise.resolve();

    expect(service.boxRetrievalResults.isLoading()).toBe(false);
    expect(service.boxRetrievalResults.error()).toBeUndefined();
    expect(service.boxRetrievalResults.value()).toEqual(TEST_BOX_RETRIEVAL_RESULTS);
    expect(service.uploadBoxes()).toEqual(TEST_BOX_RETRIEVAL_RESULTS.boxes);
  });

  it('should filter upload boxes by title, state, location and file states', async () => {
    service.loadAllUploadBoxes();
    testBed.tick();

    const req = httpMock.expectOne('http://mock.dev/rs/upload-boxes');
    expect(req.request.method).toBe('GET');
    req.flush(TEST_BOX_RETRIEVAL_RESULTS);

    const labelsReq = httpMock.expectOne(
      'http://mock.dev/.well-known/values/storage_labels',
    );
    expect(labelsReq.request.method).toBe('GET');
    labelsReq.flush({
      storage_labels: { TUE01: 'Tübingen 1', HD02: 'Heidelberg 2' },
    });

    await Promise.resolve();

    service.setUploadBoxesFilter({
      title: 'alpha',
      state: undefined,
      location: undefined,
    });
    expect(service.filteredUploadBoxes()).toEqual([
      TEST_BOX_RETRIEVAL_RESULTS.boxes[0],
    ]);

    service.setUploadBoxesFilter({
      title: undefined,
      state: UploadBoxState.locked,
      location: undefined,
    });
    expect(service.filteredUploadBoxes()).toEqual([
      TEST_BOX_RETRIEVAL_RESULTS.boxes[1],
    ]);

    service.setUploadBoxesFilter({
      title: undefined,
      state: undefined,
      location: 'HD02',
    });
    expect(service.filteredUploadBoxes()).toEqual([
      TEST_BOX_RETRIEVAL_RESULTS.boxes[1],
    ]);

    const notArchived: UploadBoxVirtualFilter = 'not_archived';
    service.setUploadBoxesFilter({
      title: undefined,
      state: notArchived,
      location: undefined,
    });
    expect(service.filteredUploadBoxes()).toEqual([
      TEST_BOX_RETRIEVAL_RESULTS.boxes[0],
      TEST_BOX_RETRIEVAL_RESULTS.boxes[1],
    ]);

    // Without the state counts, no box matches a condition on the states.
    service.setUploadBoxesFilter({
      title: undefined,
      state: undefined,
      location: undefined,
      fileStates: 'some_not_ready',
    });
    expect(service.filteredUploadBoxes()).toEqual([]);

    // The condition needs the counts of all open and locked boxes, not of a page
    testBed.tick();
    httpMock.expectOne(FILE_STATE_COUNTS_URL).flush(TEST_FILE_STATE_COUNTS);
    await Promise.resolve();

    // Gamma is archived, so it matches no condition on the states.
    service.setUploadBoxesFilter({
      title: undefined,
      state: undefined,
      location: undefined,
      fileStates: 'some_failed',
    });
    expect(service.filteredUploadBoxes()).toEqual([
      TEST_BOX_RETRIEVAL_RESULTS.boxes[0],
    ]);

    service.setUploadBoxesFilter({
      title: undefined,
      state: undefined,
      location: undefined,
      fileStates: 'some_not_ready',
    });
    expect(service.filteredUploadBoxes()).toEqual([
      TEST_BOX_RETRIEVAL_RESULTS.boxes[0],
      TEST_BOX_RETRIEVAL_RESULTS.boxes[1],
    ]);

    // An empty box is found by its file count alone.
    service.setUploadBoxesFilter({
      title: undefined,
      state: undefined,
      location: undefined,
      fileStates: 'no_files',
    });
    expect(service.filteredUploadBoxes()).toEqual([
      TEST_BOX_RETRIEVAL_RESULTS.boxes[2],
    ]);
  });

  /**
   * Load all upload boxes and their storage labels.
   * @param results - the upload boxes the RS returns
   */
  async function loadBoxes(results = TEST_BOX_RETRIEVAL_RESULTS): Promise<void> {
    service.loadAllUploadBoxes();
    testBed.tick();
    httpMock.expectOne('http://mock.dev/rs/upload-boxes').flush(results);
    httpMock
      .expectOne('http://mock.dev/.well-known/values/storage_labels')
      .flush({ storage_labels: {} });
    await Promise.resolve();
  }

  it('should fetch the file state counts of the open and locked boxes on the page', async () => {
    await loadBoxes();

    // The boxes are there before the counts are asked for
    expect(service.uploadBoxes()).toEqual(TEST_BOX_RETRIEVAL_RESULTS.boxes);
    httpMock.expectNone((req) => req.url === FILE_STATE_COUNTS_URL);

    // Gamma is archived, so it needs no counts; the order does not matter
    const [alpha, beta, gamma] = TEST_BOX_RETRIEVAL_RESULTS.boxes;
    service.showFileStateCountsOf([gamma, beta, alpha]);
    testBed.tick();
    expect(service.fileStateCounts.isLoading()).toBe(true);
    expect(service.fileStateCountsByBox()).toBeUndefined();

    const req = httpMock.expectOne(ALPHA_AND_BETA_COUNTS_URL);
    expect(req.request.method).toBe('GET');
    req.flush(TEST_FILE_STATE_COUNTS);
    await Promise.resolve();

    expect(service.fileStateCounts.isLoading()).toBe(false);
    expect(service.fileStateCountsByBox()).toEqual(TEST_FILE_STATE_COUNTS);

    // The same boxes again, as when the list is filtered, load nothing
    service.showFileStateCountsOf([alpha, beta]);
    testBed.tick();
    httpMock.expectNone((req) => req.url === FILE_STATE_COUNTS_URL);

    // A page with only boxes that need no counts loads nothing either
    service.showFileStateCountsOf([gamma]);
    testBed.tick();
    httpMock.expectNone((req) => req.url === FILE_STATE_COUNTS_URL);
  });

  it('should fetch the file state counts of all boxes when the page holds too many', async () => {
    await loadBoxes();
    const alpha = TEST_BOX_RETRIEVAL_RESULTS.boxes[0];
    const boxes = Array.from({ length: MAX_FILE_STATE_COUNTS_BOXES + 1 }, (_, i) => ({
      ...alpha,
      id: `box-${i}`,
    }));
    service.showFileStateCountsOf(boxes);
    testBed.tick();
    httpMock.expectOne(FILE_STATE_COUNTS_URL).flush(TEST_FILE_STATE_COUNTS);
    await Promise.resolve();

    expect(service.fileStateCountsByBox()).toEqual(TEST_FILE_STATE_COUNTS);
  });

  it('should find an open box without files by its failed uploads', async () => {
    const [alpha, beta] = TEST_BOX_RETRIEVAL_RESULTS.boxes;
    const emptyBox = { ...alpha, id: 'empty-box', file_count: 0, size: 0 };
    await loadBoxes({ count: 2, boxes: [emptyBox, beta] });

    service.showFileStateCountsOf([emptyBox]);
    testBed.tick();
    httpMock
      .expectOne(`${FILE_STATE_COUNTS_URL}?box_id=empty-box`)
      .flush({ 'empty-box': { failed: 2 } });
    await Promise.resolve();

    service.setUploadBoxesFilter({
      title: undefined,
      state: undefined,
      location: undefined,
      fileStates: 'some_not_uploaded',
    });
    testBed.tick();
    httpMock
      .expectOne(FILE_STATE_COUNTS_URL)
      .flush({ ...TEST_FILE_STATE_COUNTS, 'empty-box': { failed: 2 } });
    await Promise.resolve();
    expect(service.filteredUploadBoxes()).toEqual([emptyBox]);
  });

  it('should keep the upload boxes when the file state counts fail', async () => {
    await loadBoxes();
    service.showFileStateCountsOf(TEST_BOX_RETRIEVAL_RESULTS.boxes);
    testBed.tick();
    httpMock
      .expectOne(ALPHA_AND_BETA_COUNTS_URL)
      .flush({ detail: 'UCS unavailable' }, { status: 500, statusText: 'Error' });
    await Promise.resolve();

    expect(service.fileStateCounts.error()).toBeInstanceOf(HttpErrorResponse);
    expect(service.fileStateCountsByBox()).toBeUndefined();
    expect(service.uploadBoxes()).toEqual(TEST_BOX_RETRIEVAL_RESULTS.boxes);
  });

  it('should fetch the priority order together with all upload boxes', async () => {
    await loadBoxes();
    expect(service.prioritizedUploadBoxes()).toBeUndefined();

    const req = httpMock.expectOne(PRIORITY_URL);
    expect(req.request.method).toBe('GET');
    req.flush(TEST_PRIORITY);
    await Promise.resolve();

    const [alpha, beta] = TEST_BOX_RETRIEVAL_RESULTS.boxes;
    expect(service.prioritizedUploadBoxes()).toEqual([beta, alpha]);
  });

  it('should keep the upload boxes when the priority order fails', async () => {
    await loadBoxes();
    httpMock
      .expectOne(PRIORITY_URL)
      .flush({ detail: 'RS unavailable' }, { status: 500, statusText: 'Error' });
    await Promise.resolve();

    expect(service.boxPriority.error()).toBeInstanceOf(HttpErrorResponse);
    expect(service.prioritizedUploadBoxes()).toBeUndefined();
    expect(service.uploadBoxes()).toEqual(TEST_BOX_RETRIEVAL_RESULTS.boxes);
  });

  it('should save a new priority order and show it without another request', async () => {
    await loadBoxes();
    httpMock.expectOne(PRIORITY_URL).flush(TEST_PRIORITY);
    await Promise.resolve();

    const [alpha, beta] = TEST_BOX_RETRIEVAL_RESULTS.boxes;
    const savedPriority: UploadBoxPriority = {
      ...TEST_PRIORITY,
      version: TEST_PRIORITY.version + 1,
      entries: [...TEST_PRIORITY.entries].reverse(),
    };
    let result: UploadBoxPriority | undefined;
    service
      .saveBoxPriority(TEST_PRIORITY.version, [alpha.id, beta.id])
      .subscribe((priority) => (result = priority));

    const req = httpMock.expectOne(PRIORITY_URL);
    expect(req.request.method).toBe('PUT');
    expect(req.request.body).toEqual({
      version: TEST_PRIORITY.version,
      box_ids: [alpha.id, beta.id],
    });
    req.flush(savedPriority);

    expect(result).toEqual(savedPriority);
    expect(service.boxPriority.value()).toEqual(savedPriority);
    expect(service.prioritizedUploadBoxes()).toEqual([alpha, beta]);
  });

  it('should resolve storage aliases to storage location labels', async () => {
    service.loadAllUploadBoxes();
    testBed.tick();

    const req = httpMock.expectOne('http://mock.dev/rs/upload-boxes');
    req.flush(TEST_BOX_RETRIEVAL_RESULTS);

    const labelsReq = httpMock.expectOne(
      'http://mock.dev/.well-known/values/storage_labels',
    );
    labelsReq.flush({
      storage_labels: { TUE01: 'Tübingen 1', HD02: 'Heidelberg 2' },
    });

    await Promise.resolve();

    expect(service.getStorageLocationLabel('TUE01')).toBe('Tübingen 1');
    expect(service.getStorageLocationLabel('UNKNOWN')).toBe('UNKNOWN');
  });

  it('should expose storage location options from labels even without upload boxes', async () => {
    service.loadStorageLabels();
    testBed.tick();

    const labelsReq = httpMock.expectOne(
      'http://mock.dev/.well-known/values/storage_labels',
    );
    labelsReq.flush({
      storage_labels: { B01: 'Berlin', TUE01: 'Tübingen 1' },
    });

    await Promise.resolve();

    expect(service.uploadBoxes()).toEqual([]);
    expect(service.uploadBoxLocationOptions()).toEqual([
      { value: 'B01', label: 'Berlin' },
      { value: 'TUE01', label: 'Tübingen 1' },
    ]);
  });

  it('should expose only WKVS storage location options', async () => {
    service.loadAllUploadBoxes();
    testBed.tick();

    const req = httpMock.expectOne('http://mock.dev/rs/upload-boxes');
    req.flush(TEST_BOX_RETRIEVAL_RESULTS);

    const labelsReq = httpMock.expectOne(
      'http://mock.dev/.well-known/values/storage_labels',
    );
    labelsReq.flush({
      storage_labels: { B01: 'Berlin' },
    });

    await Promise.resolve();

    expect(service.uploadBoxLocationOptions()).toEqual([
      { value: 'B01', label: 'Berlin' },
    ]);
  });

  it('should expose empty upload box signals when upload box retrieval fails', async () => {
    service.loadAllUploadBoxes();
    testBed.tick();

    const req = httpMock.expectOne('http://mock.dev/rs/upload-boxes');
    expect(req.request.method).toBe('GET');
    req.flush(
      { detail: 'upload box retrieval failed' },
      { status: 409, statusText: 'Conflict' },
    );

    const labelsReq = httpMock.expectOne(
      'http://mock.dev/.well-known/values/storage_labels',
    );
    expect(labelsReq.request.method).toBe('GET');
    labelsReq.flush({ storage_labels: { TUE01: 'Tübingen 1' } });

    await Promise.resolve();

    expect(service.boxRetrievalResults.isLoading()).toBe(false);
    expect(service.boxRetrievalResults.error()).toBeInstanceOf(HttpErrorResponse);
    expect(service.uploadBoxes()).toEqual([]);
    expect(service.filteredUploadBoxes()).toEqual([]);
  });

  it('should fetch a single upload box', async () => {
    const singleBox = TEST_BOX_RETRIEVAL_RESULTS.boxes[0];

    expect(service.uploadBox.isLoading()).toBe(false);
    expect(service.uploadBox.value()).toBeUndefined();

    service.loadUploadBox(singleBox.id);
    testBed.tick();

    expect(service.uploadBox.isLoading()).toBe(true);

    const req = httpMock.expectOne(`http://mock.dev/rs/upload-boxes/${singleBox.id}`);
    expect(req.request.method).toBe('GET');
    req.flush(singleBox);

    await Promise.resolve();

    expect(service.uploadBox.isLoading()).toBe(false);
    expect(service.uploadBox.error()).toBeUndefined();
    expect(service.uploadBox.value()).toEqual(singleBox);
  });

  it('should expose an error when fetching a single upload box fails', async () => {
    const id = TEST_BOX_RETRIEVAL_RESULTS.boxes[0].id;

    service.loadUploadBox(id);
    testBed.tick();

    const req = httpMock.expectOne(`http://mock.dev/rs/upload-boxes/${id}`);
    req.flush({ detail: 'not found' }, { status: 404, statusText: 'Not Found' });

    await Promise.resolve();

    expect(service.uploadBox.isLoading()).toBe(false);
    expect(service.uploadBox.error()).toBeInstanceOf(HttpErrorResponse);
  });

  it('should create an upload box and return its id', async () => {
    const newBoxData: ResearchDataUploadBoxBase = {
      title: 'New Test Box',
      description: 'A box created in a test',
      storage_alias: 'TUE01',
      max_size: 2_000_000_000_000,
    };
    const createdId = '0a36607a-b53f-49ed-bf3e-a5f2dbc68099';

    let emittedId: string | undefined;
    service.createUploadBox(newBoxData).subscribe((id) => (emittedId = id));

    const req = httpMock.expectOne('http://mock.dev/rs/upload-boxes');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual(newBoxData);
    req.flush(createdId, { status: 201, statusText: 'Created' });

    expect(emittedId).toBe(createdId);
    expect(service.uploadBoxes().some((box) => box.id === createdId)).toBe(true);

    const created = service.uploadBoxes().find((box) => box.id === createdId);
    expect(created?.title).toBe(newBoxData.title);
    expect(created?.description).toBe(newBoxData.description);
    expect(created?.storage_alias).toBe(newBoxData.storage_alias);
    expect(created?.state).toBe(UploadBoxState.open);
    expect(created?.changed_by).toBe('doe@test.dev');
    expect(created?.file_count).toBe(0);
    expect(created?.size).toBe(0);
  });

  it('should propagate an error when creating an upload box fails', async () => {
    const newBoxData: ResearchDataUploadBoxBase = {
      title: 'Bad Box',
      description: 'A box that will fail',
      storage_alias: 'INVALID',
      max_size: 2_000_000_000_000,
    };

    let caughtError: HttpErrorResponse | undefined;
    service
      .createUploadBox(newBoxData)
      .subscribe({ error: (err) => (caughtError = err) });

    const req = httpMock.expectOne('http://mock.dev/rs/upload-boxes');
    expect(req.request.method).toBe('POST');
    req.flush(
      { detail: 'invalid storage alias' },
      { status: 422, statusText: 'Unprocessable Entity' },
    );

    expect(caughtError).toBeInstanceOf(HttpErrorResponse);
    expect(caughtError?.status).toBe(422);
  });

  it('should update an upload box', () => {
    const id = TEST_BOX_RETRIEVAL_RESULTS.boxes[0].id;
    const changes: ResearchDataUploadBoxUpdate = { version: 1, title: 'Updated Title' };

    let completed = false;
    service
      .updateUploadBox(id, changes)
      .subscribe({ complete: () => (completed = true) });

    const req = httpMock.expectOne(`http://mock.dev/rs/upload-boxes/${id}`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.body).toEqual(changes);
    req.flush(null, { status: 204, statusText: 'No Content' });

    expect(completed).toBe(true);
  });

  it('should propagate an error when updating an upload box fails', () => {
    const id = TEST_BOX_RETRIEVAL_RESULTS.boxes[0].id;
    const changes: ResearchDataUploadBoxUpdate = { version: 1, title: 'Bad Update' };

    let caughtError: HttpErrorResponse | undefined;
    service
      .updateUploadBox(id, changes)
      .subscribe({ error: (err) => (caughtError = err) });

    const req = httpMock.expectOne(`http://mock.dev/rs/upload-boxes/${id}`);
    expect(req.request.method).toBe('PATCH');
    req.flush({ detail: 'version conflict' }, { status: 409, statusText: 'Conflict' });

    expect(caughtError).toBeInstanceOf(HttpErrorResponse);
    expect(caughtError?.status).toBe(409);
  });

  it('should lock an upload box without a force flag by default', () => {
    const id = TEST_BOX_RETRIEVAL_RESULTS.boxes[0].id;

    let completed = false;
    service.lockUploadBox(id, 1).subscribe({ complete: () => (completed = true) });

    const req = httpMock.expectOne(`http://mock.dev/rs/upload-boxes/${id}`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.body).toEqual({ version: 1, state: UploadBoxState.locked });
    expect('force' in req.request.body).toBe(false);
    req.flush(null, { status: 204, statusText: 'No Content' });

    expect(completed).toBe(true);
  });

  it('should add the force flag when locking is forced', () => {
    const id = TEST_BOX_RETRIEVAL_RESULTS.boxes[0].id;

    service.lockUploadBox(id, 1, true).subscribe();

    const req = httpMock.expectOne(`http://mock.dev/rs/upload-boxes/${id}`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.body).toEqual({
      version: 1,
      state: UploadBoxState.locked,
      force: true,
    });
    req.flush(null, { status: 204, statusText: 'No Content' });
  });

  it('should reopen an upload box', () => {
    const id = TEST_BOX_RETRIEVAL_RESULTS.boxes[0].id;

    let completed = false;
    service.openUploadBox(id, 2).subscribe({ complete: () => (completed = true) });

    const req = httpMock.expectOne(`http://mock.dev/rs/upload-boxes/${id}`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.body).toEqual({ version: 2, state: UploadBoxState.open });
    req.flush(null, { status: 204, statusText: 'No Content' });

    expect(completed).toBe(true);
  });

  describe('loadBoxGrants', () => {
    const BOX_ID = '0a36607a-b53f-49ed-bf3e-a5f2dbc68001';
    const GRANT: UploadGrant = {
      id: 'grant-box-001',
      user_id: 'user-abc',
      iva_id: null,
      box_id: BOX_ID,
      created: '2025-03-01T08:00:00Z',
      valid_from: '2025-03-01',
      valid_until: '2025-12-31',
      user_name: 'Alice Example',
      user_email: 'alice@test.dev',
      user_title: 'Dr.',
    };

    it('should request access-grants filtered by box_id', async () => {
      service.loadBoxGrants(BOX_ID);
      testBed.tick();

      const req = httpMock.expectOne(
        `http://mock.dev/rs/upload-grants?box_id=${encodeURIComponent(BOX_ID)}`,
      );
      expect(req.request.method).toBe('GET');
      expect(req.request.url).toContain(`box_id=${encodeURIComponent(BOX_ID)}`);
      req.flush([GRANT]);

      await Promise.resolve();

      expect(service.boxGrants.value()).toEqual([GRANT]);
    });

    it('should not request grants when no box id has been set', () => {
      testBed.tick();
      httpMock.expectNone('http://mock.dev/rs/upload-grants');
      expect(service.boxGrants.value()).toEqual([]);
    });
  });

  describe('getAccessGrants', () => {
    const TEST_GRANTS: GrantWithBoxInfo[] = [
      {
        id: 'grant-001',
        user_id: 'user-abc',
        iva_id: null,
        box_id: '0a36607a-b53f-49ed-bf3e-a5f2dbc68001',
        created: '2025-03-01T08:00:00Z',
        valid_from: '2025-03-01T00:00:00Z',
        valid_until: '2025-06-01T00:00:00Z',
        user_name: 'Alice Example',
        user_email: 'alice@test.dev',
        user_title: 'Dr.',
        box_title: 'Upload Box Alpha',
        box_description: 'First upload box for stewardship tests',
        box_state: UploadBoxState.open,
        box_version: 1,
      },
      {
        id: 'grant-002',
        user_id: 'user-xyz',
        iva_id: 'iva-001',
        box_id: '0a36607a-b53f-49ed-bf3e-a5f2dbc68002',
        created: '2025-04-01T08:00:00Z',
        valid_from: '2025-04-01T00:00:00Z',
        valid_until: '2025-04-30T00:00:00Z',
        user_name: 'Bob Example',
        user_email: 'bob@test.dev',
        user_title: null,
        box_title: 'Upload Box Beta',
        box_description: 'Second upload box for stewardship tests',
        box_state: UploadBoxState.locked,
        box_version: 2,
      },
    ];
    it('should fetch upload grants without filters', () => {
      let result: GrantWithBoxInfo[] | undefined;
      service.getUploadGrants().subscribe((grants) => (result = grants));

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants');
      expect(req.request.method).toBe('GET');
      expect(req.request.params.keys()).toHaveLength(0);
      req.flush(TEST_GRANTS);

      expect(result).toEqual(TEST_GRANTS);
    });

    it('should pass user_id query param when userId is provided', () => {
      service.getUploadGrants({ userId: 'user-abc' }).subscribe();

      const req = httpMock.expectOne(
        'http://mock.dev/rs/upload-grants?user_id=user-abc',
      );
      expect(req.request.params.get('user_id')).toBe('user-abc');
      expect(req.request.params.has('box_id')).toBe(false);
      expect(req.request.params.has('valid')).toBe(false);
      req.flush([]);
    });

    it('should pass box_id query param when boxId is provided', () => {
      const boxId = '0a36607a-b53f-49ed-bf3e-a5f2dbc68001';
      service.getUploadGrants({ boxId }).subscribe();

      const req = httpMock.expectOne(
        `http://mock.dev/rs/upload-grants?box_id=${boxId}`,
      );
      expect(req.request.params.get('box_id')).toBe(boxId);
      expect(req.request.params.has('user_id')).toBe(false);
      expect(req.request.params.has('valid')).toBe(false);
      req.flush([]);
    });

    it('should pass valid=true when valid is true', () => {
      service.getUploadGrants({ valid: true }).subscribe();

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants?valid=true');
      expect(req.request.params.get('valid')).toBe('true');
      req.flush([]);
    });

    it('should pass valid=false when valid is false', () => {
      service.getUploadGrants({ valid: false }).subscribe();

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants?valid=false');
      expect(req.request.params.get('valid')).toBe('false');
      req.flush([]);
    });

    it('should omit valid query param when valid is null', () => {
      service.getUploadGrants({ valid: null }).subscribe();

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants');
      expect(req.request.params.has('valid')).toBe(false);
      req.flush([]);
    });

    it('should pass all filter params when all are provided', () => {
      const boxId = '0a36607a-b53f-49ed-bf3e-a5f2dbc68001';
      service.getUploadGrants({ userId: 'user-abc', boxId, valid: true }).subscribe();

      const req = httpMock.expectOne(
        (r) =>
          r.url === 'http://mock.dev/rs/upload-grants' &&
          r.params.get('user_id') === 'user-abc' &&
          r.params.get('box_id') === boxId &&
          r.params.get('valid') === 'true',
      );
      expect(req.request.method).toBe('GET');
      req.flush(TEST_GRANTS);
    });

    it('should propagate a 401 error when not authenticated', () => {
      let caughtError: HttpErrorResponse | undefined;
      service.getUploadGrants().subscribe({ error: (err) => (caughtError = err) });

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants');
      req.flush(
        { detail: 'unauthorized' },
        { status: 401, statusText: 'Unauthorized' },
      );

      expect(caughtError).toBeInstanceOf(HttpErrorResponse);
      expect(caughtError?.status).toBe(401);
    });

    it('should propagate a 404 error when the endpoint is not found', () => {
      let caughtError: HttpErrorResponse | undefined;
      service.getUploadGrants().subscribe({ error: (err) => (caughtError = err) });

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants');
      req.flush({ detail: 'not found' }, { status: 404, statusText: 'Not Found' });

      expect(caughtError).toBeInstanceOf(HttpErrorResponse);
      expect(caughtError?.status).toBe(404);
    });
  });

  describe('createUploadGrant', () => {
    const CREATED_AT = '2026-01-01T00:00:00.000Z';
    const GRANT_PAYLOAD = {
      user_id: 'user-abc',
      iva_id: null,
      box_id: '0a36607a-b53f-49ed-bf3e-a5f2dbc68001',
      valid_from: '2026-01-01T00:00:00.000Z',
      valid_until: '2026-12-31T23:59:59.999Z',
    };
    const USER = {
      name: 'Alice Example',
      email: 'alice@test.dev',
      title: null,
    };

    beforeEach(() => {
      vitest.useFakeTimers();
      vitest.setSystemTime(new Date(CREATED_AT));
    });

    afterEach(() => {
      vitest.useRealTimers();
    });

    it('should POST to access-grants and return the new grant id', () => {
      const newId = 'grant-new-001';
      let result: { id: string } | undefined;
      service.createUploadGrant(GRANT_PAYLOAD).subscribe((r) => (result = r));

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toEqual(GRANT_PAYLOAD);
      req.flush({ id: newId }, { status: 201, statusText: 'Created' });

      expect(result).toEqual({ id: newId });
    });

    it('should append the grant to the in-memory list after loading when user data is provided', async () => {
      const newId = 'grant-new-001';
      service.loadBoxGrants(GRANT_PAYLOAD.box_id);
      testBed.tick();

      const grantsReq = httpMock.expectOne(
        `http://mock.dev/rs/upload-grants?box_id=${encodeURIComponent(GRANT_PAYLOAD.box_id)}`,
      );
      grantsReq.flush([]);
      await Promise.resolve();

      expect(service.boxGrants.value()).toEqual([]);

      service.createUploadGrant(GRANT_PAYLOAD, USER).subscribe();

      const createReq = httpMock.expectOne('http://mock.dev/rs/upload-grants');
      expect(createReq.request.method).toBe('POST');
      createReq.flush({ id: newId }, { status: 201, statusText: 'Created' });

      expect(service.boxGrants.value()).toEqual([
        {
          ...GRANT_PAYLOAD,
          id: newId,
          created: CREATED_AT,
          user_name: USER.name,
          user_email: USER.email,
          user_title: USER.title,
        },
      ]);
    });

    it('should not throw when user data is provided before box grants are loaded', () => {
      expect(() => {
        service.createUploadGrant(GRANT_PAYLOAD, USER).subscribe();
      }).not.toThrow();

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants');
      req.flush({ id: 'grant-new-001' }, { status: 201, statusText: 'Created' });
    });

    it('should propagate an error when creating a grant fails', () => {
      let caughtError: HttpErrorResponse | undefined;
      service
        .createUploadGrant(GRANT_PAYLOAD)
        .subscribe({ error: (err) => (caughtError = err) });

      const req = httpMock.expectOne('http://mock.dev/rs/upload-grants');
      req.flush({ detail: 'conflict' }, { status: 409, statusText: 'Conflict' });

      expect(caughtError).toBeInstanceOf(HttpErrorResponse);
      expect(caughtError?.status).toBe(409);
    });
  });

  describe('revokeUploadGrant', () => {
    const GRANT_ID = 'grant-to-revoke-001';
    const OTHER_GRANT_ID = 'grant-to-keep-001';
    const BOX_ID = '0a36607a-b53f-49ed-bf3e-a5f2dbc68001';
    const EXISTING_GRANTS: UploadGrant[] = [
      {
        id: GRANT_ID,
        user_id: 'user-abc',
        iva_id: null,
        box_id: BOX_ID,
        created: '2026-01-01T00:00:00Z',
        valid_from: '2026-01-01',
        valid_until: '2026-12-31',
        user_name: 'Alice Example',
        user_email: 'alice@test.dev',
        user_title: null,
      },
      {
        id: OTHER_GRANT_ID,
        user_id: 'user-def',
        iva_id: null,
        box_id: BOX_ID,
        created: '2026-01-02T00:00:00Z',
        valid_from: '2026-01-02',
        valid_until: '2026-12-31',
        user_name: 'Bob Example',
        user_email: 'bob@test.dev',
        user_title: 'Dr.',
      },
    ];

    it('should DELETE the access-grant by id', () => {
      let completed = false;
      service
        .revokeUploadGrant(GRANT_ID)
        .subscribe({ complete: () => (completed = true) });

      const req = httpMock.expectOne(`http://mock.dev/rs/upload-grants/${GRANT_ID}`);
      expect(req.request.method).toBe('DELETE');
      req.flush(null, { status: 204, statusText: 'No Content' });

      expect(completed).toBe(true);
    });

    it('should remove the grant from the in-memory list after loading', async () => {
      service.loadBoxGrants(BOX_ID);
      testBed.tick();

      const grantsReq = httpMock.expectOne(
        `http://mock.dev/rs/upload-grants?box_id=${encodeURIComponent(BOX_ID)}`,
      );
      grantsReq.flush(EXISTING_GRANTS);
      await Promise.resolve();

      expect(service.boxGrants.value()).toEqual(EXISTING_GRANTS);

      service.revokeUploadGrant(GRANT_ID).subscribe();

      const req = httpMock.expectOne(`http://mock.dev/rs/upload-grants/${GRANT_ID}`);
      expect(req.request.method).toBe('DELETE');
      req.flush(null, { status: 204, statusText: 'No Content' });

      expect(service.boxGrants.value()).toEqual([EXISTING_GRANTS[1]]);
    });

    it('should not throw when grants have not been loaded yet', () => {
      expect(() => {
        service.revokeUploadGrant(GRANT_ID).subscribe();
      }).not.toThrow();

      const req = httpMock.expectOne(`http://mock.dev/rs/upload-grants/${GRANT_ID}`);
      req.flush(null, { status: 204, statusText: 'No Content' });
    });

    it('should propagate an error when revoking a grant fails', () => {
      let caughtError: HttpErrorResponse | undefined;
      service
        .revokeUploadGrant(GRANT_ID)
        .subscribe({ error: (err) => (caughtError = err) });

      const req = httpMock.expectOne(`http://mock.dev/rs/upload-grants/${GRANT_ID}`);
      req.flush({ detail: 'not found' }, { status: 404, statusText: 'Not Found' });

      expect(caughtError).toBeInstanceOf(HttpErrorResponse);
      expect(caughtError?.status).toBe(404);
    });
  });

  describe('loadFileUploadsForBox', () => {
    const BOX_ID = '0a36607a-b53f-49ed-bf3e-a5f2dbc68001';
    const UPLOADS_URL = `http://mock.dev/rs/upload-boxes/${encodeURIComponent(BOX_ID)}/uploads`;

    const FILE: FileUploadWithAccession = {
      id: 'file-1',
      box_id: 'b0f11e00-0000-4000-8000-a5f2dbc68001',
      alias: 'alpha.txt',
      state: 'interrogated',
      state_updated: '2026-01-01T00:00:00Z',
      storage_alias: 'TUE01',
      bucket_id: 'inbox-tue01',
      decrypted_sha256: null,
      decrypted_size: 1024,
      encrypted_size: 2048,
      part_size: 512,
      accession: null,
    };

    /**
     * Flush the pending request for a page of file uploads.
     * @param page - the page to respond with
     * @returns the query parameters of the flushed request
     */
    async function flushUploads(page: BoxUploadsPage): Promise<URLSearchParams> {
      const req = httpMock.expectOne((request) => request.url === UPLOADS_URL);
      expect(req.request.method).toBe('GET');
      const params = new URLSearchParams(req.request.params.toString());
      req.flush(page);
      await Promise.resolve();
      return params;
    }

    it('should request the first page of file uploads for the box', async () => {
      service.loadFileUploadsForBox(BOX_ID);
      testBed.tick();

      const params = await flushUploads({ items: [FILE], total_count: 42 });

      expect(params.get('skip')).toBe('0');
      expect(params.get('limit')).toBe(String(DEFAULT_UPLOADS_PAGE_SIZE));
      expect(params.has('sort')).toBe(false);

      expect(service.boxFiles()).toEqual([FILE]);
      expect(service.boxFilesTotalCount()).toBe(42);
    });

    it('should request another page when paginated', async () => {
      service.loadFileUploadsForBox(BOX_ID);
      testBed.tick();
      await flushUploads({ items: [FILE], total_count: 42 });

      service.paginateFileUploads(25, 50);
      testBed.tick();
      const params = await flushUploads({ items: [], total_count: 42 });

      expect(params.get('skip')).toBe('50');
      expect(params.get('limit')).toBe('25');
      expect(service.boxFilesSkip()).toBe(50);
      expect(service.boxFilesLimit()).toBe(25);
    });

    it('should cap the page size at the maximum the backend accepts', async () => {
      service.loadFileUploadsForBox(BOX_ID);
      testBed.tick();
      await flushUploads({ items: [], total_count: 0 });

      service.paginateFileUploads(5000, 0);
      testBed.tick();
      const params = await flushUploads({ items: [], total_count: 0 });

      expect(params.get('limit')).toBe(String(MAX_UPLOADS_PAGE_SIZE));
    });

    it('should send the sort order and return to the first page when sorting', async () => {
      service.loadFileUploadsForBox(BOX_ID);
      testBed.tick();
      await flushUploads({ items: [], total_count: 42 });

      service.paginateFileUploads(DEFAULT_UPLOADS_PAGE_SIZE, 20);
      testBed.tick();
      await flushUploads({ items: [], total_count: 42 });

      service.sortFileUploadsByColumn('size', 'desc');
      testBed.tick();
      const params = await flushUploads({ items: [], total_count: 42 });

      expect(params.get('sort')).toBe('-decrypted_size');
      expect(params.get('skip')).toBe('0');
      expect(service.boxFilesSortState()).toEqual({
        column: 'size',
        direction: 'desc',
      });
    });

    it('should sort by the accession shown for archived boxes', async () => {
      service.loadFileUploadsForBox(BOX_ID);
      testBed.tick();
      await flushUploads({ items: [], total_count: 42 });

      service.sortFileUploadsByColumn('accession', 'asc');
      testBed.tick();
      const params = await flushUploads({ items: [], total_count: 42 });

      expect(params.get('sort')).toBe('accession');
      expect(service.boxFilesSortState()).toEqual({
        column: 'accession',
        direction: 'asc',
      });
    });

    it('should reset pagination and sorting when switching to another box', async () => {
      service.loadFileUploadsForBox(BOX_ID);
      testBed.tick();
      await flushUploads({ items: [], total_count: 42 });

      service.paginateFileUploads(25, 50);
      service.sortFileUploadsByColumn('alias', 'desc');
      testBed.tick();
      await flushUploads({ items: [], total_count: 42 });

      const OTHER_BOX_ID = '0a36607a-b53f-49ed-bf3e-a5f2dbc68002';
      service.loadFileUploadsForBox(OTHER_BOX_ID);
      testBed.tick();

      const req = httpMock.expectOne(
        (request) =>
          request.url ===
          `http://mock.dev/rs/upload-boxes/${encodeURIComponent(OTHER_BOX_ID)}/uploads`,
      );
      const params = new URLSearchParams(req.request.params.toString());
      req.flush({ items: [], total_count: 0 });
      await Promise.resolve();

      expect(params.get('skip')).toBe('0');
      expect(params.get('limit')).toBe(String(DEFAULT_UPLOADS_PAGE_SIZE));
      expect(params.has('sort')).toBe(false);
    });

    it('should not request file uploads when no box id has been set', () => {
      testBed.tick();
      // httpMock.verify() in afterEach ensures no unexpected requests were made
      expect(service.boxFiles()).toEqual([]);
      expect(service.boxFilesTotalCount()).toBe(0);
    });
  });

  describe('loadAllFileUploadsForBox', () => {
    const BOX_ID = '0a36607a-b53f-49ed-bf3e-a5f2dbc68001';
    const UPLOADS_URL = `http://mock.dev/rs/upload-boxes/${encodeURIComponent(BOX_ID)}/uploads`;

    /**
     * Build a page of distinct file uploads.
     * @param count - the number of file uploads on the page
     * @param offset - the index the aliases and IDs start at
     * @returns the file uploads of the page
     */
    function makeFiles(count: number, offset = 0): FileUploadWithAccession[] {
      return Array.from({ length: count }, (_, index) => ({
        id: `file-${offset + index}`,
        box_id: 'b0f11e00-0000-4000-8000-a5f2dbc68001',
        alias: `file-${offset + index}.txt`,
        state: 'interrogated' as const,
        state_updated: '2026-01-01T00:00:00Z',
        storage_alias: 'TUE01',
        bucket_id: 'inbox-tue01',
        decrypted_sha256: null,
        decrypted_size: 1024,
        encrypted_size: 2048,
        part_size: 512,
        accession: null,
      }));
    }

    /**
     * Flush the pending request for a page of the complete file list.
     * @param page - the page to respond with
     * @returns the query parameters of the flushed request
     */
    async function flushPage(page: BoxUploadsPage): Promise<URLSearchParams> {
      const req = httpMock.expectOne((request) => request.url === UPLOADS_URL);
      const params = new URLSearchParams(req.request.params.toString());
      req.flush(page);
      // Two microtask turns: one for the HTTP promise, one for the loader loop.
      await Promise.resolve();
      await Promise.resolve();
      return params;
    }

    it('should request the complete file list with the maximum page size', async () => {
      service.loadAllFileUploadsForBox(BOX_ID);
      testBed.tick();

      const files = makeFiles(3);
      const params = await flushPage({ items: files, total_count: 3 });

      expect(params.get('skip')).toBe('0');
      expect(params.get('limit')).toBe(String(MAX_UPLOADS_PAGE_SIZE));
      expect(service.allBoxFiles()).toEqual(files);
    });

    it('should walk through all pages of a box larger than one page', async () => {
      service.loadAllFileUploadsForBox(BOX_ID);
      testBed.tick();

      const totalCount = 2 * MAX_UPLOADS_PAGE_SIZE + 5;
      const firstPage = makeFiles(MAX_UPLOADS_PAGE_SIZE);
      const secondPage = makeFiles(MAX_UPLOADS_PAGE_SIZE, MAX_UPLOADS_PAGE_SIZE);
      const thirdPage = makeFiles(5, 2 * MAX_UPLOADS_PAGE_SIZE);

      const first = await flushPage({ items: firstPage, total_count: totalCount });
      expect(first.get('skip')).toBe('0');

      const second = await flushPage({ items: secondPage, total_count: totalCount });
      expect(second.get('skip')).toBe(String(MAX_UPLOADS_PAGE_SIZE));

      const third = await flushPage({ items: thirdPage, total_count: totalCount });
      expect(third.get('skip')).toBe(String(2 * MAX_UPLOADS_PAGE_SIZE));

      // httpMock.verify() in afterEach ensures no further page was requested.
      expect(service.allBoxFiles()).toHaveLength(totalCount);
      expect(service.allBoxFiles()).toEqual([
        ...firstPage,
        ...secondPage,
        ...thirdPage,
      ]);
    });

    it('should stop walking when a page comes back empty despite a higher count', async () => {
      service.loadAllFileUploadsForBox(BOX_ID);
      testBed.tick();

      const files = makeFiles(2);
      await flushPage({ items: files, total_count: 99 });
      // The backend claims more files than it delivers; the walk must not loop
      // forever on the same offset.
      await flushPage({ items: [], total_count: 99 });

      expect(service.allBoxFiles()).toEqual(files);
    });
  });
});

describe('UploadBoxService with the HTTP cache in place', () => {
  let service: UploadBoxService;
  let httpMock: HttpTestingController;
  let testBed: TestBed;

  const BOX = TEST_BOX_RETRIEVAL_RESULTS.boxes[0];
  const BOXES_URL = 'http://mock.dev/rs/upload-boxes';
  const BOX_URL = `${BOXES_URL}/${BOX.id}`;
  const GRANTS_URL = 'http://mock.dev/rs/upload-grants';
  const UPLOADS_URL = `${BOX_URL}/uploads`;
  const BOX_RPC_URL = `http://mock.dev/rs/rpc/upload-boxes/${BOX.id}`;
  const USER_GRANTS_URL =
    'http://mock.dev/rs/upload-grants?user_id=doe%40test.dev&valid=true';

  beforeEach(() => {
    testBed = TestBed.configureTestingModule({
      providers: [
        // The cache interceptor is part of the chain here, as it is in the app,
        // so a request that is served from the cache never reaches the backend.
        provideHttpClient(withInterceptors([httpCacheInterceptor])),
        provideHttpClientTesting(),
        { provide: AuthService, useClass: MockAuthService },
        { provide: ConfigService, useClass: MockConfigService },
      ],
    });
    service = TestBed.inject(UploadBoxService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  /**
   * Answer the request for the current user's grants, which starts as soon as
   * the user is known and is not the subject of most tests here.
   * @param grants - the grants to respond with
   */
  async function flushUserGrants(grants: GrantWithBoxInfo[] = []): Promise<void> {
    testBed.tick();
    httpMock.expectOne(USER_GRANTS_URL).flush(grants);
    await Promise.resolve();
  }

  /**
   * Load the single box resource and answer the resulting request.
   * @param box - the box to respond with
   */
  async function loadBox(box = BOX): Promise<void> {
    service.loadUploadBox(BOX.id);
    testBed.tick();
    httpMock.expectOne(BOX_URL).flush(box);
    await Promise.resolve();
  }

  /**
   * Load the list of boxes with their file state counts and priority order.
   */
  async function loadBoxList(): Promise<void> {
    service.loadAllUploadBoxes();
    testBed.tick();
    httpMock.expectOne(BOXES_URL).flush(TEST_BOX_RETRIEVAL_RESULTS);
    httpMock.expectOne(PRIORITY_URL).flush(TEST_PRIORITY);
    httpMock.expectOne('http://mock.dev/.well-known/values/storage_labels').flush({});
    await Promise.resolve();
    service.showFileStateCountsOf(TEST_BOX_RETRIEVAL_RESULTS.boxes);
    testBed.tick();
    httpMock.expectOne(ALPHA_AND_BETA_COUNTS_URL).flush(TEST_FILE_STATE_COUNTS);
    await Promise.resolve();
  }

  it('should fetch the box list, file state counts and priority order again when reloaded', async () => {
    await flushUserGrants();
    await loadBoxList();

    service.reloadAllUploadBoxes();
    testBed.tick();
    httpMock.expectOne(BOXES_URL).flush(TEST_BOX_RETRIEVAL_RESULTS);
    httpMock.expectOne(ALPHA_AND_BETA_COUNTS_URL).flush({});
    httpMock.expectOne(PRIORITY_URL).flush({ ...TEST_PRIORITY, entries: [] });
    await Promise.resolve();

    expect(service.fileStateCountsByBox()).toEqual({});
    // Without entries, the boxes come oldest first
    const [alpha, beta] = TEST_BOX_RETRIEVAL_RESULTS.boxes;
    expect(service.prioritizedUploadBoxes()).toEqual([alpha, beta]);
  });

  it('should drop the cached priority order when a new one is saved', async () => {
    await flushUserGrants();
    await loadBoxList();

    service.saveBoxPriority(TEST_PRIORITY.version, []).subscribe();
    httpMock.expectOne({ method: 'PUT', url: PRIORITY_URL }).flush(TEST_PRIORITY);

    service.boxPriority.reload();
    testBed.tick();
    httpMock.expectOne(PRIORITY_URL).flush(TEST_PRIORITY);
  });

  it('should drop all cached box data when a box is changed', async () => {
    await flushUserGrants();
    await loadBoxList();
    await loadBox();

    service.lockUploadBox(BOX.id, BOX.version).subscribe();
    httpMock.expectOne({ method: 'PATCH', url: BOX_URL }).flush(null);

    service.boxRetrievalResults.reload();
    service.fileStateCounts.reload();
    service.userGrants.reload();
    const otherBox = TEST_BOX_RETRIEVAL_RESULTS.boxes[1];
    service.loadUploadBox(otherBox.id);
    testBed.tick();
    httpMock.expectOne(BOXES_URL).flush(TEST_BOX_RETRIEVAL_RESULTS);
    httpMock.expectOne(ALPHA_AND_BETA_COUNTS_URL).flush(TEST_FILE_STATE_COUNTS);
    httpMock.expectOne(USER_GRANTS_URL).flush([]);
    httpMock.expectOne(`${BOXES_URL}/${otherBox.id}`).flush(otherBox);
    await Promise.resolve();

    // Coming back to the box must not show its old version, which the backend
    // would reject in the next change.
    const locked = { ...BOX, state: UploadBoxState.locked, version: BOX.version + 1 };
    await loadBox(locked);
    expect(service.uploadBox.value()).toEqual(locked);
  });

  it.each([
    [
      'created',
      'POST',
      (): Observable<unknown> =>
        service.createUploadBox({
          title: 'New box',
          description: 'A new upload box',
          storage_alias: 'TUE01',
          max_size: 1,
        }),
    ],
    [
      'deleted',
      'DELETE',
      (): Observable<unknown> => service.deleteUploadBox(BOX.id, BOX.version),
    ],
  ])('should drop the cached lists when a box is %s', async (_, method, change) => {
    await flushUserGrants();
    await loadBoxList();

    change().subscribe();
    httpMock.expectOne((req) => req.method === method).flush('new-box');

    service.boxRetrievalResults.reload();
    service.fileStateCounts.reload();
    service.userGrants.reload();
    testBed.tick();
    httpMock.expectOne(BOXES_URL).flush(TEST_BOX_RETRIEVAL_RESULTS);
    httpMock.expectOne(ALPHA_AND_BETA_COUNTS_URL).flush(TEST_FILE_STATE_COUNTS);
    httpMock.expectOne(USER_GRANTS_URL).flush([]);
  });

  it('should fetch the grants of a box again when reloaded or revoked', async () => {
    await flushUserGrants();
    const flushBoxGrants = async () => {
      testBed.tick();
      httpMock.expectOne(`${GRANTS_URL}?box_id=${BOX.id}`).flush([]);
      await Promise.resolve();
    };
    service.loadBoxGrants(BOX.id);
    await flushBoxGrants();

    service.reloadBoxGrants(BOX.id);
    await flushBoxGrants();

    service.revokeUploadGrant('grant-1').subscribe();
    httpMock.expectOne(`${GRANTS_URL}/grant-1`).flush(null);
    service.boxGrants.reload();
    await flushBoxGrants();
  });

  it('should fetch the file uploads again when a file is deleted', async () => {
    await flushUserGrants();
    const file = { id: 'file-1', decrypted_size: 1 } as FileUploadWithAccession;
    const flushUploads = async (items: FileUploadWithAccession[]) => {
      testBed.tick();
      httpMock
        .expectOne((req) => req.url === UPLOADS_URL)
        .flush({ items, total_count: items.length });
      await Promise.resolve();
    };
    service.loadFileUploadsForBox(BOX.id);
    await flushUploads([file]);

    service.deleteFileUpload(BOX.id, file).subscribe();
    httpMock.expectOne(`${UPLOADS_URL}/file-1`).flush(null);
    await flushUploads([]);

    expect(service.boxFiles()).toEqual([]);
  });

  it('should serve a plain reload of a box from the cache', async () => {
    await flushUserGrants();
    await loadBox();

    // Requesting the box that is already loaded leaves the request unchanged,
    // so no request is issued at all ...
    service.loadUploadBox(BOX.id);
    testBed.tick();
    httpMock.expectNone(BOX_URL);

    // ... and reloading without dropping the cache entry replays the response.
    service.uploadBox.reload();
    testBed.tick();
    await Promise.resolve();
    httpMock.expectNone(BOX_URL);
    expect(service.uploadBox.value()).toEqual(BOX);
  });

  it('should fetch a box again when reloaded', async () => {
    await flushUserGrants();
    await loadBox();

    service.reloadUploadBox(BOX.id);
    testBed.tick();
    const changed = { ...BOX, file_count: 7, size: 700 };
    httpMock.expectOne(BOX_URL).flush(changed);
    await Promise.resolve();

    expect(service.uploadBox.value()).toEqual(changed);
  });

  it('should fetch the file uploads of a box again when reloaded', async () => {
    await flushUserGrants();

    service.loadFileUploadsForBox(BOX.id);
    testBed.tick();
    const firstFiles = [{ id: 'file-1' }] as unknown as FileUploadWithAccession[];
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: firstFiles, total_count: 1 });
    await Promise.resolve();
    expect(service.boxFiles()).toEqual(firstFiles);

    // Files arrive through the GHGA Connector, so the same page must be fetched
    // again rather than replayed from the cache.
    service.reloadFileUploadsForBox(BOX.id);
    testBed.tick();
    const moreFiles = [
      { id: 'file-1' },
      { id: 'file-2' },
    ] as unknown as FileUploadWithAccession[];
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: moreFiles, total_count: 2 });
    await Promise.resolve();

    expect(service.boxFiles()).toEqual(moreFiles);
    expect(service.boxFilesTotalCount()).toBe(2);
  });

  it('should drop all cached pages of the file uploads, not just the current one', async () => {
    await flushUserGrants();

    service.loadFileUploadsForBox(BOX.id);
    testBed.tick();
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: [], total_count: 100 });
    await Promise.resolve();

    service.paginateFileUploads(DEFAULT_UPLOADS_PAGE_SIZE, DEFAULT_UPLOADS_PAGE_SIZE);
    testBed.tick();
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: [], total_count: 100 });
    await Promise.resolve();

    // Back to the first page, which is still cached under its own key.
    service.reloadFileUploadsForBox(BOX.id);
    testBed.tick();
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: [], total_count: 100 });
    await Promise.resolve();

    service.paginateFileUploads(DEFAULT_UPLOADS_PAGE_SIZE, 0);
    testBed.tick();
    const req = httpMock.expectOne((req) => req.url === UPLOADS_URL);
    expect(new URLSearchParams(req.request.params.toString()).get('skip')).toBe('0');
    req.flush({ items: [], total_count: 100 });
    await Promise.resolve();
  });

  it('should fetch the user grants again when reloaded', async () => {
    await flushUserGrants();

    service.reloadUserGrants();
    testBed.tick();
    const grants = [{ id: 'grant-1' }] as unknown as GrantWithBoxInfo[];
    httpMock.expectOne(USER_GRANTS_URL).flush(grants);
    await Promise.resolve();

    expect(service.userGrants.value()).toEqual(grants);
  });

  it('should drop the cached user grants when a grant is created', async () => {
    await flushUserGrants();

    service
      .createUploadGrant({
        user_id: 'doe@test.dev',
        iva_id: null,
        box_id: BOX.id,
        valid_from: '2026-01-01T00:00:00Z',
        valid_until: '2026-07-01T00:00:00Z',
      })
      .subscribe();
    httpMock.expectOne('http://mock.dev/rs/upload-grants').flush({ id: 'grant-1' });
    await Promise.resolve();

    // The new grant is only visible on the account page once the grants are
    // fetched again, which the dropped cache entry now allows.
    service.userGrants.reload();
    testBed.tick();
    httpMock.expectOne(USER_GRANTS_URL).flush([]);
    await Promise.resolve();
  });

  it('should add the accessions of a submitted file mapping locally', async () => {
    await flushUserGrants();

    service.loadFileUploadsForBox(BOX.id);
    service.loadAllFileUploadsForBox(BOX.id);
    testBed.tick();
    const page = { items: [{ id: 'file-1', accession: null }], total_count: 1 };
    for (const req of httpMock.match((req) => req.url === UPLOADS_URL)) {
      req.flush(page);
    }
    await new Promise((resolve) => setTimeout(resolve));

    const request = {
      box_version: BOX.version,
      study_id: 'STUDY-1',
      mapping: { 'META-1': 'file-1' },
    };
    service.submitFileMapping(BOX.id, request).subscribe();
    const req = httpMock.expectOne(`${BOX_URL}/file-ids`);
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual(request);
    req.flush(null, { status: 204, statusText: 'No Content' });
    testBed.tick();

    httpMock.expectNone((req) => req.url === UPLOADS_URL);
    for (const files of [service.boxFiles(), service.allBoxFiles()]) {
      expect(files).toEqual([{ id: 'file-1', accession: 'META-1' }]);
    }

    // Later requests must not bring back the files without accessions.
    service.boxFileUploads.reload();
    testBed.tick();
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: [], total_count: 0 });
  });

  it('should move a requeued file back to the inbox state locally', async () => {
    await flushUserGrants();

    service.loadFileUploadsForBox(BOX.id);
    service.loadAllFileUploadsForBox(BOX.id);
    testBed.tick();
    const failedFile = {
      id: 'file-1',
      state: 'failed_interrogation',
      state_updated: '2025-01-01T00:00:00Z',
    } as unknown as FileUploadWithAccession;
    const otherFile = { id: 'file-2', state: 'failed_interrogation' };
    const page = { items: [failedFile, otherFile], total_count: 2 };
    for (const req of httpMock.match((req) => req.url === UPLOADS_URL)) {
      req.flush(page);
    }
    await new Promise((resolve) => setTimeout(resolve));

    service.requeueFileUpload(BOX.id, failedFile).subscribe();
    const requeueReq = httpMock.expectOne(`${BOX_RPC_URL}/uploads/file-1/requeue`);
    expect(requeueReq.request.method).toBe('POST');
    expect(requeueReq.request.body).toBeNull();
    requeueReq.flush(null, { status: 204, statusText: 'No Content' });
    await Promise.resolve();
    testBed.tick();

    // The file lists are updated in place instead of being fetched again.
    httpMock.expectNone((req) => req.url === UPLOADS_URL);
    for (const files of [service.boxFiles(), service.allBoxFiles()]) {
      expect(files[0].state).toBe('inbox');
      expect(files[0].state_updated).not.toBe(failedFile.state_updated);
      expect(files[1]).toEqual(otherFile);
    }

    // Later requests must not bring back the state from before the requeue.
    service.boxFileUploads.reload();
    testBed.tick();
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: [], total_count: 0 });
  });

  it('should move the files of a box-wide requeue back to the inbox state locally', async () => {
    await flushUserGrants();

    service.loadFileUploadsForBox(BOX.id);
    testBed.tick();
    const files = [
      { id: 'file-1', state: 'failed_interrogation' },
      { id: 'file-2', state: 'failed_interrogation' },
    ];
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: files, total_count: 2 });
    await Promise.resolve();

    let result: { requeued: string[]; skipped: string[] } | undefined;
    service.requeueAllFileUploads(BOX.id).subscribe((value) => (result = value));
    const requeueReq = httpMock.expectOne(`${BOX_RPC_URL}/requeue`);
    expect(requeueReq.request.method).toBe('POST');
    expect(requeueReq.request.body).toBeNull();
    requeueReq.flush({ requeued: ['file-1'], skipped: ['file-2'] });
    await Promise.resolve();
    testBed.tick();

    httpMock.expectNone((req) => req.url === UPLOADS_URL);
    expect(result).toEqual({ requeued: ['file-1'], skipped: ['file-2'] });
    expect(service.boxFiles().map((f) => f.state)).toEqual([
      'inbox',
      'failed_interrogation',
    ]);

    // Later requests must not bring back the state from before the requeue.
    service.boxFileUploads.reload();
    testBed.tick();
    httpMock
      .expectOne((req) => req.url === UPLOADS_URL)
      .flush({ items: [], total_count: 0 });
  });
});
