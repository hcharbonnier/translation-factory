export type Role = "admin" | "editor" | "reader";

export interface User {
  id: number;
  username: string;
  role: Role;
  is_active: boolean;
  must_change_password: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface AuditEntry {
  id: number;
  user_id: number | null;
  action: string;
  entity_type: string | null;
  entity_id: string | null;
  detail: Record<string, unknown> | null;
  created_at: string;
}

export interface Job {
  id: number;
  work_id: string;
  stage: string;
  status: string;
  params: Record<string, unknown> | null;
  result: Record<string, unknown> | null;
  triggered_by: string | null;
  workflow_id: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface Work {
  id: string;
  title: string;
  source_language: string;
  target_language: string;
  chapter_count: number;
  chapter_status: Record<string, number>;
  cost_usd: number;
  bible_version: number | null;
  active_jobs: number;
}

export interface WorkDetail extends Work {
  jobs: Job[];
  stages: Record<string, string>;
}

export interface AliasInfo {
  alias_form: string;
  from_chapter: number | null;
  to_chapter: number | null;
  frequency: number;
}

export interface DecisionVersion {
  version: number;
  target_form: string;
  strategie: string | null;
  justification: string | null;
  valid_from_chapter: number | null;
  valid_to_chapter: number | null;
  auteur: string;
  created_at: string | null;
}

export interface DecisionDiff {
  from_version: number | null;
  to_version: number;
  changes: Record<string, { from: unknown; to: unknown }>;
}

export interface BibleEntity {
  id: string;
  type: string;
  canonical_form: string;
  first_chapter: number | null;
  revealed_at_chapter: number | null;
  frequency: number;
  aliases: AliasInfo[];
  current_decision: DecisionVersion | null;
}

export interface BibleEntityDetail extends BibleEntity {
  decision_history: DecisionVersion[];
  diffs: DecisionDiff[];
  facts: string[];
  address_rules: Record<string, unknown>[];
}

export interface BibleData {
  work_id: string;
  version: number;
  entities: BibleEntity[];
  style_guide: Record<string, unknown> | null;
  style_version: number | null;
}

export interface Impact {
  stale_chapters: number[];
  chapter_count: number;
  segment_count: number;
}

export interface SynonymCandidate {
  form: string;
  justification: string;
}

export interface Synonyms {
  candidates: SynonymCandidate[];
  model: string | null;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
  }
}

function csrfToken(): string | null {
  const match = document.cookie.match(/(?:^|;\s*)factory_csrf=([^;]*)/);
  return match ? decodeURIComponent(match[1]) : null;
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  const method = (options.method ?? "GET").toUpperCase();
  if (options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (method !== "GET" && method !== "HEAD") {
    const token = csrfToken();
    if (token) {
      headers.set("X-CSRF-Token", token);
    }
  }
  const response = await fetch(`/api${path}`, {
    ...options,
    headers,
    credentials: "include",
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = (await response.json()) as { detail?: string };
      detail = body.detail ?? detail;
    } catch {
      // corps non JSON : on garde le statut
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}
