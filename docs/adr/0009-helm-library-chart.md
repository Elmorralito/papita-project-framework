# ADR-0009: Helm library chart, hardened by default

**Status:** Accepted

## Context

- Per-app charts re-implement the same helpers, and hardening ends up partial: some pods get a security context, others do not, and production overlays can silently drop it.
- Target clusters run Argo CD GitOps, External Secrets backed by a cloud parameter store, and often a Prometheus outside the cluster that scrapes through the API proxy.

## Decision

- **Shared chart:** `charts/papita-app-lib`, a Helm `type: library` chart. Workloads are described as component dictionaries.
- **Defaults:**
  - non-root, seccomp `RuntimeDefault`, all capabilities dropped, read-only root filesystem with a `/tmp` emptyDir, and no ServiceAccount token;
  - default-deny NetworkPolicy, so policies are in place even on clusters whose CNI does not enforce them yet;
  - PDB when there is more than one replica;
  - startup probes.
- **Production renders fail on:** an empty or `latest` image tag, or a disabled security context unless `security.allowInsecure: true` is set and announced.
- **Secrets:** ExternalSecrets from the `ClusterSecretStore` named in values, with `existingSecret` as a fallback.
- **Edge routing:** public exposure uses a Gateway API `HTTPRoute` with an origin-verify header taken from a Secret reference. LAN access uses ingress-nginx.
- **Metrics:** a Role that lets the scraper ServiceAccount do `services/proxy get`. Metrics are never exposed through ingress.
- **Publishing:** pushed to GHCR as an OCI artifact; apps pin its version.
