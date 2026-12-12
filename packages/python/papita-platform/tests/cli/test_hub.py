from __future__ import annotations

import re
from pathlib import Path

import pytest

from papita.cli.hub import NAMESPACED_KINDS, hub_snippets
from papita.cli.main import main
from papita.cli.secrets_scan import scan_text

LIB_TEMPLATES = Path(__file__).resolve().parents[5] / "charts" / "papita-app-lib" / "templates"


def _docs(out: str) -> dict[str, str]:
    docs = out.split("---\n")
    return {doc.splitlines()[0].removeprefix("# hub: "): doc for doc in docs if doc.startswith("# hub: ")}


def _active(doc: str) -> list[str]:
    return [line for line in doc.splitlines() if not line.lstrip().startswith("#")]


def test_default_output_has_project_and_application_per_env() -> None:
    out = hub_snippets("demo-app")
    assert list(_docs(out)) == [
        "apps/demo-app/preprod/appproject.yaml",
        "apps/demo-app/preprod/application.yaml",
        "apps/demo-app/prod/appproject.yaml",
        "apps/demo-app/prod/application.yaml",
    ]
    assert out.endswith('#   papita.io/public-routes: "true"\n')
    assert "/<org>/<cluster>/demo-app/prod/database-url" in out
    assert list(scan_text(out, Path("hub"))) == []
    for line in out.splitlines():
        assert "\t" not in line
        assert (len(line) - len(line.lstrip(" "))) % 2 == 0


@pytest.mark.parametrize("env", ["preprod", "prod"])
def test_app_project_is_least_privilege(env: str) -> None:
    doc = _docs(hub_snippets("demo-app", owner="example-org"))[f"apps/demo-app/{env}/appproject.yaml"]
    name = f"demo-app-{env}"
    lines = _active(doc)
    assert lines[:8] == [
        "apiVersion: argoproj.io/v1alpha1",
        "kind: AppProject",
        "metadata:",
        f"  name: {name}",
        "  namespace: argocd",
        "  labels:",
        "    papita.io/client: demo-app",
        "spec:",
    ]
    text = "\n".join(lines)
    assert "  sourceRepos:\n    - https://github.com/example-org/demo-app.git\n" in text
    assert (
        "  destinations:\n    - server: https://kubernetes.default.svc\n"
        f"      namespace: demo-app-{env}\n  clusterResourceWhitelist: []\n"
    ) in text
    kinds = "".join(f'    - group: "{g}"\n      kind: {k}\n' for g, k in NAMESPACED_KINDS)
    assert f"  namespaceResourceWhitelist:\n{kinds}  orphanedResources:\n    warn: true\n" in text
    assert lines[-5:] == [
        "    - name: ci-sync",
        f"      description: CI may read and sync {name} only",
        "      policies:",
        f"        - p, proj:{name}:ci-sync, applications, get, {name}/{name}, allow",
        f"        - p, proj:{name}:ci-sync, applications, sync, {name}/{name}, allow",
    ]
    assert f"argocd proj role create-token {name} ci-sync" in doc
    assert "ARGOCD_AUTH_TOKEN" in doc
    assert "Blacklist" not in doc
    assert ("#   - kind: allow" in doc) is (env == "prod")
    assert not any("syncWindows" in line for line in lines)


def test_preprod_application_syncs_automatically() -> None:
    doc = _docs(hub_snippets("demo-app"))["apps/demo-app/preprod/application.yaml"]
    assert _active(doc) == [
        "apiVersion: argoproj.io/v1alpha1",
        "kind: Application",
        "metadata:",
        "  name: demo-app-preprod",
        "  namespace: argocd",
        "  labels:",
        "    papita.io/client: demo-app",
        "  finalizers:",
        "    - resources-finalizer.argocd.argoproj.io",
        "spec:",
        "  project: demo-app-preprod",
        "  source:",
        "    repoURL: https://github.com/<owner>/demo-app.git",
        "    targetRevision: release/preprod",
        "    path: deploy/chart",
        "    helm:",
        "      valueFiles:",
        "        - values.yaml",
        "        - values.preprod.yaml",
        "        - values.preprod.image.yaml",
        "  destination:",
        "    server: https://kubernetes.default.svc",
        "    namespace: demo-app-preprod",
        "  syncPolicy:",
        "    automated:",
        "      prune: true",
        "      selfHeal: true",
        "    syncOptions:",
        "      - CreateNamespace=false",
        "      - PruneLast=true",
        "    retry:",
        "      limit: 3",
        "      backoff:",
        "        duration: 15s",
        "        factor: 2",
        "        maxDuration: 5m",
    ]


def test_prod_application_has_no_automated_sync_or_finalizer() -> None:
    doc = _docs(hub_snippets("demo-app", namespace="shop"))["apps/demo-app/prod/application.yaml"]
    lines = _active(doc)
    assert not any(word in line for line in lines for word in ("automated", "finalizer", "prune:"))
    assert "  # no resources-finalizer: deleting this Application must not cascade-delete prod" in doc
    assert "    targetRevision: release/prod" in lines
    assert "    namespace: shop-prod" in lines
    assert "        - values.prod.image.yaml" in lines
    assert lines[lines.index("  syncPolicy:") + 1] == "    syncOptions:"
    assert lines[-7:] == [
        "      - PruneLast=true",
        "    retry:",
        "      limit: 3",
        "      backoff:",
        "        duration: 15s",
        "        factor: 2",
        "        maxDuration: 5m",
    ]


def test_project_override_skips_app_projects() -> None:
    out = hub_snippets("demo-app", project="shared-apps")
    assert list(_docs(out)) == [
        "apps/demo-app/preprod/application.yaml",
        "apps/demo-app/prod/application.yaml",
    ]
    assert "kind: AppProject" not in out
    assert out.count("  project: shared-apps\n") == 2


def test_custom_label_prefix_and_branch() -> None:
    out = hub_snippets(
        "demo-app",
        client_label_key="example.com/client",
        secret_prefix="/acme/k8s/",
        env_branch_prefix="envs/",
    )
    assert out.count("    example.com/client: demo-app\n") == 4
    assert "/acme/k8s/demo-app/preprod/app-secrets" in out
    assert "    targetRevision: envs/preprod\n" in out
    assert "    targetRevision: envs/prod\n" in out


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"app": "Bad App"}, "DNS label"),
        ({"app": "demo\nkind: Secret"}, "DNS label"),
        ({"app": "demo-"}, "DNS label"),
        ({"app": "a" * 42}, "DNS label"),
        ({"owner": "example org"}, "owner"),
        ({"owner": "org\n  evil: x"}, "owner"),
        ({"owner": "o" * 40}, "owner"),
        ({"owner": "org/other"}, "owner"),
        ({"namespace": "Shop"}, "namespace"),
        ({"namespace": "s" * 56}, "namespace"),
        ({"namespace": "shop\n"}, "namespace"),
        ({"project": "x: y"}, "project"),
        ({"project": "Default"}, "project"),
        ({"client_label_key": "bad key"}, "label key"),
        ({"client_label_key": "a\nb"}, "label key"),
        ({"secret_prefix": "relative"}, "secret_prefix"),
        ({"secret_prefix": "/org\nkind: Secret"}, "secret_prefix"),
        ({"env_branch_prefix": "/release/"}, "git ref"),
        ({"env_branch_prefix": "release//"}, "git ref"),
        ({"env_branch_prefix": "re..lease/"}, "git ref"),
        ({"env_branch_prefix": "release.lock/"}, "git ref"),
        ({"env_branch_prefix": "-release/"}, "git ref"),
        ({"env_branch_prefix": "rel ease/"}, "git ref"),
        ({"env_branch_prefix": "release@{/"}, "git ref"),
        ({"env_branch_prefix": "release/\n  x: y/"}, "git ref"),
        ({"env_branch_prefix": "r/" * 60}, "git ref"),
    ],
)
def test_rejects_values_that_could_inject_yaml(kwargs: dict[str, str], message: str) -> None:
    app = kwargs.pop("app", "demo-app")
    with pytest.raises(ValueError, match=message):
        hub_snippets(app, **kwargs)


def test_cli_prints_output_and_one_line_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["hub-snippets", "demo-app", "--env-branch-prefix", "env/"]) == 0
    out = capsys.readouterr().out
    assert out == hub_snippets("demo-app", env_branch_prefix="env/")
    assert main(["hub-snippets", "demo-app", "--project", "shared"]) == 0
    assert "kind: AppProject" not in capsys.readouterr().out
    assert main(["hub-snippets", "Bad App"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("papita hub-snippets: app must be")
    assert len(captured.err.splitlines()) == 1


@pytest.mark.skipif(not LIB_TEMPLATES.is_dir(), reason="library chart not in this checkout")
def test_whitelist_matches_library_chart_kinds() -> None:
    rendered = set()
    for template in LIB_TEMPLATES.glob("*.tpl"):
        text = template.read_text(encoding="utf-8")
        for api_version, kind in re.findall(r"^apiVersion: (\S+)\nkind: (\S+)$", text, re.MULTILINE):
            rendered.add((api_version.rpartition("/")[0], kind))
    assert rendered == set(NAMESPACED_KINDS)
    assert list(NAMESPACED_KINDS) == sorted(NAMESPACED_KINDS)


def test_output_parses_as_yaml_when_pyyaml_is_available() -> None:
    yaml = pytest.importorskip("yaml")
    docs = [d for d in yaml.safe_load_all(hub_snippets("demo-app")) if d]
    assert [(d["kind"], d["metadata"]["name"]) for d in docs] == [
        ("AppProject", "demo-app-preprod"),
        ("Application", "demo-app-preprod"),
        ("AppProject", "demo-app-prod"),
        ("Application", "demo-app-prod"),
    ]
    project = docs[2]["spec"]
    assert project["clusterResourceWhitelist"] == []
    assert project["destinations"] == [
        {"server": "https://kubernetes.default.svc", "namespace": "demo-app-prod"}
    ]
    assert project["roles"][0]["policies"][1] == (
        "p, proj:demo-app-prod:ci-sync, applications, sync, demo-app-prod/demo-app-prod, allow"
    )
    assert "syncWindows" not in project
    preprod, prod = docs[1], docs[3]
    assert preprod["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}
    assert "automated" not in prod["spec"]["syncPolicy"]
    assert "finalizers" not in prod["metadata"]
    assert prod["spec"]["source"]["targetRevision"] == "release/prod"
    assert prod["spec"]["syncPolicy"]["retry"]["backoff"] == {
        "duration": "15s",
        "factor": 2,
        "maxDuration": "5m",
    }
