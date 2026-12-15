/**
 * Playwright tests for requesting access to a dataset with the access request form.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { expect, test } from '../shared-features/fixtures';
import { expectPageRequiresLogin } from '../utils/expect-login-required-error';
import { expectTitle } from '../utils/expect-title';

const DATASET_ID = 'GHGAD12345678901238';

test('does not show the access request form when not logged in', async ({ page }) => {
  await page.goto(`/dataset/${DATASET_ID}/request-access`);
  await expectPageRequiresLogin(page, 'Request access to dataset');
});

test('requests access to a dataset with the form', async ({ loggedInPage: page }) => {
  await page.goto(`/dataset/${DATASET_ID}`);
  await page.getByRole('button', { name: 'Request Access' }).click();

  await expect(page).toHaveURL(`/dataset/${DATASET_ID}/request-access`);
  await expectTitle(page, 'Request Access');
  const main = page.locator('main');
  await expect(main.getByRole('heading', { level: 1 })).toHaveText(
    `Request access to dataset ${DATASET_ID}`,
  );

  // sending an empty form lists what needs attention and moves the focus there
  await main.getByRole('button', { name: 'Send request' }).click();
  const problems = main.getByRole('region', { name: /needs? attention/ });
  await expect(problems).toBeFocused();
  await problems.getByRole('button', { name: 'Postcode' }).click();
  await expect(main.getByRole('textbox', { name: 'Postcode' })).toBeFocused();

  await main.getByRole('radio', { name: 'SMS: +441234567890004 (Verified)' }).check();

  // another contact email than the LS Login email is verified with a code
  const contactEmail = main.getByRole('combobox', { name: /contact you/ });
  await expect(contactEmail).toHaveValue('doe@home.org');
  await contactEmail.fill('john.doe@uni-example.de');
  const codeEntry = main.getByRole('group', { name: 'Verify the contact email' });
  const codeSent = page.waitForRequest(
    (request) =>
      request.method() === 'POST' &&
      request.url().endsWith('/api/ars/contact-emails/codes'),
  );
  await codeEntry.getByRole('button', { name: 'Send a code' }).click();
  expect((await codeSent).postDataJSON()).toEqual({ email: 'john.doe@uni-example.de' });
  const code = codeEntry.getByRole('textbox', { name: 'Code from the email' });
  await expect(code).toBeFocused();
  // the code of the mocked access request service, verified once it is complete
  await code.fill('abc123');
  await expect(codeEntry).toHaveCount(0);
  await expect(main.getByText(/Verified on/)).toBeVisible();
  // the focus moves from the code entry to the confirmation that replaces it
  await expect(
    main.getByText('Your contact email john.doe@uni-example.de has been verified.'),
  ).toBeFocused();

  // the institution is picked from the suggestions of the mocked ROR API
  await main.getByRole('combobox', { name: 'Institution' }).fill('Krebs');
  await page.getByRole('option', { name: /German Cancer Research Center/ }).click();
  await expect(main.getByRole('textbox', { name: 'City' })).toHaveValue('Heidelberg');

  const texts: [string, string][] = [
    ['Street and number', 'Im Neuenheimer Feld 280'],
    ['Postcode', '69120'],
    ['Project title', 'Germline variants'],
    ['Specific aims', 'Find germline variants.'],
    ['Analysis plan and use of results', 'Association tests.'],
    ['Lay summary', 'We look for inherited differences.'],
    ['Location and specification of the environment', 'Our HPC cluster.'],
    ['Data protection officer: name', 'Dr. Data Protector'],
    ['Data protection officer: email', 'dpo@uni-example.de'],
    ['IT security officer: email', 'it@uni-example.de'],
  ];
  for (const [label, text] of texts) {
    await main.getByRole('textbox', { name: label, exact: true }).fill(text);
  }
  const choices: [string, string][] = [
    ['Primary purpose', 'Research on a specific disease'],
    ['Ethics approval for this project', 'Applied for'],
    ['Where will the data be stored, decrypted and analysed?', 'Workstation'],
  ];
  for (const [label, option] of choices) {
    await main.getByRole('combobox', { name: label, exact: true }).click();
    await page.getByRole('option', { name: option, exact: true }).click();
  }
  // the follow-up question appears only after its trigger answer
  await main.getByRole('textbox', { name: 'Disease' }).fill('breast cancer');
  await main
    .getByRole('radiogroup', { name: /for-profit/ })
    .getByRole('radio', { name: 'No' })
    .check();
  await main.getByRole('checkbox', { name: /stays encrypted at rest/ }).check();
  await main
    .getByRole('radiogroup', { name: /data protection concept/ })
    .getByRole('radio', { name: 'Yes' })
    .check();
  await expect(problems).toHaveCount(0);

  const sent = page.waitForRequest(
    (request) =>
      request.method() === 'POST' && request.url().endsWith('/api/ars/access-requests'),
  );
  await main.getByRole('button', { name: 'Send request' }).click();
  const body = (await sent).postDataJSON();
  expect(body.dataset_id).toBe(DATASET_ID);
  expect(body.email).toBe('john.doe@uni-example.de');
  expect(body.iva_id).toBeTruthy();
  expect(body.form.requester.institution).toEqual({
    name: 'German Cancer Research Center',
    ror_id: 'https://ror.org/04cdgtt98',
  });
  expect(body.form.project.disease).toBe('breast cancer');

  await expect(page).toHaveURL(`/dataset/${DATASET_ID}`);
  await expect(
    page.getByText('Your access request has been submitted successfully.'),
  ).toBeVisible();
});

test('copies the answers of an earlier request and explains the fields', async ({
  loggedInPage: page,
}) => {
  await page.goto(`/dataset/${DATASET_ID}/request-access`);
  const main = page.locator('main');

  // the earlier request comes from the user's requests in the mocked access request service
  const reuse = main.getByRole('region', { name: 'Reuse an earlier request' });
  await expect(reuse).toContainText('You asked for GHGAD12345678901235');
  await reuse.getByRole('button', { name: 'Copy answers' }).click();
  await expect(reuse).toContainText('Copied from your request');
  await expect(main.getByRole('combobox', { name: 'Institution' })).toHaveValue(
    'German Cancer Research Center',
  );
  await expect(main.getByRole('textbox', { name: 'Street and number' })).toHaveValue(
    'Im Neuenheimer Feld 280',
  );
  await expect(main.getByRole('textbox', { name: 'Project title' })).toHaveValue('');

  // the help opens in an overlay next to the field and closes on Escape
  const help = main.getByRole('button', {
    name: 'About this field: Street and number',
  });
  await help.click();
  const note = page.getByRole('note');
  await expect(note).toContainText('not your home address');
  await page.keyboard.press('Escape');
  await expect(note).toHaveCount(0);
  await expect(help).toBeFocused();
});
