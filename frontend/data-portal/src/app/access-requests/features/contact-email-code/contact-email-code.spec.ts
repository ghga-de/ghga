/**
 * Test the entry of the code that verifies a contact email
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { HttpErrorResponse } from '@angular/common/http';
import { ContactEmailService } from '@app/access-requests/services/contact-email';
import {
  createEvent,
  fireEvent,
  render,
  RenderResult,
  screen,
} from '@testing-library/angular';
import userEvent, { UserEvent } from '@testing-library/user-event';
import { Observable, of, Subject, throwError } from 'rxjs';
import { ContactEmailCode } from './contact-email-code';

const EMAIL = 'john@uni-example.de';
const HINT =
  'No email within a few minutes? Request a new code. Only the latest code is valid.';
const VERIFIED = {
  id: 'a1b2c3d4-0000-5000-8000-000000000001',
  email: EMAIL,
  verified_at: 'now',
  valid_until: 'later',
};

const contactEmails = {
  sendCode: vitest.fn<(email: string) => Observable<void>>(),
  verify: vitest.fn<(email: string, code: string) => Observable<unknown>>(),
  load: vitest.fn(),
  codeSentAt: vitest.fn<(email: string) => number | undefined>(),
  forgetCode: vitest.fn<(email: string) => void>(),
};

/**
 * Make the error of a request that failed with a status
 * @param status - the HTTP status
 * @param detail - the detail that the backend gives
 * @returns an observable that fails with the error
 */
function failWith(status: number, detail?: string) {
  return throwError(
    () => new HttpErrorResponse({ status, error: detail ? { detail } : null }),
  );
}

describe('ContactEmailCode', () => {
  let user: UserEvent;
  let rendered: RenderResult<ContactEmailCode>;

  /**
   * Render the code entry
   * @param expiredOn - when the earlier verification of the address expired
   */
  async function setup(expiredOn?: string) {
    user = userEvent.setup();
    contactEmails.sendCode.mockReset().mockReturnValue(of(undefined));
    contactEmails.verify.mockReset().mockReturnValue(of(VERIFIED));
    contactEmails.load.mockReset();
    contactEmails.codeSentAt.mockReset();
    contactEmails.forgetCode.mockReset();
    rendered = await render(ContactEmailCode, {
      inputs: { email: EMAIL, expiredOn },
      providers: [{ provide: ContactEmailService, useValue: contactEmails }],
    });
  }

  /**
   * Send a code and wait for the code field
   * @returns the code field
   */
  async function sendCode() {
    await user.click(screen.getByRole('button', { name: 'Send a code' }));
    return screen.findByRole('textbox', { name: 'Code from the email' });
  }

  /**
   * Tell whether a button is disabled; the send button stays focusable then
   * @param button - the button
   * @returns whether it is disabled
   */
  function isDisabled(button: HTMLElement): boolean {
    return (
      button.hasAttribute('disabled') || button.getAttribute('aria-disabled') === 'true'
    );
  }

  /**
   * Let time pass on a fake clock, as set up by `useFakeClock`
   * @param ms - how many milliseconds pass
   */
  async function wait(ms: number) {
    vitest.advanceTimersByTime(ms);
    await rendered.fixture.whenStable();
  }

  /** Use a fake clock and timer for the wait before a new code */
  function useFakeClock() {
    vitest.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
  }

  afterEach(() => {
    vitest.useRealTimers();
  });

  /**
   * Get the button that verifies the code
   * @returns the button
   */
  function verifyButton() {
    return screen.getByRole('button', { name: 'Verify' });
  }

  it('offers to send a code before it asks for one', async () => {
    await setup();
    expect(screen.getByRole('group')).toHaveTextContent(
      'Please confirm that this address is yours.',
    );
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.queryByText(HINT)).toBeNull();
    expect(screen.queryByText(/expired/)).toBeNull();
  });

  it('has a short name and is described by its introduction', async () => {
    await setup();
    const group = screen.getByRole('group', { name: 'Verify the contact email' });
    expect(group).toHaveAccessibleDescription(/confirm that this address is yours/);
  });

  it('offers the LS Login email instead', async () => {
    await setup();
    expect(screen.getByRole('group')).toHaveTextContent(
      'Or use your LS Login email, which needs no code.',
    );
  });

  it('offers the verified addresses too, if there are any', async () => {
    await setup();
    rendered.fixture.componentRef.setInput('verifiedOthers', true);
    await rendered.fixture.whenStable();
    expect(screen.getByRole('group')).toHaveTextContent(
      'Or pick your LS Login email or one of your verified addresses from the field, which need no code.',
    );
  });

  it('says when the earlier verification of the address expired', async () => {
    await setup('2026-11-06T10:00:00Z');
    expect(
      screen.getByText('The verification of this address expired on 6 November 2026.'),
    ).toBeVisible();
  });

  it('sends a code and moves the focus to the code field', async () => {
    await setup();
    const field = await sendCode();
    expect(contactEmails.sendCode).toHaveBeenCalledWith(EMAIL);
    expect(screen.getByRole('status')).toHaveTextContent(
      `We have sent a code to ${EMAIL}.`,
    );
    expect(screen.getByText(HINT)).toBeVisible();
    await vitest.waitFor(() => expect(field).toHaveFocus());
  });

  it('keeps only the letters and digits of a code, upper-cased, up to six', async () => {
    await setup();
    const field = await sendCode();
    await user.type(field, 'ab-c 2');
    expect(field).toHaveValue('ABC2');
    await user.type(field, '3456789');
    expect(field).toHaveValue('ABC234');
  });

  it('can be verified only with a complete code', async () => {
    await setup();
    contactEmails.verify.mockReturnValue(new Subject());
    const field = await sendCode();
    expect(verifyButton()).toBeDisabled();
    await user.type(field, 'ABC23');
    expect(verifyButton()).toBeDisabled();
    expect(contactEmails.verify).not.toHaveBeenCalled();
  });

  it('verifies a complete code at once', async () => {
    await setup();
    const emitted = vitest.fn();
    rendered.fixture.componentInstance.verified.subscribe(emitted);
    const field = await sendCode();
    await user.type(field, 'abc234');
    expect(contactEmails.verify).toHaveBeenCalledExactlyOnceWith(EMAIL, 'ABC234');
    expect(emitted).toHaveBeenCalledWith(VERIFIED);
  });

  it('accepts the verified address in lower case', async () => {
    await setup();
    const emitted = vitest.fn();
    rendered.fixture.componentInstance.verified.subscribe(emitted);
    rendered.fixture.componentRef.setInput('email', 'John@Uni-Example.de ');
    await rendered.fixture.whenStable();
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(emitted).toHaveBeenCalledWith(VERIFIED);
  });

  it('accepts the verified address with its domain in Unicode', async () => {
    await setup();
    rendered.fixture.componentRef.setInput('email', 'Doe@xn--bcher-kva.de');
    await rendered.fixture.whenStable();
    const verified = { ...VERIFIED, email: 'doe@bücher.de' };
    contactEmails.verify.mockReturnValue(of(verified));
    const emitted = vitest.fn();
    rendered.fixture.componentInstance.verified.subscribe(emitted);
    await user.type(await sendCode(), 'ABC234');
    expect(emitted).toHaveBeenCalledWith(verified);
  });

  it('says so if another address than the one entered was verified', async () => {
    await setup();
    const emitted = vitest.fn();
    rendered.fixture.componentInstance.verified.subscribe(emitted);
    contactEmails.verify.mockReturnValue(of({ ...VERIFIED, email: 'other@uni.de' }));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The address could not be verified. Please try again later.',
    );
    expect(emitted).not.toHaveBeenCalled();
  });

  it('verifies a pasted code with blanks around it', async () => {
    await setup();
    const field = await sendCode();
    await user.click(field);
    await user.paste('  abc234 ');
    expect(field).toHaveValue('ABC234');
    expect(contactEmails.verify).toHaveBeenCalledExactlyOnceWith(EMAIL, 'ABC234');
  });

  it('keeps the Enter key from sending the form around it', async () => {
    await setup();
    const field = await sendCode();
    await user.type(field, 'ABC23');
    // the default of Enter in a text field would send the request form
    const enter = createEvent.keyDown(field, { key: 'Enter' });
    fireEvent(field, enter);
    expect(enter.defaultPrevented).toBe(true);
    expect(contactEmails.verify).not.toHaveBeenCalled();
  });

  it('verifies the code again with the Enter key after an error', async () => {
    await setup();
    contactEmails.verify.mockReturnValueOnce(failWith(500));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    await user.type(field, '{Enter}');
    expect(contactEmails.verify).toHaveBeenCalledTimes(2);
  });

  it('shows that the code is being sent', async () => {
    await setup();
    const answer = new Subject<void>();
    contactEmails.sendCode.mockReturnValue(answer);
    const button = screen.getByRole('button', { name: 'Send a code' });
    await user.click(button);
    expect(isDisabled(button)).toBe(true);
    expect(button).toHaveFocus();
    answer.next();
    answer.complete();
    expect(
      await screen.findByRole('button', { name: /^Request a new code/ }),
    ).toBeVisible();
  });

  it('lets a new code be requested only after a minute', async () => {
    useFakeClock();
    await setup();
    await sendCode();
    const button = screen.getByRole('button', { name: 'Request a new code (1:00)' });
    expect(isDisabled(button)).toBe(true);
    await user.click(button);
    expect(contactEmails.sendCode).toHaveBeenCalledTimes(1);
    await wait(30_000);
    expect(button).toHaveAccessibleName('Request a new code (0:30)');
    await wait(30_000);
    expect(button).toHaveAccessibleName('Request a new code');
    expect(isDisabled(button)).toBe(false);
    await user.click(button);
    expect(contactEmails.sendCode).toHaveBeenCalledTimes(2);
    expect(button).toHaveAccessibleName('Request a new code (1:00)');
  });

  it('requests a new code and clears the code entered', async () => {
    useFakeClock();
    await setup();
    const field = await sendCode();
    await user.type(field, 'ABC');
    await wait(60_000);
    await user.click(screen.getByRole('button', { name: 'Request a new code' }));
    expect(contactEmails.sendCode).toHaveBeenCalledTimes(2);
    expect(field).toHaveValue('');
    expect(screen.getByRole('status')).toHaveTextContent(
      `We have sent a new code to ${EMAIL}.`,
    );
  });

  it.each([410, 429])(
    'lets a new code be requested at once when the code is void with status %i',
    async (status) => {
      useFakeClock();
      await setup();
      contactEmails.verify.mockReturnValue(failWith(status));
      const field = await sendCode();
      await user.type(field, 'ABC234');
      expect(await screen.findByRole('alert')).toBeVisible();
      const button = screen.getByRole('button', { name: 'Request a new code' });
      expect(isDisabled(button)).toBe(false);
    },
  );

  it('keeps the wait for a new code when the code is wrong', async () => {
    useFakeClock();
    await setup();
    contactEmails.verify.mockReturnValue(failWith(403));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    const button = screen.getByRole('button', { name: /^Request a new code \(/ });
    expect(isDisabled(button)).toBe(true);
  });

  it('stops the timer when the code entry is removed', async () => {
    useFakeClock();
    await setup();
    await sendCode();
    expect(vitest.getTimerCount()).toBe(1);
    rendered.fixture.destroy();
    expect(vitest.getTimerCount()).toBe(0);
  });

  it.each([
    [
      409,
      'This address needs no code: it is your LS Login email or has already been verified.',
    ],
    [422, 'This address was not accepted. Please check it.'],
    [429, 'You have requested too many codes in the last 24 hours.'],
    [500, 'The code could not be sent. Please try again later.'],
  ])('says why a code could not be sent with status %i', async (status, message) => {
    await setup();
    contactEmails.sendCode.mockReturnValue(failWith(status));
    await user.click(screen.getByRole('button', { name: 'Send a code' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(isDisabled(screen.getByRole('button', { name: 'Send a code' }))).toBe(false);
  });

  it('loads the verified addresses again when the address needs no code', async () => {
    await setup();
    contactEmails.sendCode.mockReturnValue(failWith(409));
    await user.click(screen.getByRole('button', { name: 'Send a code' }));
    expect(contactEmails.load).toHaveBeenCalled();
  });

  it('does not load the verified addresses after other errors', async () => {
    await setup();
    contactEmails.sendCode.mockReturnValue(failWith(429));
    await user.click(screen.getByRole('button', { name: 'Send a code' }));
    expect(contactEmails.load).not.toHaveBeenCalled();
  });

  it('leaves it to the session handling to say that the session has ended', async () => {
    await setup();
    contactEmails.sendCode.mockReturnValue(failWith(401, 'Session has ended'));
    await user.click(screen.getByRole('button', { name: 'Send a code' }));
    await rendered.fixture.whenStable();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it.each([
    [403, 'This code is not correct. Please check it and try again.'],
    [410, 'This code is no longer valid. Please request a new code.'],
    [422, 'This address was not accepted. Please check it.'],
    [
      429,
      'Too many wrong codes have been entered, so this code is no longer valid. Please request a new code.',
    ],
    [500, 'The address could not be verified. Please try again later.'],
  ])('says why the code was not accepted with status %i', async (status, message) => {
    await setup();
    contactEmails.verify.mockReturnValue(failWith(status));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
  });

  it('shows why the code was not accepted directly below the code field', async () => {
    await setup();
    contactEmails.verify.mockReturnValue(failWith(403));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    const alert = await screen.findByRole('alert');
    const hint = screen.getByText(HINT);
    const following = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(field.compareDocumentPosition(alert) & following).toBeTruthy();
    expect(alert.compareDocumentPosition(hint) & following).toBeTruthy();
  });

  it('does not verify a refused code again, until it is changed', async () => {
    await setup();
    contactEmails.verify.mockReturnValue(failWith(403));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(verifyButton()).toBeDisabled();
    await user.type(field, '{Backspace}');
    expect(screen.queryByRole('alert')).toBeNull();
    await user.type(field, '5');
    expect(verifyButton()).toBeEnabled();
    await user.click(verifyButton());
    expect(contactEmails.verify).toHaveBeenLastCalledWith(EMAIL, 'ABC235');
  });

  it('verifies a corrected code only on request, as the IVA dialog does', async () => {
    await setup();
    contactEmails.verify.mockReturnValueOnce(failWith(403));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    await user.clear(field);
    await user.type(field, 'ABC235');
    expect(contactEmails.verify).toHaveBeenCalledTimes(1);
    await user.type(field, '{Enter}');
    expect(contactEmails.verify).toHaveBeenCalledTimes(2);
    expect(contactEmails.verify).toHaveBeenLastCalledWith(EMAIL, 'ABC235');
  });

  it('verifies the first complete code at once again after a new code', async () => {
    await setup();
    contactEmails.verify.mockReturnValueOnce(failWith(410));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Request a new code' }));
    await user.type(field, 'XYZ789');
    expect(contactEmails.verify).toHaveBeenCalledTimes(2);
    expect(contactEmails.verify).toHaveBeenLastCalledWith(EMAIL, 'XYZ789');
  });

  it('lets a code be verified again after an error a retry may fix', async () => {
    await setup();
    contactEmails.verify.mockReturnValueOnce(failWith(500));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(contactEmails.verify).toHaveBeenCalledTimes(1);
    expect(verifyButton()).toBeEnabled();
    await user.click(verifyButton());
    expect(contactEmails.verify).toHaveBeenCalledTimes(2);
  });

  it('clears the error when a new code is requested', async () => {
    await setup();
    contactEmails.verify.mockReturnValue(failWith(410));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Request a new code' }));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(field).toHaveValue('');
  });

  it('marks the code field as invalid and links it to the error', async () => {
    await setup();
    const field = await sendCode();
    expect(field).not.toHaveAttribute('aria-invalid', 'true');
    contactEmails.verify.mockReturnValue(failWith(403));
    await user.type(field, 'ABC234');
    const alert = await screen.findByRole('alert');
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field).toHaveAccessibleDescription(new RegExp(alert.textContent!.trim()));
  });

  it('shows the spinner only on the button whose request is under way', async () => {
    await setup();
    contactEmails.verify.mockReturnValue(new Subject());
    const field = await sendCode();
    await user.type(field, 'ABC234');
    const resend = screen.getByRole('button', { name: /^Request a new code/ });
    expect(verifyButton().querySelector('mat-progress-spinner')).not.toBeNull();
    expect(resend.querySelector('mat-progress-spinner')).toBeNull();
    expect(isDisabled(resend)).toBe(true);
  });

  it('starts over when the address changes', async () => {
    await setup();
    contactEmails.verify.mockReturnValue(failWith(403));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    rendered.fixture.componentRef.setInput('email', 'john@other-uni.de');
    await rendered.fixture.whenStable();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByRole('status')).toHaveTextContent('');
    await sendCode();
    expect(contactEmails.sendCode).toHaveBeenLastCalledWith('john@other-uni.de');
  });

  it('offers the field for the code sent to an address before', async () => {
    useFakeClock();
    const sentAt = Date.now();
    await setup();
    await sendCode();
    await wait(20_000);
    contactEmails.codeSentAt.mockImplementation((email) =>
      email === EMAIL ? sentAt : undefined,
    );
    rendered.fixture.componentRef.setInput('email', 'john@other-uni.de');
    await rendered.fixture.whenStable();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(isDisabled(screen.getByRole('button', { name: 'Send a code' }))).toBe(false);
    rendered.fixture.componentRef.setInput('email', EMAIL);
    await rendered.fixture.whenStable();
    expect(screen.getByRole('textbox', { name: 'Code from the email' })).toHaveValue(
      '',
    );
    expect(screen.getByRole('status')).toHaveTextContent(
      `We have sent a code to ${EMAIL}.`,
    );
    // the wait for a new code goes on from when the code was sent
    const button = screen.getByRole('button', { name: 'Request a new code (0:40)' });
    expect(isDisabled(button)).toBe(true);
    await wait(40_000);
    expect(button).toHaveAccessibleName('Request a new code');
    expect(isDisabled(button)).toBe(false);
    expect(contactEmails.sendCode).toHaveBeenCalledTimes(1);
  });

  it('lets a new code be requested at once for an address sent to long ago', async () => {
    useFakeClock();
    contactEmails.codeSentAt.mockReturnValue(Date.now() - 120_000);
    user = userEvent.setup();
    rendered = await render(ContactEmailCode, {
      inputs: { email: EMAIL },
      providers: [{ provide: ContactEmailService, useValue: contactEmails }],
    });
    expect(screen.getByRole('textbox', { name: 'Code from the email' })).toBeVisible();
    const button = screen.getByRole('button', { name: 'Request a new code' });
    expect(isDisabled(button)).toBe(false);
    expect(vitest.getTimerCount()).toBe(0);
    contactEmails.codeSentAt.mockReset();
  });

  it('forgets the code sent when it is void', async () => {
    await setup();
    contactEmails.verify.mockReturnValue(failWith(410));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(contactEmails.forgetCode).toHaveBeenCalledWith(EMAIL);
  });

  it('keeps the code sent when it is wrong', async () => {
    await setup();
    contactEmails.verify.mockReturnValue(failWith(403));
    const field = await sendCode();
    await user.type(field, 'ABC234');
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(contactEmails.forgetCode).not.toHaveBeenCalled();
  });

  it('ignores the answer for an address that has been changed meanwhile', async () => {
    await setup();
    const answer = new Subject<void>();
    contactEmails.sendCode.mockReturnValue(answer);
    await user.click(screen.getByRole('button', { name: 'Send a code' }));
    rendered.fixture.componentRef.setInput('email', 'john@other-uni.de');
    await rendered.fixture.whenStable();
    answer.next();
    await rendered.fixture.whenStable();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.getByRole('status')).toHaveTextContent('');
  });

  it('drops a pending request when the code entry is removed', async () => {
    await setup();
    const answer = new Subject<void>();
    contactEmails.sendCode.mockReturnValue(answer);
    await user.click(screen.getByRole('button', { name: 'Send a code' }));
    expect(answer.observed).toBe(true);
    rendered.fixture.destroy();
    expect(answer.observed).toBe(false);
  });

  it('uses only the answer to the latest request for the same address', async () => {
    await setup();
    const first = new Subject<void>();
    const second = new Subject<void>();
    contactEmails.sendCode.mockReturnValueOnce(first).mockReturnValueOnce(second);
    await user.click(screen.getByRole('button', { name: 'Send a code' }));
    rendered.fixture.componentRef.setInput('email', 'john@other-uni.de');
    await rendered.fixture.whenStable();
    rendered.fixture.componentRef.setInput('email', EMAIL);
    await rendered.fixture.whenStable();
    const button = screen.getByRole('button', { name: 'Send a code' });
    await user.click(button);
    first.next();
    await rendered.fixture.whenStable();
    // the second request is still under way
    expect(isDisabled(button)).toBe(true);
    expect(screen.queryByRole('textbox')).toBeNull();
    second.next();
    expect(
      await screen.findByRole('textbox', { name: 'Code from the email' }),
    ).toBeVisible();
  });
});
