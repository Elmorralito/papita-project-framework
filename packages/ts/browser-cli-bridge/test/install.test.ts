import { readFile, rm, stat, mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { HOST_NAME, install, launcherScript, main, nativeMessagingDirs, type InstallOptions } from "../src/install.js";
import { CONSENT_FILE, readConsents } from "../src/store.js";

const EXTENSION_ID = "abcdefghijklmnopabcdefghijklmnop";

describe("nativeMessagingDirs", () => {
  it("uses the macOS application-support locations", () => {
    expect(nativeMessagingDirs("/h", "darwin", ["chrome", "chromium"])).toEqual([
      "/h/Library/Application Support/Google/Chrome/NativeMessagingHosts",
      "/h/Library/Application Support/Chromium/NativeMessagingHosts",
    ]);
  });

  it("uses the Linux config locations", () => {
    expect(nativeMessagingDirs("/h", "linux", ["chrome"])).toEqual(["/h/.config/google-chrome/NativeMessagingHosts"]);
  });

  it("refuses platforms the installer does not support", () => {
    expect(() => nativeMessagingDirs("/h", "win32", ["chrome"])).toThrow(/unsupported platform/);
  });
});

describe("launcherScript", () => {
  it("runs the host with absolute paths and forwards arguments", () => {
    const script = launcherScript("/usr/local/bin/node", "/opt/bridge/dist/native-host.js");
    expect(script.split("\n")[0]).toBe("#!/bin/sh");
    expect(script).toContain(`exec '/usr/local/bin/node' '/opt/bridge/dist/native-host.js' "$@"`);
  });
});

describe("install", () => {
  let home: string;
  let base: InstallOptions;

  beforeEach(async () => {
    home = await mkdtemp(join(tmpdir(), "bridge-install-"));
    base = {
      home,
      configDir: join(home, "cfg"),
      extensionId: EXTENSION_ID,
      origins: ["https://app.example.com", "http://localhost:5173"],
      nodePath: "/usr/local/bin/node",
      hostEntry: "/opt/bridge/dist/native-host.js",
      platform: "linux",
    };
  });

  afterEach(async () => {
    await rm(home, { recursive: true, force: true });
  });

  it("writes the config, launcher and a manifest that only the extension id may use", async () => {
    const result = await install(base);

    const config = JSON.parse(await readFile(result.configPath, "utf8")) as unknown;
    expect(config).toEqual({ allowedOrigins: ["http://localhost:5173", "https://app.example.com"], extraEnv: [] });
    expect((await stat(result.configPath)).mode & 0o777).toBe(0o600);

    expect((await stat(result.launcherPath)).mode & 0o777).toBe(0o700);

    const [manifestPath] = result.manifestPaths;
    expect(manifestPath).toBe(join(home, ".config", "google-chrome", "NativeMessagingHosts", `${HOST_NAME}.json`));
    const manifest = JSON.parse(await readFile(manifestPath ?? "", "utf8")) as Record<string, unknown>;
    expect(manifest).toEqual({
      name: HOST_NAME,
      description: "Papita browser-to-CLI bridge (ADR-0014)",
      path: result.launcherPath,
      type: "stdio",
      allowed_origins: [`chrome-extension://${EXTENSION_ID}/`],
    });
  });

  it("is safe to run again with the same options", async () => {
    await install(base);
    await expect(install(base)).resolves.toMatchObject({ manifestPaths: expect.any(Array) });
  });

  it("writes one manifest per requested browser", async () => {
    const result = await install({ ...base, browsers: ["chrome", "chromium"] });
    expect(result.manifestPaths).toHaveLength(2);
  });

  it("rejects an extension id that is not 32 characters from a to p", async () => {
    await expect(install({ ...base, extensionId: "not-an-extension-id" })).rejects.toThrow(/extension id/);
  });

  it("requires at least one origin", async () => {
    await expect(install({ ...base, origins: [] })).rejects.toThrow(/--origin/);
  });

  it("rejects an origin that is not exact", async () => {
    await expect(install({ ...base, origins: ["https://app.example.com/"] })).rejects.toThrow(TypeError);
  });

  it("rejects extra env names that are not allowed", async () => {
    await expect(install({ ...base, extraEnv: ["NODE_OPTIONS"] })).rejects.toThrow(/not allowed/);
  });

  it("rejects paths that could break out of the launcher's quoting", async () => {
    await expect(install({ ...base, hostEntry: "/opt/it's/host.js" })).rejects.toThrow(/absolute path/);
    await expect(install({ ...base, nodePath: "relative/node" })).rejects.toThrow(/absolute path/);
  });

  it("rejects an unknown browser", async () => {
    await expect(install({ ...base, browsers: ["firefox" as never] })).rejects.toThrow(/unknown browser/);
  });

  it("writes enabledClis when provided and rejects unknown CLIs", async () => {
    const result = await install({ ...base, enabledClis: ["cursor", "claude", "cursor"] });
    const config = JSON.parse(await readFile(result.configPath, "utf8")) as unknown;
    expect(config).toEqual({
      allowedOrigins: ["http://localhost:5173", "https://app.example.com"],
      enabledClis: ["claude", "cursor"],
      extraEnv: [],
    });
    await expect(install({ ...base, enabledClis: ["rm" as never] })).rejects.toThrow(/unknown cli/);
  });

  it("grants and revokes per-CLI consent via CLI commands", async () => {
    const prevBridgeHome = process.env["PAPITA_CLI_BRIDGE_HOME"];
    process.env["PAPITA_CLI_BRIDGE_HOME"] = base.configDir;
    try {
      expect(await main(["consent", "grant", "http://localhost:5173", "--cli", "codex", "--ttl-hours", "4"])).toBe(0);
      expect(await main(["consent", "grant", "http://localhost:5173", "--ttl-hours", "4"])).toBe(0);
      let raw = JSON.parse(await readFile(join(base.configDir, CONSENT_FILE), "utf8")) as Record<string, number>;
      expect(Object.keys(raw).sort()).toEqual(["http://localhost:5173|claude", "http://localhost:5173|codex"]);

      expect(await main(["consent", "revoke", "http://localhost:5173", "--cli", "claude"])).toBe(0);
      raw = await readConsents(base.configDir);
      expect(Object.keys(raw)).toEqual(["http://localhost:5173|codex"]);

      expect(await main(["consent", "revoke", "http://localhost:5173"])).toBe(0);
      expect(await readConsents(base.configDir)).toEqual({});
    } finally {
      if (prevBridgeHome === undefined) {
        delete process.env["PAPITA_CLI_BRIDGE_HOME"];
      } else {
        process.env["PAPITA_CLI_BRIDGE_HOME"] = prevBridgeHome;
      }
    }
  });
});
