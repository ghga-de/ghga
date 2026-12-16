/**
 * Configure Playwright tests.
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

import { defineConfig, devices } from '@playwright/test';
import { execSync } from 'child_process';
import { readFileSync } from 'fs';

const parsedWorkers = Number.parseInt(process.env.PLAYWRIGHT_WORKERS ?? '', 10);
const workerCount =
  Number.isInteger(parsedWorkers) && parsedWorkers > 0 ? parsedWorkers : 1;

const LOW_MEMORY_MB = 4096;

/**
 * Report the memory the machine can still hand out, in MiB.
 *
 * MemAvailable rather than os.freemem(): the latter is MemFree on Linux and counts
 * reclaimable page cache as unavailable, which under-reports by gigabytes on a busy
 * machine. Returns undefined where /proc is not available, so callers stay silent
 * rather than guess.
 *
 * @returns Available memory in MiB, or undefined if it cannot be determined.
 */
function availableMemoryMb(): number | undefined {
  try {
    const kb = /MemAvailable:\s+(\d+)/.exec(readFileSync('/proc/meminfo', 'utf8'))?.[1];
    return kb ? Number(kb) / 1024 : undefined;
  } catch {
    return undefined;
  }
}

/**
 * Whether the local demo platform is running, by its kind node container.
 *
 * Only consulted once memory is already low, so the subprocess costs nothing on a healthy
 * machine — and a machine without docker, or with a docker that errors, is reported as not
 * running rather than guessed at, since the answer only decides how to word a hint.
 *
 * @returns True if the demo platform's cluster node container is up.
 */
function demoPlatformRunning(): boolean {
  try {
    return execSync(
      'docker ps --filter name=ghga-control-plane --format "{{.Names}}"',
      {
        encoding: 'utf8',
        timeout: 5000,
        stdio: ['ignore', 'pipe', 'ignore'],
      },
    ).includes('ghga-control-plane');
  } catch {
    return false;
  }
}

// These tests need only the dev server — the API comes from the MSW mocks — so the demo
// platform contributes nothing here but contention for memory. Playwright is what notices
// a full machine first, since it forks a worker per test file and then launches Chromium,
// and it notices by hanging silently rather than failing, which reads like a broken suite
// rather than a full machine. Warn, never fail: the threshold is a rule of thumb, and the
// demo platform is only named when it is actually there to stop.
const availableMb = availableMemoryMb();
if (availableMb !== undefined && availableMb < LOW_MEMORY_MB) {
  const hint = demoPlatformRunning()
    ? 'stop the demo platform with `just down` — e2e does not need it'
    : 'free some memory before running the tests';
  console.warn(
    `\x1b[33mOnly ${Math.round(availableMb)} MiB of memory available. If the tests hang ` +
      `with no output, ${hint}.\x1b[0m`,
  );
}

/**
 * Read environment variables from file.
 * https://github.com/motdotla/dotenv
 */
// import dotenv from 'dotenv';
// import path from 'path';
// dotenv.config({ path: path.resolve(__dirname, '.env') });

/**
 * See https://playwright.dev/docs/test-configuration.
 */
export default defineConfig({
  testDir: 'tests',
  testMatch: '**/*.spec.ts',
  /* Run tests in files in parallel */
  fullyParallel: true,
  /* Fail the build on CI if you accidentally left test.only in the source code. */
  forbidOnly: !!process.env.CI,
  /* Retry on CI only */
  retries: process.env.CI ? 2 : 0,
  /* Default to 1 worker for stability; override with PLAYWRIGHT_WORKERS. */
  workers: workerCount,
  /* Generous budgets, since the tests are much slower on CI runners than locally:
     logging in and reaching an admin page alone takes about 15 seconds there, and
     even a mocked request can take well over a second. These are upper bounds for
     tests that are stuck, not targets — do not treat a passing slow test as fine. */
  timeout: 60_000,
  expect: { timeout: 10_000 },
  /* Stop early, but on CI report several broken tests in one run instead of only
     the first of them. Locally, failing on the first one is quicker. */
  maxFailures: process.env.CI ? 5 : 1,
  /* Keep HTML report generation, but never auto-open it. On CI, also name the tests
     in the log and annotate failures on the pull request. */
  reporter: process.env.CI
    ? [['list'], ['github'], ['html', { open: 'never' }]]
    : [['html', { open: 'never' }]],
  /* Shared settings for all the projects below. See https://playwright.dev/docs/api/class-testoptions. */
  use: {
    /* Base URL to use in actions like `await page.goto('/')`. */
    baseURL: 'http://127.0.0.1:8080',

    /* On CI, keep the trace of a failed first attempt, since a retry that passes does not
       show what went wrong. This traces every test, which makes the run slower. Locally,
       there are no retries, so a trace is only recorded with `--retries` or `--trace`.
       See https://playwright.dev/docs/trace-viewer */
    trace: process.env.CI ? 'retain-on-first-failure' : 'on-first-retry',
  },

  /* Configure projects for major browsers */
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },

    {
      name: 'firefox',
      use: { ...devices['Desktop Firefox'] },
    },

    {
      name: 'webkit',
      use: { ...devices['Desktop Safari'] },
    },

    /* Test against mobile viewports. */
    // {
    //   name: 'Mobile Chrome',
    //   use: { ...devices['Pixel 5'] },
    // },
    // {
    //   name: 'Mobile Safari',
    //   use: { ...devices['iPhone 12'] },
    // },

    /* Test against branded browsers. */
    // {
    //   name: 'Microsoft Edge',
    //   use: { ...devices['Desktop Edge'], channel: 'msedge' },
    // },
    // {
    //   name: 'Google Chrome',
    //   use: { ...devices['Desktop Chrome'], channel: 'chrome' },
    // },
  ],

  /* Run your local dev server before starting the tests */
  webServer: {
    command: './run.js --dev',
    url: 'http://127.0.0.1:8080',
    reuseExistingServer: !process.env.CI,
    stdout: 'pipe',
    stderr: 'pipe',
    timeout: 60_000, // wait at most 60 seconds for the server to start
  },
});
