/**
 * On-disk state for the bridge: the operator config (origin allowlist, extra env names) and the
 * per-origin consent records. Every read fails closed: a missing, malformed, or writable-by-others
 * file grants nothing.
 */

import { chmod, mkdir, readFile, rename, stat, writeFile } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";

import { LIMITS, isExtraEnvName, normalizeOrigin, parseOriginAllowlist } from "./policy.js";

export const CONFIG_FILE = "config.json";
export const CONSENT_FILE = "consent.json";
export const RUN_DIR = "run";

export interface BridgeConfig {
  readonly configDir: string;
  readonly allowedOrigins: ReadonlySet<string>;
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
 * until the operator writes one.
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
  const extras = isRecord(raw) && Array.isArray(raw["extraEnv"]) ? raw["extraEnv"] : [];
  const extraEnv = extras.filter(isExtraEnvName);
  return { configDir, allowedOrigins, extraEnv };
}

/** Consent expiry per canonical origin, in epoch milliseconds. */
export type ConsentMap = Readonly<Record<string, number>>;

export async function readConsents(configDir: string): Promise<ConsentMap> {
  const raw = await readJsonIfSafe(join(configDir, CONSENT_FILE));
  if (!isRecord(raw)) return {};
  const consents: Record<string, number> = {};
  for (const [origin, expiresAt] of Object.entries(raw)) {
    const canonical = normalizeOrigin(origin);
    if (canonical !== null && typeof expiresAt === "number" && Number.isFinite(expiresAt)) {
      consents[canonical] = expiresAt;
    }
  }
  return consents;
}

export function hasActiveConsent(consents: ConsentMap, origin: string, now: number): boolean {
  const expiresAt = consents[origin];
  return expiresAt !== undefined && expiresAt > now;
}

async function writeConsents(configDir: string, consents: ConsentMap): Promise<void> {
  await mkdir(configDir, { recursive: true, mode: 0o700 });
  const target = join(configDir, CONSENT_FILE);
  const temp = `${target}.${process.pid}.tmp`;
  await writeFile(temp, `${JSON.stringify(consents, null, 2)}\n`, { mode: 0o600 });
  await chmod(temp, 0o600);
  await rename(temp, target);
}

/** Grants consent for `origin` until `now + ttlMs`. The origin must already be canonical. */
export async function grantConsent(
  configDir: string,
  origin: string,
  now: number,
  ttlMs: number = LIMITS.consentTtlMs,
): Promise<void> {
  if (normalizeOrigin(origin) === null) throw new TypeError("consent requires an exact origin");
  const consents = { ...(await readConsents(configDir)), [origin]: now + ttlMs };
  await writeConsents(configDir, consents);
}

export async function revokeConsent(configDir: string, origin: string): Promise<void> {
  const { [origin]: _removed, ...rest } = await readConsents(configDir);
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
