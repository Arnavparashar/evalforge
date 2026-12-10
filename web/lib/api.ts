// Server-side client for the Evalforge API. Pages are server components, so the API's
// internal compose URL is used and nothing is exposed to the browser.

export type Status = "ok" | "error";

export interface Page<T> {
  items: T[];
  page: number;
  limit: number;
  total: number;
}

export interface Project {
  id: string;
  name: string;
  created_at: string;
}

export interface TraceSummary {
  id: string;
  project_id: string;
  name: string;
  start_time: string;
  end_time: string | null;
  latency_ms: number | null;
  status: Status;
  error: string | null;
  span_count: number;
  total_tokens: number;
  cost_usd: number;
}

export interface Span {
  id: string;
  trace_id: string;
  parent_span_id: string | null;
  name: string;
  kind: string;
  input: unknown;
  output: unknown;
  metadata: Record<string, unknown> | null;
  model: string | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  cost_usd: number | null;
  start_time: string;
  end_time: string | null;
  latency_ms: number | null;
  retry_wait_ms: number | null;
  model_latency_ms: number | null;
  status: Status;
  error: string | null;
}

export interface TraceDetail extends TraceSummary {
  input: unknown;
  output: unknown;
  metadata: Record<string, unknown> | null;
  spans: Span[];
}

export interface Dataset {
  id: string;
  project_id: string;
  name: string;
  description: string | null;
  created_at: string;
  latest_version: number | null;
  item_count: number;
}

export interface DatasetVersion {
  id: string;
  dataset_id: string;
  version: number;
  item_count: number;
  note: string | null;
  created_at: string;
}

export interface DatasetItem {
  id: string;
  item_key: string;
  position: number;
  input: unknown;
  expected_output: unknown;
  metadata: Record<string, unknown> | null;
  source_trace_id: string | null;
}

export interface ScoreStat {
  mean: number | null;
  n: number;
}

export interface Summary {
  counts: Record<string, number>;
  scores: Record<string, ScoreStat>;
  total_cost_usd: number | null;
  total_tokens: number;
  mean_latency_ms: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  mean_model_latency_ms: number | null;
  p50_model_latency_ms: number | null;
  p95_model_latency_ms: number | null;
  total_retry_wait_ms: number;
  mean_output_words: number | null;
}

export interface Experiment {
  id: string;
  project_id: string;
  dataset_id: string;
  dataset_version_id: string;
  name: string;
  target: string;
  target_config: Record<string, unknown>;
  scorers: string[];
  concurrency: number;
  status: string;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  summary: Summary;
}

export interface ExperimentItem {
  id: string;
  item_key: string;
  position: number;
  status: string;
  attempts: number;
  input: unknown;
  expected_output: unknown;
  output: unknown;
  error: string | null;
  scores: Record<string, number> | null;
  score_details: Record<string, { rationale?: string; cached?: boolean; error?: string }> | null;
  model: string | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  cost_usd: number | null;
  latency_ms: number | null;
  retry_wait_ms: number | null;
  model_latency_ms: number | null;
}

export interface ScorerDelta {
  scorer: string;
  n: number;
  base_mean: number | null;
  candidate_mean: number | null;
  delta: number | null;
  regressed_items: number;
  improved_items: number;
  flagged: boolean;
}

export interface ItemDiff {
  item_key: string;
  position: number;
  input: unknown;
  expected_output: unknown;
  base: ExperimentItem | null;
  candidate: ExperimentItem | null;
  regressions: string[];
  improvements: string[];
  verdict_changed: string[];
}

export interface Comparison {
  base: Experiment;
  candidate: Experiment;
  threshold: number;
  item_threshold: number;
  scorers: ScorerDelta[];
  verdict_changes: Record<string, { pass_to_fail: number; fail_to_pass: number }>;
  deltas: Record<string, number | null>;
  regressed: boolean;
  items: Page<ItemDiff>;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

const BASE = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

export async function apiGet<T>(path: string, params?: Record<string, string | undefined>) {
  const url = new URL(path, BASE);
  for (const [k, v] of Object.entries(params ?? {})) if (v) url.searchParams.set(k, v);
  const res = await fetch(url, { cache: "no-store" });
  if (!res.ok) throw new ApiError(res.status, `${res.status} ${await res.text()}`);
  return (await res.json()) as T;
}

/** POST to the API; resolves to the JSON body, or throws ApiError with the API's `detail`. */
export async function apiPost<T>(
  path: string,
  body: BodyInit | object,
  params?: Record<string, string | undefined>,
) {
  const url = new URL(path, BASE);
  for (const [k, v] of Object.entries(params ?? {})) if (v) url.searchParams.set(k, v);
  const raw = typeof body === "string" || body instanceof Blob;
  const res = await fetch(url, {
    method: "POST",
    body: raw ? body : JSON.stringify(body),
    headers: { "content-type": raw ? "application/octet-stream" : "application/json" },
    cache: "no-store",
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = data?.detail;
    const msg = typeof detail === "string" ? detail : detail ? JSON.stringify(detail) : res.statusText;
    throw new ApiError(res.status, msg);
  }
  return data as T;
}
