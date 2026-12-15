/**
 * Mock REST responses
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpResponse } from 'msw';
import {
  accessGrants,
  accessRequests,
  allIvas,
  contactEmails,
  allIvasOfDoe,
  allIvasOfMar,
  allIvasOfRoe,
  datasetInformation,
  datasets,
  getAccessGrants,
  getAccessRequests,
  getDatasetDetails,
  getDatasetSummary,
  metadataGlobalSummary,
  newContactEmail,
  savedUploadBoxPriority,
  searchResults,
  storageLabels,
  studyData,
  emptyUploadsCollection,
  uploadBox1Uploads,
  uploadBox2Uploads,
  uploadBox3Uploads,
  uploadBox4Uploads,
  uploadBox5Uploads,
  uploadBox6Uploads,
  uploadBoxes,
  uploadBoxFileStateCounts,
  uploadBoxPriority,
  pediatricLeukemiaDatasetDetails,
  pediatricLeukemiaFileIds,
  pediatricLeukemiaStudyData,
  rareNeuroDatasetDetails,
  rareNeuroFileIds,
  rareNeuroStudyData,
  rorOrganizations,
  studiesWithUnmappedFiles,
  uploadBoxTestDatasetDetails,
  uploadBoxTestDatasetSummary,
  uploadBoxTestFileIds,
  uploadBoxTestStudyData,
  uploadGrants,
  USE_REAL_ROR,
  users,
  workPackageResponse,
} from './data';

export type ResponseValue = undefined | number | string | object;

/**
 * MSW responses to be returned for various endpoints of our API.
 *
 * The property names must contain a method and a URL separated by a space
 * and the values can be undefined (do not mock this endpoint)
 * a number (use it as response status), an object (return it as JSON),
 * or a Response (return it as it is, e.g. for an error with a body).
 */

export const responses: { [endpoint: string]: ResponseValue } = {
  /**
   * Auth API including 2FA and IVAs
   */

  // User Data
  'GET /api/auth/users/doe@test.dev': users[0],
  'GET /api/auth/users/roe@test.dev': users[1],
  'GET /api/auth/users/mar@test.dev': users[2],
  'GET /api/auth/users/jekyll@test.dev': users[3],
  'GET /api/auth/users/hyde@test.dev': users[4],
  'GET /api/auth/users/fred.flintstone@test.dev': users[5],
  'GET /api/auth/users/wilma.flintstone@test.dev': users[6],
  'GET /api/auth/users/barney.rubble@test.dev': users[7],
  'GET /api/auth/users/bamm-bamm.flintstone@test.dev': users[8],

  'GET /api/auth/users': users,

  // User IVAs
  'GET /api/auth/users/doe@test.dev/ivas': allIvasOfDoe,
  'GET /api/auth/users/roe@test.dev/ivas': allIvasOfRoe,
  'GET /api/auth/users/mar@test.dev/ivas': allIvasOfMar,
  'GET /api/auth/users/jekyll@test.dev/ivas': [],
  'GET /api/auth/users/hyde@test.dev/ivas': [],
  'GET /api/auth/users/fred.flintstone@test.dev/ivas': [],
  'GET /api/auth/users/wilma.flintstone@test.dev/ivas': [],
  'GET /api/auth/users/barney.rubble@test.dev/ivas': [],

  // Delete access grant
  'DELETE /api/auth/users/*': 204,

  // New IVA
  'POST /api/auth/users/*/ivas': { id: crypto.randomUUID() },

  // Delete IVA
  'DELETE /api/auth/users/*/ivas/*': 204,

  // Request IVA verification
  'POST /api/auth/rpc/ivas/*/request-code': 204,

  // Create IVA verification code
  'POST /api/auth/rpc/ivas/*/create-code': {
    verification_code: 'ABC123',
  },

  // Request IVA verification
  'POST /api/auth/rpc/ivas/*/code-transmitted': 204,

  // Request IVA verification with correct code
  'POST /api/auth/rpc/ivas/*/validate-code?verification_code=ABC123': 204,

  // Simulate a 2FA verification too many attempts error
  'POST /api/auth/rpc/ivas/*/validate-code?verification_code=ZZZ999': 429,

  // Request IVA verification with invalid codes
  'POST /api/auth/rpc/ivas/*/validate-code': 403,

  // Get all IVAs
  'GET /api/auth/ivas': allIvas,

  // Invalidate an access request
  'POST /api/auth/rpc/ivas/*/unverify': 204,

  /**
   * Metldata API
   */

  'GET /api/metldata/stats': metadataGlobalSummary,

  // Get summary data from a single dataset
  'GET /api/metldata/artifacts/stats_public/classes/DatasetStats/resources/GHGAD12345678901234':
    getDatasetSummary('GHGAD12345678901234'),
  // Get summary data from a single dataset
  'GET /api/metldata/artifacts/stats_public/classes/DatasetStats/resources/GHGAD12345678901235':
    getDatasetSummary('GHGAD12345678901235'),
  // Get summary data from a single dataset
  'GET /api/metldata/artifacts/stats_public/classes/DatasetStats/resources/GHGAD12345678901236':
    getDatasetSummary('GHGAD12345678901236'),
  // Get summary data from a single dataset
  'GET /api/metldata/artifacts/stats_public/classes/DatasetStats/resources/GHGAD12345678901237':
    getDatasetSummary('GHGAD12345678901237'),
  // Get summary data from a single dataset
  'GET /api/metldata/artifacts/stats_public/classes/DatasetStats/resources/GHGAD12345678901238':
    getDatasetSummary('GHGAD12345678901238'),
  // Upload box mapping test dataset summary (points to the new test study)
  'GET /api/metldata/artifacts/stats_public/classes/DatasetStats/resources/GHGAD99999999999001':
    uploadBoxTestDatasetSummary,

  // Get dataset details (embedded)
  'GET /api/metldata/artifacts/embedded_public/classes/EmbeddedDataset/resources/GHGAD12345678901234':
    getDatasetDetails('GHGAD12345678901234'),
  'GET /api/metldata/artifacts/embedded_public/classes/EmbeddedDataset/resources/GHGAD12345678901235':
    getDatasetDetails('GHGAD12345678901235'),
  'GET /api/metldata/artifacts/embedded_public/classes/EmbeddedDataset/resources/GHGAD12345678901236':
    getDatasetDetails('GHGAD12345678901236'),
  'GET /api/metldata/artifacts/embedded_public/classes/EmbeddedDataset/resources/GHGAD12345678901237':
    getDatasetDetails('GHGAD12345678901237'),
  'GET /api/metldata/artifacts/embedded_public/classes/EmbeddedDataset/resources/GHGAD12345678901238':
    getDatasetDetails('GHGAD12345678901238'),
  // Upload box mapping test dataset details (files match box 2 aliases for testing)
  'GET /api/metldata/artifacts/embedded_public/classes/EmbeddedDataset/resources/GHGAD99999999999001':
    uploadBoxTestDatasetDetails,
  // Dataset details for additional studies shown in the mapping-tool selector
  'GET /api/metldata/artifacts/embedded_public/classes/EmbeddedDataset/resources/GHGAD00000000000002':
    pediatricLeukemiaDatasetDetails,
  'GET /api/metldata/artifacts/embedded_public/classes/EmbeddedDataset/resources/GHGAD00000000000003':
    rareNeuroDatasetDetails,

  // Get study details (embedded) — specific entries before the wildcard catch-all
  'GET /api/metldata/artifacts/embedded_public/classes/Study/resources/GHGAS99999999999001':
    uploadBoxTestStudyData,
  // Study resources for additional studies shown in the mapping-tool selector
  'GET /api/metldata/artifacts/embedded_public/classes/Study/resources/GHGAS00000000000002':
    pediatricLeukemiaStudyData,
  'GET /api/metldata/artifacts/embedded_public/classes/Study/resources/GHGAS00000000000003':
    rareNeuroStudyData,
  // Get study details (embedded)
  'GET /api/metldata/artifacts/embedded_public/classes/Study/resources/*': studyData,

  /**
   * MASS API
   */

  // Pinning the limit serves the fixture as a canned page: the handler would
  // otherwise paginate it and replace its total count with the number of items.
  'GET /api/mass/search?limit=10': searchResults,

  /**
   * DINS API
   */

  // Get summary data from all files in a dataset
  'GET /api/dins/dataset_information/*': datasetInformation,

  /**
   * WPS API
   */

  // Datasets requested by doe@test.dev user
  'GET /api/wps/users/doe@test.dev/datasets': datasets,

  // Work package token returned after creating a work package
  'POST /api/wps/work-packages': workPackageResponse,

  // Simulate creating a work package with a bad file ID
  'POST /api/wps/work-packages?file_ids=["error"]': 403,

  /**
   * ARS API
   */

  // Specific access request
  'GET /api/ars/access-requests/*': accessRequests[4],

  // Specific dataset and user access requests
  'GET /api/ars/access-requests?dataset_id=GHGAD12345678901234&*': getAccessRequests(
    'doe@test.dev',
    'GHGAD12345678901234',
  ),

  // Specific dataset and user access requests
  'GET /api/ars/access-requests?*': getAccessRequests('doe@test.dev'),

  // All access requests
  'GET /api/ars/access-requests': getAccessRequests(),

  // All access grants
  'GET /api/ars/access-grants': accessGrants,

  // Access grants of a specific user
  'GET /api/ars/access-grants?user_id=doe@test.dev': getAccessGrants('doe@test.dev'),

  // User Grants
  'GET /api/ars/access-grants/doe@test.dev': accessGrants,

  // Delete access grant
  'DELETE /api/ars/access-grants/*': 204,

  // Create an access request
  'POST /api/ars/access-requests': 204,

  // Patch an access request
  'PATCH /api/ars/access-requests/*': 204,
  'POST /api/ars/access-requests/*/verification-sms': {
    internal_note: 'Verification code sent.',
  },

  // Verified contact emails of the user
  'GET /api/ars/contact-emails': contactEmails,

  // Send a code to a contact email
  'POST /api/ars/contact-emails/codes': 204,

  // Verify a contact email with the correct code, as for IVAs
  'POST /api/ars/contact-emails?code=ABC123': newContactEmail,

  // Verify a contact email with too many wrong codes
  'POST /api/ars/contact-emails?code=ZZZ999': 429,

  // Verify a contact email with a wrong code
  'POST /api/ars/contact-emails': 403,

  // Remove a verified contact email
  'DELETE /api/ars/contact-emails/*': 204,

  /**
   * ROR API, which the browser queries directly
   */
  'GET https://api.ror.org/v2/organizations': USE_REAL_ROR
    ? undefined
    : rorOrganizations,

  /**
   * RTS API
   */
  // Download metadata for a study
  'GET /api/rts/studies/GHGAS12345678901234': 404,

  /**
   * RS Studies API
   */

  // Fetch studies that still have unmapped files (for the mapping tool)
  'GET /api/rs/studies?with_unmapped_files=true': studiesWithUnmappedFiles,

  // Fetch the file mapping status (accession -> file ID or null) for a study
  'GET /api/rs/studies/GHGAS99999999999001/file-ids': uploadBoxTestFileIds,
  'GET /api/rs/studies/GHGAS00000000000002/file-ids': pediatricLeukemiaFileIds,
  'GET /api/rs/studies/GHGAS00000000000003/file-ids': rareNeuroFileIds,

  /**
   * RS Upload Boxes API
   */

  // Create a new upload box
  'POST /api/rs/upload-boxes': crypto.randomUUID(),

  // Submit file mapping for box 2 (locked box used for mapping UI testing)
  'POST /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68002/file-ids': 204,

  // Refuse to submit or lock box 5 because of its running and its failed upload,
  // unless it is forced (keep before the wildcard route)
  'PATCH /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68005?state=locked':
    HttpResponse.json(
      {
        exception_id: 'incompleteOrFailed',
        description: 'The box has incomplete or failed uploads.',
        data: {
          incomplete_uploads: ['f2d36607a-b53f-49ed-bf3e-a5f2dbc68005'],
          need_attention: [],
          not_uploaded: ['f3d36607a-b53f-49ed-bf3e-a5f2dbc68005'],
        },
      },
      { status: 409 },
    ),
  'PATCH /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68005?state=locked&force=true': 204,
  'PATCH /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68005': 204,

  // Update (submit) an upload box
  'PATCH /api/rs/upload-boxes/*': 204,

  // Fetch all upload boxes
  'GET /api/rs/upload-boxes': uploadBoxes,

  // Fetch the file state counts of all upload boxes
  'GET /api/rs/upload-boxes/file-state-counts': uploadBoxFileStateCounts,

  // Fetch file uploads for a specific box. This endpoint is paginated and sorted
  // by the RS, so the fixtures are the complete file list of each box and the
  // handler derives the requested page and sort order from them (registering them
  // without skip or limit is what opts them into that). Any page and any sort
  // order therefore works without a fixture per request.
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68001/uploads':
    uploadBox1Uploads,
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68002/uploads':
    uploadBox2Uploads,
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68003/uploads':
    uploadBox3Uploads,
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68004/uploads':
    uploadBox4Uploads,
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68005/uploads':
    uploadBox5Uploads,
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68006/uploads':
    uploadBox6Uploads,
  'GET /api/rs/upload-boxes/*/uploads': emptyUploadsCollection,

  // Delete a single file upload from a box
  'DELETE /api/rs/upload-boxes/*/uploads/*': 204,

  // Requeue a single file upload whose re-encryption failed
  // (keep before the box-wide requeue route below, whose wildcard would match it)
  'POST /api/rs/rpc/upload-boxes/*/uploads/*/requeue': 204,

  // Requeue all file uploads of a box whose re-encryption failed. Only John's open
  // box and Jim's locked box hold such a file, so every other box has nothing to
  // requeue. (keep the specific boxes before the wildcard route)
  'POST /api/rs/rpc/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68001/requeue': {
    requeued: ['f5b36607a-b53f-49ed-bf3e-a5f2dbc68001'],
    skipped: [],
  },
  'POST /api/rs/rpc/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68006/requeue': {
    requeued: ['f2e36607a-b53f-49ed-bf3e-a5f2dbc68006'],
    skipped: [],
  },
  'POST /api/rs/rpc/upload-boxes/*/requeue': { requeued: [], skipped: [] },

  // Delete an entire upload box (keep after the nested uploads route above)
  'DELETE /api/rs/upload-boxes/*': 204,

  // Fetch a single upload box
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68001': uploadBoxes.boxes[0],
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68002': uploadBoxes.boxes[1],
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68003': uploadBoxes.boxes[2],
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68004': uploadBoxes.boxes[3],
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68005': uploadBoxes.boxes[4],
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68006': uploadBoxes.boxes[5],
  'GET /api/rs/upload-boxes/0a36607a-b53f-49ed-bf3e-a5f2dbc68007': uploadBoxes.boxes[6],

  // Unknown upload box (catch-all, must stay after nested routes above)
  'GET /api/rs/upload-boxes/*': 404,

  /**
   * RS Upload Box Priority API
   */

  // Fetch the priority order of the upload boxes
  'GET /api/rs/upload-box-priority': uploadBoxPriority,

  // Replace the priority order
  'PUT /api/rs/upload-box-priority': savedUploadBoxPriority,

  /**
   * RS Upload Grants API
   */

  // Create a new upload grant
  'POST /api/rs/upload-grants': {
    id: crypto.randomUUID(),
  },

  // Fetch upload grants for a specific box
  'GET /api/rs/upload-grants?*': uploadGrants,

  // Revoke an upload grant
  'DELETE /api/rs/upload-grants/*': 204,

  /**
   * WKVS API
   */
  // Get human-readable storage aliases
  'GET /.well-known/values/storage_labels': storageLabels,

  /**
   * Static assets
   */
  'GET /assets/*': undefined,
  'GET /*.css': undefined,
  'GET /*.js': undefined,
  'GET /*.woff2': undefined,
};
