import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError, apiGet, type Comparison, type ExperimentItem } from "@/lib/api";
import { fmtCost, fmtDelta, fmtJson, fmtMs, fmtScore } from "@/lib/format";
import { first } from "@/lib/params";

const LIMIT = 25;
const FILTERS = [
  ["all", "All items"],
  ["regressions", "Regressions"],
  ["verdict_changed", "Judge verdict changed"],
  ["changed", "Any change"],
] as const;

function Side({ item, scorers, flagged }: { item: ExperimentItem | null; scorers: string[]; flagged: string[] }) {
  if (!item) return <td className="px-3 py-2 align-top text-xs text-zinc-400">not in this experiment</td>;
  return (
    <td className="max-w-sm px-3 py-2 align-top text-xs">
      <div className="whitespace-pre-wrap break-words">
        {item.error ? <span className="text-red-600">{item.error}</span> : fmtJson(item.output)}
      </div>
      <div className="mt-2 flex flex-wrap gap-1">
        {scorers.map((s) => (
          <span
            key={s}
            title={item.score_details?.[s]?.rationale ?? item.score_details?.[s]?.error ?? ""}
            className={`rounded px-1.5 py-0.5 tabular-nums ${flagged.includes(s) ? "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300" : "bg-zinc-100 dark:bg-zinc-800"}`}
          >
            {s} {fmtScore(item.scores?.[s])}
          </span>
        ))}
      </div>
      {scorers
        .filter((s) => s.startsWith("judge:") && item.score_details?.[s]?.rationale)
        .map((s) => (
          <p key={s} className="mt-1 text-zinc-500">judge: {item.score_details?.[s]?.rationale}</p>
        ))}
    </td>
  );
}

export default async function ComparePage(props: PageProps<"/compare">) {
  const sp = await props.searchParams;
  const base = first(sp.base);
  const candidate = first(sp.candidate);
  const only = first(sp.only) ?? "all";
  const page = Math.max(1, Number(first(sp.page)) || 1);
  if (!base || !candidate) notFound();
  let c: Comparison;
  try {
    c = await apiGet<Comparison>("/v1/compare", { base, candidate, only, page: String(page), limit: String(LIMIT) });
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.status === 422)) {
      return (
        <main className="mx-auto w-full max-w-6xl px-6 py-8">
          <p className="rounded bg-red-50 p-3 text-sm text-red-700">{e.message}</p>
        </main>
      );
    }
    throw e;
  }
  const scorers = c.scorers.map((s) => s.scorer);
  const href = (q: Record<string, string>) => `/compare?${new URLSearchParams({ base, candidate, only, ...q })}`;
  const pages = Math.max(1, Math.ceil(c.items.total / LIMIT));
  const b = c.base.summary;
  const k = c.candidate.summary;
  const ops: [string, string, string, string][] = [
    ["Cost", b.total_cost_usd === null ? "unknown" : fmtCost(b.total_cost_usd), k.total_cost_usd === null ? "unknown" : fmtCost(k.total_cost_usd), c.deltas.cost_usd === null ? "–" : fmtDelta(c.deltas.cost_usd, 5)],
    ["Tokens", b.total_tokens.toLocaleString(), k.total_tokens.toLocaleString(), fmtDelta(c.deltas.tokens, 0)],
    ["Model latency (mean)", fmtMs(b.mean_model_latency_ms), fmtMs(k.mean_model_latency_ms), `${fmtDelta(c.deltas.mean_model_latency_ms, 0)} ms`],
    ["Model latency (p95)", fmtMs(b.p95_model_latency_ms), fmtMs(k.p95_model_latency_ms), `${fmtDelta(c.deltas.p95_model_latency_ms, 0)} ms`],
    ["Latency incl. rate-limit waits (mean)", fmtMs(b.mean_latency_ms), fmtMs(k.mean_latency_ms), `${fmtDelta(c.deltas.mean_latency_ms, 0)} ms`],
    ["Mean output words", b.mean_output_words?.toFixed(1) ?? "–", k.mean_output_words?.toFixed(1) ?? "–", fmtDelta(c.deltas.mean_output_words, 1)],
  ];

  return (
    <main className="mx-auto w-full max-w-7xl px-6 py-8">
      <Link href="/experiments" className="text-sm text-zinc-500 hover:underline">← Experiments</Link>
      <h1 className="mt-2 text-2xl font-semibold tracking-tight">
        <Link href={`/experiments/${c.base.id}`} className="hover:underline">{c.base.name}</Link>
        <span className="text-zinc-400"> → </span>
        <Link href={`/experiments/${c.candidate.id}`} className="hover:underline">{c.candidate.name}</Link>
      </h1>
      <p className={`mt-3 rounded px-3 py-2 text-sm font-medium ${c.regressed ? "bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-300" : "bg-emerald-50 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"}`}>
        {c.regressed
          ? `Regression: ${c.scorers.filter((s) => s.flagged).map((s) => s.scorer).join(", ")} dropped by more than ${c.threshold}`
          : `No scorer dropped by more than ${c.threshold}`}
      </p>

      <div className="mt-6 grid gap-6 lg:grid-cols-2">
        <table className="w-full text-left text-sm">
          <thead className="text-xs uppercase text-zinc-500">
            <tr>
              <th className="py-1">Scorer</th>
              <th className="py-1 text-right">Base</th>
              <th className="py-1 text-right">Candidate</th>
              <th className="py-1 text-right">Δ</th>
              <th className="py-1 text-right">Items ↓ / ↑</th>
            </tr>
          </thead>
          <tbody>
            {c.scorers.map((s) => (
              <tr key={s.scorer} className={`border-t border-zinc-100 dark:border-zinc-800 ${s.flagged ? "bg-red-50 dark:bg-red-950/40" : ""}`}>
                <td className="py-1.5">{s.scorer}{s.flagged && <span className="ml-2 text-xs font-semibold text-red-700">REGRESSION</span>}</td>
                <td className="py-1.5 text-right tabular-nums">{fmtScore(s.base_mean)}</td>
                <td className="py-1.5 text-right tabular-nums">{fmtScore(s.candidate_mean)}</td>
                <td className={`py-1.5 text-right font-medium tabular-nums ${s.flagged ? "text-red-700" : ""}`}>{fmtDelta(s.delta)}</td>
                <td className="py-1.5 text-right tabular-nums">{s.regressed_items} / {s.improved_items} <span className="text-zinc-400">of {s.n}</span></td>
              </tr>
            ))}
            {Object.entries(c.verdict_changes).map(([s, v]) => (
              <tr key={`v-${s}`} className="border-t border-zinc-100 text-xs text-amber-700 dark:border-zinc-800 dark:text-amber-400">
                <td colSpan={5} className="py-1.5">
                  {s} verdict changed on {v.pass_to_fail + v.fail_to_pass} items ({v.pass_to_fail} pass→fail, {v.fail_to_pass} fail→pass)
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <table className="w-full text-left text-sm">
          <thead className="text-xs uppercase text-zinc-500">
            <tr>
              <th className="py-1">Cost &amp; latency</th>
              <th className="py-1 text-right">Base</th>
              <th className="py-1 text-right">Candidate</th>
              <th className="py-1 text-right">Δ</th>
            </tr>
          </thead>
          <tbody>
            {ops.map(([name, bv, kv, d]) => (
              <tr key={name} className="border-t border-zinc-100 dark:border-zinc-800">
                <td className="py-1.5">{name}</td>
                <td className="py-1.5 text-right tabular-nums">{bv}</td>
                <td className="py-1.5 text-right tabular-nums">{kv}</td>
                <td className="py-1.5 text-right tabular-nums">{d}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="mt-8 flex flex-wrap gap-2 text-sm">
        {FILTERS.map(([key, label]) => (
          <Link key={key} href={href({ only: key, page: "1" })} className={`rounded px-2 py-0.5 ring-1 ${only === key ? "bg-zinc-900 text-white ring-zinc-900 dark:bg-zinc-100 dark:text-zinc-900" : "ring-zinc-300 hover:bg-zinc-100 dark:ring-zinc-700 dark:hover:bg-zinc-800"}`}>
            {label}
          </Link>
        ))}
        <span className="text-zinc-500">{c.items.total} items</span>
      </div>

      <div className="mt-3 overflow-x-auto rounded-lg ring-1 ring-zinc-200 dark:ring-zinc-800">
        <table className="w-full text-left text-sm">
          <thead className="bg-zinc-50 text-xs uppercase text-zinc-500 dark:bg-zinc-900">
            <tr>
              <th className="px-3 py-2">#</th>
              <th className="px-3 py-2">Input / expected</th>
              <th className="px-3 py-2">{c.base.name}</th>
              <th className="px-3 py-2">{c.candidate.name}</th>
            </tr>
          </thead>
          <tbody>
            {c.items.items.map((d) => (
              <tr
                key={d.item_key}
                className={`border-t border-zinc-100 dark:border-zinc-800 ${d.regressions.length ? "bg-red-50/70 dark:bg-red-950/30" : d.verdict_changed.length ? "bg-amber-50/70 dark:bg-amber-950/30" : ""}`}
              >
                <td className="px-3 py-2 align-top tabular-nums text-zinc-500">
                  {d.position + 1}
                  {d.regressions.length > 0 && <div className="text-xs font-semibold text-red-700">↓</div>}
                  {d.verdict_changed.length > 0 && <div className="text-xs font-semibold text-amber-700" title="judge verdict differs">⚖</div>}
                </td>
                <td className="max-w-xs px-3 py-2 align-top text-xs">
                  <div className="whitespace-pre-wrap break-words">{fmtJson(d.input)}</div>
                  <div className="mt-1 whitespace-pre-wrap break-words text-zinc-500">expected: {fmtJson(d.expected_output)}</div>
                </td>
                <Side item={d.base} scorers={scorers} flagged={[]} />
                <Side item={d.candidate} scorers={scorers} flagged={d.regressions} />
              </tr>
            ))}
            {c.items.items.length === 0 && (
              <tr>
                <td colSpan={4} className="px-3 py-6 text-center text-zinc-500">No items match this filter.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="mt-4 flex items-center justify-between text-sm">
          {page > 1 ? <Link href={href({ page: String(page - 1) })} className="hover:underline">← Prev</Link> : <span />}
          <span className="text-zinc-500">Page {page} of {pages}</span>
          {page < pages ? <Link href={href({ page: String(page + 1) })} className="hover:underline">Next →</Link> : <span />}
        </div>
      )}
    </main>
  );
}
