/**
 * On-disk state for the bridge: the operator config (origin allowlist, extra env names) and the
 * per-origin consent records. Every read fails closed: a missing, malformed, or writable-by-others
 * file grants nothing.
 */

import { chmod, mkdir, readFile, rename, stat, writeFile } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";

import {
  type CliName,
  DEFAULT_ENABLED_CLIS,
  LIMITS,
  isCliName,
  isExtraEnvName,
  normalizeOrigin,
  parseOriginAllowlist,
} from "./policy.js";

export const CONFIG_FILE = "config.json";
export const CONSENT_FILE = "consent.json";
export const RUN_DIR = "run";

export interface BridgeConfig {
  readonly configDir: string;
  readonly allowedOrigins: ReadonlySet<string>;
  readonly enabledClis: ReadonlySet<CliName>;
  readonly extraEnv: readonly string[];
}

/** Resolves the config directory: `PAPITA_CLI_BRIDGE_HOME`, else `~/.config/papita-cli-bridge`. */
export function resolveConfigDir(env: Readonly<Record<string, string | undefined>>, home: string = homedir()): string {
  const override = env["PAPITA_CLI_BRIDGE_HOME"];
  if (override !== undefined && override !== "") return override;
  return join(home, ".config", "papita-cli-bridge");
}

/** True when `mode` lets group or other write to the file. Such files are ignored. */
function isWritableByOthers(mode: number): boolean {
  return (mode & 0o022) !== 0;
}

async function readJsonIfSafe(path: string): Promise<unknown> {
  try {
    const info = await stat(path);
    if (isWritableByOthers(info.mode)) return undefined;
    return JSON.parse(await readFile(path, "utf8")) as unknown;
  } catch {
    return undefined;
  }
}

/**
 * Loads the config. A missing or invalid file yields an empty allowlist, so every origin is denied
 * until the operator writes one. Only `claude` is enabled unless `enabledClis` explicitly opts in
 * additional entries from `CLI_TABLE`.
 */
export async function loadConfig(configDir: string): Promise<BridgeConfig> {
  const raw = await readJsonIfSafe(join(configDir, CONFIG_FILE));
  const entries = isRecord(raw) && Array.isArray(raw["allowedOrigins"]) ? raw["allowedOrigins"] : [];
  let allowedOrigins: ReadonlySet<string>;
  try {
    allowedOrigins = parseOriginAllowlist(entries);
  } catch {
    allowedOrigins = new Set<string>();
  }

  let enabledClis: ReadonlySet<CliName>;
  if (isRecord(raw) && raw["enabledClis"] !== undefined) {
    if (Array.isArray(raw["enabledClis"]) && raw["enabledClis"].every(isCliName)) {
      enabledClis = new Set<CliName>(raw["enabledClis"]);
    } else {
      enabledClis = new Set<CliName>();
    }
  } else {
    enabledClis = new Set<CliName>(DEFAULT_ENABLED_CLIS);
  }

  const extras = isRecord(raw) && Array.isArray(raw["extraEnv"]) ? raw["extraEnv"] : [];
  const extraEnv = extras.filter(isExtraEnvName);
  return { configDir, allowedOrigins, enabledClis, extraEnv };
}

/** Consent key for an `(origin, cli)` pair. */
export function consentKey(origin: string, cli: CliName): string {
  return `${origin}|${cli}`;
}

function parseConsentEntryKey(rawKey: string): string | null {
  const sep = rawKey.indexOf("|");
  if (sep < 0) return normalizeOrigin(rawKey);
  const origin = normalizeOrigin(rawKey.slice(0, sep));
  const cli = rawKey.slice(sep + 1);
  if (origin === null || !isCliName(cli)) return null;
  return consentKey(origin, cli);
}

/** Consent expiry per canonical origin or `(origin, cli)` pair, in epoch milliseconds. */
export type ConsentMap = Readonly<Record<string, number>>;

export async function readConsents(configDir: string): Promise<ConsentMap> {
  const raw = await readJsonIfSafe(join(configDir, CONSENT_FILE));
  if (!isRecord(raw)) return {};
  const consents: Record<string, number> = {};
  for (const [rawKey, expiresAt] of Object.entries(raw)) {
    const canonical = parseConsentEntryKey(rawKey);
    if (canonical !== null && typeof expiresAt === "number" && Number.isFinite(expiresAt)) {
      consents[canonical] = expiresAt;
    }
  }
  return consents;
}

export function hasActiveConsent(
  consents: ConsentMap,
  origin: string,
  now: number,
  cli: CliName = "claude",
): boolean {
  const scoped = consents[consentKey(origin, cli)];
  if (scoped !== undefined && scoped > now) return true;
  if (cli === "claude") {
    const legacy = consents[origin];
    return legacy !== undefined && legacy > now;
  }
  return false;
}

async function writeConsents(configDir: string, consents: ConsentMap): Promise<void> {
  await mkdir(configDir, { recursive: true, mode: 0o700 });
  const target = join(configDir, CONSENT_FILE);
  const temp = `${target}.${process.pid}.tmp`;
  await writeFile(temp, `${JSON.stringify(consents, null, 2)}\n`, { mode: 0o600 });
  await chmod(temp, 0o600);
  await rename(temp, target);
}

/** Grants consent for `origin` (optionally scoped to `cli`) until `now + ttlMs`. */
export async function grantConsent(
  configDir: string,
  origin: string,
  now: number,
  ttlMs: number = LIMITS.consentTtlMs,
  cli?: CliName,
): Promise<void> {
  if (normalizeOrigin(origin) === null) throw new TypeError("consent requires an exact origin");
  if (cli !== undefined && !isCliName(cli)) throw new TypeError(`unknown cli: ${String(cli)}`);
  const key = cli === undefined ? origin : consentKey(origin, cli);
  const consents = { ...(await readConsents(configDir)), [key]: now + ttlMs };
  await writeConsents(configDir, consents);
}

export async function revokeConsent(configDir: string, origin: string, cli?: CliName): Promise<void> {
  const current = await readConsents(configDir);
  if (cli !== undefined) {
    const { [consentKey(origin, cli)]: _removed, ...rest } = current;
    await writeConsents(configDir, rest);
    return;
  }
  const rest: Record<string, number> = {};
  const prefix = `${origin}|`;
  for (const [key, value] of Object.entries(current)) {
    if (key !== origin && !key.startsWith(prefix)) rest[key] = value;
  }
  await writeConsents(configDir, rest);
}

/** Creates the empty working directory used as the CLI's cwd, with owner-only permissions. */
export async function ensureRunDir(configDir: string): Promise<string> {
  const runDir = join(configDir, RUN_DIR);
  await mkdir(runDir, { recursive: true, mode: 0o700 });
  return runDir;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
