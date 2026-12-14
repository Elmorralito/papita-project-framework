# @papita/web-data

Data-layer helpers for both frontend profiles (ADR-0008):

- **Zod schemas** for the wire formats the Python platform emits: the error envelope (ADR-0005),
  cursor pages (`{ items, next_cursor, meta }`), page query parameters, and canonical decimal strings.
- **TanStack Query defaults** (`createAppQueryClient`): a retry policy that follows
  `isRetryableError` from `@papita/web-core`, no refetch on window focus, and no automatic mutation retries.
- **Idempotent mutations** (`idempotentMutation`): each logical submit gets one `Idempotency-Key`, and every
  retry replays that key, so a retry after a lost response cannot write twice.

```ts
import { createAppQueryClient, idempotentMutation, errorEnvelopeSchema, pageSchema } from "@papita/web-data";
import { createApiClient } from "@papita/web-core";
import { useMutation } from "@tanstack/react-query";

const queryClient = createAppQueryClient();
const api = createApiClient({ baseUrl: "/api" });

// itemSchema is your zod schema for one item; Draft is your request type.
const itemPage = pageSchema(itemSchema);

const createItem = idempotentMutation((draft: Draft, idempotencyKey: string) =>
  api.post("/items", draft, { idempotencyKey }),
);

const mutation = useMutation({ mutationFn: createItem });
```

## Install

```sh
pnpm add "@papita/web-data@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/web-data"
```

Peers: `@papita/web-core` (same tag) and `@tanstack/react-query` 5 or later. Zod 4 is a dependency.

## Validating responses

Parse a body before trusting it. A malformed envelope from a proxy or an error page then fails loudly
instead of reaching the UI:

```ts
const result = errorEnvelopeSchema.safeParse(body);
```

`pageQuerySchema` rejects out-of-range values rather than clamping them, so a crafted URL cannot
request a page size the backend would not serve.

## Type generation

Generated API types live in `@papita/openapi-typegen`, a separate package. It pins TypeScript 5 because
`openapi-typescript` needs the TypeScript 5 compiler API, which the TypeScript 7 native port does not provide.
