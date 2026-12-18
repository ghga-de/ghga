/**
 * The entry of the code that verifies a contact email
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { DatePipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  afterNextRender,
  Component,
  computed,
  DestroyRef,
  effect,
  inject,
  Injector,
  input,
  linkedSignal,
  output,
  signal,
  untracked,
  WritableSignal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { form, FormField } from '@angular/forms/signals';
import { MatButtonModule } from '@angular/material/button';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { MatProgressSpinner } from '@angular/material/progress-spinner';
import { ContactEmail } from '@app/access-requests/models/access-requests';
import { ContactEmailService } from '@app/access-requests/services/contact-email';
import { normalizeEmail } from '@app/access-requests/utils/contact-email';
import { isSessionEnded } from '@app/auth/services/session-ended';
import { NormalizeInput } from '@app/shared/ui/normalize-input/normalize-input';
import { FRIENDLY_DATE_FORMAT } from '@app/shared/utils/date-formats';
import {
  toVerificationCode,
  VERIFICATION_CODE_LENGTH,
} from '@app/shared/utils/verification-code';
import { Observable } from 'rxjs';

/** The message for an address that the access request service does not accept */
const NOT_ACCEPTED = 'This address was not accepted. Please check it.';

/** The messages for the error statuses of sending a code */
const SEND_ERRORS: Record<number, string> = {
  409: 'This address needs no code: it is your LS Login email or has already been verified.',
  422: NOT_ACCEPTED,
  429: 'You have requested too many codes in the last 24 hours. Please try again tomorrow, or use your LS Login email.',
};

/** The messages for the error statuses of verifying a code */
const VERIFY_ERRORS: Record<number, string> = {
  403: 'This code is not correct. Please check it and try again.',
  410: 'This code is no longer valid. Please request a new code.',
  422: NOT_ACCEPTED,
  429: 'Too many wrong codes have been entered, so this code is no longer valid. Please request a new code.',
};

/** The message for a failed verification without a known reason */
const VERIFY_FAILED = 'The address could not be verified. Please try again later.';

/** The error statuses after which the same code can never succeed */
const CODE_REFUSED = new Set([403, 410, 429]);

/** The error statuses after which the code sent can never succeed, so a new one is needed */
const CODE_VOIDED = new Set([410, 429]);

/**
 * How many seconds must pass before another code can be requested. A new code
 * voids the one that may still be on its way, and each counts against the few
 * codes allowed per day.
 */
const RESEND_WAIT_SECONDS = 60;

/**
 * Get the message for a failed request to the access request service
 * @param err - the error of the request
 * @param messages - the messages for the expected error statuses
 * @param fallback - the message for any other error
 * @returns the message to show
 */
function errorMessage(
  err: unknown,
  messages: Record<number, string>,
  fallback: string,
): string {
  return (err instanceof HttpErrorResponse && messages[err.status]) || fallback;
}

/**
 * Sends a code to a contact email that is neither the LS Login email nor verified,
 * and verifies the address with the code that the user enters.
 * A new address starts over, but an address that a code was sent to before
 * offers the field for that code again, so that no other code is needed.
 */
@Component({
  selector: 'app-contact-email-code',
  imports: [
    DatePipe,
    FormField,
    MatButtonModule,
    MatFormFieldModule,
    MatInputModule,
    MatProgressSpinner,
    NormalizeInput,
  ],
  templateUrl: './contact-email-code.html',
  host: { class: 'block' },
})
export class ContactEmailCode {
  #contactEmails = inject(ContactEmailService);
  #injector = inject(Injector);
  #destroyRef = inject(DestroyRef);

  /** The address to verify, as entered */
  email = input.required<string>();

  /** When an earlier verification of the address expired, if it did */
  expiredOn = input<string>();

  /** Whether the user has verified other addresses that have not expired */
  verifiedOthers = input(false);

  /** The address has been verified with the code */
  verified = output<ContactEmail>();

  protected readonly friendlyDateFormat = FRIENDLY_DATE_FORMAT;
  protected readonly toVerificationCode = toVerificationCode;

  /** Whether a code has been sent to the address */
  protected codeSent = signal(false);

  /** The request to the access request service that is under way, if any */
  protected busy = signal<'send' | 'verify' | undefined>(undefined);

  /** What the last action achieved */
  protected info = signal('');

  /** Why the code could not be sent */
  protected sendError = signal('');

  /**
   * The model of the code field, which keeps only the letters and digits of
   * a code, upper-cased, and at most as many as a code has
   */
  #model = linkedSignal<{ code: string }>(() => ({ code: '' }), {
    set: (model, rawSet) => rawSet({ code: toVerificationCode(model.code) }),
  });
  protected codeForm = form(this.#model);

  /** Why the code was not accepted, until it is changed */
  protected verifyError = linkedSignal<string, string>({
    source: () => this.#model().code,
    computation: () => '',
  });

  /** A code that the access request service refused, which is not sent again */
  #refusedCode = signal('');

  /**
   * Whether a code sent to the address has been checked at least once, after
   * which a corrected code is checked only on request
   */
  #verifyTried = signal(false);

  /** Whether the code can be verified: it is complete, and has not been refused */
  protected canVerify = computed(() => {
    const code = this.#model().code;
    return (
      code.length === VERIFICATION_CODE_LENGTH &&
      code !== this.#refusedCode() &&
      !this.busy()
    );
  });

  /** When another code can be requested, in milliseconds since the epoch */
  #resendAt = signal(0);

  /** The current time, updated every second while a new code must wait */
  #now = signal(0);

  /** The timer that updates the current time */
  #ticker?: ReturnType<typeof setInterval>;

  /** How many seconds must pass before another code can be requested */
  protected resendWait = computed(() =>
    Math.max(0, Math.ceil((this.#resendAt() - this.#now()) / 1000)),
  );

  /** The time left before another code can be requested, as minutes and seconds */
  protected resendWaitText = computed(() => {
    const seconds = this.resendWait();
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  });

  /** Counts the requests, so that only the answer to the latest one is used */
  #requestCount = 0;

  constructor() {
    this.#destroyRef.onDestroy(() => clearInterval(this.#ticker));
  }

  /**
   * Start over when the address changes, offering the field for a code sent to
   * the new address before, with the wait that began when it was sent
   */
  #reset = effect(() => {
    const email = this.email();
    untracked(() => {
      const sentAt = this.#contactEmails.codeSentAt(email);
      this.#requestCount++;
      this.codeSent.set(sentAt !== undefined);
      this.busy.set(undefined);
      this.info.set(
        sentAt === undefined ? '' : `We have sent a code to ${email.trim()}.`,
      );
      this.sendError.set('');
      this.#refusedCode.set('');
      this.#verifyTried.set(false);
      this.#model.set({ code: '' });
      this.#endResendWait();
      if (sentAt !== undefined) this.#startResendWait(sentAt);
    });
  });

  /**
   * Verify the first complete code at once, as the IVA and 2FA dialogs do.
   * Each attempt counts against the few wrong codes allowed, so the user
   * verifies a corrected code, or the same code after an error, on request.
   */
  #autoVerify = effect(() => {
    if (this.canVerify() && !this.#verifyTried()) {
      untracked(() => this.verify());
    }
  });

  /**
   * Show why an action failed, emptying the message first, so that the same
   * message is announced again
   * @param error - the signal holding the message
   * @param message - the message to show
   */
  #showError(error: WritableSignal<string>, message: string): void {
    error.set('');
    afterNextRender(() => error.set(message), { injector: this.#injector });
  }

  /**
   * Let another code be requested only after a while. The time left is computed
   * from the clock, since browsers slow down the timers of background tabs.
   * @param sentAt - when the last code was sent, in milliseconds since the epoch
   */
  #startResendWait(sentAt = Date.now()): void {
    clearInterval(this.#ticker);
    this.#now.set(Date.now());
    this.#resendAt.set(sentAt + RESEND_WAIT_SECONDS * 1000);
    if (!this.resendWait()) {
      this.#endResendWait();
      return;
    }
    this.#ticker = setInterval(() => {
      this.#now.set(Date.now());
      if (!this.resendWait()) this.#endResendWait();
    }, 1000);
  }

  /** Let another code be requested at once */
  #endResendWait(): void {
    clearInterval(this.#ticker);
    this.#ticker = undefined;
    this.#resendAt.set(0);
  }

  /**
   * Send a request to the access request service, as the only one under way.
   * The answer is dropped if the address changes or the code entry is removed
   * before it arrives, or if another request has been sent since.
   * @param action - what the request does
   * @param request - the request
   * @param handlers - what to do with the answer
   * @param handlers.next - what to do with a success
   * @param handlers.error - what to do with a failure
   */
  #request<T>(
    action: 'send' | 'verify',
    request: Observable<T>,
    handlers: { next: (value: T) => void; error: (err: unknown) => void },
  ): void {
    const count = ++this.#requestCount;
    const latest = () => count === this.#requestCount;
    this.busy.set(action);
    this.info.set('');
    this.sendError.set('');
    this.verifyError.set('');
    request.pipe(takeUntilDestroyed(this.#destroyRef)).subscribe({
      next: (value) => {
        if (!latest()) return;
        this.busy.set(undefined);
        handlers.next(value);
      },
      error: (err) => {
        if (!latest()) return;
        this.busy.set(undefined);
        // the session-ended interceptor has already told the user why
        if (!isSessionEnded(err)) handlers.error(err);
      },
    });
  }

  /**
   * Ask for a code to be sent to the address, replacing any code sent before
   */
  protected send(): void {
    if (this.busy() || this.resendWait()) return;
    const email = this.email();
    this.#request('send', this.#contactEmails.sendCode(email), {
      next: () => {
        this.#model.set({ code: '' });
        this.#refusedCode.set('');
        this.#verifyTried.set(false);
        const resent = this.codeSent();
        this.info.set(
          `We have sent ${resent ? 'a new' : 'a'} code to ${email.trim()}.`,
        );
        this.#startResendWait();
        this.codeSent.set(true);
        if (!resent) {
          afterNextRender(() => this.codeForm.code().focusBoundControl(), {
            injector: this.#injector,
          });
        }
      },
      error: (err) => {
        this.#showError(
          this.sendError,
          errorMessage(
            err,
            SEND_ERRORS,
            'The code could not be sent. Please try again later.',
          ),
        );
        // the address may have been verified elsewhere since the page was loaded
        if (err instanceof HttpErrorResponse && err.status === 409) {
          this.#contactEmails.load();
        }
      },
    });
  }

  /**
   * Verify the address with the code, if it is complete
   * @param event - the Enter key in the code field, which must not send the request form
   */
  protected verify(event?: Event): void {
    event?.preventDefault();
    if (!this.canVerify()) return;
    const email = this.email();
    const code = this.#model().code;
    this.#verifyTried.set(true);
    // on success, the address becomes verified and the form removes this component
    this.#request('verify', this.#contactEmails.verify(email, code), {
      next: (verified) => {
        // the service returns the address in lower case, with the domain in Unicode
        if (normalizeEmail(verified.email) === normalizeEmail(email)) {
          this.verified.emit(verified);
        } else {
          this.#showError(this.verifyError, VERIFY_FAILED);
        }
      },
      error: (err) => {
        if (err instanceof HttpErrorResponse && CODE_REFUSED.has(err.status)) {
          this.#refusedCode.set(code);
        }
        if (err instanceof HttpErrorResponse && CODE_VOIDED.has(err.status)) {
          this.#contactEmails.forgetCode(email);
          this.#endResendWait();
        }
        this.#showError(
          this.verifyError,
          errorMessage(err, VERIFY_ERRORS, VERIFY_FAILED),
        );
      },
    });
  }
}
