import { chmod, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { CONFIG_FILE, CONSENT_FILE, grantConsent, hasActiveConsent, loadConfig, readConsents, resolveConfigDir, revokeConsent } from "../src/store.js";

describe("resolveConfigDir", () => {
  it("prefers PAPITA_CLI_BRIDGE_HOME", () => {
    expect(resolveConfigDir({ PAPITA_CLI_BRIDGE_HOME: "/opt/bridge" }, "/srv/papita-test")).toBe("/opt/bridge");
  });

  it("falls back to ~/.config/papita-cli-bridge", () => {
    expect(resolveConfigDir({}, "/srv/papita-test")).toBe(join("/srv/papita-test", ".config", "papita-cli-bridge"));
  });
});

describe("store", () => {
  let dir: string;

  beforeEach(async () => {
    dir = await mkdtemp(join(tmpdir(), "bridge-store-"));
  });

  afterEach(async () => {
    await rm(dir, { recursive: true, force: true });
  });

  describe("loadConfig", () => {
    it("fails closed when the config file is missing", async () => {
      const config = await loadConfig(dir);
      expect(config.allowedOrigins.size).toBe(0);
      expect([...config.enabledClis]).toEqual(["claude"]);
      expect(config.extraEnv).toEqual([]);
    });

    it("loads the allowlist, enabledClis, and drops invalid extra env names", async () => {
      await writeFile(
        join(dir, CONFIG_FILE),
        JSON.stringify({
          allowedOrigins: ["https://app.example.com"],
          enabledClis: ["claude", "codex"],
          extraEnv: ["ANTHROPIC_API_KEY", "PATH"],
        }),
        { mode: 0o600 },
      );
      const config = await loadConfig(dir);
      expect([...config.allowedOrigins]).toEqual(["https://app.example.com"]);
      expect([...config.enabledClis]).toEqual(["claude", "codex"]);
      expect(config.extraEnv).toEqual(["ANTHROPIC_API_KEY"]);
    });

    it("denies all CLIs if enabledClis contains an unknown entry", async () => {
      await writeFile(
        join(dir, CONFIG_FILE),
        JSON.stringify({ allowedOrigins: ["https://app.example.com"], enabledClis: ["claude", "rm"] }),
        { mode: 0o600 },
      );
      expect((await loadConfig(dir)).enabledClis.size).toBe(0);
    });

    it("denies everything when any allowlist entry is not an exact origin", async () => {
      await writeFile(
        join(dir, CONFIG_FILE),
        JSON.stringify({ allowedOrigins: ["https://app.example.com", "https://*.example.com"] }),
        { mode: 0o600 },
      );
      expect((await loadConfig(dir)).allowedOrigins.size).toBe(0);
    });

    it("ignores a config that group or others can write", async () => {
      const path = join(dir, CONFIG_FILE);
      await writeFile(path, JSON.stringify({ allowedOrigins: ["https://app.example.com"] }));
      await chmod(path, 0o666);
      expect((await loadConfig(dir)).allowedOrigins.size).toBe(0);
    });
  });

  describe("consent", () => {
    const origin = "https://app.example.com";

    it("writes consent files owner-only", async () => {
      await grantConsent(dir, origin, 1_000, 5_000);
      const info = await stat(join(dir, CONSENT_FILE));
      expect(info.mode & 0o777).toBe(0o600);
    });

    it("grants consent until now + ttl and expires it afterwards", async () => {
      await grantConsent(dir, origin, 1_000, 5_000);
      const consents = await readConsents(dir);
      expect(hasActiveConsent(consents, origin, 5_999)).toBe(true);
      expect(hasActiveConsent(consents, origin, 6_000)).toBe(false);
    });

    it("keeps other origins when granting a new one", async () => {
      await grantConsent(dir, origin, 0, 10_000);
      await grantConsent(dir, "http://localhost:5173", 0, 10_000);
      const consents = await readConsents(dir);
      expect(Object.keys(consents).sort()).toEqual([origin, "http://localhost:5173"].sort());
    });

    it("refuses to grant consent to a non-origin", async () => {
      await expect(grantConsent(dir, "https://app.example.com/", 0)).rejects.toThrow(TypeError);
    });

    it("revokes one origin without touching the others", async () => {
      await grantConsent(dir, origin, 0, 10_000);
      await grantConsent(dir, "http://localhost:5173", 0, 10_000);
      await revokeConsent(dir, origin);
      expect(Object.keys(await readConsents(dir))).toEqual(["http://localhost:5173"]);
    });

    it("drops malformed consent entries on read", async () => {
      await writeFile(
        join(dir, CONSENT_FILE),
        JSON.stringify({ [origin]: 9_999, "https://bad.example.com/": 9_999, [`${origin}/x`]: 1, "http://localhost:1": "soon" }),
        { mode: 0o600 },
      );
      expect(Object.keys(await readConsents(dir))).toEqual([origin]);
    });

    it("treats a consent file writable by others as empty", async () => {
      const path = join(dir, CONSENT_FILE);
      await writeFile(path, JSON.stringify({ [origin]: Date.now() + 60_000 }));
      await chmod(path, 0o620);
      expect(await readConsents(dir)).toEqual({});
    });

    it("keeps the file contents as plain JSON", async () => {
      await grantConsent(dir, origin, 0, 100);
      expect(JSON.parse(await readFile(join(dir, CONSENT_FILE), "utf8"))).toEqual({ [origin]: 100 });
    });

    it("scopes CLI-specific consent strictly per (origin, cli) pair", async () => {
      await grantConsent(dir, origin, 1_000, 5_000, "claude");
      const consents = await readConsents(dir);
      expect(hasActiveConsent(consents, origin, 2_000, "claude")).toBe(true);
      expect(hasActiveConsent(consents, origin, 2_000, "codex")).toBe(false);
      await grantConsent(dir, origin, 1_000, 5_000, "codex");
      expect(hasActiveConsent(await readConsents(dir), origin, 2_000, "codex")).toBe(true);
      await revokeConsent(dir, origin, "claude");
      const after = await readConsents(dir);
      expect(hasActiveConsent(after, origin, 2_000, "claude")).toBe(false);
      expect(hasActiveConsent(after, origin, 2_000, "codex")).toBe(true);
    });
  });
});
