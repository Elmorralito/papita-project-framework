# Example caller workflows for an app repository

These files are templates. GitHub never runs them from here: copy them into the app repository's
`.github/workflows/`, replace every `<placeholder>`, and replace the all-zero framework SHA with the
commit SHA of a framework release (keep the `# vX.Y.Z` comment so Dependabot can bump it).

| File | Trigger | What it does |
| --- | --- | --- |
| `ci.yml` | pull request, merge queue, push to `main` | Secret scan, Actions lint, branch sync, Trivy, backend quality and tests (with Postgres), frontend quality, Helm lint and schema check, then one `CI gate` job |
| `release.yml` | push to `main`, manual | Tag the release (only with a green `CI gate` on that commit), build and push images by digest, promote and sync preprod, smoke test, promote prod (approval), sync, smoke test |
| `deploy.yml` | manual | Pin an environment to an existing tag: redeploy, resync or roll back without rebuilding images |

The layout assumed is a Python `backend/`, a Node `frontend/` and a Helm chart in `deploy/chart`
with `values.<env>.image.yaml` pin files. Adjust paths and jobs to the repository.

## Delivery model

```text
merge to main ──► CI gate ──► release (tag vX.Y.Z) ──► publish (push by digest, scan, smoke, tag)
     ──► promote preprod ──► Argo CD sync preprod ──► smoke preprod
     ──► promote prod (required reviewers) ──► Argo CD sync prod ──► smoke prod
```

- Argo CD Applications track the env branches `release/preprod` and `release/prod` of the app
  repository. Promotion moves an env branch to the release tag plus one pin commit that writes the
  image digests into `values.<env>.image.yaml`; it never deploys the tip of `main`.
- The prod pin is also recorded on `main` through a pull request (`record-on-main: pull-request`),
  so `main` shows what runs. Pin commits (`chore(gitops):` touching only pin files) never cut a
  release.
- Images are pushed by digest first. Only that digest is scanned and smoke tested, and only then
  does it get the `X.Y.Z` and `X.Y` tags. `latest` is never pushed.

## One-time setup

1. **Required check.** Protect `main` with a ruleset that requires the `CI gate` check (and pull
   requests). Releases reuse it: `reusable-release` tags only when `CI gate` passed on the merged
   pull request whose merge commit is exactly the commit being released.
2. **GitHub Environments.**
   - `release`: required reviewers if tagging itself should need an approval.
   - `preprod`: no reviewers, so a green release flows straight to preprod.
   - `prod`: required reviewers. Their approval is the production deployment approval; the prod
     promote and sync jobs wait on it.
   Restrict each environment's deployment branches to `main`.
3. **GitHub App** (recommended). Create an App installed on the app repository only, with
   *Contents: read and write* and *Pull requests: read and write*. Store its client ID as the
   repository variable `GITOPS_APP_CLIENT_ID` and its private key as the secret
   `GITOPS_APP_PRIVATE_KEY`. Pushes made with `GITHUB_TOKEN` cannot bypass rulesets and do not
   trigger workflows, so without the App the release commit cannot land on a protected `main`.
   Token minting fails the job instead of falling back to `GITHUB_TOKEN`.
4. **Rulesets for env branches and tags.** Protect `release/*` (no deletion; only the App may push
   or force-push) and `v*` tags (only the App may create them; no updates or deletion). Put the App
   on the bypass list of the `main` ruleset if the release commit is pushed there directly.
5. **Argo CD credentials.** For each environment, create an Argo CD project-role token that can
   only `get` and `sync` that environment's Application, and store it as the environment secret
   `ARGOCD_AUTH_TOKEN` of `preprod` or `prod`, with `ARGOCD_SERVER` (`host[:port]`, no scheme) and,
   for a private CA, `ARGOCD_SERVER_CA` (PEM). Keep them as environment secrets: the sync job runs
   in the environment, so a prod token is released only after the prod approval. Do not use
   `insecure: true` except for a throwaway lab.
6. **Runners.** If Argo CD or the smoke URLs are only reachable on a private network, register a
   self-hosted runner there and set `runs-on` to its labels (as `<runner-label>` in the examples).
7. **Smoke URLs.** Set repository variables `PREPROD_SMOKE_URLS` and `PROD_SMOKE_URLS`, one
   `https://` URL per line, without credentials.
8. **Argo CD Applications.** Generate the per-environment AppProjects and Applications with
   `papita hub-snippets <app> --owner <owner>` and commit them to the GitOps repository. They track
   `release/<env>` (`--env-branch-prefix` changes the prefix), prod syncs manually through the
   workflow, and the `ci-sync` project role is the one to mint the tokens from.

## Rules of thumb

- Pin every framework `uses:` to a full commit SHA. Never use `secrets: inherit` or
  `pull_request_target`.
- Change pin files only with `papita gitops pin` (the workflows do it for you), never by hand.
- Production changes go through `release.yml` or `deploy.yml` and the `prod` environment approval,
  never through `argocd app sync` from a laptop.
- Roll back with `deploy.yml` and an older tag: the images behind every released tag stay in the
  registry, and their digests are resolved from the immutable `X.Y.Z` tag.
