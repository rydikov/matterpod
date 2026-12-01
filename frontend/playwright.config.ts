import { defineConfig } from "@playwright/test";

// Local QA must not send loopback readiness requests through a corporate proxy.
process.env.NO_PROXY = [process.env.NO_PROXY, "127.0.0.1", "localhost"]
  .filter(Boolean)
  .join(",");
process.env.no_proxy = process.env.NO_PROXY;

export default defineConfig({
  testDir: "./tests",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  use: {
    baseURL: "http://127.0.0.1:8081",
    headless: true,
    trace: "retain-on-failure",
  },
  webServer: {
    command: "../.venv/bin/python ../backend/tests/run_browser_server.py",
    url: "http://127.0.0.1:8081/api/health",
    reuseExistingServer: false,
    timeout: 30000,
  },
});
