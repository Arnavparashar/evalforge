import Link from "next/link";
import { Suspense } from "react";
import { connection } from "next/server";

type Health = { status: "ok" | "degraded"; checks: Record<string, boolean> };

async function fetchHealth(): Promise<Health | null> {
  const base = process.env.API_INTERNAL_URL ?? "http://localhost:8000";
  try {
    const res = await fetch(`${base}/health`, { cache: "no-store" });
    return (await res.json()) as Health;
  } catch {
    return null;
  }
}

async function ApiStatus() {
  await connection(); // render per request, never at build time
  const health = await fetchHealth();
  if (!health) {
    return <p className="text-red-600">API unreachable</p>;
  }
  return (
    <ul className="space-y-1">
      {Object.entries(health.checks).map(([name, ok]) => (
        <li key={name} className="flex gap-2">
          <span className={ok ? "text-green-600" : "text-red-600"}>{ok ? "●" : "○"}</span>
          <span>{name}</span>
        </li>
      ))}
    </ul>
  );
}

export default function Home() {
  return (
    <main className="mx-auto w-full max-w-3xl px-6 py-16">
      <h1 className="text-3xl font-semibold tracking-tight">Evalforge</h1>
      <p className="mt-2 text-zinc-600 dark:text-zinc-400">
        Dataset → experiment → scores → compare → gate the release.
      </p>
      <section className="mt-10">
        <h2 className="mb-3 text-sm font-medium uppercase text-zinc-500">Backend status</h2>
        <Suspense fallback={<p className="text-zinc-500">Checking…</p>}>
          <ApiStatus />
        </Suspense>
      </section>
      <p className="mt-10 text-sm">
        <Link href="/traces" className="underline">
          Browse traces →
        </Link>
      </p>
    </main>
  );
}
