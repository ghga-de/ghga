/**
 * Read-only view of the answers to an access request form
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { DatePipe as CommonDatePipe } from '@angular/common';
import { Component, computed, input } from '@angular/core';
import { AccessRequestForm } from '@app/access-requests/models/access-requests';
import { formAnswerSections } from '@app/access-requests/utils/form-answers';
import { DatePipe } from '@app/shared/pipes/date-pipe';
import { ExternalLink } from '@app/shared/ui/external-link/external-link';
import {
  DEFAULT_DATE_OUTPUT_FORMAT,
  DEFAULT_TIME_ZONE,
} from '@app/shared/utils/date-formats';

/**
 * Shows the answers to an access request form section by section, as the data
 * steward sees them on the request and the requester in the list of their requests.
 */
@Component({
  selector: 'app-access-request-form-answers',
  imports: [DatePipe, ExternalLink],
  providers: [CommonDatePipe],
  templateUrl: './access-request-form-answers.html',
  host: { class: 'grid grid-cols-1 gap-x-8 gap-y-4 lg:grid-cols-2' },
})
export class AccessRequestFormAnswers {
  /** The answers to the form */
  form = input.required<AccessRequestForm>();

  /** The note to the DAC, if it is to be shown with the answers */
  noteToDac = input<string>();

  protected sections = computed(() =>
    formAnswerSections(this.form(), this.noteToDac()),
  );

  protected readonly dateFormat = DEFAULT_DATE_OUTPUT_FORMAT;
  protected readonly timeZone = DEFAULT_TIME_ZONE;
}
