import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests/e2e",
  workers: 1,
  timeout: 40_000,
  use: {
    browserName: "chromium",
    channel: "chromium",
    headless: true,
    viewport: { width: 1366, height: 768 },
    trace: "retain-on-failure",
  },
});
