export interface AclOptions {
  /**
   * Action implications, applied transitively. Defaults to `{ write: ["read"] }`.
   * Example: `{ manage: ["write"], write: ["read"] }` makes `x.manage` grant `x.write` and `x.read`.
   */
  implies?: Readonly<Record<string, readonly string[]>>;
}

export interface Acl {
  /** Expanded grant set (after implications). */
  readonly grants: ReadonlySet<string>;
  can(permission: string): boolean;
  canAny(permissions: Iterable<string>): boolean;
  canAll(permissions: Iterable<string>): boolean;
}

const DEFAULT_IMPLIES: Readonly<Record<string, readonly string[]>> = { write: ["read"] };

function splitPermission(permission: string): { resource: string; action: string } | null {
  const dot = permission.lastIndexOf(".");
  if (dot <= 0 || dot === permission.length - 1) return null;
  return { resource: permission.slice(0, dot), action: permission.slice(dot + 1) };
}

function impliedActions(action: string, implies: Readonly<Record<string, readonly string[]>>): Set<string> {
  const seen = new Set<string>([action]);
  const queue = [action];
  while (queue.length > 0) {
    const current = queue.shift()!;
    const next = Object.hasOwn(implies, current) ? implies[current] ?? [] : [];
    for (const implied of next) {
      if (!seen.has(implied)) {
        seen.add(implied);
        queue.push(implied);
      }
    }
  }
  return seen;
}

/**
 * Display-only permission checks for hiding or disabling UI.
 *
 * **The server is authoritative.** This helper never protects data: every request must still
 * be authorized by the API, and the UI must handle a 403 even when `can()` returned `true`.
 *
 * Permissions are `<resource>.<action>` strings (`orders.read`). `*` grants everything and
 * `<resource>.*` grants every action on that resource. By default `write` implies `read`.
 */
export function createAcl(grants: Iterable<string> | null | undefined, options: AclOptions = {}): Acl {
  const implies = options.implies ?? DEFAULT_IMPLIES;
  const expanded = new Set<string>();
  for (const grant of grants ?? []) {
    if (typeof grant !== "string") continue;
    const trimmed = grant.trim();
    if (trimmed === "") continue;
    expanded.add(trimmed);
    const parts = splitPermission(trimmed);
    if (parts === null || parts.action === "*") continue;
    for (const action of impliedActions(parts.action, implies)) {
      expanded.add(`${parts.resource}.${action}`);
    }
  }
  const can = (permission: string): boolean => {
    if (typeof permission !== "string" || permission.trim() === "") return false;
    const p = permission.trim();
    if (expanded.has(p) || expanded.has("*")) return true;
    const parts = splitPermission(p);
    return parts !== null && expanded.has(`${parts.resource}.*`);
  };

  return Object.freeze({
    /** A fresh copy per read: mutating it can never change what `can()` answers. */
    get grants(): ReadonlySet<string> {
      return new Set(expanded);
    },
    can,
    canAny: (permissions: Iterable<string>) => {
      for (const p of permissions) if (can(p)) return true;
      return false;
    },
    canAll: (permissions: Iterable<string>) => {
      for (const p of permissions) if (!can(p)) return false;
      return true;
    },
  });
}
