/**
 * This component shows a list of pending access requests
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { DatePipe } from '@angular/common';
import { Component, inject } from '@angular/core';
import { RouterLink } from '@angular/router';
import { AccessRequestService } from '@app/access-requests/services/access-request';
import { AccessRequestFormAnswers } from '../access-request-form-answers/access-request-form-answers';
import { FRIENDLY_DATE_FORMAT } from '@app/shared/utils/date-formats';
import { Stencil } from '../../../shared/ui/stencil/stencil/stencil';

/**
 * This component is used on the accounts page and shows a list of pending access requests the user has
 */
@Component({
  selector: 'app-pending-access-requests-list',
  imports: [AccessRequestFormAnswers, RouterLink, Stencil, DatePipe],
  templateUrl: './pending-access-requests-list.html',
})
export class PendingAccessRequestsList {
  readonly friendlyDateFormat = FRIENDLY_DATE_FORMAT;
  #ars = inject(AccessRequestService);

  pendingRequests = this.#ars.pendingUserAccessRequests;
  isLoading = this.#ars.userAccessRequests.isLoading;
  hasError = this.#ars.userAccessRequests.error;

  /**
   * Fetch the access requests again on request, since data access committees
   * process them while the account page is open.
   */
  refresh(): void {
    this.#ars.reloadUserAccessRequests();
  }
}
