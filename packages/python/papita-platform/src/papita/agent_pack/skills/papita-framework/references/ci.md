# CI workflows

GitHub Actions hygiene for apps and the framework. Workflow and composite-action edits change
what runs with repository credentials, so they always need human approval.

## Rules every workflow follows

- Top-level `permissions: {}` (or `contents: read`); jobs elevate only what they need, with a
  comment saying why.
- Every `uses:` is pinned to a full commit SHA with the tag in a comment
  (`actions/checkout@<sha> # vX.Y.Z`); Docker actions by digest. Dependabot bumps them.
- No `pull_request_target`; no `secrets: inherit`; secrets passed as named inputs and never
  echoed.
- Untrusted values (`github.event.*.title`, `body`, `head_ref`, commit messages, inputs) reach
  scripts only through `env:`, never inside `${{ }}` in a `run:` block.
- `actions/checkout` uses `persist-credentials: false` unless the job pushes.
- `timeout-minutes` on every job and `concurrency` keyed by workflow and ref.
- Release and deploy jobs run in protected environments with required reviewers.

## Typical caller set

- PRs: quality (lint, types), tests with coverage, secret scan (gitleaks + `papita doctor
  secrets`), dependency audit, IaC scan, actionlint + zizmor, `papita versions check`,
  `papita agents verify`.
- Main: the dispatch-only `release` workflow (dry run by default).

## Verify before proposing a workflow change

```bash
actionlint .github/workflows/*.yml
zizmor --offline .github/workflows/
papita doctor project
```

## Common mistakes

- Pinning to a tag or branch (`@v4`, `@main`).
- Interpolating `${{ github.event.pull_request.title }}` into a shell line.
- Granting `contents: write` at the top level "to be safe".
