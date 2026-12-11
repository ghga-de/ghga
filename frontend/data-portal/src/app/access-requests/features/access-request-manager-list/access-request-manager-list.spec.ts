/**
 * Test the Access Request Manager List component.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';

import { AccessRequestManagerList } from './access-request-manager-list';

import { ActivatedRoute } from '@angular/router';
import {
  AccessGrantStatus,
  AccessRequestStatus,
} from '@app/access-requests/models/access-requests';
import { AccessRequestService } from '@app/access-requests/services/access-request';
import { accessRequests, users } from '@app/../mocks/data';
import { UserService } from '@app/auth/services/user';
import { fakeActivatedRoute } from '@app/../mocks/route';
import { ConfigService } from '@app/shared/services/config';
import { screen } from '@testing-library/angular';

/**
 * Mock the access request service as needed by the access request manager list component
 */
class MockAccessRequestService {
  allAccessRequests = {
    value: () => accessRequests,
    isLoading: () => false,
    error: () => undefined,
  };
  allAccessRequestsFiltered = () => this.allAccessRequests.value();
  filter = signal<{ status: AccessRequestStatus | undefined }>({
    status: AccessRequestStatus.pending,
  });
  allAccessRequestsFilter = this.filter;
  grantStates = new Map<string, AccessGrantStatus>();
  loadAllAccessGrants = () => undefined;
  grantStateFor = (userId: string, datasetId: string) =>
    this.grantStates.get(`${userId} ${datasetId}`);
}

/**
 * Mock the user service, whose users give the LS Login emails
 */
class MockUserService {
  reloadUsers = vitest.fn();
  usersError = signal<unknown>(undefined);
  users = {
    value: () => users,
    isLoading: () => false,
    error: this.usersError,
  };
}

/**
 * Mock the config service as needed by the access request manager list component
 */

const MockConfigService = {
  helpdeskTicketUrl: 'https://helpdesk.test/ticket/',
};

describe('AccessRequestManagerList', () => {
  let component: AccessRequestManagerList;
  let fixture: ComponentFixture<AccessRequestManagerList>;
  let service: MockAccessRequestService;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [AccessRequestManagerList],
      providers: [
        { provide: AccessRequestService, useClass: MockAccessRequestService },
        { provide: UserService, useClass: MockUserService },
        { provide: ConfigService, useValue: MockConfigService },
        { provide: ActivatedRoute, useValue: fakeActivatedRoute },
      ],
    }).compileComponents();

    fixture = TestBed.createComponent(AccessRequestManagerList);
    component = fixture.componentInstance;
    service = TestBed.inject(
      AccessRequestService,
    ) as unknown as MockAccessRequestService;
    await fixture.whenStable();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('should show access request dataset IDs', () => {
    const compiled = fixture.nativeElement as HTMLElement;
    const text = compiled.textContent;
    expect(text).toContain('GHGAD12345678901234');
  });

  it('should not show the access column when filtered to pending only', () => {
    expect(component.columns()).not.toContain('grant');
  });

  it('should show the aggregated access state when not filtered to pending only', async () => {
    const ar = accessRequests[0];
    service.grantStates.set(
      `${ar.user_id} ${ar.dataset_id}`,
      AccessGrantStatus.expired,
    );
    service.filter.set({ status: AccessRequestStatus.allowed });
    await fixture.whenStable();
    expect(component.columns()).toContain('grant');
    const text = (fixture.nativeElement as HTMLElement).textContent;
    expect(text).toContain('Access');
    expect(text).toContain('Requested Validity');
    expect(text).toContain('Resolution');
    expect(text).toContain('expired');
  });

  it('should relabel an upcoming grant as "upcoming" in the access column', async () => {
    const ar = accessRequests[0];
    service.grantStates.set(
      `${ar.user_id} ${ar.dataset_id}`,
      AccessGrantStatus.waiting,
    );
    service.filter.set({ status: AccessRequestStatus.allowed });
    await fixture.whenStable();
    const text = (fixture.nativeElement as HTMLElement).textContent;
    expect(text).toContain('upcoming');
    expect(text).not.toContain('waiting');
  });

  it('should link each ticket ID to its own ticket', () => {
    const withTicket = accessRequests.filter((ar) => ar.ticket_id);
    expect(withTicket).toHaveLength(5);
    for (const ar of withTicket) {
      const link = screen.getByRole('link', { name: ar.ticket_id! });
      expect(link).toHaveAttribute(
        'href',
        `https://helpdesk.test/ticket/${ar.ticket_id}`,
      );
    }
  });

  it('should show no ticket link for a request without a ticket', () => {
    const cells = [
      ...(fixture.nativeElement as HTMLElement).querySelectorAll(
        'td.mat-column-ticket',
      ),
    ];
    expect(cells).toHaveLength(accessRequests.length);
    const withoutTicket = cells.filter((cell) => !cell.textContent?.trim());
    expect(withoutTicket).toHaveLength(3);
    for (const cell of withoutTicket) {
      expect(cell.querySelector('a')).toBeNull();
    }
  });

  describe('the state of the contact email', () => {
    /**
     * Get the requester cells of the table, in the order of the requests
     * @returns the text of each cell
     */
    function requesterCells(): string[] {
      const cells = (fixture.nativeElement as HTMLElement).querySelectorAll(
        'td.mat-column-requester',
      );
      return [...cells].map((cell) => cell.textContent ?? '');
    }

    it('fetches all users again to compare with their LS Login emails', () => {
      const userService = TestBed.inject(UserService) as unknown as MockUserService;
      expect(userService.reloadUsers).toHaveBeenCalled();
    });

    it('shows the date, the LS Login email or that it is not verified', () => {
      const cells = requesterCells();
      // the requester's LS Login email
      expect(accessRequests[0].email).toBe(users[0].email);
      expect(cells[0]).toContain('LS Login email');
      // verified with a code
      expect(cells[1]).toContain('verified on 2023-05-11');
      // neither, as in requests made before contact emails were verified
      expect(cells[2]).toContain('not verified');
    });

    it('shows only the date if the users could not be loaded', async () => {
      const userService = TestBed.inject(UserService) as unknown as MockUserService;
      userService.usersError.set(new Error('users not loaded'));
      await fixture.whenStable();
      const cells = requesterCells();
      expect(cells[0]).not.toContain('LS Login email');
      expect(cells[0]).not.toContain('verified');
      expect(cells[1]).toContain('verified on 2023-05-11');
    });
  });
});
