/**
 * Tests for the upload box mapping component.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { MatDialog } from '@angular/material/dialog';
import { provideRouter } from '@angular/router';
import { uploadBoxes } from '@app/../mocks/data';
import { EmFile } from '@app/metadata/models/dataset-information';
import { MetadataService } from '@app/metadata/services/metadata';
import { NavigationTracker } from '@app/shared/services/navigation';
import { Notifier } from '@app/shared/services/notification';
import { UploadBoxState } from '@app/upload/models/box';
import { FileUploadWithAccession } from '@app/upload/models/file-upload';
import { FileIdMap, Study } from '@app/upload/models/study';
import { StudyService } from '@app/upload/services/study';
import { UploadBoxService } from '@app/upload/services/upload-box';
import {
  MappingSnapshot,
  UploadBoxMappingStore,
} from '@app/upload/services/upload-box-mapping-state';
import { screen } from '@testing-library/angular';
import userEvent from '@testing-library/user-event';
import { of, Subject, throwError } from 'rxjs';
import { UploadBoxMapping } from './upload-box-mapping';
import { UploadBoxMappingConfirmDialog } from './upload-box-mapping-confirm-dialog';

const TEST_BOX = {
  ...uploadBoxes.boxes[0],
  id: 'box-1',
  version: 4,
  state: UploadBoxState.locked,
  file_count: 3,
};

const TEST_STUDY: Study = {
  id: 'STUDY-001',
  title: 'Study Title',
  description: 'Study Description',
  types: [],
  affiliations: [],
  status: 'draft',
  num_datasets: 1,
  num_publications: 0,
  has_em: true,
  created: '2026-01-01T00:00:00Z',
  created_by: 'doe@test.dev',
  approved: null,
  approved_by: null,
  superseded_by_id: null,
};

const TEST_FILE_IDS: FileIdMap = {
  'meta-1': null,
  'meta-2': null,
  'meta-3': null,
};

const TEST_METADATA_FILES: EmFile[] = [
  {
    accession: 'meta-1',
    alias: 'Case.fastq.gz',
    name: 'Sample-1.fastq.gz',
    format: 'fastq.gz',
  },
  {
    accession: 'meta-2',
    alias: 'other.fastq.gz',
    name: 'Sample-2.fastq.gz',
    format: 'fastq.gz',
  },
  {
    accession: 'meta-3',
    alias: 'dup.fastq.gz',
    name: 'Sample-3.fastq.gz',
    format: 'fastq.gz',
  },
];

const TEST_BOX_FILES: FileUploadWithAccession[] = [
  {
    id: 'file-1',
    box_id: 'box-1',
    alias: 'Case.fastq.gz',
    state: 'interrogated',
    state_updated: '2025-01-01T00:00:00Z',
    storage_alias: 'TUE01',
    bucket_id: 'bucket-1',
    decrypted_sha256: null,
    decrypted_size: 1024,
    encrypted_size: 1536,
    part_size: 512,
    accession: null,
  },
  {
    id: 'file-2',
    box_id: 'box-1',
    alias: 'OTHER.fastq.gz',
    state: 'interrogated',
    state_updated: '2025-01-01T00:00:00Z',
    storage_alias: 'TUE01',
    bucket_id: 'bucket-2',
    decrypted_sha256: null,
    decrypted_size: 2048,
    encrypted_size: 2560,
    part_size: 512,
    accession: null,
  },
  {
    id: 'file-3',
    box_id: 'box-1',
    alias: 'DUP.fastq.gz',
    state: 'interrogated',
    state_updated: '2025-01-01T00:00:00Z',
    storage_alias: 'TUE01',
    bucket_id: 'bucket-3',
    decrypted_sha256: null,
    decrypted_size: 4096,
    encrypted_size: 4608,
    part_size: 512,
    accession: null,
  },
];

/**
 * Minimal mock of UploadBoxService for mapping component tests.
 */
class MockUploadBoxService {
  #allBoxFiles = signal<FileUploadWithAccession[]>([]);

  allBoxFileUploads = {
    isLoading: signal(false),
    error: signal<Error | undefined>(undefined),
  };

  allBoxFiles = this.#allBoxFiles.asReadonly();

  loadAllFileUploadsForBox = vitest.fn();
  submitFileMapping = vitest.fn();
  archiveUploadBox = vitest.fn();

  /**
   * Set the box file uploads exposed to the component.
   * @param files - file uploads for the current box
   */
  setBoxFileUploads(files: FileUploadWithAccession[]): void {
    this.#allBoxFiles.set(files);
  }
}

/**
 * Minimal mock of StudyService for mapping component tests.
 */
class MockStudyService {
  studyList = signal<Study[]>([TEST_STUDY]);
  #error = signal<Error | undefined>(undefined);

  studies = {
    // like a resource, this throws when the request has failed
    value: () => {
      if (this.#error()) throw this.#error();
      return this.studyList();
    },
    isLoading: signal(false),
    error: this.#error,
  };

  reloadStudies = vitest.fn();
  loadFileIds = vitest.fn((_studyId: string) => of(TEST_FILE_IDS));
}

/**
 * Minimal mock of MetadataService for mapping component tests.
 */
class MockMetadataService {
  files = TEST_METADATA_FILES;

  filesOfStudyId = vitest.fn(() => of(this.files));
}

const mockNotificationService = {
  showError: vitest.fn(),
  showInfo: vitest.fn(),
  showSuccess: vitest.fn(),
  showWarning: vitest.fn(),
};
const mockNavigationService = { back: vitest.fn() };
const mockDialog = { open: vitest.fn() };
const mockMappingStateService = {
  snapshotFor: vitest.fn<(boxId: string) => MappingSnapshot | undefined>(),
  saveSnapshot: vitest.fn(),
  clearSnapshot: vitest.fn(),
};

describe('UploadBoxMapping', () => {
  let component: UploadBoxMapping;
  let fixture: ComponentFixture<UploadBoxMapping>;
  let uploadBoxService: MockUploadBoxService;

  /**
   * Create the component with an optional saved snapshot.
   * @param snapshot - optional mapping state restored during ngOnInit
   * @returns the created fixture
   */
  async function createComponent(snapshot?: MappingSnapshot): Promise<void> {
    mockMappingStateService.snapshotFor.mockReturnValue(snapshot);
    fixture = TestBed.createComponent(UploadBoxMapping);
    fixture.componentRef.setInput('box', TEST_BOX);
    component = fixture.componentInstance;
    await fixture.whenStable();
  }

  beforeEach(async () => {
    mockDialog.open.mockReset();
    mockNotificationService.showError.mockReset();
    mockNotificationService.showInfo.mockReset();
    mockNotificationService.showSuccess.mockReset();
    mockNotificationService.showWarning.mockReset();
    mockNavigationService.back.mockReset();
    mockMappingStateService.snapshotFor.mockReset();
    mockMappingStateService.saveSnapshot.mockReset();
    mockMappingStateService.clearSnapshot.mockReset();
    mockMappingStateService.snapshotFor.mockReturnValue(undefined);

    await TestBed.configureTestingModule({
      imports: [UploadBoxMapping],
      providers: [
        provideRouter([]),
        { provide: UploadBoxService, useClass: MockUploadBoxService },
        { provide: StudyService, useClass: MockStudyService },
        { provide: MatDialog, useValue: mockDialog },
        { provide: Notifier, useValue: mockNotificationService },
        { provide: NavigationTracker, useValue: mockNavigationService },
        {
          provide: UploadBoxMappingStore,
          useValue: mockMappingStateService,
        },
      ],
    })
      .overrideComponent(UploadBoxMapping, {
        set: {
          providers: [{ provide: MetadataService, useClass: MockMetadataService }],
        },
      })
      .compileComponents();

    uploadBoxService = TestBed.inject(
      UploadBoxService,
    ) as unknown as MockUploadBoxService;
    uploadBoxService.setBoxFileUploads(TEST_BOX_FILES);

    await createComponent();
  });

  it('should fetch the studies again when opened', () => {
    const studyService = TestBed.inject(StudyService) as unknown as MockStudyService;
    expect(studyService.reloadStudies).toHaveBeenCalledOnce();
  });

  it('should restore a saved snapshot on init', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'name',
      manualMappings: [['meta-3', 'file-3']],
    });

    expect(component.selectedStudyId()).toBe(TEST_STUDY.id);
    expect(component.committedMappedField()).toBe('name');
    expect(component.pendingMappedField()).toBe('name');
    expect(component.manualMappings()).toEqual(new Map([['meta-3', 'file-3']]));
  });

  it('should compute exact and unique case-insensitive auto mappings without reusing a box file', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [],
    });

    expect(component.autoMappings()).toEqual(
      new Map([
        ['meta-1', 'file-1'],
        ['meta-2', 'file-2'],
        ['meta-3', 'file-3'],
      ]),
    );
  });

  it('should exclude deleted and failed files from the box files', () => {
    uploadBoxService.setBoxFileUploads([
      ...TEST_BOX_FILES,
      {
        ...TEST_BOX_FILES[0],
        id: 'file-4',
        alias: 'deleted.fastq.gz',
        state: 'cancelled',
      },
      {
        ...TEST_BOX_FILES[1],
        id: 'file-5',
        alias: 'failed.fastq.gz',
        state: 'failed',
      },
    ]);

    expect(component.boxFiles().map((file) => file.id)).toEqual([
      'file-1',
      'file-2',
      'file-3',
    ]);
  });

  it('should confirm field changes before discarding manual mappings', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [['meta-3', 'file-3']],
    });
    mockDialog.open.mockReturnValueOnce({ afterClosed: () => of(false) });

    component.pendingMappedField.set('name');
    await fixture.whenStable();

    expect(mockDialog.open).toHaveBeenCalled();
    expect(component.committedMappedField()).toBe('alias');
    expect(component.pendingMappedField()).toBe('alias');
    expect(component.manualMappings()).toEqual(new Map([['meta-3', 'file-3']]));

    mockDialog.open.mockReturnValueOnce({ afterClosed: () => of(true) });
    component.pendingMappedField.set('name');
    await fixture.whenStable();

    expect(component.committedMappedField()).toBe('name');
    expect(component.manualMappings()).toEqual(new Map());
  });

  it('should allow a manual remap to an unused box file and reject a reused one', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [],
    });

    const unmappedRow = component
      .mappingRows()
      .find((row) => row.metadataFile.accession === 'meta-3');
    expect(unmappedRow).toBeDefined();

    component.startEditing(unmappedRow!);
    component.inlineInputValue.set('OTHER.fastq.gz');
    component.commitInlineEdit(unmappedRow!);

    expect(component.manualMappings()).toEqual(new Map());
    expect(component.editingMetaAccession()).toBeNull();

    component.startEditing(unmappedRow!);
    component.inlineInputValue.set('DUP.fastq.gz');
    component.commitInlineEdit(unmappedRow!);

    expect(component.manualMappings()).toEqual(new Map([['meta-3', 'file-3']]));
  });

  it('should submit the mapping, archive the box, clear saved state, and emit archived on success', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [
        ['meta-1', 'file-1'],
        ['meta-2', 'file-2'],
        ['meta-3', 'file-3'],
      ],
    });
    const archivedSpy = vitest.fn();
    component.archived.subscribe(archivedSpy);
    uploadBoxService.submitFileMapping.mockReturnValue(of(undefined));
    uploadBoxService.archiveUploadBox.mockReturnValue(of(undefined));
    mockDialog.open.mockReturnValue({ afterClosed: () => of(true) });
    mockDialog.open.mockClear();

    component.onConfirmAndArchive();

    expect(mockDialog.open).toHaveBeenCalledWith(
      UploadBoxMappingConfirmDialog,
      expect.objectContaining({
        data: {
          unmappedBoxFileAliases: [],
          unmappedMetaFileNames: [],
        },
      }),
    );
    expect(uploadBoxService.submitFileMapping).toHaveBeenCalledWith('box-1', {
      box_version: 4,
      study_id: TEST_STUDY.id,
      mapping: {
        'meta-1': 'file-1',
        'meta-2': 'file-2',
        'meta-3': 'file-3',
      },
    });
    expect(uploadBoxService.archiveUploadBox).toHaveBeenCalledWith('box-1', 5);
    expect(mockMappingStateService.clearSnapshot).toHaveBeenCalledWith('box-1');
    expect(mockNotificationService.showSuccess).toHaveBeenCalledWith(
      'File mapping submitted and upload box archived successfully.',
    );
    expect(archivedSpy).toHaveBeenCalled();
  });

  it('should show an error and skip archival when submitting the mapping fails', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [['meta-1', 'file-1']],
    });
    uploadBoxService.submitFileMapping.mockReturnValue(
      throwError(() => new Error('mapping failed')),
    );
    mockDialog.open.mockReturnValue({ afterClosed: () => of(true) });
    mockDialog.open.mockClear();

    component.onConfirmAndArchive();

    expect(uploadBoxService.archiveUploadBox).not.toHaveBeenCalled();
    expect(mockNotificationService.showError).toHaveBeenCalledWith(
      'Failed to submit the file mapping.',
    );
  });

  it('should say why the backend rejected a conflicting mapping', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [],
    });
    uploadBoxService.submitFileMapping.mockReturnValue(
      throwError(() => ({
        status: 409,
        error: { data: { error_type: 'accession_conflict' } },
      })),
    );
    mockDialog.open.mockReturnValue({ afterClosed: () => of(true) });

    component.onConfirmAndArchive();

    expect(mockNotificationService.showError).toHaveBeenCalledWith(
      expect.stringContaining('belong to a different study'),
    );
  });

  it('should show a specific error when archival fails after a successful mapping submission', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [['meta-1', 'file-1']],
    });
    uploadBoxService.submitFileMapping.mockReturnValue(of(undefined));
    uploadBoxService.archiveUploadBox.mockReturnValue(
      throwError(() => new Error('archival failed')),
    );
    mockDialog.open.mockReturnValue({ afterClosed: () => of(true) });
    mockDialog.open.mockClear();

    component.onConfirmAndArchive();

    expect(mockNotificationService.showError).toHaveBeenCalledWith(
      'Mapping was submitted but archival failed.',
    );
  });

  it('should name the unsettled files when archival is rejected by a conflict', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [['meta-1', 'file-1']],
    });
    uploadBoxService.submitFileMapping.mockReturnValue(of(undefined));
    const conflict = Object.assign(new Error('Conflict'), {
      status: 409,
      error: {
        exception_id: 'incompleteOrFailed',
        data: { incomplete_uploads: [], need_attention: ['file-2'] },
      },
    });
    uploadBoxService.archiveUploadBox.mockReturnValue(throwError(() => conflict));
    mockDialog.open.mockReturnValue({ afterClosed: () => of(true) });
    mockDialog.open.mockClear();

    component.onConfirmAndArchive();

    expect(mockNotificationService.showError).toHaveBeenCalledWith(
      'Mapping was submitted but archival failed because 1 file failed re-encryption.',
    );
  });

  it('should keep files that failed re-encryption in the box files', () => {
    uploadBoxService.setBoxFileUploads([
      ...TEST_BOX_FILES,
      {
        ...TEST_BOX_FILES[0],
        id: 'file-4',
        alias: 'retry.fastq.gz',
        state: 'failed_interrogation',
      },
    ]);

    expect(component.boxFiles().map((file) => file.id)).toContain('file-4');
  });

  it('should block archival while files are unsettled', async () => {
    await createComponent({
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [],
    });
    expect(component.archiveBlockedReason()).toBeNull();
    expect(component.canConfirmAndArchive()).toBe(true);

    uploadBoxService.setBoxFileUploads([
      ...TEST_BOX_FILES,
      {
        ...TEST_BOX_FILES[0],
        id: 'file-4',
        alias: 'uploading.fastq.gz',
        state: 'inbox',
      },
      {
        ...TEST_BOX_FILES[1],
        id: 'file-5',
        alias: 'retry.fastq.gz',
        state: 'failed_interrogation',
      },
    ]);

    expect(component.canConfirmAndArchive()).toBe(false);
    expect(component.archiveBlockedReason()).toBe(
      'This box cannot be archived yet because there is still 1 incomplete file upload' +
        ' and 1 file that failed re-encryption.',
    );
  });

  describe('when the data has changed since the tool was opened before', () => {
    const SNAPSHOT: MappingSnapshot = {
      studyId: TEST_STUDY.id,
      mappedField: 'alias',
      manualMappings: [['meta-3', 'file-3']],
    };
    let studyService: MockStudyService;

    beforeEach(() => {
      studyService = TestBed.inject(StudyService) as unknown as MockStudyService;
      studyService.loadFileIds.mockClear();
    });

    it('should start over when the study is not offered any more', async () => {
      studyService.studies.isLoading.set(true);
      studyService.studyList.set([]);
      await createComponent(SNAPSHOT);
      expect(component.selectedStudyId()).toBe(TEST_STUDY.id);

      studyService.studies.isLoading.set(false);
      await fixture.whenStable();

      expect(component.selectedStudyId()).toBeUndefined();
      expect(component.manualMappings()).toEqual(new Map());
      expect(mockNotificationService.showWarning).toHaveBeenCalledOnce();
      expect(screen.queryByRole('heading', { name: 'File Mapping' })).toBeNull();
    });

    it('should not ask for a study when the box only needs to be archived', async () => {
      studyService.studyList.set([]);
      uploadBoxService.setBoxFileUploads(
        TEST_BOX_FILES.map((file) => ({ ...file, accession: `meta-of-${file.id}` })),
      );
      await createComponent(SNAPSHOT);

      expect(mockNotificationService.showWarning).not.toHaveBeenCalled();
    });

    it('should keep the selection and show an error when the studies cannot be loaded', async () => {
      studyService.studies.error.set(new Error('studies failed'));
      await createComponent(SNAPSHOT);

      expect(screen.getByText(/error loading the studies/)).toBeVisible();
      expect(component.selectedStudyId()).toBe(TEST_STUDY.id);
      expect(component.canConfirmAndArchive()).toBe(false);
    });

    it('should show an error when the files of the study cannot be loaded', async () => {
      studyService.loadFileIds.mockReturnValue(
        throwError(() => new Error('file IDs failed')),
      );
      await createComponent(SNAPSHOT);

      expect(screen.getByText(/error loading the files/)).toBeVisible();
      expect(component.canConfirmAndArchive()).toBe(false);
    });

    it('should show an error when the files of the box cannot be loaded', async () => {
      uploadBoxService.allBoxFileUploads.error.set(new Error('files failed'));
      uploadBoxService.setBoxFileUploads([]);
      await createComponent(SNAPSHOT);

      expect(screen.getByText(/error loading the files/)).toBeVisible();
      expect(component.canConfirmAndArchive()).toBe(false);
    });

    it('should ignore manual mappings of files that cannot be mapped any more', async () => {
      studyService.loadFileIds.mockReturnValue(
        of({ ...TEST_FILE_IDS, 'meta-3': 'file-of-other-box' }),
      );
      await createComponent({
        ...SNAPSHOT,
        manualMappings: [
          ['meta-2', 'deleted-file'],
          ['meta-3', 'file-3'],
        ],
      });

      expect(component.effectiveMappings()).toEqual(
        new Map([
          ['meta-1', 'file-1'],
          ['meta-2', 'file-2'],
        ]),
      );
      expect(component.unusedBoxFileIds()).toEqual(new Set(['file-3']));
      expect(component.manualMappingCount()).toBe(0);
    });

    it('should fetch the files only once when the studies are loaded again', async () => {
      await createComponent(SNAPSHOT);
      studyService.studyList.set([{ ...TEST_STUDY }]);
      await fixture.whenStable();

      expect(studyService.loadFileIds).toHaveBeenCalledOnce();
    });

    it('should not allow submitting before all files are loaded', async () => {
      const fileIds = new Subject<FileIdMap>();
      studyService.loadFileIds.mockReturnValue(fileIds);
      await createComponent(SNAPSHOT);
      expect(component.canConfirmAndArchive()).toBe(false);

      fileIds.next(TEST_FILE_IDS);
      fileIds.complete();
      expect(component.canConfirmAndArchive()).toBe(true);

      uploadBoxService.allBoxFileUploads.isLoading.set(true);
      expect(component.canConfirmAndArchive()).toBe(false);
    });
  });

  describe('when a mapping was submitted before, but the box was not archived', () => {
    const MAPPED_FILES = TEST_BOX_FILES.map((file, index) => ({
      ...file,
      accession: `meta-${index + 1}`,
    }));

    it('should only offer to archive the box when all its files are mapped', async () => {
      uploadBoxService.setBoxFileUploads([
        ...MAPPED_FILES,
        { ...TEST_BOX_FILES[0], id: 'file-4', state: 'cancelled' },
      ]);
      await fixture.whenStable();
      const archivedSpy = vitest.fn();
      component.archived.subscribe(archivedSpy);
      uploadBoxService.archiveUploadBox.mockReturnValue(of(undefined));
      mockDialog.open.mockReturnValue({ afterClosed: () => of(true) });

      expect(screen.queryByRole('heading', { name: 'Study' })).toBeNull();
      await userEvent.click(screen.getByRole('button', { name: 'Archive upload box' }));

      expect(uploadBoxService.submitFileMapping).not.toHaveBeenCalled();
      expect(uploadBoxService.archiveUploadBox).toHaveBeenCalledWith('box-1', 4);
      expect(mockMappingStateService.clearSnapshot).toHaveBeenCalledWith('box-1');
      expect(mockNotificationService.showSuccess).toHaveBeenCalledWith(
        'Upload box archived successfully.',
      );
      expect(archivedSpy).toHaveBeenCalled();
    });

    it('should not archive the box when the dialog is cancelled', async () => {
      uploadBoxService.setBoxFileUploads(MAPPED_FILES);
      await fixture.whenStable();
      mockDialog.open.mockReturnValue({ afterClosed: () => of(false) });

      await userEvent.click(screen.getByRole('button', { name: 'Archive upload box' }));

      expect(uploadBoxService.archiveUploadBox).not.toHaveBeenCalled();
    });

    it('should show an error and allow another try when archiving fails', async () => {
      uploadBoxService.setBoxFileUploads(MAPPED_FILES);
      await fixture.whenStable();
      uploadBoxService.archiveUploadBox.mockReturnValue(
        throwError(() => new Error('archival failed')),
      );
      mockDialog.open.mockReturnValue({ afterClosed: () => of(true) });

      const button = screen.getByRole('button', { name: 'Archive upload box' });
      await userEvent.click(button);
      await fixture.whenStable();

      expect(mockNotificationService.showError).toHaveBeenCalledWith(
        'Archival failed.',
      );
      expect(button).toBeEnabled();
    });

    it('should not allow archiving while a mapped file is re-encrypted', async () => {
      uploadBoxService.setBoxFileUploads([
        { ...MAPPED_FILES[0], state: 'inbox' },
        ...MAPPED_FILES.slice(1),
      ]);
      await fixture.whenStable();

      const button = screen.getByRole('button', { name: 'Archive upload box' });
      expect(button).toBeDisabled();
      expect(button).toHaveAccessibleDescription(/cannot be archived yet/);
    });

    it('should submit the existing mappings along with those of new files', async () => {
      uploadBoxService.setBoxFileUploads([MAPPED_FILES[0], ...TEST_BOX_FILES.slice(1)]);
      const studyService = TestBed.inject(StudyService) as unknown as MockStudyService;
      studyService.loadFileIds.mockReturnValue(
        of({ ...TEST_FILE_IDS, 'meta-1': 'file-1' }),
      );
      await createComponent({
        studyId: TEST_STUDY.id,
        mappedField: 'alias',
        manualMappings: [],
      });
      uploadBoxService.submitFileMapping.mockReturnValue(of(undefined));
      uploadBoxService.archiveUploadBox.mockReturnValue(of(undefined));
      mockDialog.open.mockReturnValue({ afterClosed: () => of(true) });

      expect(component.boxFiles().map((file) => file.id)).toEqual(['file-2', 'file-3']);
      component.onConfirmAndArchive();

      expect(uploadBoxService.submitFileMapping).toHaveBeenCalledWith(
        'box-1',
        expect.objectContaining({
          mapping: { 'meta-1': 'file-1', 'meta-2': 'file-2', 'meta-3': 'file-3' },
        }),
      );
    });

    it('should not allow submitting when files are mapped to a different study', async () => {
      uploadBoxService.setBoxFileUploads([
        { ...TEST_BOX_FILES[0], accession: 'meta-of-other-study' },
        ...TEST_BOX_FILES.slice(1),
      ]);
      await createComponent({
        studyId: TEST_STUDY.id,
        mappedField: 'alias',
        manualMappings: [],
      });

      const button = screen.getByRole('button', {
        name: 'Confirm mapping and archive',
      });
      expect(button).toBeDisabled();
      expect(button).toHaveAccessibleDescription(/mapped to a different study/);
    });

    it('should accept mapped files that only the metadata assigns to the study', async () => {
      uploadBoxService.setBoxFileUploads([MAPPED_FILES[0], ...TEST_BOX_FILES.slice(1)]);
      const studyService = TestBed.inject(StudyService) as unknown as MockStudyService;
      studyService.loadFileIds.mockReturnValue(of({ 'meta-2': null, 'meta-3': null }));
      await createComponent({
        studyId: TEST_STUDY.id,
        mappedField: 'alias',
        manualMappings: [],
      });

      expect(component.mappedToOtherStudy()).toBe(false);
      expect(component.canConfirmAndArchive()).toBe(true);
    });

    it('should say that new files cannot be mapped when the study has no unmapped files', async () => {
      uploadBoxService.setBoxFileUploads([MAPPED_FILES[0], ...TEST_BOX_FILES.slice(1)]);
      const studyService = TestBed.inject(StudyService) as unknown as MockStudyService;
      studyService.studyList.set([]);
      await createComponent({
        studyId: TEST_STUDY.id,
        mappedField: 'alias',
        manualMappings: [],
      });

      expect(mockNotificationService.showWarning).toHaveBeenCalledExactlyOnceWith(
        expect.stringContaining('the new files cannot be mapped'),
      );
    });
  });

  it('should reset manual mappings and notify when reset is requested', () => {
    component.manualMappings.set(new Map([['meta-3', 'file-3']]));

    component.onReset();

    expect(component.manualMappings()).toEqual(new Map());
    expect(mockNotificationService.showInfo).toHaveBeenCalledWith(
      'Manual mappings have been reset.',
    );
  });

  describe('with a committed mapped field', () => {
    beforeEach(async () => {
      await createComponent({
        studyId: TEST_STUDY.id,
        mappedField: 'alias',
        manualMappings: [],
      });
    });

    /**
     * Get the button that opens the inline editor of a row
     * @param alias - the alias of the metadata file in the row
     * @returns the button, or null if the row is not shown
     */
    function editButton(alias: string) {
      return screen.queryByRole('button', {
        name: `Click to change mapping for ${alias}`,
      });
    }

    it('should filter the rows by the typed text and clear the filter', async () => {
      const filter = screen.getByRole('textbox', {
        name: 'Filter by part of filename or extension',
      });
      await userEvent.type(filter, 'other');
      await fixture.whenStable();

      expect(editButton('other.fastq.gz')).toBeVisible();
      expect(editButton('dup.fastq.gz')).toBeNull();

      await userEvent.click(screen.getByRole('button', { name: 'Clear filter' }));
      await fixture.whenStable();

      expect(filter).toHaveValue('');
      expect(editButton('dup.fastq.gz')).toBeVisible();
    });

    it('should map a row to the box file typed in the inline editor', async () => {
      await userEvent.click(editButton('dup.fastq.gz')!);
      await fixture.whenStable();

      const input = screen.getByRole('combobox', {
        name: 'Map upload box file for dup.fastq.gz',
      });
      expect(input).toHaveValue('DUP.fastq.gz');

      await userEvent.clear(input);
      await userEvent.type(input, 'DUP.fastq.gz{Enter}');
      await fixture.whenStable();

      expect(component.manualMappings()).toEqual(new Map([['meta-3', 'file-3']]));
      expect(component.editingMetaAccession()).toBeNull();
    });
  });
});
