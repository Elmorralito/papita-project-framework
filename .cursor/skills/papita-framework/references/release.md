# Versioning, releases and promotion

One SemVer line for every package in the repo (`pyproject.toml`, `package.json`,
`Chart.yaml`, and the `framework_version` default in `copier.yml`), one `vX.Y.Z` tag per
release, cut by `papita release`.

## How the version is chosen

| Commit header | Bump |
|---|---|
| `feat: …` | minor |
| `fix: …`, `perf: …` | patch |
| `feat!: …` or a `BREAKING CHANGE:` footer | major (minor while the version is 0.x) |
| `docs`, `chore`, `ci`, `refactor`, `test`, `build`, non-conventional | none |

Squash-merge PRs with a Conventional Commit title; that title is what the release reads.

## Release and delivery (workflow-driven)

1. A merge to `main` runs `release.yml`. `reusable-release` skips release commits and GitOps pin
   commits, plans the version, and tags only if `CI gate` passed on that exact commit. The tagging
   job waits on the `release` environment.
2. `reusable-container-publish` pushes each image by digest, scans and smoke tests that digest,
   then tags it `X.Y.Z` (never `latest`).
3. `reusable-gitops-promote` moves `release/preprod` to the tag plus a pin commit
   (`papita gitops pin`), `reusable-argocd-sync` syncs and checks the revision, and
   `reusable-http-smoke` checks the URLs.
4. The same steps run for prod after a reviewer approves the `prod` environment; the prod pin is
   also recorded on `main` through a pull request.
5. `deploy.yml` redeploys, resyncs or rolls back an environment to an existing tag.

Locally, without pushing: `papita release plan`, then (with human approval)
`papita release prepare`.

## Invariants for agents

- Never hand-edit a version field or `CHANGELOG.md`; never create `v*` tags yourself.
- Never edit `values.<env>.image.yaml` by hand and never push `release/*` branches; pins are
  written only by `papita gitops pin` in the promote workflow.
- Never run `argocd app sync`, `kubectl apply` or `helm upgrade` against prod from a laptop; prod
  changes go through the environment-gated workflow.
- A `chore(gitops):` commit must touch only pin files, or the release treats it as a normal
  commit (`papita gitops check-commit`).
- New packages start at the current version (`papita versions check` prints it).
- Breaking changes need `!` or a `BREAKING CHANGE:` footer and a migration note in
  `docs/UPGRADING.md`.
- Consumers pin framework artifacts to one tag; upgrade them together and run
  `papita agents sync` afterwards.

## Verify

```bash
papita versions check
papita release plan
papita gitops check-commit --rev HEAD --prefix 'chore(gitops):' --allow 'deploy/chart/values.*.image.yaml'
```
