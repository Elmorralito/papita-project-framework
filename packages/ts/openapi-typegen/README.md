# @papita/openapi-typegen

Generates TypeScript types from an OpenAPI document and fails CI when the committed types no longer match it.
It wraps [`openapi-typescript`](https://github.com/openapi-ts/openapi-typescript).

```sh
pnpm add -D "@papita/openapi-typegen@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/openapi-typegen"

# regenerate after changing the API spec
pnpm exec papita-typegen --spec openapi/openapi.json --out src/types/api.d.ts

# CI: exit 1 if src/types/api.d.ts is missing or differs from what the spec produces
pnpm exec papita-typegen --spec openapi/openapi.json --out src/types/api.d.ts --check
```

Add the check to the app's scripts (for example `"typegen:check": "papita-typegen --spec openapi/openapi.json --out src/types/api.d.ts --check"`).
The reusable Node quality workflow runs only the scripts listed in its `scripts` input (default: `build`, `typecheck`, `test`),
so add `typegen:check` there to run it on every change.

## Output

- Deterministic: the same spec always produces the same bytes.
- The header names only the spec's file name, so no local directory ends up in committed files.
- JSON and YAML specs are accepted.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Written (default) or in sync (`--check`) |
| 1 | Drift, missing output, or the spec could not be generated |
| 2 | Usage error |

## Why TypeScript 5 here

`openapi-typescript` builds its output with the TypeScript 5 compiler API. The TypeScript 7 native port does
not provide that API, so this package depends on `typescript` 5.9.3. The pin is local to this package: the rest
of the workspace compiles with TypeScript 7. The workspace root adds a `pnpm.overrides` entry so
`openapi-typescript` always resolves that compiler even when Dependabot bumps other packages to TypeScript 7;
Python tests in `papita-platform` fail if either pin drifts.

## Development

```sh
pnpm --filter @papita/openapi-typegen test
```

The tests regenerate `test/fixtures/api.d.ts` from `test/fixtures/openapi.json` and assert byte equality, so
the fixture stays in sync with the generator. To refresh it after an intentional generator upgrade:

```sh
pnpm --filter @papita/openapi-typegen build
node packages/ts/openapi-typegen/dist/cli.js --spec packages/ts/openapi-typegen/test/fixtures/openapi.json --out packages/ts/openapi-typegen/test/fixtures/api.d.ts
```
