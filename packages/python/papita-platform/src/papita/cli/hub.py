"""``papita hub-snippets``: print placeholder YAML for a GitOps hub repo. Never applies anything."""

from __future__ import annotations

import re
from dataclasses import dataclass

_APP = re.compile(r"^[a-z][a-z0-9-]{0,39}[a-z0-9]$")
_OWNER = re.compile(r"^(?:[A-Za-z0-9-]{1,39}|<owner>)$")
_NAMESPACE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,53}[a-z0-9])?$")
_PROJECT = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_LABEL_KEY = re.compile(r"^([a-z0-9.-]+/)?[a-z0-9]([a-z0-9._-]{0,61}[a-z0-9])?$")
_SECRET_PREFIX = re.compile(r"^(?:/[A-Za-z0-9<>_.-]+)+/?$")
_REF_COMPONENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_ENVS = ("preprod", "prod")
DEFAULT_CLIENT_LABEL = "papita.io/client"
DEFAULT_PARAM_PREFIX = "/<org>/<cluster>"
DEFAULT_ENV_BRANCH_PREFIX = "release/"
# Every kind charts/papita-app-lib can render, as (API group, kind); tests compare it with the templates.
NAMESPACED_KINDS: tuple[tuple[str, str], ...] = (
    ("", "ConfigMap"),
    ("", "PersistentVolumeClaim"),
    ("", "Service"),
    ("", "ServiceAccount"),
    ("apps", "Deployment"),
    ("autoscaling", "HorizontalPodAutoscaler"),
    ("batch", "CronJob"),
    ("batch", "Job"),
    ("external-secrets.io", "ExternalSecret"),
    ("gateway.networking.k8s.io", "HTTPRoute"),
    ("networking.k8s.io", "Ingress"),
    ("networking.k8s.io", "NetworkPolicy"),
    ("policy", "PodDisruptionBudget"),
    ("rbac.authorization.k8s.io", "Role"),
    ("rbac.authorization.k8s.io", "RoleBinding"),
)


@dataclass(frozen=True, slots=True)
class _Vars:
    app: str
    owner: str
    namespace: str
    label_key: str
    branch_prefix: str

    @property
    def repo(self) -> str:
        return f"https://github.com/{self.owner}/{self.app}.git"


def _check_ref_prefix(prefix: str) -> None:
    for env in _ENVS:
        components = f"{prefix}{env}".split("/")
        if len(prefix) > 100 or not all(
            _REF_COMPONENT.fullmatch(part) and ".." not in part and not part.endswith((".", ".lock"))
            for part in components
        ):
            raise ValueError("env_branch_prefix must be a safe git ref prefix such as 'release/'")


def _validate(v: _Vars, project: str | None, secret_prefix: str) -> None:
    if not _APP.fullmatch(v.app):
        raise ValueError("app must be a lowercase DNS label (2-41 chars)")
    if not _OWNER.fullmatch(v.owner):
        raise ValueError("owner must be a GitHub owner (1-39 of [A-Za-z0-9-]) or '<owner>'")
    if not _NAMESPACE.fullmatch(v.namespace):
        raise ValueError("namespace must be a lowercase DNS label of at most 55 chars")
    if project is not None and not _PROJECT.fullmatch(project):
        raise ValueError("project must be a lowercase DNS label")
    if not _LABEL_KEY.fullmatch(v.label_key):
        raise ValueError("client_label_key must be a valid Kubernetes label key")
    if not _SECRET_PREFIX.fullmatch(secret_prefix):
        raise ValueError("secret_prefix must be an absolute path such as '/<org>/<cluster>'")
    _check_ref_prefix(v.branch_prefix)


def _app_project(v: _Vars, env: str) -> str:
    name = f"{v.app}-{env}"
    kinds = "".join(f'    - group: "{group}"\n      kind: {kind}\n' for group, kind in NAMESPACED_KINDS)
    window = (
        "  # Optional: only sync prod inside a window. CI syncs count as manual syncs, so\n"
        "  # manualSync: false blocks them outside the window too.\n"
        "  # syncWindows:\n"
        "  #   - kind: allow\n"
        '  #     schedule: "0 9 * * 1-5"\n'
        "  #     duration: 8h\n"
        "  #     timeZone: UTC\n"
        "  #     applications:\n"
        f"  #       - {name}\n"
        "  #     manualSync: false\n"
        if env == "prod"
        else ""
    )
    return f"""# hub: apps/{v.app}/{env}/appproject.yaml
apiVersion: argoproj.io/v1alpha1
kind: AppProject
metadata:
  name: {name}
  namespace: argocd
  labels:
    {v.label_key}: {v.app}
spec:
  description: Least-privilege project for {v.app} in {env}
  sourceRepos:
    - {v.repo}
  destinations:
    - server: https://kubernetes.default.svc
      namespace: {v.namespace}-{env}
  clusterResourceWhitelist: []
  namespaceResourceWhitelist:
{kinds}  orphanedResources:
    warn: true
  roles:
    # Issue the CI token with `argocd proj role create-token {name} ci-sync --expires-in 90d`
    # and store it as the ARGOCD_AUTH_TOKEN secret of the {env} GitHub Environment.
    - name: ci-sync
      description: CI may read and sync {name} only
      policies:
        - p, proj:{name}:ci-sync, applications, get, {name}/{name}, allow
        - p, proj:{name}:ci-sync, applications, sync, {name}/{name}, allow
{window}"""


def _application(v: _Vars, env: str, project: str) -> str:
    if env == "prod":
        finalizers = "  # no resources-finalizer: deleting this Application must not cascade-delete prod\n"
        automated = "    # no automated sync: every prod release is an explicit, approved sync\n"
    else:
        finalizers = "  finalizers:\n    - resources-finalizer.argocd.argoproj.io\n"
        automated = "    automated:\n      prune: true\n      selfHeal: true\n"
    return f"""# hub: apps/{v.app}/{env}/application.yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: {v.app}-{env}
  namespace: argocd
  labels:
    {v.label_key}: {v.app}
{finalizers}spec:
  project: {project}
  source:
    repoURL: {v.repo}
    targetRevision: {v.branch_prefix}{env}
    path: deploy/chart
    helm:
      valueFiles:
        - values.yaml
        - values.{env}.yaml
        - values.{env}.image.yaml
  destination:
    server: https://kubernetes.default.svc
    namespace: {v.namespace}-{env}
  syncPolicy:
{automated}    syncOptions:
      - CreateNamespace=false
      - PruneLast=true
    retry:
      limit: 3
      backoff:
        duration: 15s
        factor: 2
        maxDuration: 5m
"""


def hub_snippets(
    app: str,
    *,
    owner: str = "<owner>",
    namespace: str | None = None,
    project: str | None = None,
    client_label_key: str = DEFAULT_CLIENT_LABEL,
    secret_prefix: str = DEFAULT_PARAM_PREFIX,
    env_branch_prefix: str = DEFAULT_ENV_BRANCH_PREFIX,
    target: str = "helm",
) -> str:
    """Return the Argo CD AppProjects, Applications and secret-store paths a hub PR needs for ``app``.

    Each environment gets its own AppProject (one repo, one namespace, only the kinds the
    library chart renders, a CI role limited to get and sync) unless ``project`` names an
    existing one. Applications track the env branch ``<env_branch_prefix><env>``. Preprod
    syncs automatically; prod syncs only when a human-approved release triggers it.

    Args:
        app: Lowercase DNS label; also the repository name.
        owner: GitHub owner of the app repository, or the ``<owner>`` placeholder.
        namespace: Namespace base (``<namespace>-<env>``); defaults to ``app``.
        project: Existing AppProject for both environments; skips the generated AppProjects.
        client_label_key: Label key carrying the app name.
        secret_prefix: Secret-store path prefix shown in the parameter list.
        env_branch_prefix: Git ref prefix of the env branches.
        target: ``helm`` (Argo CD snippets) or ``compose-pve`` (registry, Caddy, SSM, ForceCommand).

    Returns:
        Multi-document YAML for a human to review and apply.

    Raises:
        ValueError: If any value could break out of its YAML scalar or is not a valid name.
    """
    if target not in {"helm", "compose-pve"}:
        raise ValueError("target must be helm or compose-pve")
    v = _Vars(app, owner, namespace or app, client_label_key, env_branch_prefix)
    _validate(v, project, secret_prefix)
    if target == "compose-pve":
        return _compose_pve_snippets(v, secret_prefix)
    docs = []
    for env in _ENVS:
        if project is None:
            docs.append(_app_project(v, env))
        docs.append(_application(v, env, project or f"{app}-{env}"))
    purposes = ("database-url", "app-secrets")
    prefix = secret_prefix.rstrip("/")
    params = "\n".join(f"#   {prefix}/{app}/{env}/{purpose}" for env in _ENVS for purpose in purposes)
    docs.append(
        "# Secret-store parameters to create (encrypted, values never in git):\n"
        f"{params}\n"
        "# Namespace label for public routes (only if the app is internet-facing):\n"
        '#   papita.io/public-routes: "true"\n'
    )
    return "---\n".join(docs)


def _compose_pve_snippets(v: _Vars, secret_prefix: str) -> str:
    """Placeholder hub fragments for a Compose-on-Proxmox client. Nothing here is applied."""
    prefix = secret_prefix.rstrip("/")
    ssm = "\n".join(f"#   {prefix}/{v.app}/{env}/" for env in _ENVS)
    return f"""# hub: compose-clients/{v.app}.yaml
client_id: {v.app}
target: compose-pve
repository: {v.repo}
registry_prefix: ghcr.io/<owner>/
envs:
  preprod:
    guest: <preprod-guest>
    power: on-demand
  prod:
    guest: <prod-guest>
    power: daytime
---
# edge-gw Caddy site (placeholders). Point upstream at the guest LAN address.
# {v.app}.<LAB_DOMAIN> {{
#   reverse_proxy <guest-lan>:<port>
# }}
---
# SSM paths for papita-ssm-sync (values never in git):
{ssm}
---
# authorized_keys on the app guest, for the CT-RUNNER deploy key only:
# command="/usr/local/sbin/papita-compose-reconcile.sh",restrict <deploy-public-key>
# ForceCommand argv: deploy | status | rollback | check
"""
