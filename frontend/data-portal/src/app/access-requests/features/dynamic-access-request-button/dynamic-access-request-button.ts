/**
 * A smart button that either shows a button to create an access request or states that one already exists with it's state.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { Component, computed, inject, input } from '@angular/core';
import { MatButtonModule } from '@angular/material/button';
import { MatDialog } from '@angular/material/dialog';
import { MatIconModule } from '@angular/material/icon';
import { Router } from '@angular/router';
import {
  AccessGrant,
  AccessRequest,
  AccessRequestStatus,
} from '@app/access-requests/models/access-requests';
import { AccessRequestService } from '@app/access-requests/services/access-request';
import { AuthService } from '@app/auth/services/auth';
import { Notifier } from '@app/shared/services/notification';
// eslint-disable-next-line boundaries/dependencies
import { DownloadWorkPackageDialog } from '@app/work-packages/features/download-work-package-dialog/download-work-package-dialog';

/**
 * This component wraps some logic about access requests by only offering to create one if none exists so far.
 */
@Component({
  selector: 'app-dynamic-access-request-button',
  imports: [MatIconModule, MatButtonModule],
  templateUrl: './dynamic-access-request-button.html',
})
export class DynamicAccessRequestButton {
  protected readonly AccessRequestStatus = AccessRequestStatus;
  datasetID = input.required<string>();
  #accessRequestService = inject(AccessRequestService);
  #auth = inject(AuthService);
  #notification = inject(Notifier);
  #dialog = inject(MatDialog);
  #router = inject(Router);
  #pendingAccessRequests = computed(() =>
    this.#accessRequestService
      .pendingUserAccessRequests()
      .some((ar: AccessRequest) => ar.dataset_id == this.datasetID()),
  );
  #activeGrant = computed<AccessGrant | undefined>(
    () =>
      this.#accessRequestService
        .activeUserAccessGrants()
        .filter((grant: AccessGrant) => {
          const hasSameId = grant.dataset_id == this.datasetID();
          const isValid = (grant.daysRemaining ?? -1) > 0;
          return hasSameId && isValid;
        })
        .sort(
          (a, b) =>
            (b.daysRemaining ?? 0) - (a.daysRemaining ?? 0) || a.id.localeCompare(b.id),
        )[0],
  );
  status = computed<AccessRequestStatus>(() => {
    if (this.#activeGrant()) return AccessRequestStatus.allowed;
    if (this.#pendingAccessRequests()) return AccessRequestStatus.pending;
    return AccessRequestStatus.denied;
  });

  showDownloadTokenDialog = () => {
    const grant = this.#activeGrant();
    if (!grant) return;
    this.#dialog.open(DownloadWorkPackageDialog, {
      data: grant,
      width: '64rem',
      maxWidth: '96vw',
    });
  };

  requestAccess = () => {
    if (!this.#auth.isAuthenticated()) {
      this.#notification.showError('You must be logged in to perform this action');
      return;
    }
    this.#router.navigate(['/dataset', this.datasetID(), 'request-access']);
  };
}
