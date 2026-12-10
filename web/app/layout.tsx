import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "Evalforge",
  description: "Eval-first platform for LLM applications",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="min-h-full flex flex-col font-sans">
        <header className="border-b border-zinc-200 dark:border-zinc-800">
          <nav className="mx-auto flex w-full max-w-6xl items-center gap-6 px-6 py-3 text-sm">
            <Link href="/" className="font-semibold">
              Evalforge
            </Link>
            <Link href="/traces" className="text-zinc-600 hover:text-zinc-900 dark:text-zinc-400">
              Traces
            </Link>
            <Link href="/datasets" className="text-zinc-600 hover:text-zinc-900 dark:text-zinc-400">
              Datasets
            </Link>
            <Link href="/experiments" className="text-zinc-600 hover:text-zinc-900 dark:text-zinc-400">
              Experiments
            </Link>
          </nav>
        </header>
        {children}
      </body>
    </html>
  );
}
