"""Invariants for ``papita compose check`` and ``render``."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from papita.cli.compose import ComposeError, check_compose, load_contract, render_bundle
from papita.cli.hub import hub_snippets
from papita.cli.main import main
from papita.cli.project import run_project_checks

DIGEST = "sha256:" + "ab" * 32
API = f"ghcr.io/example/demo-api:1.2.3@{DIGEST}"
REDIS = f"redis:7.4.2@{DIGEST}"


def _contract() -> str:
    return """\
client_id: demo
target: compose-pve
project: demo
registry_prefix: ghcr.io/example/
files:
  - deploy/compose/compose.deploy.yaml
wait_timeout: 120s
migrate:
  service: migrate
images:
  api:
    repository: ghcr.io/example/demo-api
ingress:
  - service: web
    port: 8080
    host: app.example.com
    exposure: tailnet
secrets:
  - name: app
    file: /run/papita-secrets/app.env
envs:
  prod:
    overlay: deploy/compose/compose.prod.yaml
    pins: deploy/compose/images.prod.yaml
    power: daytime
    guests:
      - name: CT-DEMO
"""


def _service(
    image: str,
    *,
    user: str = "10001",
    ports: str | None = None,
    restart: str = "unless-stopped",
    health: bool = True,
    extra: str = "",
) -> str:
    published = f"    ports: [{ports!r}]\n" if ports else ""
    probe = "    healthcheck: {test: [CMD, true]}\n" if health else ""
    return (
        f"    user: {user!r}\n"
        "    read_only: true\n"
        "    cap_drop: [ALL]\n"
        "    security_opt: [no-new-privileges:true]\n"
        "    mem_limit: 128m\n"
        f"    restart: {restart}\n"
        f"{probe}"
        f"    image: {image}\n"
        f"{published}"
        f"{extra}"
    )


def _write(root: Path, *, deploy_services: str, prod_services: str = "", pins: str | None = None) -> None:
    (root / ".papita").mkdir(parents=True)
    (root / ".papita" / "compose.yaml").write_text(_contract(), encoding="utf-8")
    base = root / "deploy" / "compose"
    base.mkdir(parents=True)
    (base / "compose.deploy.yaml").write_text("services:\n" + deploy_services, encoding="utf-8")
    (base / "compose.prod.yaml").write_text(
        "services:\n" + (prod_services or "  api: {}\n"),
        encoding="utf-8",
    )
    pin_text = (
        pins
        or f"services:\n  api:\n    image: {API}\n  redis:\n    image: {REDIS}\n  web:\n    image: {API}\n"
    )
    (base / "images.prod.yaml").write_text(pin_text, encoding="utf-8")


def _good_services() -> str:
    return (
        "  api:\n"
        + _service(API)
        + "  redis:\n"
        + _service(REDIS, health=True)
        + "  web:\n"
        + _service(API, ports="127.0.0.1:8080:8080")
        + "  migrate:\n"
        + _service(API, restart="no", health=False, extra="    profiles: [migrate]\n")
        + "  orchestrator:\n"
        + _service(API, extra="    stop_grace_period: 30s\n")
    )


def test_valid_contract_passes(tmp_path: Path) -> None:
    _write(tmp_path, deploy_services=_good_services())
    assert check_compose(tmp_path, "prod") == []
    assert load_contract(tmp_path).envs["prod"].power == "daytime"


def _mutate(kind: str, services: str) -> tuple[str, str | None]:
    swaps = {
        "user": ("user: '10001'", "user: '0'"),
        "read_only": ("read_only: true", "read_only: false"),
        "cap_drop": ("cap_drop: [ALL]", "cap_drop: [NET_RAW]"),
        "security": ("no-new-privileges:true", "no-new-privileges:false"),
        "privileged": ("  api:\n", "  api:\n    privileged: true\n"),
        "hostnet": ("  api:\n", "  api:\n    network_mode: host\n"),
        "sock": ("  api:\n", "  api:\n    volumes: [/var/run/docker.sock:/var/run/docker.sock]\n"),
        "gateway": ("  api:\n", "  api:\n    extra_hosts: [metadata:host-gateway]\n"),
        "memory": ("    mem_limit: 128m\n", ""),
        "health": ("    healthcheck: {test: [CMD, true]}\n", ""),
        "restart": ("restart: unless-stopped", "restart: 'no'"),
        "grace": ("    stop_grace_period: 30s\n", ""),
        "hatchet": (
            "    stop_grace_period: 30s\n",
            "    stop_grace_period: 30s\n    environment:\n      HATCHET_CLIENT_TLS_STRATEGY: none\n      HATCHET_CLIENT_HOST_PORT: hatchet.example.internal:443\n",
        ),
        "publish": ("  redis:\n", "  redis:\n    ports: ['127.0.0.1:6379:6379']\n"),
        "wildcard": ("127.0.0.1:8080:8080", "8080:8080"),
    }
    if kind in swaps:
        old, new = swaps[kind]
        return services.replace(old, new, 1), None
    if kind == "digest":
        pins = f"services:\n  api:\n    image: ghcr.io/example/demo-api:1.2.3\n  redis:\n    image: {REDIS}\n  web:\n    image: {API}\n"
        return services, pins
    return services, None


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        ("user", "numeric non-root"),
        ("read_only", "read_only"),
        ("cap_drop", "cap_drop"),
        ("security", "no-new-privileges"),
        ("privileged", "privileged"),
        ("hostnet", "host network"),
        ("sock", "docker.sock"),
        ("gateway", "host-gateway"),
        ("memory", "memory limit"),
        ("health", "healthcheck"),
        ("restart", "unless-stopped"),
        ("grace", "stop_grace_period"),
        ("hatchet", "TLS_STRATEGY=none"),
        ("publish", "only ingress"),
        ("wildcard", "published ports"),
        ("digest", "pinned"),
        ("prefix", "registry prefix"),
    ],
)
def test_each_invariant_fails(tmp_path: Path, mutate: str, needle: str) -> None:
    services, pins = _mutate(mutate, _good_services())
    _write(tmp_path, deploy_services=services, pins=pins)
    if mutate == "prefix":
        contract = tmp_path / ".papita" / "compose.yaml"
        contract.write_text(
            contract.read_text(encoding="utf-8").replace(
                "registry_prefix: ghcr.io/example/",
                "registry_prefix: ghcr.io/example/other/",
            ),
            encoding="utf-8",
        )
    text = " ".join(str(item) for item in check_compose(tmp_path, "prod"))
    assert needle in text


def test_render_manifest_hashes_match_files(tmp_path: Path) -> None:
    _write(tmp_path, deploy_services=_good_services())
    out = tmp_path / "bundle"
    manifest_path = render_bundle(tmp_path, "prod", out, revision="rev-1")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["revision"] == "rev-1"
    assert manifest["migrate_service"] == "migrate"
    for rel, digest in manifest["files"].items():
        payload = (out / rel).read_bytes()
        assert digest == "sha256:" + hashlib.sha256(payload).hexdigest()
    override = yaml.safe_load((out / "images.override.yaml").read_text(encoding="utf-8"))
    assert override["services"]["api"]["image"] == API
    assert main(["compose", "check", "--root", str(tmp_path), "--env", "prod"]) == 0


def test_cli_import_does_not_require_pydantic() -> None:
    src = Path(__file__).resolve().parents[2] / "src"
    script = (
        "import sys\n"
        "class _Block:\n"
        "    def find_spec(self, fullname, path, target=None):\n"
        "        if fullname == 'pydantic' or fullname.startswith('pydantic.'):\n"
        "            raise ModuleNotFoundError(fullname)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Block())\n"
        "import papita.cli.main\n"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(src), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr


def test_bad_contract_is_an_error(tmp_path: Path) -> None:
    (tmp_path / ".papita").mkdir()
    (tmp_path / ".papita" / "compose.yaml").write_text("target: helm\n", encoding="utf-8")
    with pytest.raises(ComposeError, match=r"compose\.yaml"):
        load_contract(tmp_path)


def test_doctor_accepts_compose_contract_instead_of_helm(tmp_path: Path) -> None:
    (tmp_path / ".papita").mkdir()
    (tmp_path / ".papita" / "compose.yaml").write_text("target: compose-pve\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text(".env\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    messages = [item.message for item in run_project_checks(tmp_path)]
    assert not any("helm or compose" in message for message in messages)


def test_hub_compose_target_is_placeholders() -> None:
    text = hub_snippets("demo-app", target="compose-pve")
    assert "target: compose-pve" in text
    assert "papita-compose-reconcile.sh" in text
    assert "AppProject" not in text
    assert "192.0.2." not in text
    assert hub_snippets("demo-app").startswith("# hub: apps/demo-app/preprod/appproject.yaml")
