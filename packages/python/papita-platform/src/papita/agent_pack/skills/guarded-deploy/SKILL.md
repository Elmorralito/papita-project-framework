---
name: guarded-deploy
description: >-
  Prepare a Helm deployment of this app to a non-production environment as a reviewable
  plan, then run exactly that plan only after explicit human approval. Use only when the
  user explicitly asks to deploy, upgrade or roll back a release.
disable-model-invocation: true
---

# Guarded deploy

Production is never deployed by an agent: production goes through GitOps (Argo CD manual
sync) after a human merges the change in the hub repository.

## 1. Gather (read-only)

- Target environment and its values overlay (`deploy/values-<env>.yaml` or the path the
  human gives). Refuse `prod`/`production`.
- The chart (`deploy/chart` or `charts/<app>`), its `papita-app-lib` dependency version, and
  the image reference. Images must be pinned by digest (`@sha256:`), never `latest`.
- The current kube context name **only** (`kubectl config current-context`); never print the
  kubeconfig. Confirm the context and namespace with the human.

## 2. Plan

```bash
helm dependency build <chart>
helm template <release> <chart> -n <namespace> -f <values> > .tmp/deploy/<env>.yaml
helm diff upgrade <release> <chart> -n <namespace> -f <values>   # if the helm-diff plugin exists
```

Check the rendered output: no `Secret` objects with data (External Secrets only), security
context hardening present, resource limits set, probes set, no new cluster-scoped objects
unless expected. Summarize the diff: what changes, migration job (yes/no), expected
downtime, rollback command (`helm rollback <release> <revision> -n <namespace>`).

## 3. Approve

Show the human the exact command, context, namespace, chart version, image digest and diff
summary. Wait for an explicit "yes" for **this** command in the current conversation. Any
change to the plan needs a new approval.

## 4. Apply and verify

```bash
helm upgrade --install <release> <chart> -n <namespace> -f <values> --atomic --wait --timeout 10m
kubectl rollout status deploy/<release> -n <namespace>
```

Then check readiness (`/health/ready` through a port-forward the human approved) and recent
pod events. Report the result. On failure, `--atomic` rolls back; report what happened and
do not retry without a new approval.
