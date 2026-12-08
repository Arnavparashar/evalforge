import Link from "next/link";
import { apiGet, type Page, type Project, type TraceSummary } from "@/lib/api";
import { fmtCost, fmtMs, fmtTime } from "@/lib/format";
import { StatusBadge } from "@/components/StatusBadge";

const LIMIT = 50;

function first(v: string | string[] | undefined): string | undefined {
  return Array.isArray(v) ? v[0] : v;
}

export default async function TracesPage(props: PageProps<"/traces">) {
  const sp = await props.searchParams;
  const project = first(sp.project);
  const page = Math.max(1, Number(first(sp.page)) || 1);

  const [projects, traces] = await Promise.all([
    apiGet<Page<Project>>("/v1/projects", { limit: "100" }),
    apiGet<Page<TraceSummary>>("/v1/traces", {
      project_id: project,
      page: String(page),
      limit: String(LIMIT),
    }),
  ]);
  const names = new Map(projects.items.map((p) => [p.id, p.name]));
  const pages = Math.max(1, Math.ceil(traces.total / LIMIT));
  const href = (p: number) => `/traces?${new URLSearchParams({ ...(project ? { project } : {}), page: String(p) })}`;

  return (
    <main className="mx-auto w-full max-w-6xl px-6 py-8">
      <div className="mb-6 flex items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Traces</h1>
          <p className="text-sm text-zinc-500">{traces.total.toLocaleString()} total</p>
        </div>
        <form className="flex items-center gap-2 text-sm" action="/traces">
          <label htmlFor="project" className="text-zinc-500">
            Project
          </label>
          <select
            id="project"
            name="project"
            defaultValue={project ?? ""}
            className="rounded border border-zinc-300 bg-white px-2 py-1 dark:border-zinc-700 dark:bg-zinc-900"
          >
            <option value="">All projects</option>
            {projects.items.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          <button className="rounded bg-zinc-900 px-3 py-1 text-white dark:bg-zinc-100 dark:text-zinc-900">
            Filter
          </button>
        </form>
      </div>

      <div className="overflow-x-auto rounded-lg ring-1 ring-zinc-200 dark:ring-zinc-800">
        <table className="w-full text-left text-sm">
          <thead className="bg-zinc-50 text-xs uppercase text-zinc-500 dark:bg-zinc-900">
            <tr>
              <th className="px-3 py-2">Name</th>
              <th className="px-3 py-2">Project</th>
              <th className="px-3 py-2">Started</th>
              <th className="px-3 py-2 text-right">Latency</th>
              <th className="px-3 py-2 text-right">Spans</th>
              <th className="px-3 py-2 text-right">Tokens</th>
              <th className="px-3 py-2 text-right">Cost</th>
              <th className="px-3 py-2">Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {traces.items.map((t) => (
              <tr key={t.id} className="hover:bg-zinc-50 dark:hover:bg-zinc-900">
                <td className="px-3 py-2 font-medium">
                  <Link href={`/traces/${t.id}`} className="hover:underline">
                    {t.name}
                  </Link>
                </td>
                <td className="px-3 py-2 text-zinc-600">{names.get(t.project_id) ?? "–"}</td>
                <td className="px-3 py-2 tabular-nums text-zinc-600">{fmtTime(t.start_time)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{fmtMs(t.latency_ms)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{t.span_count}</td>
                <td className="px-3 py-2 text-right tabular-nums">{t.total_tokens.toLocaleString()}</td>
                <td className="px-3 py-2 text-right tabular-nums">{fmtCost(t.cost_usd)}</td>
                <td className="px-3 py-2">
                  <StatusBadge status={t.status} />
                </td>
              </tr>
            ))}
            {traces.items.length === 0 && (
              <tr>
                <td colSpan={8} className="px-3 py-10 text-center text-zinc-500">
                  No traces yet. Send some with the SDK (see <code>make load-traces</code>).
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <nav className="mt-4 flex items-center justify-between text-sm" aria-label="Pagination">
        <span className="text-zinc-500">
          Page {page} of {pages}
        </span>
        <div className="flex gap-2">
          {page > 1 ? (
            <Link href={href(page - 1)} className="rounded px-3 py-1 ring-1 ring-zinc-300 hover:bg-zinc-50 dark:ring-zinc-700">
              ← Previous
            </Link>
          ) : null}
          {page < pages ? (
            <Link href={href(page + 1)} className="rounded px-3 py-1 ring-1 ring-zinc-300 hover:bg-zinc-50 dark:ring-zinc-700">
              Next →
            </Link>
          ) : null}
        </div>
      </nav>
    </main>
  );
}
