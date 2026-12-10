import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError, apiGet, type Dataset, type DatasetItem, type DatasetVersion, type Page } from "@/lib/api";
import { fmtJson, fmtTime } from "@/lib/format";
import { first } from "@/lib/params";
import { Notice } from "@/components/Notice";
import { uploadItems } from "../actions";

const LIMIT = 50;
const cell = "max-w-md whitespace-pre-wrap break-words px-3 py-2 align-top font-mono text-xs";

export default async function DatasetPage(props: PageProps<"/datasets/[id]">) {
  const { id } = await props.params;
  const sp = await props.searchParams;
  const requested = first(sp.version);
  const page = Math.max(1, Number(first(sp.page)) || 1);
  let dataset: Dataset;
  try {
    dataset = await apiGet<Dataset>(`/v1/datasets/${encodeURIComponent(id)}`);
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.status === 422)) notFound();
    throw e;
  }
  const version = requested ? Number(requested) : dataset.latest_version;
  const [versions, items] = await Promise.all([
    apiGet<Page<DatasetVersion>>(`/v1/datasets/${id}/versions`, { limit: "100" }),
    version
      ? apiGet<Page<DatasetItem>>(`/v1/datasets/${id}/items`, {
          version: String(version),
          page: String(page),
          limit: String(LIMIT),
        }).catch((e) => {
          if (e instanceof ApiError && (e.status === 404 || e.status === 422)) notFound();
          throw e;
        })
      : Promise.resolve(null),
  ]);
  const pages = items ? Math.max(1, Math.ceil(items.total / LIMIT)) : 1;
  const href = (q: Record<string, string>) => `/datasets/${id}?${new URLSearchParams(q)}`;
  const current = versions.items.find((v) => v.version === version);

  return (
    <main className="mx-auto w-full max-w-6xl px-6 py-8">
      <Link href="/datasets" className="text-sm text-zinc-500 hover:underline">← Datasets</Link>
      <h1 className="mt-2 text-2xl font-semibold tracking-tight">{dataset.name}</h1>
      {dataset.description && <p className="mt-1 text-sm text-zinc-600">{dataset.description}</p>}
      <Notice msg={first(sp.msg)} error={first(sp.error)} />

      <div className="mt-6 flex flex-wrap items-center gap-2 text-sm">
        <span className="text-zinc-500">Version</span>
        {versions.items.length === 0 && <span className="text-zinc-500">none yet — upload items below</span>}
        {versions.items.map((v) => (
          <Link
            key={v.id}
            href={href({ version: String(v.version) })}
            className={`rounded px-2 py-0.5 ring-1 ${v.version === version ? "bg-zinc-900 text-white ring-zinc-900 dark:bg-zinc-100 dark:text-zinc-900" : "ring-zinc-300 hover:bg-zinc-100 dark:ring-zinc-700 dark:hover:bg-zinc-800"}`}
          >
            v{v.version}
          </Link>
        ))}
      </div>
      {current && (
        <p className="mt-2 text-xs text-zinc-500">
          v{current.version}: {current.item_count} items · {current.note ?? "no note"} · {fmtTime(current.created_at)}
        </p>
      )}

      {items && (
        <div className="mt-4 overflow-x-auto rounded-lg ring-1 ring-zinc-200 dark:ring-zinc-800">
          <table className="w-full text-left text-sm">
            <thead className="bg-zinc-50 text-xs uppercase text-zinc-500 dark:bg-zinc-900">
              <tr>
                <th className="px-3 py-2">#</th>
                <th className="px-3 py-2">Input</th>
                <th className="px-3 py-2">Expected output</th>
                <th className="px-3 py-2">Metadata</th>
              </tr>
            </thead>
            <tbody>
              {items.items.map((it) => (
                <tr key={it.id} className="border-t border-zinc-100 dark:border-zinc-800">
                  <td className="px-3 py-2 align-top tabular-nums text-zinc-500">
                    {it.position + 1}
                    {it.source_trace_id && (
                      <Link href={`/traces/${it.source_trace_id}`} className="block text-xs hover:underline">trace</Link>
                    )}
                  </td>
                  <td className={cell}>{fmtJson(it.input)}</td>
                  <td className={cell}>{fmtJson(it.expected_output)}</td>
                  <td className={`${cell} text-zinc-500`}>{it.metadata && Object.keys(it.metadata).length ? fmtJson(it.metadata) : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {items && pages > 1 && (
        <div className="mt-4 flex items-center justify-between text-sm">
          {page > 1 ? <Link href={href({ version: String(version), page: String(page - 1) })} className="hover:underline">← Prev</Link> : <span />}
          <span className="text-zinc-500">Page {page} of {pages}</span>
          {page < pages ? <Link href={href({ version: String(version), page: String(page + 1) })} className="hover:underline">Next →</Link> : <span />}
        </div>
      )}

      <section className="mt-10 max-w-xl">
        <h2 className="mb-2 text-sm font-medium uppercase text-zinc-500">Upload items</h2>
        <p className="mb-3 text-xs text-zinc-500">
          CSV with an <code>input</code> column (optional <code>expected_output</code>, <code>metadata</code> as a JSON
          object; other columns go into metadata), or JSON / JSONL items{" "}
          <code>{'{"input": …, "expected_output": …, "metadata": {…}}'}</code>. Each upload creates a new version.
        </p>
        <form action={uploadItems} className="grid gap-3 text-sm">
          <input type="hidden" name="dataset_id" value={dataset.id} />
          <input type="file" name="file" accept=".csv,.json,.jsonl" required />
          <label className="flex items-center gap-2">
            <select name="mode" defaultValue="append" className="rounded border border-zinc-300 bg-white px-2 py-1 dark:border-zinc-700 dark:bg-zinc-900">
              <option value="append">Append to latest version</option>
              <option value="replace">Replace all items</option>
            </select>
          </label>
          <button className="justify-self-start rounded bg-zinc-900 px-3 py-1 text-white dark:bg-zinc-100 dark:text-zinc-900">
            Upload
          </button>
        </form>
      </section>
    </main>
  );
}
