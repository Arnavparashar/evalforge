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
  status: Status;
  error: string | null;
}

export interface TraceDetail extends TraceSummary {
  input: unknown;
  output: unknown;
  metadata: Record<string, unknown> | null;
  spans: Span[];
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
