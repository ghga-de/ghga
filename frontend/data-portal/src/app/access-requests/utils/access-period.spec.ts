/**
 * Test measuring access periods
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { accessDays, earliestEnd, latestEnd } from './access-period';

/** A time long before all dates in these tests */
const LONG_AGO = Date.UTC(2020, 0, 1);

describe('access period', () => {
  it('measures whole days in the time zone of the service', () => {
    const start = new Date(2027, 0, 10);
    const end = new Date(2027, 0, 16);
    expect(accessDays(start, end, LONG_AGO)).toBeCloseTo(7);
  });

  it('measures from now if the first day has begun', () => {
    const start = new Date(2027, 0, 10);
    const end = new Date(2027, 0, 16);
    // 12:00 in Berlin on the first day
    const now = Date.UTC(2027, 0, 10, 11);
    expect(accessDays(start, end, now)).toBeCloseTo(6.5);
  });

  it('ends the longest access a day earlier when the clocks go back', () => {
    // summer time in Berlin on 30 October 2027, winter time on 28 October 2029
    const start = new Date(2027, 9, 30);
    const end = latestEnd(start, 730, LONG_AGO);
    expect([end.getFullYear(), end.getMonth(), end.getDate()]).toEqual([2029, 9, 27]);
    expect(accessDays(start, end, LONG_AGO)).toBeLessThanOrEqual(730);
  });

  it('ends the longest access 729 days after the first day otherwise', () => {
    const start = new Date(2027, 0, 10);
    const end = latestEnd(start, 730, LONG_AGO);
    expect([end.getFullYear(), end.getMonth(), end.getDate()]).toEqual([2029, 0, 8]);
  });

  it('ends the shortest access a day later if it starts late on the first day', () => {
    const start = new Date(2027, 0, 10);
    expect(earliestEnd(start, 7, LONG_AGO).getDate()).toBe(17);
    // 23:00 in Berlin on the first day, when less than 7 days are left to the 17th
    const lateNow = Date.UTC(2027, 0, 10, 22);
    expect(earliestEnd(start, 7, lateNow).getDate()).toBe(17);
    // 01:00 in Berlin on the next day, which a user west of Berlin still calls the 10th
    const nextDay = Date.UTC(2027, 0, 11, 0);
    expect(earliestEnd(start, 7, nextDay).getDate()).toBe(18);
  });
});
