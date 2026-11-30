import { defineConfig } from "@playwright/test";

// The app under test is the built frontend served by the FastAPI engine (python scripts/forewind.py start-all).
export default defineConfig({
  testDir: "./tests",
  timeout: 120_000,
  workers: 1, // one shared replay state on the backend → run serially
  reporter: [["list"]],
  use: { baseURL: process.env.FOREWIND_URL ?? "http://127.0.0.1:8787", viewport: { width: 1440, height: 900 }, screenshot: "only-on-failure" },
});
