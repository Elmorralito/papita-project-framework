"""``papita compose``: check and render a Compose-on-Proxmox delivery bundle.

The contract is ``.papita/compose.yaml`` (see ``schemas/compose-contract.schema.json``).
``check`` enforces the static guest invariants on the merged Compose files. ``render``
writes that merge, a digest-pinned image override and a ``manifest.json`` whose hashes
are what the guest reconcile verifies. Neither command talks to a guest or a registry.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_LABEL = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
_WAIT = re.compile(r"^[1-9][0-9]{0,4}s$")
_SECRET_FILE = re.compile(r"^/run/[A-Za-z0-9_./-]+$")
_GUEST = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
_PINNED_IMAGE = re.compile(r"^(?P<repo>\S+):(?P<tag>[^@\s]+)@(?P<digest>sha256:[a-f0-9]{64})$")
_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_WORKER = re.compile(r"(worker|orchestrator)", re.IGNORECASE)
_ALL_INTERFACES = ".".join(("0", "0", "0", "0"))
_WILDCARD_HOSTS = frozenset({"", _ALL_INTERFACES, "::", "[::]"})
_CONTRACT = Path(".papita") / "compose.yaml"


class ComposeError(ValueError):
    """The contract or a Compose file cannot be loaded."""


class ImageRef(BaseModel):
    """Repository of one app image, without a tag or digest."""

    model_config = ConfigDict(extra="forbid")
    repository: str = Field(min_length=1)


class MigrateSpec(BaseModel):
    """One-shot service the reconcile runs with ``docker compose run --rm``."""

    model_config = ConfigDict(extra="forbid")
    service: str

    def model_post_init(self, _context: object) -> None:
        """Reject a migrate service name that is not a DNS label."""
        if not _LABEL.fullmatch(self.service):
            raise ValueError("migrate.service must be a lowercase DNS label")


class Ingress(BaseModel):
    """One edge route the hub turns into a Caddy site."""

    model_config = ConfigDict(extra="forbid")
    service: str
    port: int = Field(ge=1, le=65535)
    host: str = Field(min_length=1)
    exposure: str

    def model_post_init(self, _context: object) -> None:
        """Reject an exposure value outside public and tailnet."""
        if self.exposure not in {"public", "tailnet"}:
            raise ValueError("ingress.exposure must be public or tailnet")


class SecretMount(BaseModel):
    """Logical secret name and the file ``papita-ssm-sync`` renders on the guest."""

    model_config = ConfigDict(extra="forbid")
    name: str
    file: str

    def model_post_init(self, _context: object) -> None:
        """Reject a secret name or file path outside the contract."""
        if not _LABEL.fullmatch(self.name):
            raise ValueError("secret name must be a lowercase DNS label")
        if not _SECRET_FILE.fullmatch(self.file):
            raise ValueError("secret file must be an absolute path under /run/")


class Guest(BaseModel):
    """Optional guest name. Omitted guests mean a single guest for that environment."""

    model_config = ConfigDict(extra="forbid")
    name: str

    def model_post_init(self, _context: object) -> None:
        """Reject a guest name outside the allowed character set."""
        if not _GUEST.fullmatch(self.name):
            raise ValueError("guest name must be 1-40 of [A-Za-z0-9_-]")


class EnvSpec(BaseModel):
    """Per-environment overlay, digest pins and power class."""

    model_config = ConfigDict(extra="forbid")
    overlay: str
    pins: str
    power: str = "daytime"
    guests: list[Guest] = Field(default_factory=list)

    def model_post_init(self, _context: object) -> None:
        """Reject a power class outside core, daytime and on-demand."""
        if self.power not in {"core", "daytime", "on-demand"}:
            raise ValueError("power must be core, daytime or on-demand")


class ComposeContract(BaseModel):
    """Parsed ``.papita/compose.yaml``."""

    model_config = ConfigDict(extra="forbid")
    client_id: str
    target: str
    project: str
    files: list[str] = Field(min_length=1)
    images: dict[str, ImageRef] = Field(min_length=1)
    migrate: MigrateSpec
    ingress: list[Ingress]
    secrets: list[SecretMount]
    wait_timeout: str
    envs: dict[str, EnvSpec] = Field(min_length=1)
    registry_prefix: str | None = None

    def model_post_init(self, _context: object) -> None:
        """Reject a contract whose names, target or timeout are out of range."""
        if not _LABEL.fullmatch(self.client_id) or not _LABEL.fullmatch(self.project):
            raise ValueError("client_id and project must be lowercase DNS labels")
        if self.target != "compose-pve":
            raise ValueError("target must be compose-pve")
        if not _WAIT.fullmatch(self.wait_timeout):
            raise ValueError("wait_timeout must look like 120s")
        for name in self.envs:
            if not _LABEL.fullmatch(name):
                raise ValueError(f"env name {name!r} must be a lowercase DNS label")


@dataclass(frozen=True, slots=True)
class Finding:
    """One invariant failure, as ``path: message``."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def load_contract(root: Path) -> ComposeContract:
    """Load and validate ``.papita/compose.yaml`` under ``root``.

    Raises:
        ComposeError: The file is missing, not a mapping, or fails the contract.
    """
    path = root / _CONTRACT
    if not path.is_file():
        raise ComposeError(f"missing {_CONTRACT.as_posix()}")
    data = _load_mapping(path, _CONTRACT.as_posix())
    try:
        return ComposeContract.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(part) for part in first["loc"])
        raise ComposeError(f"{_CONTRACT.as_posix()}: {loc}: {first['msg']}") from exc


def check_compose(root: Path, env: str | None = None) -> list[Finding]:
    """Return invariant failures for ``env``, or for every environment when ``env`` is omitted.

    Raises:
        ComposeError: The contract or a referenced file cannot be read.
    """
    contract = load_contract(root)
    names = _env_names(contract, env)
    findings: list[Finding] = []
    for name in names:
        merged = _merged_services(root, contract, name)
        findings.extend(_check_env(contract, contract.envs[name], name, merged))
    return findings


def render_bundle(root: Path, env: str, out: Path, revision: str | None = None) -> Path:
    """Write the delivery bundle for ``env`` into ``out`` and return ``manifest.json``.

    The bundle holds copies of the contract files, ``compose.merged.yaml``, an image
    override that pins every service by digest, and a manifest of sha256 hashes.

    Raises:
        ComposeError: Inputs are invalid, or ``revision`` cannot be resolved.
    """
    contract = load_contract(root)
    if env not in contract.envs:
        raise ComposeError(f"unknown env {env!r}; contract has {', '.join(contract.envs)}")
    rev = revision or _git_revision(root)
    spec = contract.envs[env]
    merged = _merge_documents(root, [*contract.files, spec.overlay, spec.pins])
    services = _services(merged, spec.overlay)
    out.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for rel in (*contract.files, spec.overlay, spec.pins):
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((root / rel).read_bytes())
        written[rel] = dest
    merged_path = out / "compose.merged.yaml"
    merged_path.write_text(_dump(merged), encoding="utf-8")
    written["compose.merged.yaml"] = merged_path
    override = {"services": {name: {"image": svc.get("image")} for name, svc in sorted(services.items())}}
    override_path = out / "images.override.yaml"
    override_path.write_text(_dump(override), encoding="utf-8")
    written["images.override.yaml"] = override_path
    manifest = {
        "client_id": contract.client_id,
        "env": env,
        "project": contract.project,
        "revision": rev,
        "wait_timeout": contract.wait_timeout,
        "migrate_service": contract.migrate.service,
        "files": {rel: _sha256(path.read_bytes()) for rel, path in sorted(written.items())},
    }
    manifest_path = out / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest_path


def _env_names(contract: ComposeContract, env: str | None) -> list[str]:
    if env is None:
        return sorted(contract.envs)
    if env not in contract.envs:
        raise ComposeError(f"unknown env {env!r}; contract has {', '.join(sorted(contract.envs))}")
    return [env]


def _merged_services(root: Path, contract: ComposeContract, env: str) -> dict[str, dict[str, Any]]:
    spec = contract.envs[env]
    merged = _merge_documents(root, [*contract.files, spec.overlay, spec.pins])
    return _services(merged, spec.overlay)


def _check_env(
    contract: ComposeContract,
    spec: EnvSpec,
    env: str,
    services: Mapping[str, Mapping[str, Any]],
) -> list[Finding]:
    findings: list[Finding] = []
    prefix = f"{env}"
    if contract.migrate.service not in services:
        findings.append(Finding(prefix, f"migrate service {contract.migrate.service!r} is not in the merge"))
    ingress = {item.service for item in contract.ingress}
    for name, svc in services.items():
        findings.extend(_check_service(contract, spec, f"{prefix}/{name}", name, svc, ingress=ingress))
    for image_name in contract.images:
        if image_name not in services:
            findings.append(Finding(prefix, f"contract image {image_name!r} has no Compose service"))
    return findings


def _check_service(
    contract: ComposeContract,
    spec: EnvSpec,
    path: str,
    name: str,
    svc: Mapping[str, Any],
    *,
    ingress: set[str],
) -> list[Finding]:
    findings: list[Finding] = []
    one_shot = _is_one_shot(name, svc, contract.migrate.service)
    findings.extend(_hardening(path, svc))
    findings.extend(_image(path, name, svc, contract))
    findings.extend(_ports(path, name, svc, ingress))
    if not one_shot:
        if svc.get("restart") != "unless-stopped":
            findings.append(Finding(path, f"power={spec.power} requires restart: unless-stopped"))
        if not _has_healthcheck(svc):
            findings.append(Finding(path, "long-running service needs a healthcheck"))
    if _is_worker(name, svc) and not svc.get("stop_grace_period"):
        findings.append(Finding(path, "worker needs stop_grace_period"))
    findings.extend(_hatchet_tls(path, svc))
    if path.startswith("prod/"):
        findings.extend(_prod_placeholders(path, svc))
    return findings


def _prod_placeholders(path: str, svc: Mapping[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    env_map = svc.get("environment") or {}
    if isinstance(env_map, dict):
        for key, value in env_map.items():
            text = str(value) if value is not None else ""
            if "example.internal" in text or "example.com" in text:
                findings.append(Finding(path, f"environment {key} still contains placeholder host"))
    elif isinstance(env_map, list):
        for item in env_map:
            text = str(item)
            if "example.internal" in text or "example.com" in text:
                key = text.partition("=")[0]
                findings.append(Finding(path, f"environment {key} still contains placeholder host"))
    return findings


def _hardening(path: str, svc: Mapping[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    uid = _uid(svc.get("user"))
    if uid is None or uid <= 0:
        findings.append(Finding(path, "user must be a numeric non-root uid"))
    if svc.get("read_only") is not True:
        findings.append(Finding(path, "read_only must be true"))
    if not _has_cap_drop_all(svc.get("cap_drop")):
        findings.append(Finding(path, "cap_drop must include ALL"))
    if not _has_no_new_privs(svc.get("security_opt")):
        findings.append(Finding(path, "security_opt must include no-new-privileges:true"))
    if svc.get("privileged") is True:
        findings.append(Finding(path, "privileged is not allowed"))
    if svc.get("network_mode") == "host" or svc.get("pid") == "host":
        findings.append(Finding(path, "host network and host pid are not allowed"))
    if _mounts_docker_sock(svc.get("volumes")):
        findings.append(Finding(path, "docker.sock must not be mounted"))
    if _uses_host_gateway(svc.get("extra_hosts")):
        findings.append(Finding(path, "extra_hosts host-gateway is not allowed"))
    if not _has_memory_limit(svc):
        findings.append(Finding(path, "memory limit is required"))
    return findings


def _image(path: str, name: str, svc: Mapping[str, Any], contract: ComposeContract) -> list[Finding]:
    image = svc.get("image")
    match = _PINNED_IMAGE.fullmatch(image) if isinstance(image, str) else None
    if match is None:
        return [Finding(path, "image must be pinned as repository:tag@sha256:<64 hex>")]
    if not _DIGEST.fullmatch(match.group("digest")):
        return [Finding(path, "image digest must be sha256 and 64 hex chars")]
    pinned = match.string
    declared = contract.images.get(name)
    if declared is not None and not pinned.startswith(f"{declared.repository}:"):
        return [Finding(path, f"image must use repository {declared.repository}")]
    prefix = contract.registry_prefix
    if declared is not None and prefix is not None and not pinned.startswith(prefix):
        return [Finding(path, f"image must start with registry prefix {prefix}")]
    return []


def _ports(path: str, name: str, svc: Mapping[str, Any], ingress: set[str]) -> list[Finding]:
    raw = svc.get("ports")
    if not raw:
        return []
    if name not in ingress:
        return [Finding(path, "only ingress services may publish ports")]
    if not isinstance(raw, list):
        return [Finding(path, "ports must be a list")]
    findings: list[Finding] = []
    for spec in raw:
        host = _published_host(spec)
        if host in _WILDCARD_HOSTS:
            findings.append(Finding(path, "published ports must bind 127.0.0.1 or a specific guest address"))
    return findings


def _is_one_shot(name: str, svc: Mapping[str, Any], migrate_service: str) -> bool:
    profiles = svc.get("profiles")
    if name == migrate_service:
        return True
    return isinstance(profiles, list) and "migrate" in profiles


def _is_worker(name: str, svc: Mapping[str, Any]) -> bool:
    if _WORKER.search(name):
        return True
    labels = svc.get("labels")
    if isinstance(labels, Mapping):
        return labels.get("papita.io/role") == "worker"
    if isinstance(labels, list):
        return "papita.io/role=worker" in labels
    return False


def _service_env(svc: Mapping[str, Any]) -> dict[str, str]:
    raw = svc.get("environment")
    if isinstance(raw, Mapping):
        return {str(key): "" if value is None else str(value) for key, value in raw.items()}
    if not isinstance(raw, list):
        return {}
    parsed: dict[str, str] = {}
    for item in raw:
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            parsed[key] = value
    return parsed


def _hatchet_tls(path: str, svc: Mapping[str, Any]) -> list[Finding]:
    env = _service_env(svc)
    strategy = env.get("HATCHET_CLIENT_TLS_STRATEGY")
    if strategy is None or strategy != "none":
        return []
    host_port = env.get("HATCHET_CLIENT_HOST_PORT", "")
    host = host_port.rsplit(":", 1)[0].strip("[]")
    if host in {"127.0.0.1", "localhost", "::1"}:
        return []
    return [Finding(path, "HATCHET_CLIENT_TLS_STRATEGY=none is allowed only on loopback")]


def _has_healthcheck(svc: Mapping[str, Any]) -> bool:
    check = svc.get("healthcheck")
    return isinstance(check, Mapping) and bool(check.get("test")) and check.get("disable") is not True


def _has_memory_limit(svc: Mapping[str, Any]) -> bool:
    if svc.get("mem_limit"):
        return True
    deploy = svc.get("deploy")
    if not isinstance(deploy, Mapping):
        return False
    resources = deploy.get("resources")
    if not isinstance(resources, Mapping):
        return False
    limits = resources.get("limits")
    return isinstance(limits, Mapping) and bool(limits.get("memory"))


def _uid(user: object) -> int | None:
    if isinstance(user, int) and not isinstance(user, bool):
        return user
    if isinstance(user, str):
        head = user.split(":", 1)[0]
        if head.isdigit():
            return int(head)
    return None


def _has_cap_drop_all(value: object) -> bool:
    return isinstance(value, list) and "ALL" in value


def _has_no_new_privs(value: object) -> bool:
    return isinstance(value, list) and "no-new-privileges:true" in value


def _mounts_docker_sock(volumes: object) -> bool:
    if not isinstance(volumes, list):
        return False
    for item in volumes:
        if isinstance(item, str) and "docker.sock" in item:
            return True
        if isinstance(item, Mapping) and _volume_has_sock(item):
            return True
    return False


def _volume_has_sock(item: Mapping[object, object]) -> bool:
    return any("docker.sock" in str(item.get(key, "")) for key in ("source", "target"))


def _uses_host_gateway(extra: object) -> bool:
    if not isinstance(extra, list):
        return False
    return any(isinstance(item, str) and item.endswith(":host-gateway") for item in extra)


def _published_host(spec: object) -> str:
    if isinstance(spec, Mapping):
        host = spec.get("host_ip")
        return str(host) if host else _ALL_INTERFACES
    if not isinstance(spec, str):
        return _ALL_INTERFACES
    body = spec.split("/", 1)[0]
    parts = body.split(":")
    if len(parts) >= 2 and _IPV4.fullmatch(parts[0]):
        return parts[0]
    return _ALL_INTERFACES


def _services(document: Mapping[str, Any], source: str) -> dict[str, dict[str, Any]]:
    raw = document.get("services")
    if not isinstance(raw, Mapping) or not raw:
        raise ComposeError(f"{source}: services must be a non-empty mapping")
    services: dict[str, dict[str, Any]] = {}
    for name, svc in raw.items():
        if not isinstance(name, str) or not isinstance(svc, Mapping):
            raise ComposeError(f"{source}: service {name!r} must be a mapping")
        services[name] = cast(dict[str, Any], dict(svc))
    return services


def _merge_documents(root: Path, rels: list[str]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for rel in rels:
        loaded = _load_mapping(_repo_file(root, rel), rel)
        merged = _deep_merge(merged, loaded)
    return merged


def _deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = _deep_merge(cast(Mapping[str, Any], current), cast(Mapping[str, Any], value))
        else:
            merged[key] = value
    return merged


def _load_mapping(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise ComposeError(f"missing {label}")
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ComposeError(f"{label} must be a YAML mapping")
    return cast(dict[str, Any], loaded)


def _repo_file(root: Path, rel: str) -> Path:
    parts = Path(rel).parts
    if not rel or rel.startswith("/") or ".." in parts:
        raise ComposeError(f"path must stay inside the repo: {rel}")
    path = (root / rel).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ComposeError(f"path must stay inside the repo: {rel}")
    if not path.is_file():
        raise ComposeError(f"missing {rel}")
    return path


def _dump(data: Mapping[str, Any]) -> str:
    text = yaml.safe_dump(data, sort_keys=True, default_flow_style=False)
    return text if isinstance(text, str) else ""


def _sha256(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _git_revision(root: Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607 - fixed argv, no shell
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    rev = result.stdout.strip()
    if result.returncode != 0 or not rev:
        raise ComposeError("pass --revision; this directory is not a git checkout")
    return rev
