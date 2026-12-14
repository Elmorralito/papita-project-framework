# Update to a new framework release

A framework release is one tag `vX.Y.Z` for every artifact: the Python package, the TypeScript
packages, the Helm library chart, the reusable workflows and the agent pack
([ADR-0012](../adr/0012-versioning.md)). Upgrade all of them together, in one pull request, so
the app never runs a mix of releases.

## What a version number promises

| Bump | Meaning | What you do |
|---|---|---|
| Patch `X.Y.Z+1` | fixes only | bump and run the checks |
| Minor `X.Y+1.0` | new features, backward compatible | bump, run the checks, adopt the new features when you want them |
| Major `X+1.0.0` | breaking changes | follow the version's section in [UPGRADING.md](../UPGRADING.md) step by step |
| Pre-release `X.Y.Z-rc.N` | release candidate | try it on a branch or in preprod only |

Before each upgrade, read the release notes of **every** version between your current tag and
the target, and the matching sections of [UPGRADING.md](../UPGRADING.md). Some changes need a
planned migration even within a major version, for example moving a chart object between a
Helm hook and a regular release object.

## Upgrade checklist

Work on a branch, for example `chore/framework-vX.Y.Z`.

### 1. Resolve the release commit

The workflows pin a commit SHA, not the tag. Resolve the tag once and reuse the SHA everywhere:

```bash
git ls-remote https://github.com/Elmorralito/papita-project-framework.git 'refs/tags/vX.Y.Z' 'refs/tags/vX.Y.Z^{}'
```

For an annotated tag, use the `^{}` line: that is the commit the tag points to.

### 2. Find every pin

```bash
rg -n 'papita-project-framework|papita-app-lib' --glob '!**/node_modules/**' .
```

You should find:

- the Python dependency in `backend/pyproject.toml` (`tag = "vX.Y.Z"`);
- the TypeScript dependencies in `frontend/package.json` (`#vX.Y.Z&path:...`);
- the library chart in `deploy/chart/Chart.yaml` and `deploy/chart/vendor/papita-app-lib/`;
- every `uses: Elmorralito/papita-project-framework/...@<sha> # vX.Y.Z` in `.github/workflows/`.

### 3. Bump each artifact

1. **Python:** change the tag, then refresh the lock file:

   ```bash
   cd backend && poetry lock && poetry install
   ```

2. **TypeScript:** re-add each package at the new tag:

   ```bash
   cd frontend
   pnpm add "@papita/web-core@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/web-core"
   # repeat for @papita/ui and @papita/next-bff if the app uses them
   ```

3. **Helm library chart:** replace the vendored copy with the one from the new tag, bump the
   `version` in `Chart.yaml`, and refresh the lock:

   ```bash
   rm -r deploy/chart/vendor/papita-app-lib
   cp -R <framework-checkout>/charts/papita-app-lib deploy/chart/vendor/papita-app-lib
   helm dependency update deploy/chart
   ```

   Once OCI publishing ships (**planned**), this becomes a version bump in `Chart.yaml`.
4. **Workflows:** set every framework `uses:` to the new SHA with the `# vX.Y.Z` comment. All
   callers must use the same SHA. Dependabot's `github-actions` updates open these pull requests
   for you, but they bump only the workflows: merge them together with the other artifacts, not
   on their own.
5. **CLI:** reinstall the `papita` CLI at the new tag, so the local commands match CI.

### 4. Refresh the agent layer

```bash
papita agents sync --root . --dry-run   # see what changes
papita agents sync --root .
papita agents verify --root .
```

`sync` overwrites only the managed files (`.cursor/rules/papita/**`, the framework skills, the
hook script, `.cursor/CLAUDE.md`) and merges the framework's hook entries. Project-owned files
(`.cursor/AGENTS.md`, `.cursor/rules/project/**`, `.papita/project.toml`) are never touched. If
`verify` reports an edited managed file, move that edit into a project rule: the next sync would
overwrite it again.

### 5. Verify

```bash
papita doctor project --root .
papita doctor secrets --root .
```

Then run the full backend and frontend test suites, and compare the rendered chart before and
after the upgrade for every overlay. With the bumps committed on the branch:

```bash
git switch main
helm dependency build deploy/chart && helm template <app> deploy/chart -f deploy/chart/values.prod.yaml > /tmp/before.yaml
git switch chore/framework-vX.Y.Z
helm dependency build deploy/chart && helm template <app> deploy/chart -f deploy/chart/values.prod.yaml > /tmp/after.yaml
diff -u /tmp/before.yaml /tmp/after.yaml
```

Read every change in the diff. A new hardened default (a tighter NetworkPolicy, a new security
context field) can need a values change or a named opt-out. The NOTES output lists every opt-out
in effect.

### 6. Roll out

1. Open the pull request with all the bumps together. `CI gate` must pass.
2. Merge it. The app's release workflow deploys to preprod. Check the app there, including the
   features the release notes call out.
3. Approve the prod promotion.

To roll back, revert the upgrade pull request, or redeploy the previous app tag with
`deploy.yml`.

## When the upgrade conflicts with your customisations

- **A framework default changed** and the app relied on the old one: set the old value
  explicitly in settings or chart values, if the framework still allows it, and note why.
- **An extension point changed signature**: update your adapter or registration. Major
  releases list these in [UPGRADING.md](../UPGRADING.md).
- **You had patched a framework file** (a vendored chart template, a managed agent rule): drop
  the patch, re-apply the behaviour through an extension point, and open a framework issue if
  none fits. See [Extend and customise](extending.md).

## The Copier template

`copier update --vcs-ref vX.Y.Z` also updates the **plumbing** the template generated: workflow
callers, Dockerfiles, the chart skeleton and overlays, deploy scripts, pre-commit, CODEOWNERS,
Dependabot and the other hygiene files. Answer its conflicts with the same rule: keep your app
code, take the framework's plumbing.

The **starter code** is written once and then belongs to the app, so `copier update` never
touches it (`_skip_if_exists` in `copier.yml`):

- `backend/src/**`, `backend/tests/**` and `backend/README.md`
- `frontend/src/**`, `frontend/public/**` and `frontend/index.html`
- `compose.yaml` and `README.md`

Changes to these files in a release are not applied for you. Read the release notes and
[UPGRADING.md](../UPGRADING.md), then compare your files with a fresh render of the target tag,
for example with the answers recorded in `.copier-answers.yml`:

```bash
copier copy --vcs-ref vX.Y.Z --data-file .copier-answers.yml \
  --data framework_commit=<sha> gh:Elmorralito/papita-project-framework /tmp/render
diff -ru backend/src /tmp/render/backend/src
```

The answers are kept in `.copier-answers.yml` and include `strictness` (`strict` or `lite`).
Changing it later with `copier update --data strictness=lite` adds or removes the optional CI
jobs (Trivy, hadolint, requirements check, docstring coverage) and the extra lint rules; the
starter code is not rewritten.

`framework_commit` is required: resolve it as shown in [step 1](#1-resolve-the-release-commit) and
pass it with `--data framework_commit=<sha>` whenever you move to a new tag.
