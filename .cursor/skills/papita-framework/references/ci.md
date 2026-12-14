# CI workflows

GitHub Actions hygiene for apps and the framework. Workflow and composite-action edits change
what runs with repository credentials, so they always need human approval.

## Use the framework workflows

Apps call the framework's reusable workflows instead of writing their own. The caller set to copy
is `examples/github-workflows/` in the framework (`ci.yml`, `release.yml`, `deploy.yml`):

```yaml
jobs:
  python-tests:
    uses: Elmorralito/papita-project-framework/.github/workflows/reusable-python-tests.yml@<sha> # vX.Y.Z
    permissions:
      contents: read
    with:
      working-directory: backend
```

- Quality: `reusable-secret-scan`, `-actions-lint`, `-branch-sync`, `-trivy`, `-python-quality`,
  `-python-tests`, `-node-quality`, `-helm-check`.
- Delivery: `reusable-release`, `-container-publish`, `-gitops-promote`, `-argocd-sync`,
  `-http-smoke`.
- One job named `CI gate` depends on every other job and is the only required check; the release
  workflow requires it on the exact commit it tags.

## Rules every workflow follows

- Top-level `permissions: {}`; jobs elevate only what they need, with a comment saying why. A
  caller grants a reusable workflow at least the permissions its jobs declare.
- Every `uses:` is pinned to a full commit SHA with the tag in a comment
  (`actions/checkout@<sha> # vX.Y.Z`); Docker images by digest. Dependabot bumps them.
- No `pull_request_target`; no `secrets: inherit`; secrets passed as named inputs or kept as
  environment secrets, never echoed.
- Untrusted values (`github.event.*.title`, `body`, `head_ref`, commit messages, inputs) reach
  scripts only through `env:`, never inside `${{ }}` in a `run:` block.
- `actions/checkout` uses `persist-credentials: false` unless the job pushes.
- `timeout-minutes` on every job and `concurrency` on jobs that move shared state.
- Release, promote and sync jobs run in GitHub Environments; prod has required reviewers.

## Verify before proposing a workflow change

```bash
actionlint .github/workflows/*.yml
zizmor --offline .github/workflows/
papita doctor project
```

## Common mistakes

- Pinning to a tag or branch (`@v4`, `@main`), including framework workflows.
- Interpolating `${{ github.event.pull_request.title }}` or `${{ inputs.x }}` into a shell line.
- Granting `contents: write` at the top level "to be safe".
- Adding a job without listing it in `CI gate`'s `needs:`, so it never blocks a merge.
- Passing an Argo CD or registry token as a repository secret to every job instead of an
  environment secret of the one job that needs it.
