/**
 * Service for the contact emails that the user verifies with a code
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpClient, HttpErrorResponse, httpResource } from '@angular/common/http';
import { inject, Service, signal } from '@angular/core';
import { ConfigService } from '@app/shared/services/config';
import { volatileCacheContext } from '@app/shared/utils/http-cache';
import { CacheBucket, HttpCacheManager } from '@ngneat/cashew';
import { catchError, Observable, of, tap, throwError } from 'rxjs';
import { ContactEmail } from '../models/access-requests';
import { normalizeEmail } from '../utils/contact-email';

/**
 * Loads the verified contact emails of the current user, sends codes to new
 * addresses and verifies them with the code that the user enters.
 */
@Service()
export class ContactEmailService {
  #http = inject(HttpClient);
  #httpCache = inject(HttpCacheManager);
  #config = inject(ConfigService);

  #url = `${this.#config.arsUrl}/contact-emails`;

  #bucket = new CacheBucket();
  #context = volatileCacheContext(this.#bucket);

  #load = signal(false);

  /**
   * When a code was last sent to an address, by normalized address, in
   * milliseconds since the epoch, so that the user who goes back to an address
   * can enter the code already sent instead of using up another
   */
  #codesSent = new Map<string, number>();

  /**
   * The verified contact emails of the user, the most recently verified first,
   * including those whose verification has expired
   */
  contactEmails = httpResource<ContactEmail[]>(
    () => (this.#load() ? { url: this.#url, context: this.#context } : undefined),
    { defaultValue: [] },
  );

  /**
   * Fetch the verified contact emails, bypassing the HTTP cache, since an
   * address may have been verified or may have expired since the last visit
   */
  load(): void {
    this.#httpCache.delete(this.#bucket);
    if (this.#load()) {
      this.contactEmails.reload();
    } else {
      this.#load.set(true);
    }
  }

  /**
   * Ask the access request service to send a verification code to an address.
   * The observable completes when the code has been accepted for sending, not
   * when it has been delivered.
   * @param email - the address to verify
   * @returns an observable that completes when the code has been accepted
   */
  sendCode(email: string): Observable<void> {
    return this.#http
      .post<void>(`${this.#url}/codes`, { email: email.trim() })
      .pipe(tap(() => this.#codesSent.set(normalizeEmail(email), Date.now())));
  }

  /**
   * Tell when the latest code was sent to an address in this session, if one
   * was sent and is not known to be void
   * @param email - the address as entered
   * @returns the time it was sent, in milliseconds since the epoch, or undefined
   */
  codeSentAt(email: string): number | undefined {
    return this.#codesSent.get(normalizeEmail(email));
  }

  /**
   * Forget the code sent to an address, since it can no longer succeed
   * @param email - the address as entered
   */
  forgetCode(email: string): void {
    this.#codesSent.delete(normalizeEmail(email));
  }

  /**
   * Verify an address with the code sent to it, and add it to the verified ones
   * @param email - the address the code was sent to
   * @param code - the code as entered, in any letter case
   * @returns an observable that emits the verified address
   */
  verify(email: string, code: string): Observable<ContactEmail> {
    return this.#http
      .post<ContactEmail>(this.#url, { email: email.trim(), code: code.trim() })
      .pipe(
        tap((verified) => {
          this.forgetCode(email);
          this.#addLocally(verified);
        }),
      );
  }

  /**
   * Remove a verified address, with a code pending for it, and drop it from the list.
   * A 404 counts as removed: the address is gone, whether removed elsewhere
   * meanwhile or purged after its verification expired.
   * @param id - the ID of the verified address
   * @returns an observable that completes when the address has been removed
   */
  remove(id: string): Observable<void> {
    return this.#http.delete<void>(`${this.#url}/${encodeURIComponent(id)}`).pipe(
      catchError((err: unknown) =>
        err instanceof HttpErrorResponse && err.status === 404
          ? of(undefined)
          : throwError(() => err),
      ),
      tap(() => this.#removeLocally(id)),
    );
  }

  /**
   * Drop an address from the list
   * @param id - the ID of the removed address
   */
  #removeLocally(id: string): void {
    if (this.contactEmails.error()) return;
    this.contactEmails.value.update((entries) =>
      entries.filter((entry) => entry.id !== id),
    );
  }

  /**
   * Put a verified address first in the list, replacing an older record of it
   * @param verified - the address as the access request service returned it
   */
  #addLocally(verified: ContactEmail): void {
    // after a failed load, the list holds at least the address just verified
    const current = this.contactEmails.error() ? [] : this.contactEmails.value();
    const email = normalizeEmail(verified.email);
    const others = current.filter((entry) => normalizeEmail(entry.email) !== email);
    this.contactEmails.value.set([verified, ...others]);
  }
}
