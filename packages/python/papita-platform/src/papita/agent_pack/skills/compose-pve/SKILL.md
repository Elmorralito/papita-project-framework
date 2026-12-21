---
name: compose-pve
description: >-
  Check and render a Compose-on-Proxmox contract, and prepare a guest reconcile
  bundle. Use when the repository has `.papita/compose.yaml` or the user asks to
  validate, render, or deploy that contract. Guest contact still needs approval.
---

# Compose on Proxmox VE

Read `.papita/compose.yaml` and `deploy/compose/` before changing delivery files.
Local `compose.yaml` is development only.

## Local (no guest)

1. `papita compose check` and, when an env is named, `papita compose check --env <env>`.
2. Fix every finding. Do not weaken hardening to make the check pass.
3. `papita compose render --env <env> --out <dir>` when a bundle is requested.
4. Report the command and its exit status.

## Guest (human gate)

Do not SSH, copy secrets, or run the reconcile script until the human approves
that exact action in this conversation. When approved, the guest accepts only
`deploy`, `status`, and `rollback` through the pinned reconcile script.

Helm repositories without `.papita/compose.yaml` stay on the `guarded-deploy` skill.
