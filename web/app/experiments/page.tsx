import Link from "next/link";
import { apiGet, type Experiment, type Page, type Project } from "@/lib/api";
import { fmtCost, fmtMs, fmtScore, fmtTime } from "@/lib/format";
import { first } from "@/lib/params";
import { ExperimentStatus } from "@/components/ExperimentStatus";

const LIMIT = 50;
const select = "rounded border border-zinc-300 bg-white px-2 py-1 dark:border-zinc-700 dark:bg-zinc-900";
const button = "rounded bg-zinc-900 px-3 py-1 text-white dark:bg-zinc-100 dark:text-zinc-900";

export default async function ExperimentsPage(props: PageProps<"/experiments">) {
  const sp = await props.searchParams;
  const project = first(sp.project);
  const page = Math.max(1, Number(first(sp.page)) || 1);
  const [projects, exps] = await Promise.all([
    apiGet<Page<Project>>("/v1/projects", { limit: "100" }),
    apiGet<Page<Experiment>>("/v1/experiments", { project_id: project, page: String(page), limit: String(LIMIT) }),
  ]);
  const scorers = [...new Set(exps.items.flatMap((e) => e.scorers))];
  const pages = Math.max(1, Math.ceil(exps.total / LIMIT));
  const href = (p: number) => `/experiments?${new URLSearchParams({ ...(project ? { project } : {}), page: String(p) })}`;

  return (
    <main className="mx-auto w-full max-w-6xl px-6 py-8">
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Experiments</h1>
          <p className="text-sm text-zinc-500">{exps.total.toLocaleString()} total · run with <code>make experiment VERSION=A NAME=A-1</code></p>
        </div>
        <form className="flex items-center gap-2 text-sm" action="/experiments">
          <select name="project" defaultValue={project ?? ""} className={select}>
            <option value="">All projects</option>
            {projects.items.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
          <button className={button}>Filter</button>
        </form>
      </div>

      <form action="/compare" className="mb-6 flex flex-wrap items-center gap-2 text-sm">
        <span className="text-zinc-500">Compare</span>
        <select name="base" required defaultValue="" className={select}>
          <option value="" disabled>Base…</option>
          {exps.items.map((e) => (
            <option key={e.id} value={e.id}>{e.name}</option>
          ))}
        </select>
        <span className="text-zinc-500">vs</span>
        <select name="candidate" required defaultValue="" className={select}>
          <option value="" disabled>Candidate…</option>
          {exps.items.map((e) => (
            <option key={e.id} value={e.id}>{e.name}</option>
          ))}
        </select>
        <button className={button}>Compare</button>
      </form>

      <div className="overflow-x-auto rounded-lg ring-1 ring-zinc-200 dark:ring-zinc-800">
        <table className="w-full text-left text-sm">
          <thead className="bg-zinc-50 text-xs uppercase text-zinc-500 dark:bg-zinc-900">
            <tr>
              <th className="px-3 py-2">Name</th>
              <th className="px-3 py-2">Target</th>
              <th className="px-3 py-2">Status</th>
              <th className="px-3 py-2 text-right">Done</th>
              {scorers.map((s) => (
                <th key={s} className="px-3 py-2 text-right">{s}</th>
              ))}
              <th className="px-3 py-2 text-right">Model latency</th>
              <th className="px-3 py-2 text-right">Cost</th>
              <th className="px-3 py-2">Created</th>
            </tr>
          </thead>
          <tbody>
            {exps.items.map((e) => (
              <tr key={e.id} className="border-t border-zinc-100 dark:border-zinc-800">
                <td className="px-3 py-2">
                  <Link href={`/experiments/${e.id}`} className="font-medium hover:underline">{e.name}</Link>
                </td>
                <td className="px-3 py-2 font-mono text-xs text-zinc-600">
                  {e.target} {Object.keys(e.target_config).length > 0 && JSON.stringify(e.target_config).slice(0, 40)}
                </td>
                <td className="px-3 py-2"><ExperimentStatus status={e.status} /></td>
                <td className="px-3 py-2 text-right tabular-nums">
                  {e.summary.counts.done}/{e.summary.counts.total}
                  {e.summary.counts.error > 0 && <span className="text-red-600"> ({e.summary.counts.error} err)</span>}
                </td>
                {scorers.map((s) => (
                  <td key={s} className="px-3 py-2 text-right tabular-nums">{fmtScore(e.summary.scores[s]?.mean)}</td>
                ))}
                <td className="px-3 py-2 text-right tabular-nums">{fmtMs(e.summary.mean_model_latency_ms)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{fmtCost(e.summary.total_cost_usd)}</td>
                <td className="px-3 py-2 text-zinc-600">{fmtTime(e.created_at)}</td>
              </tr>
            ))}
            {exps.items.length === 0 && (
              <tr>
                <td colSpan={7 + scorers.length} className="px-3 py-6 text-center text-zinc-500">No experiments yet.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="mt-4 flex items-center justify-between text-sm">
          {page > 1 ? <Link href={href(page - 1)} className="hover:underline">← Prev</Link> : <span />}
          <span className="text-zinc-500">Page {page} of {pages}</span>
          {page < pages ? <Link href={href(page + 1)} className="hover:underline">Next →</Link> : <span />}
        </div>
      )}
    </main>
  );
}
