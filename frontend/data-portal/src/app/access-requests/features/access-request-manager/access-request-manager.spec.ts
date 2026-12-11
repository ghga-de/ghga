/**
 * Test the Access Request Manager component.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { ComponentFixture, TestBed } from '@angular/core/testing';

import { AccessRequestService } from '@app/access-requests/services/access-request';
import { AccessRequestManager } from './access-request-manager';

import { provideNativeDateAdapter } from '@angular/material/core';
import { ActivatedRoute } from '@angular/router';
import { MockAccessRequestService } from '@app/access-requests/services/access-request.mock-service';
import { UserService } from '@app/auth/services/user';
import { ConfigService } from '@app/shared/services/config';
import { screen } from '@testing-library/angular';
import { fakeActivatedRoute } from '../../../../mocks/route';

/**
 * Mock the config service as needed by the access request manager component
 */

const MockConfigService = {
  helpdesk_url: 'https://helpdesk.test',
};

/**
 * Mock the user service, whose users the list compares contact emails with
 */
const MockUserService = {
  reloadUsers: () => undefined,
  users: { value: () => [], isLoading: () => false, error: () => undefined },
};

describe('AccessRequestManager', () => {
  let component: AccessRequestManager;
  let fixture: ComponentFixture<AccessRequestManager>;
  let accessRequestService: AccessRequestService;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [AccessRequestManager],
      providers: [
        { provide: AccessRequestService, useClass: MockAccessRequestService },
        { provide: ConfigService, useValue: MockConfigService },
        { provide: UserService, useValue: MockUserService },
        { provide: ActivatedRoute, useValue: fakeActivatedRoute },
        provideNativeDateAdapter(),
      ],
    }).compileComponents();

    fixture = TestBed.createComponent(AccessRequestManager);
    accessRequestService = TestBed.inject(AccessRequestService);
    accessRequestService.reloadAllAccessRequests = vitest.fn();
    component = fixture.componentInstance;
    await fixture.whenStable();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('should show the proper heading', () => {
    const heading = screen.getByRole('heading', { level: 1 });
    expect(heading).toHaveTextContent('Access Request Management');
  });

  it('should fetch all the access requests again upon initialization', () => {
    expect(accessRequestService.reloadAllAccessRequests).toHaveBeenCalled();
  });

  it('should fetch all the access requests again when the refresh button is used', () => {
    screen.getByRole('button', { name: 'Refresh the access requests' }).click();
    expect(accessRequestService.reloadAllAccessRequests).toHaveBeenCalledTimes(2);
  });
});
