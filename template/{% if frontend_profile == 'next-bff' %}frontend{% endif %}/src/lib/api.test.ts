import { describe, expect, it } from "vitest";

import { createAppClient } from "./api";

describe("createAppClient", () => {
  it("reads the service info through the BFF mount", async () => {
    const calls: string[] = [];
    const fakeFetch = async (input: RequestInfo | URL) => {
      calls.push(String(input));
      return new Response(JSON.stringify({ name: "app", version: "1.0.0" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const info = await createAppClient(fakeFetch).serviceInfo();

    expect(info).toEqual({ name: "app", version: "1.0.0" });
    expect(calls).toEqual(["/api/proxy/info"]);
  });
});
