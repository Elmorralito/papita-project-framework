import { createBffRouteHandlers } from "@papita/next-bff";

import { API_MOUNT } from "@/lib/routes";

type Handlers = ReturnType<typeof createBffRouteHandlers>;
type Method = keyof Handlers;
type Handler = Handlers["GET"];

let handlers: Handlers | undefined;

// Built on the first request: `next build` loads this module without the runtime environment.
// Server-only: the browser never learns the API origin. Add prefixes as the backend grows.
function bff(): Handlers {
  handlers ??= createBffRouteHandlers({
    upstreamOrigin: requiredEnv("UPSTREAM_API_ORIGIN"),
    upstreamPrefix: "/api/v1",
    allowPrefixes: ["/info"],
    mountPath: API_MOUNT,
    requireSession: false,
  });
  return handlers;
}

function requiredEnv(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set`);
  return value;
}

const route =
  (method: Method): Handler =>
  (request, context) =>
    bff()[method](request, context);

export const GET = route("GET");
export const HEAD = route("HEAD");
export const POST = route("POST");
export const PUT = route("PUT");
export const PATCH = route("PATCH");
export const DELETE = route("DELETE");
