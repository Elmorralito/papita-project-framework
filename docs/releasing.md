# Releasing

Every release is one tag, `vX.Y.Z`, that covers all packages in the monorepo: the Python
package, the TypeScript packages, the Helm library chart and the reusable workflows and
composite actions under `.github/` (ADR-0012). The Copier template (`template/`) and the example
app (`examples/minimal-app/`) are part of the same tag. The release stamps
`framework_version` in `copier.yml`, then regenerates the example from the template.
The release stamps versions and creates the tag and GitHub release; it does not publish
artifacts to registries yet (pushing the chart to `oci://ghcr.io/elmorralito/charts` is planned).
After the stamp, `papita release prepare` regenerates `examples/minimal-app` with
`scripts/check-template-drift.sh --update` so the example tracks the new `framework_version`.

Stamping rewrites top-level `version`/`appVersion` fields, plus `^`, `~` or exact ranges in
a `package.json` `peerDependencies` object that point at a sibling package of the same
release (the operator is kept). `papita versions check` fails if such a peer range lags the
shared version. Runtime and dev dependencies on siblings are never stamped, because the
lockfile pins them and a release does not regenerate it (`--frozen-lockfile` would fail):
declare them with `workspace:` specs and let pnpm resolve them. In-repo `file://` chart
dependencies use a range (`>=0.1.0-0`) so they keep matching. The example chart's
`Chart.lock` is not committed (it is gitignored with the vendored `charts/`), because a lock of
an in-repo library would go stale on every bump: without a lock, `helm dependency build`
resolves the range and writes a fresh one. Apps that consume a released chart still commit
their own `Chart.lock` and run `helm dependency update` when they bump the dependency.

## How versions are chosen

`papita release` reads the Conventional Commit headers on `main` since the last stable tag:

| Commit | Bump |
|---|---|
| `feat: …` | minor |
| `fix: …`, `perf: …` | patch |
| `feat!: …` or a `BREAKING CHANGE:` footer | major (minor while the version is `0.x`) |
| `docs:`, `chore:`, `ci:`, `refactor:`, `test:` and non-conventional commits | none |

Squash-merge pull requests and give each a Conventional Commit title; that title becomes the
commit header the release reads.

## Cutting a release

The release is gated on the framework's own CI ([ci.md](architecture/ci.md)): when there is
something to release, the plan job requires the `CI gate` check of `ci.yml` to have passed on the
exact commit being released (`required-checks-gate` in commit mode). `CI gate` covers the secret
scan, Actions lint, Trivy, the Python and TypeScript suites, the example Compose check and
template drift. Dispatch only after CI on `main` is green; otherwise the plan job fails before
anything is tagged.

1. Open **Actions → release → Run workflow** on `main`. Keep **dry-run** checked.
2. Read the job summary: it shows the next tag and the release notes.
3. Run it again with **dry-run** unchecked. The `Tag and release` job waits for a reviewer
   on the `release` environment.
4. After approval the job:
   - stamps the version into every manifest;
   - prepends the notes to `CHANGELOG.md`;
   - regenerates `examples/minimal-app` from the stamped template;
   - commits `chore(release): vX.Y.Z` and creates an annotated tag;
   - pushes both atomically, so neither lands if `main` moved;
   - creates the GitHub release.

For a pre-release, check **prerelease** and pick a channel. Repeated runs give
`X.Y.Z-rc.1`, `X.Y.Z-rc.2` and so on. A later stable run promotes the line to `X.Y.Z`.

The same steps work locally, without pushing:

```bash
export PYTHONPATH=packages/python/papita-platform/src
python3 -m papita.cli.main versions list     # every versioned manifest
python3 -m papita.cli.main versions check    # fails if any manifest disagrees
python3 -m papita.cli.main release plan      # next version, changes nothing
python3 -m papita.cli.main release prepare   # commit + tag locally, never pushes
```

## One-time repository setup

1. **Environment:** create the `release` environment with required reviewers, and limit
   its deployment branches to `main`. Without reviewers, nothing stops an unreviewed tag.
2. **Tag ruleset:** protect `v*` tags so only the release identity can create them, and
   no one can update or delete them.
3. **Protected `main`:** `GITHUB_TOKEN` cannot bypass branch rulesets. If `main` is
   protected, create a GitHub App that has only the `contents: write` permission:
   - add it to the bypass list of the branch and tag rulesets;
   - store its client ID in the repository variable `RELEASE_APP_CLIENT_ID`;
   - store its private key in the `release` environment secret `RELEASE_APP_PRIVATE_KEY`.

   Tags pushed with `GITHUB_TOKEN` do not trigger other workflows. Publishing therefore
   belongs in the release workflow itself, or must be triggered by the App token.
4. **Required check:** require `CI gate` on `main` so the commit the release evaluates already
   passed it.

Apps release with `reusable-release` instead of copying this workflow; the
[example caller set](../examples/github-workflows/README.md) chains it to publish, promote and sync.

## Adding a package

Nothing to configure. Give the new `pyproject.toml`, `package.json` or `Chart.yaml` the
current version (`versions check` prints it) and it joins the release line. The root
`copier.yml` joins it through its `framework_version` default, so the template always
depends on the release it ships with; its other questions are never touched.

These paths are never line-stamped: `examples/`, `template/`, test fixtures, `node_modules` and
virtualenvs, plus manifests without a static version (for example `dynamic = ["version"]`
or a private workspace root). `examples/minimal-app` is regenerated from `template/` after
the stamp instead.
