/**
 * Mocks navigateur du smoke test webui.
 *
 * Aucun backend n'est lancé : chaque appel `/api/**` est intercepté et servi par
 * Playwright. Les données sont un jeu synthétique déterministe, et aucun appel
 * LLM (payant ou non) n'est effectué. Un endpoint non prévu est enregistré dans
 * `state.unexpected` pour que le test échoue au lieu de contacter un service réel.
 */

import type { Page, Route } from "@playwright/test";

export const SMOKE_WORK_ID = "smoke-work";
export const SMOKE_TITLE = "Synthetic Smoke Text";

const FIXED_TIME = "2026-12-05T10:00:00.000Z";

export interface MockState {
  /** L'ingestion a-t-elle eu lieu ? La liste `/works` est vide avant. */
  ingestDone: boolean;
  /** Corps multipart du dernier import (preuve que le fichier a été envoyé). */
  ingestBody: string;
  exportStarted: boolean;
  unexpected: string[];
}

function json(route: Route, body: unknown, status = 200): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

function user() {
  return {
    id: 1,
    username: "e2e-editor",
    role: "editor",
    is_active: true,
    must_change_password: false,
    created_at: FIXED_TIME,
    last_login_at: FIXED_TIME,
    theme: null,
  };
}

function zeroTranslations() {
  return {
    performed: 0,
    flagged: 0,
    flagged_pct: 0,
    translator_performed: 0,
    translator_flagged: 0,
    translator_flagged_pct: 0,
    second_chance_used: 0,
    second_chance_repaired: 0,
    flagged_original: 0,
    second_chance_repair_pct: 0,
  };
}

function translationPolicy() {
  return {
    characters: "auto",
    organizations: "auto",
    places: "auto",
    measurements: {
      distance: "original",
      weight: "original",
      volume: "original",
      area: "original",
      speed: "original",
      temperature: "original",
    },
    origin: null,
    origin_title: null,
    confirmed_at: null,
  };
}

function ingestReport() {
  return {
    work_id: SMOKE_WORK_ID,
    title: SMOKE_TITLE,
    chapter_count: 2,
    segment_count: 2,
    total_chars: 176,
    holes: [],
    duplicates: [],
    truncated: [],
    empty: [],
    fatal: false,
    summary: "2 chapters imported from a synthetic fixture.",
    encoding: "utf-8",
    fallback: null,
    renumbered: false,
    chapter_regex: null,
    warnings: [],
  };
}

function ingestJob() {
  return {
    id: 1,
    work_id: SMOKE_WORK_ID,
    stage: "ingest",
    status: "done",
    params: {},
    progress: { phase: "done", current: 2, total: 2 },
    result: { work_id: SMOKE_WORK_ID, report: ingestReport() },
    error: null,
    triggered_by: "e2e",
    started_at: FIXED_TIME,
    finished_at: FIXED_TIME,
  };
}

function exportJob() {
  return {
    id: 2,
    work_id: SMOKE_WORK_ID,
    stage: "export",
    status: "done",
    params: { glossary: true, notes: false },
    progress: { phase: "done", current: 2, total: 2 },
    result: {
      work_id: SMOKE_WORK_ID,
      epub_artifact: "smoke-work.epub",
      jsonl_artifact: "smoke-work.jsonl",
      chapter_count: 2,
      segment_count: 2,
    },
    error: null,
    triggered_by: "e2e",
    started_at: FIXED_TIME,
    finished_at: FIXED_TIME,
  };
}

function workSummary() {
  return {
    id: SMOKE_WORK_ID,
    title: SMOKE_TITLE,
    source_language: "en",
    target_language: "fr",
    chapter_count: 2,
    chapter_status: { ingested: 2 },
    cost_usd: 0,
    bible_version: null,
    active_jobs: 0,
    archived_at: null,
    relations: [],
    translations: zeroTranslations(),
    translation_policy: translationPolicy(),
  };
}

function workDetail(state: MockState) {
  return {
    ...workSummary(),
    jobs: state.exportStarted ? [ingestJob(), exportJob()] : [ingestJob()],
    stages: {},
  };
}

export async function installApiMock(page: Page, state: MockState): Promise<void> {
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api/, "");
    const method = request.method();

    if (method === "GET" && path === "/auth/me") {
      await json(route, user());
      return;
    }
    if (method === "GET" && path === "/locales") {
      await json(route, {
        locales: [{ code: "en", label: "English", origin: "source" }],
      });
      return;
    }
    if (method === "GET" && path === "/llm/config") {
      await json(route, {
        base_url: "http://127.0.0.1:9/unused",
        timeout_s: 1,
        max_concurrency: 1,
        prompts_version: "e2e",
        models_version: null,
        config_ready: true,
        dev_mode: false,
        roles: [],
      });
      return;
    }
    if (method === "GET" && path === "/budget") {
      await json(route, {
        limit_usd: 1,
        spent_usd: 0,
        ratio: 0,
        auto_status: "ok",
        operator_state: "running",
        updated_at: FIXED_TIME,
      });
      return;
    }
    if (method === "GET" && path === "/live") {
      await json(route, {
        llm: { count: 0, calls: [] },
        jobs: { count: 0, jobs: [] },
      });
      return;
    }
    if (method === "GET" && path === "/works") {
      await json(route, state.ingestDone ? [workSummary()] : []);
      return;
    }
    if (method === "POST" && path === "/works/ingest") {
      state.ingestDone = true;
      state.ingestBody = request.postDataBuffer()?.toString("utf8") ?? "";
      await json(route, ingestJob(), 202);
      return;
    }
    if (method === "GET" && path === `/works/${SMOKE_WORK_ID}/events`) {
      // 204 : EventSource s'arrête sans se reconnecter (pas de boucle de polling).
      await route.fulfill({ status: 204, body: "" });
      return;
    }
    if (method === "GET" && path === `/works/${SMOKE_WORK_ID}/jobs`) {
      await json(route, state.exportStarted ? [ingestJob(), exportJob()] : [ingestJob()]);
      return;
    }
    if (method === "GET" && path === `/works/${SMOKE_WORK_ID}/jobs/conflicts`) {
      await json(route, []);
      return;
    }
    if (method === "GET" && path === `/works/${SMOKE_WORK_ID}/config-drift`) {
      await json(route, {
        deprecated: false,
        stale_segments: 0,
        stale_chapters: 0,
        current_specs: [],
        stale_specs: [],
      });
      return;
    }
    if (method === "GET" && path === `/works/${SMOKE_WORK_ID}`) {
      await json(route, workDetail(state));
      return;
    }
    if (method === "POST" && path === `/works/${SMOKE_WORK_ID}/export`) {
      state.exportStarted = true;
      await json(route, exportJob());
      return;
    }
    if (method === "GET" && path.startsWith("/artifacts/")) {
      const name = decodeURIComponent(path.slice("/artifacts/".length));
      await route.fulfill({
        status: 200,
        headers: {
          "Content-Type": "application/epub+zip",
          "Content-Disposition": `attachment; filename="${name}"`,
        },
        body: "PK\u0003\u0004 synthetic e2e artifact",
      });
      return;
    }

    state.unexpected.push(`${method} ${path}`);
    await json(route, { detail: `e2e: unmocked endpoint ${method} ${path}` }, 404);
  });
}
