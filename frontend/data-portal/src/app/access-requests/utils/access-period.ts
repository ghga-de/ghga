/**
 * The length of a requested access period, as the access request service measures it
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { localDateToContractIsoUtc } from '@app/shared/utils/date-formats';

const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * Get a date some days after another date, at the end of that day
 * @param date - the date to start from
 * @param days - the number of days to add, which may be negative
 * @returns the new date at 23:59:59.999
 */
export function endOfDayAfter(date: Date, days: number): Date {
  const result = new Date(date);
  result.setHours(23, 59, 59, 999);
  result.setDate(result.getDate() + days);
  return result;
}

/**
 * Get the length of an access period in days as the access request service measures it:
 * from the start of the first day, or from now if that has passed, to the end of the
 * last day, both in the time zone of the service. Days with a change of the clocks
 * make the length differ from the number of calendar days by an hour.
 * @param start - the first day
 * @param end - the last day
 * @param now - the current time in milliseconds
 */
export function accessDays(start: Date, end: Date, now = Date.now()): number {
  const from = Math.max(Date.parse(localDateToContractIsoUtc(start)), now);
  return (Date.parse(localDateToContractIsoUtc(end, true)) - from) / DAY_MS;
}

/**
 * Get the earliest last day of an access that lasts at least the given number of days
 * @param start - the first day
 * @param minDays - the least number of days
 * @param now - the current time in milliseconds
 * @returns the last day at 23:59:59.999
 */
export function earliestEnd(start: Date, minDays: number, now = Date.now()): Date {
  let end = endOfDayAfter(start, minDays);
  while (accessDays(start, end, now) < minDays) end = endOfDayAfter(end, 1);
  return end;
}

/**
 * Get the latest last day of an access that lasts at most the given number of days
 * @param start - the first day
 * @param maxDays - the most number of days
 * @param now - the current time in milliseconds
 * @returns the last day at 23:59:59.999
 */
export function latestEnd(start: Date, maxDays: number, now = Date.now()): Date {
  let end = endOfDayAfter(start, maxDays - 1);
  while (accessDays(start, end, now) > maxDays) end = endOfDayAfter(end, -1);
  return end;
}
