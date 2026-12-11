/**
 * This component lists the verified contact emails of the user and removes them
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { DatePipe } from '@angular/common';
import {
  Component,
  computed,
  ElementRef,
  inject,
  OnInit,
  signal,
  viewChild,
} from '@angular/core';
import { MatButtonModule } from '@angular/material/button';
import { MatIconModule } from '@angular/material/icon';
import { ContactEmailService } from '@app/access-requests/services/contact-email';
import { ConfirmationService } from '@app/shared/services/confirmation';
import { Notifier } from '@app/shared/services/notification';
import { Stencil } from '@app/shared/ui/stencil/stencil/stencil';
import { FRIENDLY_DATE_FORMAT } from '@app/shared/utils/date-formats';
import { html } from '@app/shared/utils/html';
import { ContactEmail } from '../../models/access-requests';

/**
 * Used on the account page: lists the contact emails that the user has verified
 * in access requests, expired ones included, and removes them after confirmation.
 * Addresses are added only in the access request form.
 */
@Component({
  selector: 'app-contact-email-list',
  imports: [DatePipe, MatButtonModule, MatIconModule, Stencil],
  templateUrl: './contact-email-list.html',
})
export class ContactEmailList implements OnInit {
  protected readonly friendlyDateFormat = FRIENDLY_DATE_FORMAT;
  #contactEmails = inject(ContactEmailService);
  #confirm = inject(ConfirmationService);
  #notify = inject(Notifier);

  /** Takes the focus from a remove button that disappears with its address */
  private heading = viewChild.required<ElementRef<HTMLElement>>('heading');

  protected isLoading = this.#contactEmails.contactEmails.isLoading;
  protected hasError = this.#contactEmails.contactEmails.error;

  /** Whether an address is being removed */
  protected removing = signal(false);

  /** The verified addresses, each marked whether its verification has expired */
  protected entries = computed(() => {
    const now = Date.now();
    return this.#contactEmails.contactEmails
      .value()
      .map((entry) => ({ ...entry, expired: Date.parse(entry.valid_until) <= now }));
  });

  /** Fetch the addresses, since they may have changed in a request form meanwhile */
  ngOnInit(): void {
    this.#contactEmails.load();
  }

  /**
   * Remove the given address after the user has confirmed it
   * @param entry - the address to remove
   */
  protected removeWhenConfirmed(entry: ContactEmail): void {
    // the buttons stay interactive while one address is being removed
    if (this.removing()) return;
    this.#confirm.confirm({
      title: 'Remove contact email',
      message: html`<p>
          Remove <strong>${entry.email}</strong> from your verified contact emails?
        </p>
        <p>
          Requests you have already made with this address keep using it. To use it in a
          new request, you would need to verify it again.
        </p>`,
      cancelText: 'Cancel',
      confirmText: 'Remove',
      confirmClass: 'danger',
      callback: (confirmed) => {
        if (confirmed) this.#remove(entry);
      },
    });
  }

  /**
   * Remove the given address
   * @param entry - the address to remove
   */
  #remove(entry: ContactEmail): void {
    this.removing.set(true);
    this.#contactEmails.remove(entry.id).subscribe({
      next: () => {
        this.removing.set(false);
        this.heading().nativeElement.focus();
        this.#notify.showSuccess('The contact email has been removed.');
      },
      error: (err) => {
        console.debug(err);
        this.removing.set(false);
        this.#notify.showError('The contact email could not be removed.');
      },
    });
  }
}
