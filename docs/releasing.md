# Releasing

Every release is one tag, `vX.Y.Z`, that covers all packages in the monorepo: the Python
package, the TypeScript packages, the Helm library chart, the reusable workflows and the
template (ADR-0012).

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

1. Open **Actions → release → Run workflow** on `main`. Keep **dry-run** checked.
2. Read the job summary: it shows the next tag and the release notes.
3. Run it again with **dry-run** unchecked. The `Tag and publish` job waits for a reviewer
   on the `release` environment.
4. After approval the job:
   - stamps the version into every manifest;
   - prepends the notes to `CHANGELOG.md`;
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

## Adding a package

Nothing to configure. Give the new `pyproject.toml`, `package.json` or `Chart.yaml` the
current version (`versions check` prints it) and it joins the release line.

These paths are never stamped: `examples/`, `template/`, test fixtures, `node_modules` and
virtualenvs, plus manifests without a static version (for example `dynamic = ["version"]`
or a private workspace root).
