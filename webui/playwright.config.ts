import { defineConfig, devices } from "@playwright/test";

/** Port dédié : le smoke test ne dépend d'aucun serveur déjà lancé. */
const PORT = 4173;

export default defineConfig({
  testDir: "./e2e",
  outputDir: "./e2e/test-results",
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  workers: 1,
  reporter: [["list"]],
  timeout: 60_000,
  expect: { timeout: 10_000 },
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: {
    // Configuration Vite dédiée (`e2e/vite.config.e2e.ts`) : même rendu que le
    // serveur de développement, mais sans proxy `/api`, donc aucun backend réel
    // ne peut être joint si un mock manquait.
    command: `npm run dev -- --config e2e/vite.config.e2e.ts --host 127.0.0.1 --port ${PORT} --strictPort`,
    url: `http://127.0.0.1:${PORT}`,
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
