import { createApiClient, type FetchLike } from "@papita/web-core";

export interface ServiceInfo {
  name: string;
  version: string;
}

/** Same-origin client: nginx (or the Vite dev server) proxies /api; domain logic stays in the backend. */
export function createAppClient(fetchImpl?: FetchLike) {
  const client = createApiClient({ baseUrl: "/api/v1", fetch: fetchImpl });
  return {
    serviceInfo: () => client.get<ServiceInfo>("/info"),
  };
}
