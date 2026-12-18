/**
 * Tests for the UserUploadBoxDetailsDialog.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { computed, signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { MAT_DIALOG_DATA } from '@angular/material/dialog';
import { ResearchDataUploadBox, UploadBoxState } from '@app/upload/models/box';
import {
  DEFAULT_UPLOADS_PAGE_SIZE,
  FileUploadWithAccession,
} from '@app/upload/models/file-upload';
import { GrantWithBoxInfo } from '@app/upload/models/grant';
import { UploadBoxService } from '@app/upload/services/upload-box';
import { screen } from '@testing-library/angular';
import { UserUploadBoxDetailsDialog } from './user-upload-box-details-dialog';

const TIB = 1_099_511_627_776;

const box: ResearchDataUploadBox = {
  id: 'box-1',
  version: 1,
  title: 'My Box',
  description: 'My description',
  storage_alias: 'TUE01',
  max_size: 4 * TIB,
  state: UploadBoxState.locked,
  last_changed: '2026-01-01T00:00:00Z',
  changed_by: 'user-1',
  file_count: 1,
  size: 1024,
  // The underlying file upload box ID differs from the research box `id`; file
  // uploads reference this value via their own `box_id`.
  file_upload_box_id: 'file-upload-box-1',
};

const grant = { box_id: 'box-1' } as GrantWithBoxInfo;

const file: FileUploadWithAccession = {
  id: 'file-1',
  box_id: 'file-upload-box-1',
  alias: 'alpha.txt',
  state: 'interrogated',
  state_updated: '2026-01-01T00:00:00Z',
  storage_alias: 'TUE01',
  bucket_id: 'bucket-1',
  decrypted_sha256: null,
  decrypted_size: 1024,
  encrypted_size: 2048,
  part_size: 512,
  accession: null,
};

/**
 * Minimal mock of UploadBoxService for the details dialog tests.
 */
class MockUploadBoxService {
  #boxValue = signal<ResearchDataUploadBox | undefined>(undefined);
  #boxLoading = signal<boolean>(false);
  #boxError = signal<Error | undefined>(undefined);
  #files = signal<FileUploadWithAccession[]>([]);
  #filesLoading = signal<boolean>(false);

  uploadBox = {
    value: this.#boxValue.asReadonly(),
    isLoading: this.#boxLoading.asReadonly(),
    error: this.#boxError.asReadonly(),
  };

  boxFileUploads = {
    isLoading: this.#filesLoading.asReadonly(),
    error: () => undefined,
  };

  boxFiles = this.#files.asReadonly();
  boxFilesTotalCount = computed<number>(() => this.#files().length);
  boxFilesSkip = signal<number>(0);
  boxFilesLimit = signal<number>(DEFAULT_UPLOADS_PAGE_SIZE);
  boxFilesSortState = signal({ column: 'alias', direction: 'asc' as const });

  loadUploadBox = vitest.fn();
  reloadUploadBox = vitest.fn();
  loadFileUploadsForBox = vitest.fn();
  reloadFileUploadsForBox = vitest.fn();
  paginateFileUploads = vitest.fn();
  sortFileUploadsByColumn = vitest.fn();

  /**
   * Test helper: set the loaded box.
   * @param value - the box value to expose
   */
  setBox(value: ResearchDataUploadBox | undefined): void {
    this.#boxValue.set(value);
  }

  /**
   * Test helper: set an error on the box resource.
   * @param error - the error to expose
   */
  setError(error: Error): void {
    this.#boxError.set(error);
  }

  /**
   * Test helper: set the box file uploads.
   * @param files - the files to expose
   */
  setFiles(files: FileUploadWithAccession[]): void {
    this.#files.set(files);
  }

  /**
   * Test helper: set the loading state of the box file uploads.
   * @param loading - whether the file list is currently loading
   */
  setFilesLoading(loading: boolean): void {
    this.#filesLoading.set(loading);
  }
}

/**
 * Configure the testing module and create the component.
 * @returns the created fixture and the mocked service
 */
async function createComponent(): Promise<{
  fixture: ComponentFixture<UserUploadBoxDetailsDialog>;
  service: MockUploadBoxService;
}> {
  await TestBed.configureTestingModule({
    imports: [UserUploadBoxDetailsDialog],
    providers: [
      { provide: MAT_DIALOG_DATA, useValue: grant },
      { provide: UploadBoxService, useClass: MockUploadBoxService },
    ],
  }).compileComponents();
  const service = TestBed.inject(UploadBoxService) as unknown as MockUploadBoxService;
  const fixture = TestBed.createComponent(UserUploadBoxDetailsDialog);
  return { fixture, service };
}

describe('UserUploadBoxDetailsDialog', () => {
  it('should fetch the box again when opened', async () => {
    const { fixture, service } = await createComponent();
    await fixture.whenStable();
    expect(service.reloadUploadBox).toHaveBeenCalledWith('box-1');
  });

  it('should show the box details and files once loaded', async () => {
    const { fixture, service } = await createComponent();
    service.setBox(box);
    service.setFiles([file]);
    await fixture.whenStable();
    expect(screen.getByText('My Box')).toBeInTheDocument();
    expect(screen.getByText('alpha.txt')).toBeInTheDocument();
    expect(service.reloadFileUploadsForBox).toHaveBeenCalledWith('box-1');
  });

  it('should fetch the box and its files again when the refresh button is used', async () => {
    const { fixture, service } = await createComponent();
    service.setBox(box);
    await fixture.whenStable();
    screen.getByRole('button', { name: 'Refresh the file list' }).click();
    expect(service.reloadUploadBox).toHaveBeenCalledTimes(2);
    expect(service.reloadFileUploadsForBox).toHaveBeenCalledTimes(2);
  });

  it('should fetch the files only once per opening', async () => {
    const { fixture, service } = await createComponent();
    service.setBox(box);
    await fixture.whenStable();
    // a later change of the box, e.g. a differing file count, must not refetch
    service.setBox({ ...box, file_count: box.file_count + 1 });
    await fixture.whenStable();
    expect(service.reloadFileUploadsForBox).toHaveBeenCalledTimes(1);
  });

  it('should not offer any modifying actions', async () => {
    const { fixture, service } = await createComponent();
    service.setBox(box);
    service.setFiles([file]);
    await fixture.whenStable();
    expect(screen.queryByLabelText(/^Delete file/)).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /edit|lock|delete|submit/i }),
    ).toBeNull();
  });

  it('should show a loading placeholder while the files are still loading', async () => {
    const { fixture, service } = await createComponent();
    service.setBox(box);
    service.setFilesLoading(true);
    await fixture.whenStable();
    expect(screen.getByText(/loading files/i)).toBeInTheDocument();
  });

  it('should show the files once loaded, not a stuck loading placeholder', async () => {
    const { fixture, service } = await createComponent();
    service.setBox(box);
    service.setFiles([file]);
    service.setFilesLoading(false);
    await fixture.whenStable();
    expect(screen.getByText('alpha.txt')).toBeInTheDocument();
    expect(screen.queryByText(/loading files/i)).not.toBeInTheDocument();
  });

  it('should show a notice when the box is empty', async () => {
    const { fixture, service } = await createComponent();
    service.setBox({ ...box, file_count: 0 });
    await fixture.whenStable();
    expect(screen.getByText(/still empty/i)).toBeInTheDocument();
  });

  it('should list the uploads of a box that has only deleted ones', async () => {
    const { fixture, service } = await createComponent();
    service.setBox({ ...box, file_count: 0 });
    service.setFiles([{ ...file, state: 'cancelled' }]);
    await fixture.whenStable();
    expect(service.reloadFileUploadsForBox).toHaveBeenCalledWith('box-1');
    expect(screen.getByRole('row', { name: /alpha\.txt deleted/ })).toBeVisible();
    expect(screen.queryByText(/still empty/i)).not.toBeInTheDocument();
  });

  it('should show an error message when loading fails', async () => {
    const { fixture, service } = await createComponent();
    service.setError(new Error('boom'));
    await fixture.whenStable();
    expect(screen.getByText(/error retrieving the upload box/i)).toBeInTheDocument();
  });
});
