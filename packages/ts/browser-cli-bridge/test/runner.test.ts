import { chmod, mkdir, mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";

import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { isBinaryOnPath, runCli } from "../src/runner.js";

/** A stand-in CLI: behaviour is chosen by the first argument, so no real AI CLI is needed. */
const FAKE_CLI = `
const mode = process.argv[2];
const rest = process.argv.slice(3);
if (mode === "echo") process.stdout.write(JSON.stringify(rest));
else if (mode === "fail") process.exit(3);
else if (mode === "sleep") setTimeout(() => {}, 60_000);
else if (mode === "big") process.stdout.write("x".repeat(100_000));
else if (mode === "stderr") { process.stderr.write("SECRET-DIAGNOSTIC"); process.stdout.write("ok"); }
else if (mode === "env") process.stdout.write(JSON.stringify(Object.keys(process.env).sort()));
else if (mode === "cwd") process.stdout.write(process.cwd());
`;

describe("runCli", () => {
  let dir: string;
  let script: string;

  beforeAll(async () => {
    dir = await mkdtemp(join(tmpdir(), "bridge-runner-"));
    script = join(dir, "fake-cli.mjs");
    await writeFile(script, FAKE_CLI);
  });

  afterAll(async () => {
    await rm(dir, { recursive: true, force: true });
  });

  const base = (mode: string, extra: Partial<Parameters<typeof runCli>[0]> = {}) => ({
    binary: process.execPath,
    args: [script, mode],
    env: {},
    cwd: dir,
    ...extra,
  });

  it("passes arguments verbatim and returns stdout", async () => {
    const result = await runCli(base("echo", { args: [script, "echo", "$(whoami)", "; rm -rf /", "--tools", ""] }));
    expect(result).toEqual({ ok: true, output: JSON.stringify(["$(whoami)", "; rm -rf /", "--tools", ""]) });
  });

  it("reports a non-zero exit as CLI_FAILED", async () => {
    expect(await runCli(base("fail"))).toEqual({ ok: false, code: "CLI_FAILED" });
  });

  it("stops a child that runs past the timeout", async () => {
    const started = Date.now();
    const result = await runCli(base("sleep", { timeoutMs: 150 }));
    expect(result).toEqual({ ok: false, code: "TIMEOUT" });
    expect(Date.now() - started).toBeLessThan(2000);
  });

  it("stops a child whose output exceeds the cap", async () => {
    expect(await runCli(base("big", { maxOutputBytes: 1000 }))).toEqual({ ok: false, code: "OUTPUT_TOO_LARGE" });
  });

  it("reports a missing binary as CLI_NOT_FOUND", async () => {
    const result = await runCli({ binary: join(dir, "no-such-binary"), args: [], env: {}, cwd: dir });
    expect(result).toEqual({ ok: false, code: "CLI_NOT_FOUND" });
  });

  it("never returns stderr", async () => {
    const result = await runCli(base("stderr"));
    expect(result).toEqual({ ok: true, output: "ok" });
  });

  it("gives the child only the environment it was handed", async () => {
    const result = await runCli(base("env", { env: { PATH: "/usr/bin", SECRET_TOKEN: "x" } }));
    // macOS adds __CF_* to every process; that is the OS, not the runner, so it is ignored here.
    const keys = result.ok ? (JSON.parse(result.output) as string[]).filter((key) => !key.startsWith("__CF_")) : [];
    expect(keys).toEqual(["PATH", "SECRET_TOKEN"]);
  });

  it("runs the child in the working directory it was given", async () => {
    const result = await runCli(base("cwd"));
    // On some systems the temp directory is a symlink; the child reports the resolved path.
    expect(result).toEqual({ ok: true, output: await realpath(dir) });
  });

  it("checks executable regular files on PATH cleanly", async () => {
    const binDir = join(dir, "bin");
    await mkdir(binDir, { recursive: true });
    await mkdir(join(binDir, "subdir-not-exec"));
    const nonExec = join(binDir, "not-exec");
    await writeFile(nonExec, "#!/bin/sh\n", { mode: 0o644 });
    const execFile = join(binDir, "my-cli");
    await writeFile(execFile, "#!/bin/sh\nexit 0\n", { mode: 0o755 });
    await chmod(execFile, 0o755);

    const pathEnv = `/nonexistent${delimiter}${binDir}`;
    expect(await isBinaryOnPath("my-cli", pathEnv)).toBe(true);
    expect(await isBinaryOnPath("not-exec", pathEnv)).toBe(false);
    expect(await isBinaryOnPath("subdir-not-exec", pathEnv)).toBe(false);
    expect(await isBinaryOnPath("../my-cli", pathEnv)).toBe(false);
    expect(await isBinaryOnPath("", pathEnv)).toBe(false);
  });
});
