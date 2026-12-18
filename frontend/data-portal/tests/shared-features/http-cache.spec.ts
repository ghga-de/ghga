/**
 * Playwright test for the HTTP cache in the assembled app.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { Page } from '@playwright/test';
import { clickAndWaitForUrl } from '../utils/navigation-helpers';
import { expect, test } from './fixtures';

/**
 * Record the paths of the GET requests that the app sends
 * @param page the page to watch
 * @param prefix the start of the paths to record
 * @returns the list that the rest of each path is added to
 */
function recordRequests(page: Page, prefix: string): string[] {
  const sent: string[] = [];
  page.on('request', (request) => {
    const { pathname } = new URL(request.url());
    if (request.method() === 'GET' && pathname.startsWith(prefix)) {
      sent.push(pathname.slice(prefix.length));
    }
  });
  return sent;
}

test('answers a repeated request from the cache', async ({ page }) => {
  const sent = recordRequests(
    page,
    '/api/metldata/artifacts/stats_public/classes/DatasetStats/resources/',
  );
  const openSummary = async (accession: string) => {
    await page.getByRole('button', { name: accession }).click();
    const panel = page.locator('mat-expansion-panel').filter({ hasText: accession });
    await expect(panel).toContainText('14 Experiments');
  };
  const navigation = page.getByRole('navigation', { name: 'Header Navigation' });
  const [first, second] = ['GHGAD12345678901234', 'GHGAD12345678901235'];

  await page.goto('/browse');
  await openSummary(first);

  // Coming back creates the page anew, so that it asks for the summary again.
  // Only links keep the cache, which a reload of the app would empty.
  await clickAndWaitForUrl(page, navigation.getByRole('link', { name: 'Home' }), '/');
  await clickAndWaitForUrl(
    page,
    navigation.getByRole('link', { name: 'Browse Data', exact: true }),
    '/browse',
  );
  await openSummary(first);

  // the second request shows that a repeated first one would have been seen
  await openSummary(second);
  await expect.poll(() => sent).toEqual([first, second]);
});
