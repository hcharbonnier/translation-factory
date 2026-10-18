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

export interface ChapterInfo {
  id: string;
  index: number;
  title: string | null;
  char_count: number;
  segment_count: number;
  status: string;
}

export interface TranslationInfo {
  id: number;
  attempt: number;
  texte: string;
  model: string | null;
  status: string;
  context_hash: string;
  prompt_version: string | null;
  bible_version: number | null;
  created_at: string;
}

export interface QaResultInfo {
  kind: string;
  checks: unknown;
  score: number | null;
  verdict: string | null;
  judge_model: string | null;
}

export interface SegmentInfo {
  id: string;
  index: number;
  type: string;
  source_text: string;
  char_count: number;
  translation: TranslationInfo | null;
  history: TranslationInfo[];
  qa: QaResultInfo[];
}

export interface AuditFinding {
  kind: string;
  entity_id: string | null;
  segment_id: string | null;
  details: string;
}

export interface LlmCallsStats {
  total_calls: number;
  total_cost_usd: number;
  by_role: {
    role: string;
    calls: number;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
  }[];
}

export interface RoleConfigInfo {
  role: string;
  model: string;
  spec: string;
  fallback: string | null;
  thinking: boolean | null;
  reasoning_effort: string | null;
  max_token: number | null;
}

export interface LlmConfig {
  base_url: string;
  timeout_s: number;
  max_concurrency: number;
  batch_enabled: boolean;
  prompts_version: string;
  models_version: string | null;
  roles: RoleConfigInfo[];
}

export interface LlmTestResult {
  ok: boolean;
  role: string;
  model: string | null;
  latency_ms: number | null;
  cost_usd: number | null;
  response: string | null;
  error: string | null;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Traduction légère des messages de validation pydantic les plus courants. */
const VALIDATION_FR: Array<[RegExp, string]> = [
  [/^String should have at least (\d+) characters$/, "au moins $1 caractères requis"],
  [/^String should have at most (\d+) characters$/, "au plus $1 caractères autorisés"],
  [/^Input should be a valid integer$/, "nombre entier attendu"],
  [/^Input should be a valid boolean$/, "booléen attendu"],
  [/^Field required$/, "champ obligatoire"],
];

function translateValidation(msg: string): string {
  for (const [pattern, replacement] of VALIDATION_FR) {
    const match = msg.match(pattern);
    if (match) {
      return replacement.replace("$1", match[1] ?? "");
    }
  }
  return msg;
}

function formatDetail(body: unknown, fallback: string): string {
  if (body !== null && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") {
      return detail;
    }
    if (Array.isArray(detail)) {
      // Erreurs de validation pydantic : [{loc, msg, ...}, ...]
      const parts = detail.map((entry) => {
        if (entry !== null && typeof entry === "object" && "msg" in entry) {
          const err = entry as { msg: unknown; loc?: unknown };
          const field =
            Array.isArray(err.loc) && err.loc.length > 1
              ? String(err.loc[err.loc.length - 1])
              : null;
          const msg = translateValidation(String(err.msg));
          return field ? `${field} : ${msg}` : msg;
        }
        return JSON.stringify(entry);
      });
      return parts.filter(Boolean).join(" ; ") || fallback;
    }
    if (detail !== undefined && detail !== null) {
      return JSON.stringify(detail);
    }
  }
  return fallback;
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
      const body: unknown = await response.json();
      detail = formatDetail(body, response.statusText);
    } catch {
      // corps non JSON : on garde le statut
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}
