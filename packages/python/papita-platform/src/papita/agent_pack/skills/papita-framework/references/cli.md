# `papita` CLI

Installed with `papita-platform` (stdlib only). Static checks and generators; no command
touches infrastructure.

## Commands

| Command | What it does | When to run |
|---|---|---|
| `papita doctor secrets [--staged]` | Scans for private/CGNAT IPs, tailnet names, real emails, account-id shapes, keys and local machine paths (`/Users/<name>/`, `/home/<name>/`, `C:\Users\<name>`); prints masked findings | Before every commit; in CI |
| `papita doctor project` | Checks the platform contract: SHA-pinned actions, permissions blocks, forbidden workflow patterns, `.env` ignored, required files | After CI or repo-layout changes |
| `papita hub-snippets <app> [--owner --namespace --project --client-label-key --secret-prefix]` | Prints Argo CD Applications (preprod auto-sync, prod manual) and secret-store paths for a human to apply in the GitOps hub | Onboarding a new app |
| `papita versions list \| check [--expect vX.Y.Z] \| set X.Y.Z [--stage]` | Lists, checks or stamps the shared version of every manifest | `check` in CI; `set` only through `papita release` |
| `papita release plan \| prepare [--prerelease --channel rc]` | Next SemVer from Conventional Commits; `prepare` commits and tags locally | Through the release workflow |
| `papita agents init \| sync [--dry-run] \| verify [--quiet] \| list` | Installs and checks the agent rules, guides, skills and hooks | `init` once; `sync` after framework upgrades; `verify` in CI |

## Invariants

- Findings from `doctor secrets` are fixed with placeholders (`192.0.2.0/24`, `example.com`,
  `<owner>`) or settings. Mark a reviewed line with `papita: allow-secret` only with a reason
  in the same change.
- Never paste a finding's real value into chat, commits or PR text.
- `hub-snippets` output is reviewed and applied by a human in the hub repo.
- `release prepare` creates a commit and tag: it needs explicit human approval.

## Verify

```bash
papita doctor secrets && papita doctor project && papita versions check && papita agents verify
```
