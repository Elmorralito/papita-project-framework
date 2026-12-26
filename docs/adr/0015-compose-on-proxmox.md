# ADR-0015: Compose-on-Proxmox delivery target

**Status:** Accepted

**Implementation status:** Partial. The contract, `papita compose check|render`, the Copier
`deploy_target`, the guest reconcile script, and reusable `compose-check|sync|drift`
workflows are in the repository. A tagged release that apps can pin is still gated.

## Context

- Apps on this framework currently ship through a Helm chart and Argo CD. The lab is moving
  that path to Compose on Proxmox VE guests.
- Guest delivery needs one contract the CLI can check, a digest-pinned bundle, and a
  guest-side reconcile that fails closed.
- Helm remains valid for clusters that still run Kubernetes. Existing Helm repositories
  must keep that path without a silent rewrite.

## Decision

- **Default target:** Copier `deploy_target` defaults to `compose-pve`. Helm stays opt-in
  (`-d deploy_target=helm`). `copier update` on an existing Helm repo must pass that flag.
- **Contract:** `.papita/compose.yaml` is the only delivery contract. Workflows read it;
  they do not invent service names, ports, or image repositories.
- **CLI:** `papita compose check` enforces hardening, digest pins, ingress bind addresses,
  migrate one-shots, and worker stop grace. `papita compose render` writes a checksummed
  bundle. Neither command contacts a guest.
- **Reconcile:** `tools/compose-reconcile/papita-compose-reconcile.sh` accepts
  `deploy`, `status`, `rollback`, and `check`. Deploy takes a lock, verifies the allowlist
  and bundle checksums, applies the guest image policy, runs migrate with `compose run --rm`,
  waits for health, records `deployed.json`, and rolls back on failure. One Compose
  project name is used per app/env.
- **App CD:** push reconcile (C0) is the locked default after the 2026-12-26 spike.
  doco-cd failed the adopt rules. Ansible owns the guest OS baseline only.
- **Local Compose:** `compose.yaml` stays the developer stack. Guest files live under
  `deploy/compose/` and do not replace local development.

## Consequences

- A framework release must land before app repositories pin the contract.
- Reusable compose workflows are repository workflow edits and need explicit approval.
- Helm charts, Argo CD callers, and `deploy_target=helm` stay available until a separate
  retirement decision.
