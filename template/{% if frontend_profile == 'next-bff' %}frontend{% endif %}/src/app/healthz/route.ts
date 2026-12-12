/** Liveness for the kubelet and Compose; it never calls the API. */
export function GET(): Response {
  return new Response("ok", { status: 200, headers: { "Cache-Control": "no-store" } });
}
