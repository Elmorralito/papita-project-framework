import { createApiClient, type FetchLike } from "@papita/web-core";

import { API_MOUNT } from "./routes";

export interface ServiceInfo {
  name: string;
  version: string;
}

/** Browser-side client for the BFF; domain logic stays in the backend. */
export function createAppClient(fetchImpl?: FetchLike) {
  const client = createApiClient({ baseUrl: API_MOUNT, fetch: fetchImpl });
  return {
    serviceInfo: () => client.get<ServiceInfo>("/info"),
  };
}
