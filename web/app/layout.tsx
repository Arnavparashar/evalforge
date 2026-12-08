import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Evalforge",
  description: "Eval-first platform for LLM applications",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="min-h-full flex flex-col font-sans">{children}</body>
    </html>
  );
}
