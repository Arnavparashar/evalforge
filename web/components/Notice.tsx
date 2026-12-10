export function Notice({ msg, error }: { msg?: string; error?: string }) {
  if (error)
    return <p className="mt-4 rounded bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950 dark:text-red-300">{error}</p>;
  if (msg)
    return <p className="mt-4 rounded bg-emerald-50 px-3 py-2 text-sm text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300">{msg}</p>;
  return null;
}
