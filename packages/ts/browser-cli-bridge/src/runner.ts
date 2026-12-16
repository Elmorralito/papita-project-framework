/**
 * Runs one CLI child process with no shell, an explicit environment, a fixed working directory,
 * a wall-clock timeout and a stdout cap. Stderr is discarded so CLI diagnostics never reach the page.
 */

import { spawn } from "node:child_process";
import { constants } from "node:fs";
import { access, stat } from "node:fs/promises";
import { delimiter, join } from "node:path";

import { LIMITS } from "./policy.js";

const KILL_GRACE_MS = 2_000;

export type RunFailureCode = "CLI_NOT_FOUND" | "CLI_FAILED" | "TIMEOUT" | "OUTPUT_TOO_LARGE";

export type RunResult = { readonly ok: true; readonly output: string } | { readonly ok: false; readonly code: RunFailureCode };

export interface RunOptions {
  readonly binary: string;
  readonly args: readonly string[];
  readonly env: Readonly<Record<string, string>>;
  readonly cwd: string;
  readonly timeoutMs?: number;
  readonly maxOutputBytes?: number;
}

/** Spawns `binary` with `args` and resolves once with a bounded result. Never rejects. */
export function runCli(options: RunOptions): Promise<RunResult> {
  const timeoutMs = options.timeoutMs ?? LIMITS.timeoutMs;
  const maxOutputBytes = options.maxOutputBytes ?? LIMITS.outputBytes;

  return new Promise<RunResult>((resolve) => {
    let settled = false;
    let stdoutBytes = 0;
    const stdoutChunks: Buffer[] = [];
    let killTimer: NodeJS.Timeout | undefined;
    let timer: NodeJS.Timeout | undefined;

    const finish = (result: RunResult): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (killTimer !== undefined) clearTimeout(killTimer);
      resolve(result);
    };

    const stopChild = (child: ReturnType<typeof spawn>, result: RunResult): void => {
      finish(result);
      const sendSignal = (sig: NodeJS.Signals): void => {
        if (process.platform !== "win32" && child.pid !== undefined) {
          try {
            process.kill(-child.pid, sig);
            return;
          } catch {
            // fall through to direct child signal
          }
        }
        child.kill(sig);
      };
      sendSignal("SIGTERM");
      killTimer = setTimeout(() => sendSignal("SIGKILL"), KILL_GRACE_MS);
      killTimer.unref();
    };

    let child: ReturnType<typeof spawn>;
    try {
      child = spawn(options.binary, [...options.args], {
        cwd: options.cwd,
        env: { ...options.env },
        shell: false,
        detached: process.platform !== "win32",
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
      });
    } catch {
      finish({ ok: false, code: "CLI_FAILED" });
      return;
    }

    timer = setTimeout(() => stopChild(child, { ok: false, code: "TIMEOUT" }), timeoutMs);

    child.stdout?.on("data", (chunk: Buffer) => {
      if (settled) return;
      stdoutBytes += chunk.byteLength;
      if (stdoutBytes > maxOutputBytes) {
        stopChild(child, { ok: false, code: "OUTPUT_TOO_LARGE" });
        return;
      }
      stdoutChunks.push(chunk);
    });
    // Discard stderr: it may carry prompt fragments or credentials, and it never reaches the browser.
    child.stderr?.on("data", () => undefined);

    child.on("error", (error: NodeJS.ErrnoException) => {
      finish({ ok: false, code: error.code === "ENOENT" ? "CLI_NOT_FOUND" : "CLI_FAILED" });
    });

    child.on("close", (code) => {
      if (code !== 0) {
        finish({ ok: false, code: "CLI_FAILED" });
        return;
      }
      const output = Buffer.concat(stdoutChunks).toString("utf8").trimEnd();
      finish({ ok: true, output });
    });
  });
}

/** Checks whether `binary` resolves to an executable regular file on `pathValue` without spawning it. */
export async function isBinaryOnPath(binary: string, pathValue: string | undefined): Promise<boolean> {
  if (
    binary === "" ||
    binary.includes("/") ||
    binary.includes("\\") ||
    binary.includes("\u0000") ||
    pathValue === undefined ||
    pathValue === ""
  ) {
    return false;
  }
  for (const dir of pathValue.split(delimiter)) {
    if (dir === "") continue;
    const candidate = join(dir, binary);
    try {
      const info = await stat(candidate);
      if (!info.isFile()) continue;
      await access(candidate, constants.X_OK);
      return true;
    } catch {
      // keep searching PATH entries
    }
  }
  return false;
}
