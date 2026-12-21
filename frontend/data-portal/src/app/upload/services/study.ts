/**
 * Service handling studies served by the research service (rs).
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpClient, httpResource } from '@angular/common/http';
import { inject, Service, signal } from '@angular/core';
import { ConfigService } from '@app/shared/services/config';
import {
  CacheBucket,
  HttpCacheManager,
  volatileCacheContext,
} from '@app/shared/utils/http-cache';
import { Observable } from 'rxjs';
import { FileIdMap, Study } from '../models/study';

/**
 * Service for loading studies and their file mapping status from the
 * research service (rs).
 *
 * This service is used by the upload box file mapping tool to determine which
 * studies still have unmapped files and which of a study's files are unmapped.
 * File display metadata (names, aliases, formats) is obtained separately from
 * metldata, since rs does not carry filenames.
 */
@Service()
export class StudyService {
  #config = inject(ConfigService);
  #http = inject(HttpClient);
  #httpCache = inject(HttpCacheManager);
  #rsUrl = this.#config.rsUrl;
  #studiesUrl = `${this.#rsUrl}/studies`;

  // A submitted file mapping changes both the studies that still have unmapped
  // files and the file IDs of the mapped study.
  #mappingStatusBucket = new CacheBucket();
  #mappingStatusContext = volatileCacheContext(this.#mappingStatusBucket);

  #loadStudies = signal<boolean>(false);

  /**
   * Resource for loading the studies that still have unmapped files.
   * Only triggered once `loadStudies()` has been called.
   */
  studies = httpResource<Study[]>(
    () =>
      this.#loadStudies()
        ? {
            url: `${this.#studiesUrl}?with_unmapped_files=true`,
            context: this.#mappingStatusContext,
          }
        : undefined,
    { defaultValue: [] },
  );

  /**
   * Trigger loading of the studies that still have unmapped files.
   */
  loadStudies(): void {
    this.#loadStudies.set(true);
  }

  /**
   * Fetch the studies that still have unmapped files again, bypassing the HTTP
   * cache, and make sure that the file IDs of a study are fetched again as well.
   * Both change when a file mapping is submitted, so opening the mapping tool for
   * another box must not show what was fetched earlier in the session.
   */
  reloadStudies(): void {
    this.#httpCache.delete(this.#mappingStatusBucket);
    if (this.#loadStudies()) {
      this.studies.reload();
    } else {
      this.loadStudies();
    }
  }

  /**
   * Load the file mapping status for a single study.
   *
   * The mapping tool uses this to show only the files that still need mapping:
   * a `null` value marks a file as unmapped, while a non-null value marks a file
   * that is already mapped and cannot be re-mapped (the backend only supports
   * adding new mappings, not changing existing ones).
   * @param studyId - the study ID (equal to the GHGA study accession)
   * @returns An observable emitting a map from file accession to internal file
   *   ID, where a `null` value marks a file that is still unmapped
   */
  loadFileIds(studyId: string): Observable<FileIdMap> {
    return this.#http.get<FileIdMap>(
      `${this.#studiesUrl}/${encodeURIComponent(studyId)}/file-ids`,
      { context: this.#mappingStatusContext },
    );
  }
}
