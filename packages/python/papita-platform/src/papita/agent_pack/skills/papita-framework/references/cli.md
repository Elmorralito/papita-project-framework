# `papita` CLI

Installed with `papita-platform` (stdlib only). Static checks and generators; no command
touches infrastructure.

## Commands

| Command | What it does | When to run |
|---|---|---|
| `papita doctor secrets [--staged] [--include-ignored]` | Scans tracked + untracked-non-ignored files in git checkouts (pass `--include-ignored` to include gitignored paths) for private/CGNAT IPs, tailnet names, real emails, account-id shapes, keys and local machine paths (`/Users/<name>/`, `/home/<name>/`, `C:\Users\<name>`); prints masked findings | Before every commit; in CI |
| `papita doctor project` | Checks the platform contract: SHA-pinned actions, permissions blocks, forbidden workflow patterns, `.env` ignored, required files | After CI or repo-layout changes |
| `papita hub-snippets <app> [--owner --namespace --project --client-label-key --secret-prefix --env-branch-prefix]` | Prints, per env (preprod, prod), a least-privilege AppProject and an Application tracking `release/<env>`, plus the secret-store paths, for a human to apply in the GitOps hub | Onboarding a new app |
| `papita gitops pin --file FILE --image PATH=TAG@DIGEST [--image ...] [--create]` | Writes `tag` and `digest` under each image mapping of a values file; prints only `changed=true\|false` | In the promote workflow; locally to reproduce a pin |
| `papita gitops check-commit --rev REV --prefix PREFIX --allow GLOB [--allow ...] [--root DIR]` | Exit 0 if REV is a non-merge, pin-only commit; 1 if not (reason on stderr); 2 on errors | Before trusting a commit as a pin |
| `papita versions list \| check [--expect vX.Y.Z] \| set X.Y.Z [--stage]` | Lists, checks or stamps the shared version of every manifest | `check` in CI; `set` only through `papita release` |
| `papita release plan \| prepare [--prerelease --channel rc]` | Next SemVer from Conventional Commits; `prepare` commits and tags locally | Through the release workflow |
| `papita agents init \| sync [--dry-run] \| verify [--quiet] \| list` | Installs and checks the agent rules, guides, skills and hooks | `init` once; `sync` after framework upgrades; `verify` in CI |
| `papita compose check [--env ENV] [--root DIR]` | Checks `.papita/compose.yaml` and the merged guest Compose files | Before a contract change; in app CI |
| `papita compose render --env ENV --out DIR [--root DIR]` | Writes a checksummed delivery bundle; does not contact a guest | Before an approved guest deploy |

## Invariants

- Findings from `doctor secrets` are fixed with placeholders (`192.0.2.0/24`, `example.com`,
  `<owner>`) or settings. Mark a reviewed line with `papita: allow-secret` only with a reason
  in the same change.
- Never paste a finding's real value into chat, commits or PR text.
- `hub-snippets` output is reviewed and applied by a human in the hub repo.
- `release prepare` creates a commit and tag: it needs explicit human approval.

## `hub-snippets` output

Per env, unless `--project` names an existing AppProject for both envs:

- **AppProject `<app>-<env>`**: one source repo, one destination namespace `<namespace>-<env>`,
  no cluster-scoped kinds, a namespaced whitelist limited to the kinds the library chart renders,
  orphaned-resource warnings, and a `ci-sync` role allowed only `get` and `sync` on
  `<app>-<env>`. Its token (`argocd proj role create-token`) becomes the `ARGOCD_AUTH_TOKEN`
  secret of the matching GitHub Environment. Prod adds a commented `syncWindows` example.
- **Application `<app>-<env>`**: `targetRevision: release/<env>` (`--env-branch-prefix`),
  value files `values.yaml`, `values.<env>.yaml`, `values.<env>.image.yaml`,
  `CreateNamespace=false`, `PruneLast=true` and a bounded retry. Preprod syncs automatically
  (prune, self-heal) and keeps the resources finalizer. Prod has neither: every prod sync is an
  explicit, approved action, and deleting the Application never cascade-deletes prod.

Every interpolated value is validated (DNS labels, GitHub owner, label key, ref prefix), so
the output cannot carry injected YAML.

## `gitops pin`

- `PATH` is a dotted mapping path such as `components.api.image` (segments `[A-Za-z0-9_-]`,
  at most 8). `TAG` is strict SemVer without a leading `v` (pre-releases allowed; `latest` and
  `+build` metadata rejected). `DIGEST` is `sha256:` plus 64 lowercase hex characters.
- The file must use the subset the tool owns: two-space block mappings, plain or double-quoted
  scalars, full-line comments, blank lines. Lists, flow collections, anchors, tags, block
  scalars, inline comments, tabs and multiple documents fail with exit 2 before anything is
  written.
- Comments and key order are kept; `tag` is written double-quoted, `digest` plain. Writes are
  atomic and skipped when nothing changes. Without `--create` every PATH must already exist;
  with it, missing mappings (or the whole file, with a managed-by header) are created.

## `gitops check-commit`

Passes only when REV has at most one parent, its subject starts with PREFIX, it changes at
least one path, and every changed path (renames count as delete plus add) matches an `--allow`
glob (`fnmatch` on repo-relative POSIX paths; `*` also matches `/`).

## Verify

```bash
papita doctor secrets && papita doctor project && papita versions check && papita agents verify
```
