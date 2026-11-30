import { defineConfig, devices } from '@playwright/test';

/**
 * Browser e2e against the real stack: the offline-simulation API on a fresh temporary database
 * (e2e/start-backend.mjs) and the production bundle served by `vite preview`.
 * Ports are separate from the dev ports so a running dev setup is never touched.
 */
const apiPort = process.env.E2E_API_PORT ?? '8041';
const webPort = process.env.E2E_WEB_PORT ?? '4173';
const apiUrl = `http://127.0.0.1:${apiPort}`;
const webUrl = `http://127.0.0.1:${webPort}`;

export default defineConfig({
  testDir: './e2e',
  outputDir: './test-results',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 180_000,
  expect: { timeout: 20_000 },
  reporter: [['list']],
  use: {
    baseURL: webUrl,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } }],
  webServer: [
    {
      command: 'node e2e/start-backend.mjs',
      url: `${apiUrl}/v1/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: { E2E_API_PORT: apiPort },
      stderr: 'pipe',
      // SIGTERM (not the default SIGKILL) so the launcher can delete its temporary database
      gracefulShutdown: { signal: 'SIGTERM', timeout: 5000 },
    },
    {
      command: `npm run build && npx vite preview --host 127.0.0.1 --port ${webPort} --strictPort`,
      url: webUrl,
      reuseExistingServer: false,
      timeout: 180_000,
      env: { VITE_API_TARGET: apiUrl },
    },
  ],
});
