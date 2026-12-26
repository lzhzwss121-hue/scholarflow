import { defineConfig, devices } from "@playwright/test";

const e2eDbPath = process.env.SCHOLARFLOW_DB_PATH ?? "/private/tmp/scholarflow-e2e.sqlite3";
const e2eOutputDir = process.env.PLAYWRIGHT_OUTPUT_DIR ?? "test-results";
const port = Number(process.env.SCHOLARFLOW_E2E_PORT ?? "5173");
if (!Number.isInteger(port) || port < 1024 || port > 65535) {
  throw new Error("SCHOLARFLOW_E2E_PORT must be an integer from 1024 to 65535");
}
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "./e2e",
  testIgnore: /real-backend\.spec\.ts/,
  outputDir: e2eOutputDir,
  timeout: 60_000,
  expect: {
    timeout: 10_000,
  },
  use: {
    baseURL,
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: {
    command: `npm run dev -- --host 127.0.0.1 --port ${port} --strictPort`,
    env: {
      ...process.env,
      SCHOLARFLOW_DB_PATH: e2eDbPath,
    },
    reuseExistingServer: false,
    timeout: 60_000,
    url: baseURL,
  },
});
