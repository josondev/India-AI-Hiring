import { defineConfig, devices } from "@playwright/test";

const baseURL = "http://127.0.0.1:8010";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: "list",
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
    command: "python -m uvicorn tests.e2e_app:app --host 127.0.0.1 --port 8010",
    url: `${baseURL}/healthz`,
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
    env: {
      DATABASE_URL: "sqlite://",
      ENABLE_DEMO_MODE: "true",
      ENABLE_EVAL_ENDPOINTS: "false",
    },
  },
});
