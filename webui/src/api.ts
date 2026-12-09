/** Web UI API client: `/api/*` calls, translated errors, uploads. */

import { translateNow } from "./i18n";

export type Role = "admin" | "editor" | "reader";

export interface User {
  id: number;
  username: string;
  role: Role;
  is_active: boolean;
  must_change_password: boolean;
  created_at: string;
  last_login_at: string | null;
  theme: string | null;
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

export interface JobProgressCounter {
  current?: number;
  total?: number;
  unit?: string;
  label?: string;
}

export interface JobProgress {
  phase?: string;
  current?: number;
  total?: number;
  message?: string;
  overall?: JobProgressCounter | null;
  task?: JobProgressCounter | null;
}

export interface Job {
  id: number;
  work_id: string;
  stage: string;
  status: string;
  params: Record<string, unknown>;
  progress: JobProgress | null;
  result: Record<string, unknown> | null;
  error: string | null;
  triggered_by: string | null;
  started_at: string | null;
  finished_at: string | null;
}

/** Active job that locks the launch of a stage ("stop and launch" dialog). */
export interface JobConflict {
  id: number;
  stage: string;
  status: string;
  triggered_by: string | null;
  /** False: run by another process - cooperative stop, lock kept. */
  hard_stoppable: boolean;
}

export type RelationKind = "sequel" | "same_universe" | "prequel";

export interface WorkRelation {
  id: number | null;
  work_id: string;
  related_work_id: string;
  kind: RelationKind;
  related_title: string | null;
}

export interface InheritanceReport {
  related_work_id: string;
  kind: RelationKind;
  entities: number;
  aliases: number;
  decisions: number;
  facts: number;
  relations: number;
  address_rules: number;
  style_versions: number;
  skipped: number;
  diverged: number;
  summary_ref: string | null;
  summary_version: number | null;
}

export interface InheritanceRefresh {
  reports: InheritanceReport[];
  copied: number;
  stale_chapters: number[];
}

/** Published translation statistics (ablation): flagged and second chance. */
export interface TranslationStats {
  performed: number;
  flagged: number;
  flagged_pct: number;
  translator_performed: number;
  translator_flagged: number;
  translator_flagged_pct: number;
  second_chance_used: number;
  second_chance_repaired: number;
  /** "Original flagged" denominator (served by the API: never redefined client-side). */
  flagged_original: number;
  second_chance_repair_pct: number;
}

export type NamePolicyValue = "auto" | "translate" | "keep" | "meaningful";

export type MeasurementUnitValue = "metric" | "imperial" | "original";
export type TemperatureUnitValue = "celsius" | "fahrenheit" | "original";

/** Time convention of the work (`auto` = resolved by the target language). */
export type TimeFormatValue = "auto" | "12h" | "24h";

/** Measurement conventions, one value per dimension (`original` by default). */
export interface MeasurementPolicy {
  distance: MeasurementUnitValue;
  weight: MeasurementUnitValue;
  volume: MeasurementUnitValue;
  area: MeasurementUnitValue;
  speed: MeasurementUnitValue;
  temperature: TemperatureUnitValue;
}

/** Translation policy (proper names + measurements), server source of truth. */
export interface TranslationPolicy {
  characters: NamePolicyValue;
  organizations: NamePolicyValue;
  places: NamePolicyValue;
  measurements: MeasurementPolicy;
  times: TimeFormatValue;
  origin: string | null;
  origin_title: string | null;
  /** UTC timestamp of the last explicit confirmation (successful PUT). */
  confirmed_at: string | null;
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
  archived_at: string | null;
  relations: WorkRelation[];
  translations: TranslationStats;
  translation_policy: TranslationPolicy;
}

export interface WorkDetail extends Work {
  jobs: Job[];
  stages: Record<string, { status: string; error: string | null; result: Record<string, unknown> | null }>;
}

export interface AliasInfo {
  id: number | null;
  alias_form: string;
  from_chapter: number | null;
  to_chapter: number | null;
  frequency: number;
  version: number;
  auteur: string;
}

export interface FactInfo {
  id: number;
  fact: string;
  revealed_at_chapter: number;
  version: number;
  auteur: string;
  supersedes_id: number | null;
}

export interface AddressRuleInfo {
  id: number;
  entity_a: string;
  entity_b: string;
  form: string;
  /** P9: register level of the address (`null` = not observed). */
  niveau: string | null;
  from_chapter: number | null;
  to_chapter: number | null;
  version: number;
  auteur: string;
}

export interface RelationEvidence {
  chapter: number;
  quote: string;
}

export interface RelationInfo {
  id: number;
  subject_id: string;
  object_id: string;
  relation: string;
  evidence: RelationEvidence[];
  from_chapter: number | null;
  version: number;
  auteur: string;
}

export interface BibleEdit {
  family: string;
  row: { id: number; version: number; auteur: string };
  impact: Impact | null;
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
  /** Confidence declared by the namer (N5); `null` for any other author. */
  confidence: number | null;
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
  /** C-5: current gender regime (`null` = not decided, never guessed). */
  gender: string | null;
  gender_from_chapter: number | null;
  /** D-8: reduced narrative role. */
  role: string | null;
  aliases: AliasInfo[];
  current_decision: DecisionVersion | null;
}

export interface BibleEntityDetail extends BibleEntity {
  decision_history: DecisionVersion[];
  diffs: DecisionDiff[];
  facts: FactInfo[];
  address_rules: AddressRuleInfo[];
}

export interface BibleData {
  work_id: string;
  version: number;
  entities: BibleEntity[];
  style_guide: Record<string, unknown> | null;
  style_version: number | null;
  style_auteur: string | null;
  address_rules: AddressRuleInfo[];
  relations: RelationInfo[];
  /** C-5: entities with no decided gender ("N entities of unknown gender" indicator). */
  unknown_gender_count: number;
}

/** Relation inside the series component (read-only grouped view). */
export interface SeriesBibleRelation {
  work_id: string;
  related_work_id: string;
  kind: RelationKind;
}

/** Progress and provenance counts of one work in a series. */
export interface SeriesBibleWork {
  id: string;
  title: string;
  source_language: string;
  target_language: string;
  chapter_count: number;
  chapter_status: Record<string, number>;
  bible_version: number | null;
  archived_at: string | null;
  inherited_decisions: number;
  local_decisions: number;
  undecided_entities: number;
}

/** Current decision of one entity in a series work, with stable provenance. */
export interface SeriesBibleEntry {
  work_id: string;
  entity_id: string;
  canonical_form: string;
  type: string;
  target_form: string | null;
  strategie: string | null;
  auteur: string | null;
  inherited: boolean;
  origin_work_id: string | null;
  origin_ref_id: string | null;
  origin_work_title: string | null;
  version: number | null;
}

/** Grouped, read-only bible view of the series containing a work (S12.3). */
export interface SeriesBible {
  series_key: string;
  focus_work_id: string;
  works: SeriesBibleWork[];
  entries: SeriesBibleEntry[];
  relations: SeriesBibleRelation[];
  total_entries: number;
  limit: number;
  offset: number;
  truncated: boolean;
}

/** Stable code of a bible data defect (the interface carries the label). */
export type BibleQualityCode =
  | "alias_unused"
  | "occurrence_outside_alias_range"
  | "decision_starts_after_first_use"
  | "target_form_foreign_script"
  | "alias_nested_in_longer_word"
  | "target_form_empty";

/** A bible data defect, bounded and without source text (read-only). */
export interface BibleQualityIssue {
  code: string;
  severity: string;
  entity_id: string;
  canonical_form: string;
  target_form: string | null;
  alias_form: string | null;
  chapter_from: number | null;
  chapter_to: number | null;
  occurrence_count: number;
  sample_chapters: number[];
  message: string;
}

/** Bounded bible data quality report (no writes). */
export interface BibleQuality {
  work_id: string;
  issues: BibleQualityIssue[];
  counts_by_code: Record<string, number>;
  counts_by_severity: Record<string, number>;
  truncated: boolean;
}

export interface Impact {
  stale_chapters: number[];
  chapter_count: number;
  segment_count: number;
}

/** Entity of a rename preview (N7 identity, N6 undecided). */
export interface RenamePreviewEntity {
  entity_id: string;
  canonical_form: string;
  /** `null`: the entity has no decision - the target form is unknown before the namer. */
  target_form: string | null;
  version: number;
}

/** Upper-bound preview of a rename or of the ratification (no writes). */
export interface RenamePreview {
  selected: number;
  entities: RenamePreviewEntity[];
  chapter_count: number;
  segment_count: number;
  stale_chapters: number[];
}

/** Outcome of the bulk ratification of namer proposals (N6). */
export interface ProposalsApplyResult {
  applied: number;
  skipped: number;
  impact: Impact | null;
}

export interface SynonymCandidate {
  form: string;
  justification: string;
}

export interface Synonyms {
  candidates: SynonymCandidate[];
  model: string | null;
}

/** Result of one model for multi-model suggestion (ephemeral). */
export interface SynonymModelProposal {
  model_id: number;
  model_name: string;
  backend_id: string;
  backend_name: string;
  candidates: SynonymCandidate[];
  cost_usd: number | null;
  latency_ms: number;
  cached: boolean;
  error: string | null;
}

/** Proposals grouped by model/backend (no decision written). */
export interface SynonymsMulti {
  proposals: SynonymModelProposal[];
}

/** Source occurrence of an entity, anchored in a bounded excerpt. */
export interface EntityOccurrence {
  segment_id: string;
  chapter_index: number;
  chapter_title: string | null;
  segment_index: number;
  form: string;
  excerpt: string;
  /** `excerpt[match_start:match_end] === form`. */
  match_start: number;
  match_end: number;
  translation_text: string | null;
  translation_status: string | null;
}

/** Page of source usage examples of an entity (read-only). */
export interface EntityOccurrences {
  entity_id: string;
  canonical_form: string;
  total: number;
  truncated: boolean;
  limit: number;
  offset: number;
  items: EntityOccurrence[];
}

/** Reviewer opinion on a decision: report only, no writes. */
export interface TermReview {
  entity_id: string;
  agree: boolean;
  proposed_target_form: string | null;
  reason: string | null;
  confirm_keep: boolean;
  council_target_form: string | null;
  council_justification: string | null;
  reviewer_model: string;
  llm_call_id: number | null;
}

export interface ChapterInfo {
  id: string;
  index: number;
  title: string | null;
  char_count: number;
  segment_count: number;
  status: string;
}

/** Expression (bible entity) detected in a source segment. */
export interface ExpressionInfo {
  entity_id: string | null;
  canonical_form: string | null;
  form: string;
  occurrences: number;
  target_form: string | null;
  decision_version: number | null;
  auteur: string | null;
}

/** An occurrence of an expression in the work, with its final translation. */
export interface ExpressionUsage {
  segment_id: string;
  chapter_index: number;
  segment_index: number;
  source_text: string;
  translation_text: string | null;
  translation_status: string | null;
  flagged: boolean;
}

/** Usage context of an expression in the work. */
export interface ExpressionUsages {
  expression: string;
  entity: ExpressionInfo | null;
  total: number;
  limit: number;
  offset: number;
  items: ExpressionUsage[];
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
  /** J4 (plan section 2.3): produced by an earlier version of the prompt. */
  prompt_outdated: boolean;
}

export interface QaResultInfo {
  kind: string;
  checks: unknown;
  score: number | null;
  /** Version of the scoring protocol (migration 0021) - `null` = historical score. */
  score_version: string | null;
  verdict: string | null;
  judge_model: string | null;
}

/** Readable reason for a `flagged` status (computed by the server). */
export interface FlagReason {
  source: "status" | "deterministic" | "judge" | "confidence" | "minor_count";
  /** Stable ASCII code: the interface carries the translated label. */
  code: string;
  severity: string | null;
  segment_id: string | null;
  confidence: number | null;
  count: number | null;
  /** Short and safe text: check name, MQM category or threshold. */
  detail: string | null;
  /**
   * Target form that should have been used (bible_name_missing, bible_name_stray).
   * Optional field: absent from older payloads.
   */
  expected?: string | null;
  /**
   * Exact excerpt of the translation concerned by the reason
   * (bible_name_stray, judge_issue). Used to highlight the words.
   */
  quote?: string | null;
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
  /** QA of the translation replaced by a pending proposal (comparison). */
  original_qa: QaResultInfo[];
  /** Reasons for the flag (empty outside the `flagged` status). */
  flag_reasons?: FlagReason[];
  /**
   * Level derived from the flag: `blocking` (blocking deterministic check
   * failed, repair allowed) or `warning` (advisory judge, uncalibrated
   * check). `null` outside the `flagged` status; the stored status stays binary.
   */
  flag_severity?: "blocking" | "warning" | null;
}

/** Status of a proposal (draft): evaluated or awaiting the judge. */
export interface ProposalStatus {
  segment_id: string;
  evaluated: boolean;
}

/** Shared query key of the work record (avoids duplicate calls). */
export function workQueryKey(workId: string) {
  return ["work", workId] as const;
}

export interface AuditFinding {
  kind: string;
  /** G-4 severity: only localized `blocking` findings are re-translated by the audit. */
  severity: "blocking" | "warning";
  entity_id: string | null;
  segment_id: string | null;
  details: string;
}

/** Persisted audit round (G-1): append-only trace of the closed loop. */
export interface AuditFindingRecord {
  id: number;
  round: number;
  kind: string;
  severity: "blocking" | "warning";
  entity_id: string | null;
  segment_id: string | null;
  details: string;
  status: "open" | "reported" | "repaired" | "remaining";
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
  thinking: boolean | null;
  reasoning_effort: string | null;
  reasoning_budget: number | null;
  max_token: number | null;
}

export interface LlmConfig {
  base_url: string;
  timeout_s: number;
  max_concurrency: number;
  prompts_version: string;
  models_version: string | null;
  /** Config ready: all 9 roles are assigned in the database (D-M29, no file fallback). */
  config_ready: boolean;
  /** Dev/test mode active (`dev_override_model` set): dedicated banner. */
  dev_mode: boolean;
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

// --------------------------------------------- LLM admin space (M4, `/models`)

export interface LlmBackendInfo {
  id: string;
  name: string;
  provider: string;
  protocol: string;
  base_url: string;
  key_set: boolean;
  key_hint: string | null;
  /** Headers: `{name: hint}` - values are encrypted at rest, never rendered (D-M11). */
  extra_headers: Record<string, string> | null;
  timeout_s: number;
  max_concurrency: number;
  /** Backend rate (calls/s): null = inherited from the global setting, 0 = unlimited. */
  rate_limit_per_second: number | null;
  enabled: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface LlmBackendInput {
  name?: string;
  provider?: string;
  protocol?: string;
  base_url?: string;
  api_key?: string | null;
  clear_api_key?: boolean;
  extra_headers?: Record<string, string> | null;
  timeout_s?: number;
  max_concurrency?: number;
  /** Backend rate (calls/s): null = inherited, 0 = unlimited. */
  rate_limit_per_second?: number | null;
  /** Clears the override and returns to inheriting the global setting. */
  clear_rate_limit?: boolean;
  enabled?: boolean;
}

export interface LlmBackendTest {
  ok: boolean;
  latency_ms: number | null;
  models_listed: number | null;
  error: string | null;
}

/** Known backend offered by the "Backends" screen (D-M30) - locked configuration. */
export interface LlmProviderPreset {
  id: string;
  label: string;
  /** `hosted` (locked) - `self_hosted` (editable address) - `custom`. */
  kind: "hosted" | "self_hosted" | "custom";
  provider: string;
  base_url: string;
  protocols: string[];
  key_required: boolean;
  endpoint_editable: boolean;
}

/** Reasoning bound guard (source: backend, fallback computed UI-side). */
export interface ReasoningCompatibility {
  status: "compatible" | "indicative" | "incompatible";
  profile: string | null;
  /** Historical hard bound (budget_tokens). Kept for backward compatibility. */
  hard_bound: boolean;
  can_disable: boolean;
  reason:
    | "budget_tokens"
    | "effort_indicative"
    | "toggle"
    | "reasoning_mandatory"
    | "unknown";
  /**
   * Nature of the bound, single backend/UI vocabulary: `hard` (graduated budget),
   * `indicative` (soft effort), `on_off` (toggle: thinking ON, uncapped) or
   * `none`. A `toggle` model is `on_off`, never "bounded".
   */
  bound_kind: "hard" | "indicative" | "on_off" | "none";
  /** True only for a **graduated** bound (`hard`). */
  can_bound_reasoning: boolean;
}

export interface LlmModelInfo {
  backend_id: string;
  model_name: string;
  source: string;
  /** Added to the instance (admin choice) vs simple catalog candidate. */
  active: boolean;
  context_window: number | null;
  supports_structured_output: boolean | null;
  /** Published thinking profile: the active mode lives on the role (migration 0030). */
  reasoning_options: { type: string; values?: string[]; min?: number; max?: number } | null;
  /** Bound guard: can this model bound its reasoning? */
  reasoning_compatibility: ReasoningCompatibility | null;
  fetched_at: string | null;
  /** SDK card (registry `model_cost`): context, costs and tiers, read-only. */
  sdk_card: {
    context_window: number | null;
    max_output_tokens: number | null;
    input_cost_per_mtok: number | null;
    output_cost_per_mtok: number | null;
    litellm_provider: string | null;
    /** Effort tiers known to the SDK for this model (D-M16). */
    reasoning_effort_levels: string[] | null;
    default_reasoning_effort: string | null;
    supports_response_schema: boolean | null;
    supports_native_structured_output: boolean | null;
  } | null;
  /** Metadata published by the provider (listing): indicative prices, read-only. */
  published_card: {
    context_window: number | null;
    max_output_tokens: number | null;
    input_cost_per_mtok: number | null;
    output_cost_per_mtok: number | null;
  } | null;
}

export interface LlmModelInput {
  model_name: string;
  source?: string;
  active?: boolean;
  context_window?: number | null;
  supports_structured_output?: boolean | null;
  reasoning_options?: LlmModelInfo["reasoning_options"];
}

export interface LlmModelsRefresh {
  backend_id: string;
  /** Models listed by the provider (candidates). */
  models: string[];
  /** New candidates recorded - nothing is added without an explicit choice. */
  discovered: number;
  latency_ms: number;
}

/** Model deletion - `unassigned_roles`: roles unassigned (warning). */
export interface LlmModelDelete {
  model_name: string;
  unassigned_roles: string[];
}

/** Models added to the instance (all backends) - feeds the "backend - model" selector. */
export interface LlmCatalogModel {
  /** Stable key of the `llm_models` row: identifier sent to AI proposals. */
  id: number;
  model_name: string;
  source: string;
  backend_id: string;
  known: boolean;
  /** Effective availability of structured output (published, otherwise SDK card). */
  supports_structured_output: boolean | null;
  /** Published thinking profile: bounds the role levers (migration 0030). */
  reasoning_options: { type: string; values?: string[]; min?: number; max?: number } | null;
  /** Bound guard: the Roles page disables a non-boundable save. */
  reasoning_compatibility: ReasoningCompatibility | null;
}

export interface LlmCatalog {
  models: LlmCatalogModel[];
}

/** AI proposal for a segment: alternative text not saved (no writes). */
export interface AiProposal {
  text: string;
  model: string;
  model_label: string;
  latency_ms: number;
  cost_usd: number;
  thinking: boolean | null;
  cached: boolean;
  reasoning_fallback: boolean;
  reasoning_note: string | null;
}

export interface LlmRoleAssignment {
  role: string;
  backend_id: string | null;
  model: string | null;
  spec: string | null;
  thinking: boolean | null;
  reasoning_effort: string | null;
  reasoning_budget: number | null;
  max_token: number | null;
  /** Effective temperature of the role (F-9): null if no setting. */
  temperature: number | null;
  effort_ladder: string[];
  output_mode: string;
  guide_key: string;
  assigned: boolean;
  /** Optional role (`namer`): fallback when the role is not assigned (N6). */
  fallback: string | null;
}

export interface LlmRoleImpact {
  role: string;
  current_spec: string | null;
  new_spec: string;
  changed: boolean;
  segments: number;
  chapters: number;
  global_impact: boolean;
  message: string;
}

/** Model chosen for a plan slot (backend + provider identifier). */
export interface ModelPlanSelection {
  backend_id: string;
  model: string;
  /** Tri-state: `null` = inherit, `true` = on, `false` = off. */
  thinking: boolean | null;
}

/** Details of a slot selection (family, availability, reasoning). */
export interface ModelPlanSelectionInfo {
  backend_id: string;
  model: string;
  /** Tri-state: `null` = inherit, `true` = on, `false` = off. */
  thinking: boolean | null;
  family: string | null;
  /** Is the model still registered and added to the instance? */
  available: boolean;
  reasoning_options: { type: string; values?: string[]; min?: number; max?: number } | null;
  reasoning_compatibility: ReasoningCompatibility | null;
  /** Hard reasoning bound (budget_tokens); false for toggle and effort. */
  can_bound_reasoning: boolean;
}

/** Capacity slot of the plan (slot where the operator designates a model). */
export interface ModelPlanSlot {
  id: string;
  label_key: string;
  qualities: string[];
  roles: string[];
  optional: boolean;
  /** Fallback slot (second chance not set -> main). */
  fallback_slot: string | null;
  selected: ModelPlanSelectionInfo | null;
}

/** Warning or error of the plan; `code` is stable and translated by the UI. */
export interface ModelPlanWarning {
  code: string;
  severity: "warning" | "error";
  slot_id: string | null;
  role: string | null;
  message: string;
  guidance: string | null;
}

/** State of a role with respect to the plan (read-only). */
export interface ModelPlanRole {
  role: string;
  slot_id: string;
  overridden: boolean;
  backend_id: string | null;
  model: string | null;
  /** Thinking currently stored on the role (`null` = no setting). */
  thinking: boolean | null;
  planned_backend_id: string | null;
  planned_model: string | null;
  /** Thinking projected by the slot (`null` = inherit/do not change). */
  planned_thinking: boolean | null;
  planned_slot_id: string | null;
  matches_plan: boolean;
}

export interface ModelPlan {
  slots: ModelPlanSlot[];
  overrides: Record<string, boolean>;
  roles: ModelPlanRole[];
  warnings: ModelPlanWarning[];
  second_chance_guidance: string;
}

/** Body of `PUT /api/llm/model-plan`: authoritative replacement, inert. */
export interface ModelPlanInput {
  slots: Record<string, ModelPlanSelection | null>;
  overrides: Record<string, boolean>;
}

export interface ModelPlanApply {
  applied_roles: string[];
  skipped_roles: string[];
  impacts: LlmRoleImpact[];
  warnings: ModelPlanWarning[];
}

export interface LlmSettingInfo {
  key: string;
  kind: string;
  default: unknown;
  value: unknown;
  minimum: number | null;
  maximum: number | null;
  choices: string[];
  order: number;
  restart: boolean;
  label_key: string;
  help_key: string;
}

export interface LlmSettings {
  settings: LlmSettingInfo[];
}

export interface LlmConfigVersions {
  current_version: number;
  versions: { version: number; changed_by: number | null; reason: string | null; created_at: string | null }[];
}

export interface LlmSecretsStatus {
  master_key_set: boolean;
  /** `ok` - `missing` - `placeholder` (example value) - `too_short`. */
  master_key_state: "ok" | "missing" | "placeholder" | "too_short";
  /** Minimum length required of the master key (parameter of the messages). */
  master_key_min_len: number;
  cipher_id: string | null;
}

/** Deprecated corpus of a work (D-M24): visual marking, optional rerun. */
export interface ConfigDrift {
  deprecated: boolean;
  stale_segments: number;
  stale_chapters: number;
  current_specs: string[];
  stale_specs: { spec: string; segments: number }[];
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Translation of the most common pydantic validation messages.
 *
 * The keys live in the interface bundle (section `strings`): the message
 * is displayed in the interface language, with its parameters.
 */
const VALIDATION_PATTERNS: Array<[RegExp, string]> = [
  [/^String should have at least (\d+) characters$/, "error.validation.min_length"],
  [/^String should have at most (\d+) characters$/, "error.validation.max_length"],
  [/^Input should be a valid integer$/, "error.validation.integer"],
  [/^Input should be a valid boolean$/, "error.validation.boolean"],
  [/^Field required$/, "error.validation.required"],
];

function translateValidation(msg: string): string {
  for (const [pattern, key] of VALIDATION_PATTERNS) {
    const match = msg.match(pattern);
    if (match) {
      return translateNow(key).replace("{count}", match[1] ?? "");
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
      // Pydantic validation errors: [{loc, msg, ...}, ...]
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
      // non-JSON body: keep the status
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

/** Multipart upload (work import, calibration): Content-Type carried by FormData. */
export async function apiUpload<T>(
  path: string,
  form: FormData,
  method: "POST" | "PUT" = "POST",
): Promise<T> {
  const headers = new Headers();
  const token = csrfToken();
  if (token) {
    headers.set("X-CSRF-Token", token);
  }
  const response = await fetch(`/api${path}`, {
    method,
    headers,
    body: form,
    credentials: "include",
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body: unknown = await response.json();
      detail = formatDetail(body, response.statusText);
    } catch {
      // non-JSON body
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

// ------------------------------------------------------------------ W6: import

export interface IngestionReport {
  work_id: string;
  title: string | null;
  chapter_count: number;
  segment_count: number;
  total_chars: number;
  holes: number[];
  duplicates: number[];
  truncated: number[];
  empty: number[];
  fatal: boolean;
  summary: string;
  encoding: string | null;
  fallback: string | null;
  renumbered: boolean;
  chapter_regex: string | null;
  warnings: string[];
}

// ------------------------------------------------------------------ E-5: author notes

export interface AuthorNoteInfo {
  id: number;
  chapter_index: number;
  text: string;
  cause: string;
}

export interface ChapterCut {
  line: number;
  number: number;
  text: string;
  position: number;
  chars: number;
}

export interface ChapterRuleSuggestion {
  pattern: string | null;
  examples: string[];
  valid: boolean;
  reason: string | null;
  reason_code: string | null;
  match_count: number;
  encoding: string | null;
  warnings: string[];
  uncovered: string[];
  holes: number[];
  cuts: ChapterCut[];
  long_chapters: number[];
  provenance: Record<string, string>;
}

// ------------------------------------------------------------------ W6: budget

export interface Budget {
  limit_usd: number;
  spent_usd: number;
  ratio: number;
  auto_status: string;
  operator_state: string;
  updated_at: string | null;
}

// ----------------------------------------------------------- live HUD

/** LLM request in flight in the web process (never a prompt or secret). */
export interface LiveLlmCall {
  /** Stable identifier of the entry (process-local registry). */
  id: string;
  role: string;
  model: string;
  run_id: string | null;
  backend_id: string | null;
  started_at: string;
  elapsed_ms: number;
  thinking: boolean | null;
  /** Phase in flight (`queued`, `rate_limited`, `running`) or terminal status. */
  status: string;
  /**
   * Persisted identifier `llm_calls.id` when known: the detail stays
   * resolvable through the table once the entry is evicted from the process-local registry.
   */
  llm_call_id: number | null;
}

/**
 * Read-only detail of an LLM call (debug opt-in).
 *
 * available=false with reason signals that the body was not captured
 * (debug disabled, request not attached yet, unknown call). truncated
 * signals a payload bounded to 1 MiB by the API.
 */export interface LiveLlmCallDetail {
  id: string;
  role: string;
  model: string;
  model_label: string | null;
  run_id: string | null;
  backend_id: string | null;
  thinking: boolean | null;
  status: string;
  started_at: string | null;
  elapsed_ms: number | null;
  cost_usd: number | null;
  request_payload: unknown;
  request_bytes: number | null;
  response_payload: unknown;
  response_bytes: number | null;
  cached: boolean | null;
  reasoning_note: string | null;
  available: boolean;
  reason: string | null;
  truncated: boolean;
}

export interface LiveLlm {
  /** In-flight requests only (the counter never counts completed ones). */
  count: number;
  calls: LiveLlmCall[];
  /** Recently completed calls: final status and frozen duration (bounded cache). */
  completed: LiveLlmCall[];
}

/** Active job joined to its work and its current progress. */
export interface LiveJob {
  id: number;
  work_id: string;
  work_title: string | null;
  stage: string;
  status: string;
  started_at: string | null;
  progress: JobProgress | null;
}

export interface LiveJobs {
  count: number;
  jobs: LiveJob[];
}

/** Interface language translation in progress (projected from its state). */
export interface LocaleJob {
  code: string;
  label: string;
  status: string;
  done: number;
  total: number;
  started_at: string | null;
  model: string;
  cost_usd: number;
}

/** Coverage of an interface language with respect to the English source bundle. */
export interface LocaleCoverage {
  code: string;
  label: string;
  origin: string;
  total: number;
  translated: number;
  missing: number;
  /** Bounded sample of missing keys (`section:key`), never text. */
  missing_keys: string[];
  /** The source changed since the last translation (state fingerprint). */
  source_changed: boolean;
  up_to_date: boolean;
}

export interface LocalesCoverage {
  locales: LocaleCoverage[];
  default_locale: string;
  source_total: number;
  /** Number of incomplete or stale languages (never the source language). */
  needs_update: number;
}

export interface LiveSnapshot {
  llm: LiveLlm;
  jobs: LiveJobs;
  /** Active interface language translations (process visibility). */
  locale_jobs: LocaleJob[];
}

export interface WorkArchive {
  work_id: string;
  archived: boolean;
  active_jobs: number;
  archive_dir: string | null;
  consequences: string[];
}

export interface WorkPurge {
  work_id: string;
  purged: boolean;
  deleted: Record<string, number>;
  kept: string[];
}

// ------------------------------------------------------------------ W6: system

export interface BackendHealth {
  id: string;
  name: string;
  ok: boolean;
  status_code: number | null;
  latency_ms: number | null;
  detail: string | null;
}

export interface ServiceHealth {
  name: string;
  ok: boolean;
  status: "ok" | "down" | "not_configured";
  detail: string | null;
  backends: BackendHealth[];
}

export interface Health {
  status: string;
  services: ServiceHealth[];
  checked_at: string;
}

export interface SessionInfo {
  id: number;
  created_at: string;
  expires_at: string;
  ip: string | null;
  user_agent: string | null;
  current: boolean;
}

// -------------------------------------------------------------- W6: provenance

export interface LlmCallDetail {
  id: number;
  run_id: string | null;
  role: string;
  model: string;
  prompt_version: string | null;
  bible_version: number | null;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
  latency_ms: number;
  cost_usd: number;
  idempotency_key: string | null;
  status: string;
  payload_ref: string | null;
  /** True when a debug body was captured at call time (`llm_debug_payloads`). */
  has_debug_payload: boolean;
  created_at: string;
}

/** Capped, sanitized debug bodies persisted for a historical LLM call. */
export interface LlmCallDebug {
  available: boolean;
  reason: string | null;
  request_payload: unknown;
  request_bytes: number | null;
  response_payload: unknown;
  response_bytes: number | null;
  /** Persisted reasoning levers (not only an active flag). */
  thinking: unknown;
  truncated: boolean;
}

export interface LlmCallPage {
  items: LlmCallDetail[];
  total: number;
  limit: number;
  offset: number;
}

export interface RunInfo {
  id: string;
  started_at: string;
  finished_at: string | null;
  models: Record<string, unknown> | null;
  prompts_version: string | null;
  bible_version: number | null;
  config: Record<string, unknown> | null;
  git_commit: string | null;
  status: string;
}

// -------------------------------------------------------------- W6: evaluation

export interface BenchContamination {
  segments_probed: number;
  substitution_drop: number;
  reconstruction_score: number;
  reconstructed_names: string[];
  is_witness: boolean;
  warnings: string[];
}

export interface BenchResult {
  work_id: string;
  chapters_tested: number;
  total_chapters: number;
  segments_tested: number;
  accepted: number;
  flagged: number;
  repairs: number;
  llm_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  duration_s: number;
  type_distribution: Record<string, number>;
  strata: Record<string, number>;
  est_cost_usd: number;
  est_duration_s: number;
  est_llm_calls: number;
  contamination: BenchContamination | null;
  is_witness: boolean;
  probe_llm_calls: number;
  probe_cost_usd: number;
  warnings: string[];
  job_id: number | null;
  finished_at: string | null;
}

export interface Agreement {
  n: number;
  accuracy: number;
  kappa: number | null;
  confusion: Record<string, Record<string, number>>;
}

export interface Calibration {
  suggested_threshold: number;
  operational_threshold: number;
  agreement: Agreement;
  report: string;
}

/** Uniform probe report (V-10a) as written by the CLI. */
export interface ProbeReportPayload {
  schema: string;
  schema_version: number;
  spec_version: string;
  probe: string;
  work: string;
  parameters: Record<string, unknown>;
  versions?: { probe: number; threshold_fixed_on: string | null };
  commit: string | null;
  timestamp: string;
  date: string;
  verdict: string;
  result?: {
    name: string;
    value: number | null;
    threshold: number | null;
    verdict: string;
    n: number;
    detail?: Record<string, unknown>;
    version: number;
    threshold_fixed_on: string | null;
  };
}

export interface ProbeReport {
  /** Date of the report file (YYYY-MM-DD, UTC). */
  date: string;
  report: ProbeReportPayload;
}

export interface ProbeReports {
  items: ProbeReport[];
}

// --------------------------------------------------------------- W7: analytics

export interface AnalyticsWindow {
  days: number;
  all_time: boolean;
  since: string | null;
  until: string;
}

export interface AnalyticsWorkVolumes {
  total: number;
  archived: number;
  active: number;
}

export interface AnalyticsChapterVolumes {
  total: number;
  ingested: number;
  translated: number;
  finalized: number;
  flagged: number;
  stale: number;
  translated_pct: number;
  finalized_pct: number;
}

export interface AnalyticsSegmentVolumes {
  total: number;
  translated: number;
  finalized: number;
  flagged: number;
  draft: number;
  coverage_pct: number;
  finalized_pct: number;
}

export interface AnalyticsEntityVolumes {
  total: number;
  aliases: number;
  decisions: number;
  unknown_gender: number;
}

export interface AnalyticsVolumes {
  scope: "all-time";
  works: AnalyticsWorkVolumes;
  chapters: AnalyticsChapterVolumes;
  segments: AnalyticsSegmentVolumes;
  entities: AnalyticsEntityVolumes;
}

export interface AnalyticsTranslationQuality {
  total: number;
  accepted: number;
  flagged: number;
  draft: number;
  rejected: number;
  superseded: number;
  performed: number;
}

export interface AnalyticsQaQuality {
  total: number;
  by_verdict: Record<string, number>;
  by_kind: Record<string, number>;
}

export interface AnalyticsSecondChance {
  attempted: number;
  repaired: number;
  flagged_original: number;
  repair_pct: number;
}

export interface AnalyticsQuality {
  scope: "window";
  translations: AnalyticsTranslationQuality;
  flagged_pct: number;
  qa: AnalyticsQaQuality;
  second_chance: AnalyticsSecondChance;
}

export interface AnalyticsCostTotals {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
  cost_usd: number;
  avg_latency_ms: number;
  max_latency_ms: number;
}

export interface AnalyticsCostBreakdown extends AnalyticsCostTotals {
  key: string;
}

export interface AnalyticsCost {
  window: AnalyticsWindow;
  totals: AnalyticsCostTotals;
  by_role: AnalyticsCostBreakdown[];
  by_model: AnalyticsCostBreakdown[];
  by_backend: AnalyticsCostBreakdown[];
  budget: Budget;
}

export interface AnalyticsJobs {
  total: number;
  by_status: Record<string, number>;
  succeeded: number;
  failed: number;
  canceled: number;
  avg_duration_s: number;
}

export interface AnalyticsRun {
  id: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  prompts_version: string | null;
  bible_version: number | null;
  git_commit: string | null;
}

export interface AnalyticsRuns {
  count: number;
  latest: AnalyticsRun | null;
  items: AnalyticsRun[];
}

export interface AnalyticsFailedJob {
  id: number;
  work_id: string;
  work_title: string | null;
  stage: string;
  status: string;
  error: string | null;
  finished_at: string | null;
}

export interface AnalyticsThroughput {
  scope: "window";
  jobs: AnalyticsJobs;
  runs: AnalyticsRuns;
  failed_jobs: AnalyticsFailedJob[];
}

export interface AnalyticsWorkRef {
  id: string;
  title: string;
}

export interface Analytics {
  generated_at: string;
  window: AnalyticsWindow;
  work: AnalyticsWorkRef | null;
  volumes: AnalyticsVolumes;
  quality: AnalyticsQuality;
  cost: AnalyticsCost;
  throughput: AnalyticsThroughput;
}

export interface AnalyticsResetResult {
  deleted: number;
  work_id: string | null;
}
