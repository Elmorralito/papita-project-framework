import { NextResponse, type NextRequest } from "next/server";
import { createAuthProxy } from "@papita/next-bff";

import { PUBLIC_PATHS } from "@/lib/routes";

// Per-request CSP nonce and the route guard: pages without a session go to /login, API calls get 401.
const authProxy = createAuthProxy({
  loginPath: "/login",
  publicPaths: PUBLIC_PATHS,
  csp: { developmentEval: true },
});

export function proxy(request: NextRequest) {
  return authProxy(request, ({ requestHeaders }) => NextResponse.next({ request: { headers: requestHeaders } }));
}

export const config = {
  matcher: [
    {
      source: "/((?!_next/static|_next/image|favicon.ico).*)",
      missing: [{ type: "header", key: "next-router-prefetch" }],
    },
  ],
};
