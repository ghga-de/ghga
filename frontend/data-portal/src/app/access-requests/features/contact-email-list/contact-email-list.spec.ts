/**
 * Tests for the list of verified contact emails on the account page
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { signal } from '@angular/core';
import { ContactEmail } from '@app/access-requests/models/access-requests';
import { ContactEmailService } from '@app/access-requests/services/contact-email';
import { ConfirmationService } from '@app/shared/services/confirmation';
import { Notifier } from '@app/shared/services/notification';
import { toMarkup } from '@app/shared/utils/html';
import { render, screen } from '@testing-library/angular';
import userEvent from '@testing-library/user-event';
import { Observable, of, Subject, throwError } from 'rxjs';
import { ContactEmailList } from './contact-email-list';

const VERIFIED: ContactEmail = {
  id: 'a1b2c3d4-0000-5000-8000-000000000001',
  email: 'john.doe@uni-example.de',
  verified_at: '2026-03-02T12:00:00Z',
  valid_until: '2099-03-02T12:00:00Z',
};

const EXPIRED: ContactEmail = {
  id: 'a1b2c3d4-0000-5000-8000-000000000002',
  email: 'john.doe@old-uni.de',
  verified_at: '2025-11-06T12:00:00Z',
  valid_until: '2026-11-06T12:00:00Z',
};

/**
 * Mock the contact email service as needed by the list
 */
class MockContactEmailService {
  contactEmails = {
    value: signal<ContactEmail[]>([VERIFIED, EXPIRED]),
    isLoading: signal(false),
    error: signal<Error | undefined>(undefined),
  };
  load = vitest.fn();
  /** Drops the address from the list, as the service does */
  remove = vitest.fn<(id: string) => Observable<void>>((id) => {
    this.contactEmails.value.update((entries) =>
      entries.filter((entry) => entry.id !== id),
    );
    return of(undefined);
  });
}

const mockConfirmationService = { confirm: vitest.fn() };
const mockNotifier = { showSuccess: vitest.fn(), showError: vitest.fn() };

describe('ContactEmailList', () => {
  let service: MockContactEmailService;

  /**
   * Render the list with the given addresses
   * @param emails - the verified addresses the service holds
   */
  async function setup(emails: ContactEmail[] = [VERIFIED, EXPIRED]): Promise<void> {
    mockConfirmationService.confirm.mockReset();
    mockNotifier.showSuccess.mockReset();
    mockNotifier.showError.mockReset();
    await render(ContactEmailList, {
      providers: [
        { provide: ContactEmailService, useClass: MockContactEmailService },
        { provide: ConfirmationService, useValue: mockConfirmationService },
        { provide: Notifier, useValue: mockNotifier },
      ],
      configureTestBed: (testBed) => {
        service = testBed.inject(
          ContactEmailService,
        ) as unknown as MockContactEmailService;
        service.contactEmails.value.set(emails);
      },
    });
  }

  /**
   * Click the remove button of an address and answer the confirmation dialog
   * @param email - the address to remove
   * @param confirmed - whether the user confirms the removal
   */
  async function clickRemove(email: string, confirmed: boolean): Promise<void> {
    await userEvent.click(screen.getByRole('button', { name: `Remove ${email}` }));
    expect(mockConfirmationService.confirm).toHaveBeenCalledTimes(1);
    mockConfirmationService.confirm.mock.calls[0][0].callback(confirmed);
  }

  it('fetches the addresses when shown', async () => {
    await setup();
    expect(service.load).toHaveBeenCalledTimes(1);
  });

  it('lists the addresses with their validity and a remove button each', async () => {
    await setup();
    const items = screen.getAllByRole('listitem');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent(VERIFIED.email);
    expect(items[0]).toHaveTextContent(/Verified until .*2099/);
    expect(items[1]).toHaveTextContent(EXPIRED.email);
    expect(items[1]).toHaveTextContent(/Verification expired on .*2026/);
    expect(
      screen.getByRole('list', { name: 'Additional verified contact emails' }),
    ).toBeVisible();
    for (const { email } of [VERIFIED, EXPIRED]) {
      expect(screen.getByRole('button', { name: `Remove ${email}` })).toBeEnabled();
    }
  });

  it('says so when there are no addresses', async () => {
    await setup([]);
    expect(screen.queryByRole('list')).toBeNull();
    expect(screen.getByText(/You have not verified any other address/)).toBeVisible();
  });

  it('shows a stencil while loading', async () => {
    await setup();
    service.contactEmails.isLoading.set(true);
    expect(await screen.findByLabelText('loading')).toBeInTheDocument();
    expect(screen.queryByRole('list')).toBeNull();
  });

  it('says so when the addresses could not be loaded', async () => {
    await setup();
    service.contactEmails.error.set(new Error('failed'));
    expect(
      await screen.findByText('Your verified contact emails could not be loaded.'),
    ).toBeVisible();
    expect(screen.queryByRole('list')).toBeNull();
  });

  it('asks before removing and tells that requests keep the address', async () => {
    await setup([{ ...VERIFIED, email: 'a&b@example.org' }]);
    await clickRemove('a&b@example.org', false);
    const { message, confirmText } = mockConfirmationService.confirm.mock.calls[0][0];
    expect(toMarkup(message)).toContain('<strong>a&amp;b@example.org</strong>');
    expect(toMarkup(message)).toContain('Requests you have already made');
    expect(confirmText).toBe('Remove');
    expect(service.remove).not.toHaveBeenCalled();
  });

  it('removes a confirmed address by its ID and moves the focus', async () => {
    await setup();
    await clickRemove(EXPIRED.email, true);
    expect(service.remove).toHaveBeenCalledExactlyOnceWith(EXPIRED.id);
    await vitest.waitFor(() =>
      expect(
        screen.queryByRole('button', { name: `Remove ${EXPIRED.email}` }),
      ).toBeNull(),
    );
    expect(mockNotifier.showSuccess).toHaveBeenCalledWith(
      'The contact email has been removed.',
    );
    expect(
      screen.getByRole('heading', { name: 'Additional verified contact emails' }),
    ).toHaveFocus();
  });

  it('lets all remove buttons wait while an address is being removed', async () => {
    await setup();
    const removal = new Subject<void>();
    service.remove.mockReturnValue(removal);
    await clickRemove(VERIFIED.email, true);
    const buttons = screen.getAllByRole('button', { name: /^Remove / });
    await vitest.waitFor(() => {
      for (const button of buttons) {
        // they stay focusable, so that the focus stays on the clicked one
        expect(button).toHaveAttribute('aria-disabled', 'true');
      }
    });
    expect(buttons[0]).toHaveFocus();
    await userEvent.click(buttons[1]);
    expect(mockConfirmationService.confirm).toHaveBeenCalledTimes(1);

    removal.next();
    removal.complete();
    await vitest.waitFor(() =>
      expect(buttons[1]).not.toHaveAttribute('aria-disabled', 'true'),
    );
  });

  it('says so when an address could not be removed, keeping the focus', async () => {
    await setup();
    service.remove.mockReturnValue(throwError(() => new Error('failed')));
    await clickRemove(VERIFIED.email, true);
    expect(mockNotifier.showError).toHaveBeenCalledWith(
      'The contact email could not be removed.',
    );
    expect(mockNotifier.showSuccess).not.toHaveBeenCalled();
    const button = screen.getByRole('button', { name: `Remove ${VERIFIED.email}` });
    await vitest.waitFor(() =>
      expect(button).not.toHaveAttribute('aria-disabled', 'true'),
    );
    expect(button).toHaveFocus();
  });
});
