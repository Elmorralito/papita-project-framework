import type { NextConfig } from "next";
import { securityHeaders } from "@papita/next-bff";

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  async headers() {
    return [
      {
        source: "/:path*",
        // Evaluated at build time. Browsers ignore HSTS over plain HTTP, so the local stack is unaffected.
        headers: securityHeaders({ hsts: true }),
      },
    ];
  },
};

export default nextConfig;
