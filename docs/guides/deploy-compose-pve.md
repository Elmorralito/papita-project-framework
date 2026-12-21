# Deploy with Compose on Proxmox VE

Use this guide when the app repository was generated with `deploy_target=compose-pve`,
or when an existing app is adding that contract. Helm repositories stay on the
guarded Helm deploy path until they opt in.

The CLI checks and renders locally. It does not SSH to a guest, start Compose, or
change DNS. Guest power, apply, and secret copy stay human-gated.

## Contract files

| Path | Role |
|---|---|
| `.papita/compose.yaml` | Client id, images, ingress, secrets, migrate service, env overlays |
| `deploy/compose/compose.deploy.yaml` | Hardened guest defaults |
| `deploy/compose/compose.<env>.yaml` | Env overlay; only ingress services publish ports |
| `deploy/compose/images.<env>.yaml` | Digest pins (`repository:tag@sha256:…`) |

Local `compose.yaml` is the developer stack. Do not point guest reconcile at it.

Datastores are not in the generated guest file. Connection strings arrive in the
secret file named by the contract (`/run/papita-secrets/app.env` in the template).
Add Postgres or Redis services in the app overlay when that guest owns them, and
keep the same hardening rules.

## Check and render

```bash
papita compose check
papita compose check --env prod
papita compose render --env prod --out /tmp/bundle
```

`check` fails closed on a missing contract, an unpinned image, a published port
outside the ingress list, a wildcard bind, a privileged service, or a long-running
service without a healthcheck.

`render` writes `compose.merged.yaml`, `images.override.yaml`, copies of the
contract files, and `manifest.json` with sha256 hashes. Replace the template's
all-zero digests with the release digests before any guest deploy.

## Guest reconcile

The hub installs a pinned copy of
`tools/compose-reconcile/papita-compose-reconcile.sh`. The ForceCommand accepts
only `deploy`, `status`, and `rollback`.

Deploy reads a tar bundle on stdin, requires an allowlist entry under
`/etc/papita/compose-apps.d/`, verifies checksums, pulls digest-pinned images,
runs the migrate profile with `compose run --rm`, then `compose up -d --wait`.
A failed migrate or wait rolls back to the previous release when one exists.

## What is not in this release yet

Reusable workflows `reusable-compose-check`, `reusable-compose-sync`, and
`reusable-compose-drift` need a separate workflow approval. Until that release,
app CI can run `papita compose check` directly, as the Copier template does.

Existing Helm apps keep `deploy_target=helm` on `copier update`. See
[UPGRADING.md](../UPGRADING.md).
