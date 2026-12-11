/** Paths reachable without a session. Everything else needs one once sign-in is wired. */
export const PUBLIC_PATHS: readonly string[] = ["/", "/login", "/healthz", "/api/proxy/info"];

/** Where the browser reaches the API: the BFF route, never the API service directly. */
export const API_MOUNT = "/api/proxy";
