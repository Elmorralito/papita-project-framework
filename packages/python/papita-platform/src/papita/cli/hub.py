"""``papita hub-snippets``: print placeholder YAML for a GitOps hub repo. Never applies anything."""

from __future__ import annotations

import re

_APP = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
_LABEL_KEY = re.compile(r"^([a-z0-9.-]+/)?[a-z0-9]([a-z0-9._-]{0,61}[a-z0-9])?$")
_ENVS = ("preprod", "prod")
DEFAULT_CLIENT_LABEL = "papita.io/client"
DEFAULT_PARAM_PREFIX = "/<org>/<cluster>"


def hub_snippets(
    app: str,
    *,
    owner: str = "<owner>",
    namespace: str | None = None,
    project: str = "default",
    client_label_key: str = DEFAULT_CLIENT_LABEL,
    secret_prefix: str = DEFAULT_PARAM_PREFIX,
) -> str:
    """Return the Argo CD Applications and secret-store paths a hub PR needs for ``app``.

    Preprod syncs automatically; prod syncs manually so a human approves every release.
    """
    if not _APP.fullmatch(app):
        raise ValueError("app must be a lowercase DNS label (2-41 chars)")
    if not _LABEL_KEY.fullmatch(client_label_key):
        raise ValueError("client_label_key must be a valid Kubernetes label key")
    ns = namespace or app
    docs = []
    for env in _ENVS:
        sync = (
            "  syncPolicy:\n    automated: {prune: true, selfHeal: true}\n"
            if env != "prod"
            else "  syncPolicy: {}  # manual sync: a human approves prod releases\n"
        )
        docs.append(
            f"""# hub: apps/{app}/{env}/application.yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: {app}-{env}
  namespace: argocd
  labels:
    {client_label_key}: {app}
spec:
  project: {project}
  source:
    repoURL: https://github.com/{owner}/{app}.git
    targetRevision: main
    path: deploy/chart
    helm:
      valueFiles: [values.yaml, values.{env}.yaml, values.{env}.image.yaml]
  destination:
    server: https://kubernetes.default.svc
    namespace: {ns}-{env}
{sync}"""
        )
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
