import type { Span } from "@/lib/api";
import { fmtCost, fmtJson, fmtMs } from "@/lib/format";
import { StatusBadge } from "./StatusBadge";

interface Node {
  span: Span;
  children: Node[];
}

/** Build a forest from parent ids. Spans whose parent is missing become roots. */
function buildTree(spans: Span[]): Node[] {
  const nodes = new Map(spans.map((s) => [s.id, { span: s, children: [] as Node[] }]));
  const roots: Node[] = [];
  for (const node of nodes.values()) {
    const parent = node.span.parent_span_id ? nodes.get(node.span.parent_span_id) : undefined;
    (parent ? parent.children : roots).push(node);
  }
  return roots;
}

const KIND_COLORS: Record<string, string> = {
  llm: "bg-violet-500",
  retrieval: "bg-sky-500",
  tool: "bg-amber-500",
  embedding: "bg-teal-500",
  span: "bg-zinc-400",
};

function Row({ node, depth, t0, total }: { node: Node; depth: number; t0: number; total: number }) {
  const s = node.span;
  const start = new Date(s.start_time).getTime() - t0;
  const left = total > 0 ? Math.max(0, (start / total) * 100) : 0;
  const width = total > 0 ? Math.max(0.5, ((s.latency_ms ?? 0) / total) * 100) : 100;
  const tokens = (s.prompt_tokens ?? 0) + (s.completion_tokens ?? 0);
  return (
    <li>
      <details className="group border-b border-zinc-100 dark:border-zinc-800">
        <summary className="grid cursor-pointer grid-cols-[minmax(0,2fr)_minmax(0,3fr)_6rem] items-center gap-4 py-2 text-sm hover:bg-zinc-50 dark:hover:bg-zinc-900">
          <span className="flex items-center gap-2 truncate" style={{ paddingLeft: depth * 16 }}>
            <span className={`h-2 w-2 shrink-0 rounded-full ${KIND_COLORS[s.kind] ?? KIND_COLORS.span}`} />
            <span className="truncate font-medium">{s.name}</span>
            <span className="text-xs text-zinc-500">{s.kind}</span>
            {s.status === "error" && <StatusBadge status="error" />}
          </span>
          <span className="relative h-2 rounded bg-zinc-100 dark:bg-zinc-800">
            <span
              className={`absolute h-2 rounded ${KIND_COLORS[s.kind] ?? KIND_COLORS.span}`}
              style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%` }}
            />
          </span>
          <span className="text-right tabular-nums text-zinc-600">{fmtMs(s.latency_ms)}</span>
        </summary>
        <div className="space-y-3 bg-zinc-50 px-4 py-3 text-xs dark:bg-zinc-900">
          {(s.model || tokens > 0 || s.cost_usd) && (
            <p className="text-zinc-600">
              {s.model && <>model <b>{s.model}</b> · </>}
              tokens {s.prompt_tokens ?? 0} in / {s.completion_tokens ?? 0} out · cost {fmtCost(s.cost_usd)}
              {s.retry_wait_ms ? (
                <>
                  {" "}
                  · model {fmtMs(s.model_latency_ms)} + rate-limit/retry wait {fmtMs(s.retry_wait_ms)}
                </>
              ) : null}
            </p>
          )}
          {s.error && <pre className="whitespace-pre-wrap text-red-700">{s.error}</pre>}
          <IO label="Input" value={s.input} />
          <IO label="Output" value={s.output} />
        </div>
      </details>
      {node.children.length > 0 && (
        <ul>
          {node.children.map((c) => (
            <Row key={c.span.id} node={c} depth={depth + 1} t0={t0} total={total} />
          ))}
        </ul>
      )}
    </li>
  );
}

export function IO({ label, value }: { label: string; value: unknown }) {
  return (
    <div>
      <div className="mb-1 font-medium uppercase tracking-wide text-zinc-500">{label}</div>
      <pre className="max-h-80 overflow-auto whitespace-pre-wrap rounded bg-white p-2 font-mono ring-1 ring-zinc-200 dark:bg-black dark:ring-zinc-800">
        {fmtJson(value)}
      </pre>
    </div>
  );
}

export function SpanTree({ spans, traceStart, traceLatency }: { spans: Span[]; traceStart: string; traceLatency: number | null }) {
  if (spans.length === 0) return <p className="text-sm text-zinc-500">No spans recorded.</p>;
  const t0 = new Date(traceStart).getTime();
  const spanEnd = Math.max(...spans.map((s) => new Date(s.start_time).getTime() - t0 + (s.latency_ms ?? 0)));
  const total = Math.max(traceLatency ?? 0, spanEnd);
  return (
    <ul>
      {buildTree(spans).map((n) => (
        <Row key={n.span.id} node={n} depth={0} t0={t0} total={total} />
      ))}
    </ul>
  );
}
