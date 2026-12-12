#!/usr/bin/env node
/**
 * `papita-typegen --spec <openapi> --out <file.d.ts> [--check]`
 *
 * Without `--check`, writes the types. With `--check`, writes nothing and exits 1 when the committed
 * file differs from what the spec generates, so CI fails on drift. Exit codes: 0 ok, 1 drift or
 * generation failure, 2 usage error.
 */

import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { checkApiTypes, writeApiTypes, type TypegenPaths } from "./index.js";

export const USAGE = "usage: papita-typegen --spec <openapi.json|yaml> --out <types.d.ts> [--check]";

export type ParsedCli = { readonly ok: true; readonly paths: TypegenPaths; readonly check: boolean } | { readonly ok: false };

export function parseCliArgs(argv: readonly string[]): ParsedCli {
  let spec: string | undefined;
  let out: string | undefined;
  let check = false;
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (token === "--check") {
      check = true;
    } else if ((token === "--spec" || token === "--out") && argv[index + 1] !== undefined) {
      const value = argv[index + 1] as string;
      if (token === "--spec") spec = value;
      else out = value;
      index += 1;
    } else {
      return { ok: false };
    }
  }
  if (spec === undefined || out === undefined) return { ok: false };
  return { ok: true, paths: { specPath: spec, outPath: out }, check };
}

/** Runs the CLI and returns the exit code. Never throws. */
export async function runCli(argv: readonly string[]): Promise<number> {
  const parsed = parseCliArgs(argv);
  if (!parsed.ok) {
    console.error(USAGE);
    return 2;
  }
  try {
    if (parsed.check) {
      const result = await checkApiTypes(parsed.paths);
      if (result.inSync) {
        console.log(`types are in sync with ${parsed.paths.specPath}`);
        return 0;
      }
      const reason = result.reason === "missing" ? "is missing" : "has drifted from the spec";
      console.error(`${parsed.paths.outPath} ${reason}; regenerate with: papita-typegen --spec ${parsed.paths.specPath} --out ${parsed.paths.outPath}`);
      return 1;
    }
    await writeApiTypes(parsed.paths);
    console.log(`wrote ${parsed.paths.outPath}`);
    return 0;
  } catch (error) {
    console.error(error instanceof Error ? error.message : "type generation failed");
    return 1;
  }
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
  runCli(process.argv.slice(2)).then((code) => {
    process.exitCode = code;
  });
}
