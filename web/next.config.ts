import type { NextConfig } from "next";

// Every page shows live data fetched at request time, so Cache Components / partial
// prefetching (on by default in create-next-app) are switched off: plain dynamic rendering.
const nextConfig: NextConfig = {
  output: "standalone",
  // Dataset uploads go through a Server Action; the API accepts up to 10 MB.
  experimental: { serverActions: { bodySizeLimit: "10mb" } },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
