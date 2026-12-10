import Link from "next/link";
import { apiGet, type Dataset, type Page, type Project } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { first } from "@/lib/params";
import { Notice } from "@/components/Notice";
import { createDataset } from "./actions";

const LIMIT = 50;
const input = "rounded border border-zinc-300 bg-white px-2 py-1 dark:border-zinc-700 dark:bg-zinc-900";
const button = "rounded bg-zinc-900 px-3 py-1 text-white dark:bg-zinc-100 dark:text-zinc-900";

export default async function DatasetsPage(props: PageProps<"/datasets">) {
  const sp = await props.searchParams;
  const project = first(sp.project);
  const page = Math.max(1, Number(first(sp.page)) || 1);
  const [projects, datasets] = await Promise.all([
    apiGet<Page<Project>>("/v1/projects", { limit: "100" }),
    apiGet<Page<Dataset>>("/v1/datasets", { project_id: project, page: String(page), limit: String(LIMIT) }),
  ]);
  const names = new Map(projects.items.map((p) => [p.id, p.name]));
  const pages = Math.max(1, Math.ceil(datasets.total / LIMIT));
  const href = (p: number) => `/datasets?${new URLSearchParams({ ...(project ? { project } : {}), page: String(p) })}`;

  return (
    <main className="mx-auto w-full max-w-6xl px-6 py-8">
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Datasets</h1>
          <p className="text-sm text-zinc-500">{datasets.total.toLocaleString()} total</p>
        </div>
        <form className="flex items-center gap-2 text-sm" action="/datasets">
          <label htmlFor="project" className="text-zinc-500">Project</label>
          <select id="project" name="project" defaultValue={project ?? ""} className={input}>
            <option value="">All projects</option>
            {projects.items.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
          <button className={button}>Filter</button>
        </form>
      </div>
      <Notice error={first(sp.error)} />

      <div className="overflow-x-auto rounded-lg ring-1 ring-zinc-200 dark:ring-zinc-800">
        <table className="w-full text-left text-sm">
          <thead className="bg-zinc-50 text-xs uppercase text-zinc-500 dark:bg-zinc-900">
            <tr>
              <th className="px-3 py-2">Name</th>
              <th className="px-3 py-2">Project</th>
              <th className="px-3 py-2 text-right">Version</th>
              <th className="px-3 py-2 text-right">Items</th>
              <th className="px-3 py-2">Created</th>
            </tr>
          </thead>
          <tbody>
            {datasets.items.map((d) => (
              <tr key={d.id} className="border-t border-zinc-100 dark:border-zinc-800">
                <td className="px-3 py-2">
                  <Link href={`/datasets/${d.id}`} className="font-medium hover:underline">{d.name}</Link>
                  {d.description && <p className="text-xs text-zinc-500">{d.description}</p>}
                </td>
                <td className="px-3 py-2 text-zinc-600">{names.get(d.project_id) ?? d.project_id.slice(0, 8)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{d.latest_version ? `v${d.latest_version}` : "–"}</td>
                <td className="px-3 py-2 text-right tabular-nums">{d.item_count.toLocaleString()}</td>
                <td className="px-3 py-2 text-zinc-600">{fmtTime(d.created_at)}</td>
              </tr>
            ))}
            {datasets.items.length === 0 && (
              <tr>
                <td colSpan={5} className="px-3 py-6 text-center text-zinc-500">No datasets yet.</td>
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

      <section className="mt-10 max-w-xl">
        <h2 className="mb-3 text-sm font-medium uppercase text-zinc-500">New dataset</h2>
        <form action={createDataset} className="grid gap-3 text-sm">
          <select name="project_id" required defaultValue={project ?? ""} className={input}>
            <option value="" disabled>Project…</option>
            {projects.items.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
          <input name="name" required maxLength={100} placeholder="Name, e.g. squad-subset" className={input} />
          <input name="description" maxLength={2000} placeholder="Description (optional)" className={input} />
          <button className={`${button} justify-self-start`}>Create</button>
        </form>
      </section>
    </main>
  );
}
