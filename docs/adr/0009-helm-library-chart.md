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
- **Renders fail on:** an empty or `latest` image tag (every environment), `hostPath` and other node or network volumes (every environment), names, label keys and values, enums or quantities that are not in their Kubernetes format (every environment; every emitted scalar is also quoted, so values cannot inject YAML), an unrecognised `environment` (so a misspelt production name cannot skip the gate), and, in production, any security opt-out (a weakened security context, AppArmor, SELinux types outside the Pod Security baseline allowlist `container_t`/`container_init_t`/`container_kvm_t`/`container_engine_t` or any SELinux `user`/`role`, sysctls, `procMount`, Windows HostProcess, a ServiceAccount token mounted by automount or a projected volume, probe or lifecycle `host` fields, a non-`ClusterIP` Service, an ingress without a source allowlist, world-wide CIDRs or allow-all extra NetworkPolicy rules, a public route without origin verify, an unrestricted metrics proxy Role, Secret-exposing RBAC grants including Deployment patch) unless `security.allowInsecure: true` is set and announced.
- **Secrets:** ExternalSecrets from the `ClusterSecretStore` named in values, with `existingSecret` as a fallback.
- **Edge routing:** public exposure uses a Gateway API `HTTPRoute` whose rules match an origin-verify header taken from a Secret reference (or a value injected at render time). When that value cannot be resolved the route is withheld; publishing without the header match (`originVerify.required: false`, for a check enforced at the Gateway instead) is a production opt-out. LAN access uses ingress-nginx today; a Gateway API private edge is planned as an alternative (see the roadmap in [overview.md](../architecture/overview.md#roadmap-and-status)).
- **Metrics:** a Role that lets the scraper ServiceAccount do `services/proxy get`. Metrics are never exposed through ingress.
- **Publishing (planned, not yet available):** pushed to GHCR as an OCI artifact (`oci://ghcr.io/elmorralito/charts/papita-app-lib`); apps pin its version. Until the release workflow publishes it, apps use a `file://` dependency on a checkout of the framework at the release tag, or a `helm package` archive built locally from that checkout.
