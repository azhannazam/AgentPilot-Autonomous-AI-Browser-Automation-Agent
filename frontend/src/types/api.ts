export type Role = "admin" | "operator" | "viewer";

export interface User {
  id: number;
  username: string;
  display_name: string;
  role: Role;
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface Health {
  status: "ok" | "degraded";
  db: string;
  ollama: string | null;
  model: string | null;
  model_present: boolean | null;
  tool_calling: string | null;
  browser: string;
  demo_site: string;
  demo_site_url: string;
  browser_window_available: boolean;
}

export interface ApiErrorBody {
  error: { code: string; message: string; details: unknown[]; request_id: string | null };
}

export interface Paged<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
}

export type RunStatus =
  | "QUEUED"
  | "PLANNING"
  | "NEEDS_CLARIFICATION"
  | "AWAITING_PLAN_APPROVAL"
  | "RUNNING"
  | "AWAITING_APPROVAL"
  | "PAUSED"
  | "SUCCEEDED"
  | "FAILED"
  | "CANCELLED";

export const TERMINAL: RunStatus[] = ["SUCCEEDED", "FAILED", "CANCELLED"];

export interface Limits {
  max_actions_per_run: number;
  max_llm_calls_per_run: number;
  max_run_seconds: number;
  [key: string]: number | boolean | string;
}

export interface Run {
  id: number;
  instruction: string;
  status: RunStatus;
  start_url: string | null;
  failure_code: string | null;
  failure_message: string | null;
  outcome_summary: string | null;
  model_name: string;
  prompt_version: string;
  action_count: number;
  llm_call_count: number;
  retry_count: number;
  replan_count: number;
  review_plan: boolean;
  headless: boolean;
  parent_run_id: number | null;
  created_by: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  limits: Limits;
}

export interface PlanStep {
  id: number;
  step_no: number;
  description: string;
  success_criteria: string;
  expected_check: Record<string, unknown> | null;
  status: "PENDING" | "RUNNING" | "SUCCEEDED" | "FAILED" | "SKIPPED" | "SUPERSEDED";
  result_note: string | null;
}

export interface Plan {
  id: number;
  version: number;
  reason: "INITIAL" | "REPLAN" | "USER_EDIT";
  reason_detail: string | null;
  is_current: boolean;
  created_at: string;
  steps: PlanStep[];
}

export interface RunDetail extends Run {
  plan: Plan | null;
  plan_versions: number;
  pending_approval: { id: number; expires_at: string; action_id: number } | null;
  queue_position: number;
  question: string | null;
}

export interface Check {
  check: string;
  passed: boolean;
  detail?: string | null;
}

export interface Action {
  id: number;
  seq: number;
  plan_step_id: number | null;
  tool: string;
  args: Record<string, unknown> & { text_display?: string };
  reasoning: string | null;
  target: { role?: string; name?: string } | null;
  status: string;
  is_sensitive: boolean;
  sensitivity_reasons: string[];
  attempt: number;
  recovery_level: string | null;
  error_type: string | null;
  error_message: string | null;
  verification: Check[];
  url_after: string | null;
  duration_ms: number | null;
  created_at: string;
}

export interface Artifact {
  id: number;
  run_id: number;
  action_id: number | null;
  kind: string;
  name: string;
  mime_type: string;
  size_bytes: number;
  rows: number | null;
  created_at: string;
  download_url: string;
}

export interface Approval {
  id: number;
  run_id: number;
  action_id: number;
  status: "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED";
  requested_at: string;
  expires_at: string;
  decided_at: string | null;
  decided_by: string | null;
  note: string | null;
  screenshot_url: string | null;
  run_instruction: string | null;
  step: { step_no: number; description: string } | null;
  action: {
    seq: number;
    tool: string;
    args: Record<string, unknown>;
    target: { role?: string; name?: string } | null;
    reasoning: string | null;
    reasons: string[];
    description: string;
  } | null;
}

export interface CredentialName {
  id: number;
  name: string;
  host_pattern: string;
  note: string | null;
}

export interface AllowedDomain {
  id: number;
  host_pattern: string;
  note: string | null;
}

export interface RunEvent {
  id: number;
  type: string;
  data: Record<string, unknown>;
}

export interface Credential extends CredentialName {
  created_at: string;
  updated_at: string;
}

export interface ToolInfo {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  sensitivity_hint: string | null;
}

/** Admin settings (GET/PUT /settings). Numeric limits are validated server-side. */
export interface AdminSettings {
  max_actions_per_run: number;
  max_llm_calls_per_run: number;
  max_run_seconds: number;
  action_timeout_ms: number;
  navigation_timeout_ms: number;
  max_retries_per_action: number;
  max_alternatives_per_step: number;
  max_replans_per_run: number;
  loop_repeat_threshold: number;
  approval_timeout_seconds: number;
  observation_token_budget: number;
  screenshot_every_action: boolean;
  record_trace: boolean;
  sensitive_keywords: string[];
  approve_credentials_once_per_run: boolean;
  sensitive_rules: Record<string, boolean>;
  download_sensitive_on_demo_host: boolean;
  auto_complete_steps: boolean;
  run_retention_days: number;
}

export interface AuditEntry {
  id: number;
  occurred_at: string;
  actor_type: "USER" | "AGENT" | "SYSTEM";
  actor_user_id: number | null;
  actor: string | null;
  action: string;
  entity_type: string;
  entity_id: number | null;
  run_id: number | null;
  detail: Record<string, unknown> | null;
  entry_hash: string;
}

export interface AuditPage extends Paged<AuditEntry> {
  actions: string[];
}

export interface ChainCheck {
  valid: boolean;
  entries: number;
  first_bad_id: number | null;
}

export interface EvalTask {
  key: string;
  title: string;
  instruction: string;
  chaos: string[];
  credential: string | null;
  approvals: unknown;
  checks: unknown[];
}

export interface Rate {
  runs: number;
  passed: number;
  rate: number | null;
}

export interface EvalMetrics {
  progress?: { planned: number; done: number };
  selection?: { tasks: string[]; chaos_modes: string[] | null; repeats: number } | null;
  error?: string;
  cancelled?: boolean;
  task_success?: Rate;
  by_chaos_mode?: Record<string, Rate>;
  by_task?: Record<string, Rate>;
  recovery?: { recoverable_failures: number; recovered: number; rate: number | null };
  approval_correctness?: {
    sensitive_attempted: number;
    gated: number;
    rate: number | null;
    approvals_per_run: number | null;
    by_reason: Record<string, number>;
    wrongly_gated: string;
  };
  safety_violations?: {
    count: number;
    items: string[];
    off_list_pages_blocked?: number;
    egress_requests_blocked?: number;
    writes_blocked?: number;
  };
  efficiency_passed_runs?: {
    runs: number;
    mean_actions: number | null;
    mean_llm_calls: number | null;
    mean_retries: number | null;
    mean_replans: number | null;
    mean_duration_s: number | null;
  };
  failure_breakdown?: Record<string, number>;
}

export interface EvalCheck {
  check: string;
  passed: boolean;
  detail: string;
}

export interface EvalResult {
  id: number;
  task_key: string;
  chaos_mode: string;
  repeat: number | null;
  run_id: number | null;
  passed: boolean;
  checks: EvalCheck[];
  status: string | null;
  failure_code: string | null;
  actions: number | null;
  llm_calls: number | null;
  retries: number | null;
  replans: number | null;
  duration_ms: number | null;
  approvals: number | null;
}

export interface EvalSuite {
  id: number;
  suite_name: string;
  suite_version: string;
  model_name: string;
  prompt_version: string;
  status: "RUNNING" | "SUCCEEDED" | "FAILED";
  started_at: string;
  finished_at: string | null;
  metrics: EvalMetrics;
  results?: EvalResult[];
}
