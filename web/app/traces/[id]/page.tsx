import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError, apiGet, type Dataset, type Page, type TraceDetail } from "@/lib/api";
import { fmtCost, fmtJson, fmtMs, fmtTime } from "@/lib/format";
import { IO, SpanTree } from "@/components/SpanTree";
import { StatusBadge } from "@/components/StatusBadge";
import { Notice } from "@/components/Notice";
import { first } from "@/lib/params";
import { addTraceToDataset } from "@/app/datasets/actions";

export default async function TracePage(props: PageProps<"/traces/[id]">) {
  const { id } = await props.params;
  const sp = await props.searchParams;
  let trace: TraceDetail;
  try {
    trace = await apiGet<TraceDetail>(`/v1/traces/${encodeURIComponent(id)}`);
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.status === 422)) notFound();
    throw e;
  }

  const datasets = await apiGet<Page<Dataset>>("/v1/datasets", { project_id: trace.project_id, limit: "100" });

  const stats: [string, string][] = [
    ["Started", fmtTime(trace.start_time)],
    ["Latency", fmtMs(trace.latency_ms)],
    ["Spans", String(trace.span_count)],
    ["Tokens", trace.total_tokens.toLocaleString()],
    ["Cost", fmtCost(trace.cost_usd)],
  ];

  return (
    <main className="mx-auto w-full max-w-6xl px-6 py-8">
      <Link href="/traces" className="text-sm text-zinc-500 hover:underline">
        ← Traces
      </Link>
      <div className="mt-2 flex items-center gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">{trace.name}</h1>
        <StatusBadge status={trace.status} />
      </div>
      <p className="mt-1 font-mono text-xs text-zinc-500">{trace.id}</p>
      <Notice msg={first(sp.msg)} error={first(sp.error)} />
      <form action={addTraceToDataset} className="mt-4 flex flex-wrap items-center gap-2 text-sm">
        <input type="hidden" name="trace_id" value={trace.id} />
        <select
          name="dataset_id"
          required
          defaultValue={first(sp.dataset) ?? ""}
          className="rounded border border-zinc-300 bg-white px-2 py-1 dark:border-zinc-700 dark:bg-zinc-900"
        >
          <option value="" disabled>
            {datasets.items.length ? "Dataset…" : "No datasets in this project"}
          </option>
          {datasets.items.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
        <button
          disabled={datasets.items.length === 0}
          className="rounded bg-zinc-900 px-3 py-1 text-white disabled:opacity-40 dark:bg-zinc-100 dark:text-zinc-900"
        >
          Add to dataset
        </button>
        <span className="text-xs text-zinc-500">input → item input, output → expected output</span>
      </form>

      <dl className="mt-6 grid grid-cols-2 gap-4 sm:grid-cols-5">
        {stats.map(([k, v]) => (
          <div key={k} className="rounded-lg p-3 ring-1 ring-zinc-200 dark:ring-zinc-800">
            <dt className="text-xs uppercase text-zinc-500">{k}</dt>
            <dd className="mt-1 text-sm font-medium tabular-nums">{v}</dd>
          </div>
        ))}
      </dl>

      {trace.error && (
        <pre className="mt-6 whitespace-pre-wrap rounded bg-red-50 p-3 text-sm text-red-700">{trace.error}</pre>
      )}

      <section className="mt-8 grid gap-4 md:grid-cols-2 text-xs">
        <IO label="Input" value={trace.input} />
        <IO label="Output" value={trace.output} />
      </section>

      <section className="mt-8">
        <h2 className="mb-2 text-sm font-medium uppercase text-zinc-500">Span tree</h2>
        <div className="rounded-lg px-3 ring-1 ring-zinc-200 dark:ring-zinc-800">
          <SpanTree spans={trace.spans} traceStart={trace.start_time} traceLatency={trace.latency_ms} />
        </div>
      </section>

      {trace.metadata && Object.keys(trace.metadata).length > 0 && (
        <section className="mt-8 text-xs">
          <h2 className="mb-2 text-sm font-medium uppercase text-zinc-500">Metadata</h2>
          <pre className="rounded bg-zinc-50 p-2 font-mono dark:bg-zinc-900">{fmtJson(trace.metadata)}</pre>
        </section>
      )}
    </main>
  );
}
