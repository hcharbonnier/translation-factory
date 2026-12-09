# Web UI E2E smoke test (Playwright)

Browser smoke test: **import of a file -> list / pipeline view -> export and
download of the artifact**. It checks that the interface can be driven end to
end without a backend, without a production database and without an LLM call.

## Principle

- The test starts the Vite development server with a dedicated configuration
  (`webui/e2e/vite.config.e2e.ts`) on `127.0.0.1:4173`. This configuration
  reuses React, Tailwind and the language bundle alias, but **has no `/api`
  proxy**: an API call that escaped the mocks cannot reach a real backend.
- All the `/api/**` calls are intercepted by Playwright (`webui/e2e/apiMock.ts`)
  and served with a deterministic synthetic dataset.
- The test also blocks any HTTP(S) request outside `127.0.0.1` / `localhost`.
- No backend is started, no database is opened and no LLM call (paid or not) is
  emitted. An unexpected endpoint is recorded and then fails the test: it
  therefore cannot contact a real service by mistake.
- The source fixture is `webui/e2e/fixtures/smoke-book.txt`: a synthetic text
  of two chapters, with no content from a real work.

Files:

- `webui/playwright.config.ts` - configuration (Chromium, 1 worker, dedicated port).
- `webui/e2e/vite.config.e2e.ts` - test Vite configuration, without an `/api` proxy.
- `webui/e2e/webui-smoke.spec.ts` - import -> list/pipeline -> export scenario.
- `webui/e2e/apiMock.ts` - API mocks, test data and endpoint guard.
- `webui/e2e/fixtures/smoke-book.txt` - synthetic TXT fixture.

## Prerequisites on `ai`

Node.js and npm are not in the default `PATH`; use the already provisioned
installation:

```bash
export PATH="<remote-workspace>/nodejs/bin:$PATH"
node --version   # >= 20
npm --version
```

The Playwright Chromium browser must be installed once:

```bash
cd webui
npm run e2e:install
# équivalent : npx playwright install chromium
```

The browser download happens in `~/.cache/ms-playwright`. If the browser
installation is blocked (network, permissions), the test cannot start: report
the exact blockage rather than working around it.

## Exact commands

From `webui/` on `ai`:

```bash
export PATH="<remote-workspace>/nodejs/bin:$PATH"
npm ci --no-audit --no-fund
npm run build
npx playwright install chromium
npm run e2e
```

Targeted run of the smoke test alone:

```bash
npm run e2e -- e2e/webui-smoke.spec.ts
```

Local run (development machine, same commands without the `ai` `PATH`):

```bash
cd webui
npm ci
npm run e2e:install
npm run e2e
```

## What the test checks

1. Import: dropping `smoke-book.txt`, clicking the primary import button, and
   checking that the multipart body does contain the file part with the name
   `smoke-book.txt`. The import report must expose the structural link to the
   work.
2. List and pipeline: the mock returns an empty `/works` list before the import,
   then the work appears on the dashboard; the pipeline view opens with its
   title and its pipeline tab.
3. Export: no artifact link before triggering; after clicking the primary
   export button, the download link appears and the downloaded file is checked
   (`smoke-work.epub`).

The selectors are structural (`main h1`, `main a[href=...]`, primary button
`bg-accent`, file entry) and depend neither on simple/technical mode nor on the
translated labels.

## Troubleshooting

- **Port 4173 busy**: the test fails intentionally (`reuseExistingServer:
  false`). Free the port; do not reuse an existing server.
- **`/api` proxy**: do not run the test with `npm run dev` alone; Playwright
  necessarily uses `e2e/vite.config.e2e.ts`, which proxies nothing.
- **Chromium does not start (missing system libraries)**: run
  `npx playwright install --with-deps chromium` if `sudo` is allowed. On `ai`,
  `sudo` is not granted to the `<ai-user>` account: in that case, report the
  blockage and the missing libraries.
- **Failure trace**: kept in `webui/e2e/test-results/` (ignored by Git).
  Replay it with `npx playwright show-trace <fichier>.zip`.