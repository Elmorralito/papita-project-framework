import type { CliName } from "../src/policy.js";

export const BRIDGE_CHANNEL: "papita-cli-bridge:v1";
export const NATIVE_HOST_NAME: "com.papita.cli_bridge";
export const STORAGE_KEY: "approvedOrigins";
export const CONSENT_TTL_MS: number;
export const DENIAL_COOLDOWN_MS: number;
export const MAX_PROMPT_BYTES: number;
export const REQUEST_ID_PATTERN: RegExp;
export const MODEL_PATTERN: RegExp;

export interface CliRiskNote {
  readonly label: string;
  readonly flagsSummary: string;
  readonly toolsDisabled: boolean;
}

export const CLI_RISK_NOTES: Readonly<Record<CliName, CliRiskNote>>;

export interface ExtensionSender {
  readonly id?: string | undefined;
  readonly origin?: string | undefined;
  readonly url?: string | undefined;
  readonly tab?: { readonly url?: string | undefined } | null | undefined;
}

export interface StoredConsentRecord {
  readonly origin: string;
  readonly cli: CliName;
  readonly granted: boolean;
  readonly grantedAt: number;
  readonly expiresAt: number;
}

export type StoredConsentMap = Record<string, StoredConsentRecord>;

export interface PendingConsentEntry {
  readonly resolve: (result: { readonly granted: boolean; readonly reason?: string }) => void;
  readonly promise?: Promise<{ readonly granted: boolean; readonly reason?: string }>;
  readonly origin: string;
  readonly cli: CliName;
  windowId: number | null;
}

export interface BridgeMessageDeps {
  readonly runtimeId: string;
  readonly now: () => number;
  readonly storageGet: () => Promise<unknown>;
  readonly storageSet: (value: StoredConsentMap) => Promise<void>;
  readonly sendNative: (payload: Record<string, unknown>) => Promise<Record<string, unknown>>;
  readonly openConsentPrompt: (origin: string, cli: CliName) => Promise<{ readonly granted: boolean }>;
  readonly pendingConsents: Map<string, PendingConsentEntry>;
  readonly inflightPrompts?: Map<string, Promise<{ readonly granted: boolean }>>;
  /** Per (origin, cli) key: epoch ms until which page requests are refused after a denial. */
  readonly denials?: Map<string, number>;
}

export interface NativePortLike {
  readonly onMessage: { addListener: (fn: (response: Record<string, unknown>) => void) => void };
  readonly onDisconnect: { addListener: (fn: () => void) => void };
  postMessage: (message: Record<string, unknown>) => void;
}

export function createNativePortTransport(options: {
  readonly connectNative: () => NativePortLike;
  readonly randomUUID: () => string;
  readonly getDisconnectError?: () => string | undefined;
  readonly timeoutMs?: number;
  readonly scheduleTimer?: typeof setTimeout;
  readonly cancelTimer?: typeof clearTimeout;
}): {
  readonly sendNative: (message: Record<string, unknown>) => Promise<Record<string, unknown>>;
};

export function isCliKey(value: unknown): value is CliName;
export function consentStorageKey(origin: string, cli: CliName): string;
export function parseConsentStorageKey(rawKey: unknown): { origin: string; cli: CliName; key: string } | null;
export function normalizeCanonicalOrigin(value: unknown): string | null;
export function extractTrustedSenderOrigin(sender: ExtensionSender | undefined, runtimeId: string): string | null;
export function isExtensionInternalSender(sender: ExtensionSender | undefined, runtimeId: string): boolean;
export function pruneConsents(rawMap: unknown, now: number): StoredConsentMap;
export function hasConsentForOriginCli(
  consents: StoredConsentMap,
  origin: string,
  cli: CliName,
  now: number,
): boolean;
export function handleBridgeMessage(
  message: unknown,
  sender: ExtensionSender | undefined,
  deps: BridgeMessageDeps,
): Promise<Record<string, unknown>>;
