# Upgrading

Every release tag `vX.Y.Z` covers the Python package, the TypeScript packages and the Helm
library chart, plus the reusable workflows and the Copier template (ADR-0012). Upgrade them together. How releases are cut: [releasing.md](releasing.md).

## Compose-on-Proxmox default

From the Compose-on-PVE release, `copier update` applies `deploy_target=compose-pve` unless the
answers file already records a target. Existing Helm repositories must pass
`-d deploy_target=helm`, otherwise the new default applies and Helm plumbing is omitted.

## Procedure

The detailed checklist, with commands for each artifact, is in
[Update to a new framework release](guides/updating.md). In short:

1. Read the section below for every version between your current tag and the target.
2. In a generated app, run `copier update --vcs-ref <target-tag>` and resolve conflicts: keep your app code, take the framework's plumbing.
3. Bump the Python and TypeScript git dependencies and the chart dependency (today a
   `file://` checkout at the tag; OCI publishing is planned), and the SHAs of the reusable
   workflows your callers pin (Dependabot's github-actions updates open those PRs).
4. Run `papita agents sync`, then `papita doctor project --root .` and the full test suite.
5. Deploy to preprod before prod.

## Helm library chart: hook objects

Some changes to an app's values move an object between a Helm hook and a regular release object
without renaming it. Helm handles the two differently, so plan the change instead of syncing it
blindly. The points below follow from Helm hook semantics; with Argo CD, check how your sync hooks and
pruning treat the same objects. Details: [Hook objects across upgrades and uninstall](../charts/papita-app-lib/README.md#hook-objects-across-upgrades-and-uninstall).

| Change | What happens | Migration |
|---|---|---|
| `externalSecrets.asHook` or `externalSecrets.secrets.<name>.asHook` from `true` to `false` | The ExternalSecret becomes a regular object, but the hook object of the same name exists without release ownership, so Helm refuses to adopt it | Delete the hook ExternalSecret right before the upgrade (its Secret stays, because hooks use `creationPolicy: Orphan`), or set a new `targetName` |
| `asHook` from `false` to `true` | The upgrade runs the hooks, then deletes the old regular object of the same name, which can remove the hook just created; an `Owner` ExternalSecret also takes its Secret with it | Set a new `targetName`, or run a second sync and check that the ExternalSecret and its Secret exist |
| A job's `hook` from `pre` to `post` | Its NetworkPolicy stops being a pre-sync hook and becomes a regular object of the same name | Delete the job's NetworkPolicy right before the upgrade |
| A job's `hook` from `post` to `pre` | Its NetworkPolicy becomes a hook, and the old regular one is deleted after the hooks ran | Run a second sync, or check that the policy exists before the next Job run |

`helm uninstall` does not delete hook objects: hook ExternalSecrets, the Secrets they created
(`creationPolicy: Orphan`) and the NetworkPolicies of `pre` hook Jobs stay in the namespace. Delete
them by the release label (`app.kubernetes.io/instance=<release>`) and by Secret name
(`<fullname>-<name>` or your `targetName`).

## Breaking changes

Each major version gets a section here listing what changed, why, and the exact steps to
migrate. Minor and patch releases never require one.

### Unreleased

No releases yet.
