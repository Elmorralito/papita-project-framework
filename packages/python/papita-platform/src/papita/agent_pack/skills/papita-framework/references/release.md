# Versioning and releases

One SemVer line for every package in the repo (`pyproject.toml`, `package.json`,
`Chart.yaml`), one `vX.Y.Z` tag per release, cut by `papita release`.

## How the version is chosen

| Commit header | Bump |
|---|---|
| `feat: …` | minor |
| `fix: …`, `perf: …` | patch |
| `feat!: …` or a `BREAKING CHANGE:` footer | major (minor while the version is 0.x) |
| `docs`, `chore`, `ci`, `refactor`, `test`, `build`, non-conventional | none |

Squash-merge PRs with a Conventional Commit title; that title is what the release reads.

## Cutting a release (human-driven)

1. Run the `release` workflow from the Actions tab with **dry-run** on; read the summary.
2. Run it again with **dry-run** off; a reviewer approves the `release` environment.
3. The job stamps every manifest, prepends `CHANGELOG.md`, commits `chore(release): vX.Y.Z`,
   tags, pushes atomically and creates the GitHub release.

Locally, without pushing: `papita release plan`, then (with human approval)
`papita release prepare`.

## Invariants for agents

- Never hand-edit a version field or `CHANGELOG.md`; never create `v*` tags yourself.
- New packages start at the current version (`papita versions check` prints it).
- Breaking changes need `!` or a `BREAKING CHANGE:` footer and a migration note in
  `docs/UPGRADING.md`.
- Consumers pin framework artifacts to one tag; upgrade them together and run
  `papita agents sync` afterwards.

## Verify

```bash
papita versions check
papita release plan
```
