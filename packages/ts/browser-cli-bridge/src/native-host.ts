#!/usr/bin/env node
/**
 * Native Messaging host entry point. The browser launches it through the generated launcher.
 * stdout carries only framed responses, so nothing in this process may write to it except the
 * frame writer. Diagnostics go to stderr, and only generic text.
 */

import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { serve, type HostDependencies } from "./host.js";
import { createRateLimiter } from "./policy.js";
import { ensureRunDir, loadConfig, resolveConfigDir } from "./store.js";

async function main(): Promise<number> {
  if (process.getuid?.() === 0) {
    process.stderr.write("papita-cli-bridge: refusing to run as root\n");
    return 1;
  }
  const config = await loadConfig(resolveConfigDir(process.env));
  const deps: HostDependencies = {
    config,
    runDir: await ensureRunDir(config.configDir),
    rateLimiter: createRateLimiter(),
    now: () => Date.now(),
    env: process.env,
  };
  await serve(process.stdin, (frame) => {
    process.stdout.write(frame);
  }, deps);
  return 0;
}

function isEntryPoint(moduleUrl: string): boolean {
  const entry = process.argv[1];
  if (entry === undefined) return false;
  try {
    return realpathSync(entry) === fileURLToPath(moduleUrl);
  } catch {
    return false;
  }
}

if (isEntryPoint(import.meta.url)) {
  main().then(
    (code) => {
      process.exitCode = code;
    },
    () => {
      process.stderr.write("papita-cli-bridge: host failed\n");
      process.exitCode = 1;
    },
  );
}
