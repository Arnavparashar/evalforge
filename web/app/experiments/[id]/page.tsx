import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError, apiGet, type Experiment, type ExperimentItem, type Page } from "@/lib/api";
import { fmtCost, fmtJson, fmtMs, fmtScore, fmtTime } from "@/lib/format";
import { first } from "@/lib/params";
import { ExperimentStatus } from "@/components/ExperimentStatus";

const LIMIT = 50;
const cell = "max-w-xs whitespace-pre-wrap break-words px-3 py-2 align-top text-xs";

export default async function ExperimentPage(props: PageProps<"/experiments/[id]">) {
  const { id } = await props.params;
  const sp = await props.searchParams;
  const page = Math.max(1, Number(first(sp.page)) || 1);
  let exp: Experiment;
  try {
    exp = await apiGet<Experiment>(`/v1/experiments/${encodeURIComponent(id)}`);
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.status === 422)) notFound();
    throw e;
  }
  const items = await apiGet<Page<ExperimentItem>>(`/v1/experiments/${id}/items`, {
    page: String(page),
    limit: String(LIMIT),
  });
  const s = exp.summary;
  const pages = Math.max(1, Math.ceil(items.total / LIMIT));
  const stats: [string, string][] = [
    ["Done", `${s.counts.done}/${s.counts.total}${s.counts.error ? ` · ${s.counts.error} errors` : ""}`],
    ...exp.scorers.map((k): [string, string] => [k, fmtScore(s.scores[k]?.mean)]),
    ["Model latency (mean / p95)", `${fmtMs(s.mean_model_latency_ms)} / ${fmtMs(s.p95_model_latency_ms)}`],
    ["Rate-limit wait (total)", fmtMs(s.total_retry_wait_ms)],
    ["Tokens", s.total_tokens.toLocaleString()],
    ["Cost", s.total_cost_usd === null ? "unknown" : fmtCost(s.total_cost_usd)],
    ["Mean output words", s.mean_output_words === null ? "–" : s.mean_output_words.toFixed(1)],
  ];

  return (
    <main className="mx-auto w-full max-w-6xl px-6 py-8">
      <Link href="/experiments" className="text-sm text-zinc-500 hover:underline">← Experiments</Link>
      <div className="mt-2 flex items-center gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">{exp.name}</h1>
        <ExperimentStatus status={exp.status} />
      </div>
      <p className="mt-1 font-mono text-xs text-zinc-500">
        {exp.target} {JSON.stringify(exp.target_config)} · concurrency {exp.concurrency} · created {fmtTime(exp.created_at)}
      </p>
      {exp.error && <pre className="mt-4 whitespace-pre-wrap rounded bg-red-50 p-3 text-sm text-red-700">{exp.error}</pre>}

      <dl className="mt-6 grid grid-cols-2 gap-3 sm:grid-cols-4">
        {stats.map(([k, v]) => (
          <div key={k} className="rounded-lg p-3 ring-1 ring-zinc-200 dark:ring-zinc-800">
            <dt className="text-xs uppercase text-zinc-500">{k}</dt>
            <dd className="mt-1 text-sm font-medium tabular-nums">{v}</dd>
          </div>
        ))}
      </dl>

      <div className="mt-8 overflow-x-auto rounded-lg ring-1 ring-zinc-200 dark:ring-zinc-800">
        <table className="w-full text-left text-sm">
          <thead className="bg-zinc-50 text-xs uppercase text-zinc-500 dark:bg-zinc-900">
            <tr>
              <th className="px-3 py-2">#</th>
              <th className="px-3 py-2">Input</th>
              <th className="px-3 py-2">Expected</th>
              <th className="px-3 py-2">Output</th>
              {exp.scorers.map((k) => (
                <th key={k} className="px-3 py-2 text-right">{k}</th>
              ))}
              <th className="px-3 py-2 text-right">Model ms</th>
            </tr>
          </thead>
          <tbody>
            {items.items.map((it) => (
              <tr key={it.id} className="border-t border-zinc-100 dark:border-zinc-800">
                <td className="px-3 py-2 align-top tabular-nums text-zinc-500">
                  {it.position + 1}
                  {it.status !== "done" && <div className="text-xs">{it.status}</div>}
                </td>
                <td className={cell}>{fmtJson(it.input)}</td>
                <td className={`${cell} text-zinc-500`}>{fmtJson(it.expected_output)}</td>
                <td className={cell}>
                  {it.error ? <span className="text-red-600">{it.error}</span> : fmtJson(it.output)}
                </td>
                {exp.scorers.map((k) => (
                  <td key={k} className="px-3 py-2 text-right align-top tabular-nums" title={it.score_details?.[k]?.rationale ?? it.score_details?.[k]?.error ?? ""}>
                    {fmtScore(it.scores?.[k])}
                  </td>
                ))}
                <td className="px-3 py-2 text-right align-top tabular-nums text-zinc-600">{fmtMs(it.model_latency_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="mt-4 flex items-center justify-between text-sm">
          {page > 1 ? <Link href={`/experiments/${id}?page=${page - 1}`} className="hover:underline">← Prev</Link> : <span />}
          <span className="text-zinc-500">Page {page} of {pages}</span>
          {page < pages ? <Link href={`/experiments/${id}?page=${page + 1}`} className="hover:underline">Next →</Link> : <span />}
        </div>
      )}
    </main>
  );
}
