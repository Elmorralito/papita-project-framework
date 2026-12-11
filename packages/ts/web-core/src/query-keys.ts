export interface QueryKeyScope {
  tenantId: string;
  principalId: string;
}

export type QueryKeyParams = Readonly<Record<string, string | number | boolean | null | undefined | readonly (string | number | boolean)[]>>;

export type ScopePrefix = readonly [tenantId: string, principalId: string];

export interface ResourceKeys<N extends string> {
  /** Every key for this resource (use for broad invalidation). */
  readonly all: readonly [...ScopePrefix, N];
  lists(): readonly [...ScopePrefix, N, "list"];
  list(params?: QueryKeyParams): readonly [...ScopePrefix, N, "list", Readonly<Record<string, unknown>>];
  details(): readonly [...ScopePrefix, N, "detail"];
  detail(id: string | number): readonly [...ScopePrefix, N, "detail", string | number];
}

export interface QueryKeyFactory {
  readonly scope: Readonly<QueryKeyScope>;
  /** `[tenantId, principalId]`: invalidating it drops everything cached for this user. */
  readonly all: ScopePrefix;
  resource<const N extends string>(name: N): ResourceKeys<N>;
  /** Escape hatch for keys that do not fit the resource shape; still scope-prefixed. */
  key<const P extends readonly unknown[]>(...parts: P): readonly [...ScopePrefix, ...P];
}

function requireId(value: unknown, label: string): string {
  if (typeof value !== "string" || value.trim() === "") {
    throw new TypeError(`createQueryKeys: ${label} must be a non-empty string.`);
  }
  return value;
}

function normalizeParams(params: QueryKeyParams | undefined): Readonly<Record<string, unknown>> {
  const entries: [string, unknown][] = [];
  if (params) {
    for (const key of Object.keys(params).sort()) {
      // Key hashers (e.g. TanStack's hashKey) rebuild params with `result[key] = value`, which
      // silently drops `__proto__` and makes distinct params share one cache entry.
      if (key === "__proto__") throw new TypeError('createQueryKeys: list params must not use the "__proto__" key.');
      const value = params[key];
      if (value === undefined) continue;
      entries.push([key, Array.isArray(value) ? Object.freeze([...value]) : value]);
    }
  }
  return Object.freeze(Object.fromEntries(entries));
}

/**
 * Query key factory whose keys always start with `[tenantId, principalId]`, so a cache shared
 * across a sign-out or tenant switch can never serve one user's data to another.
 *
 * @example
 * const keys = createQueryKeys({ tenantId: "tenant-a", principalId: "user-1" });
 * const items = keys.resource("items");
 * useQuery({ queryKey: items.detail(id), queryFn: ... });
 */
export function createQueryKeys(scope: QueryKeyScope): QueryKeyFactory {
  const tenantId = requireId(scope?.tenantId, "tenantId");
  const principalId = requireId(scope?.principalId, "principalId");
  const prefix = Object.freeze([tenantId, principalId] as const);
  const frozen = <T extends readonly unknown[]>(parts: T): T => Object.freeze(parts);

  return Object.freeze({
    scope: Object.freeze({ tenantId, principalId }),
    all: prefix,
    resource<const N extends string>(name: N): ResourceKeys<N> {
      const resourceName = requireId(name, "resource name") as N;
      return Object.freeze({
        all: frozen([tenantId, principalId, resourceName] as const),
        lists: () => frozen([tenantId, principalId, resourceName, "list"] as const),
        list: (params?: QueryKeyParams) =>
          frozen([tenantId, principalId, resourceName, "list", normalizeParams(params)] as const),
        details: () => frozen([tenantId, principalId, resourceName, "detail"] as const),
        detail: (id: string | number) => frozen([tenantId, principalId, resourceName, "detail", id] as const),
      });
    },
    key<const P extends readonly unknown[]>(...parts: P) {
      return frozen([tenantId, principalId, ...parts] as const);
    },
  });
}
