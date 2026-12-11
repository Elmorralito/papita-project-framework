"""Install, remove and verify pinned third-party agent packs (for example Impeccable).

A pack is downloaded from its upstream release at the version pinned in
``papita/agent_pack/vendor/packs.toml`` (or an explicit ``--version`` plus ``--sha256``),
verified by size and SHA-256 together with the upstream LICENSE, extracted only for the
harnesses the repo uses, and recorded file by file in ``agents.lock.json``. Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
import tempfile
import tomllib
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, Any

from papita.cli.agents import (
    LOCK_FILE,
    AgentsError,
    _dump,
    _load_json,
    files_for_lock,
    load_manifest,
    load_project,
    lock_files,
    pack_root,
    read_lock,
    select,
)

MAX_ARCHIVE_BYTES = 128 * 1_048_576
MAX_EXTRACTED_BYTES = 512 * 1_048_576
MAX_RATIO = 200
_CHUNK = 1 << 16

Fetcher = Callable[[str, IO[bytes], int], None]


@dataclass(frozen=True, slots=True)
class HarnessSpec:
    """What a pack installs for one harness."""

    include: tuple[str, ...]
    hooks_source: str
    hooks_target: str
    license_to: str


@dataclass(frozen=True, slots=True)
class PackPin:
    """A pack pinned to one upstream release."""

    name: str
    title: str
    version: str
    tag: str
    archive_url: str
    archive_sha256: str
    archive_size: int | None
    license: str
    license_url: str
    license_sha256: str
    hook_marker: str
    harnesses: Mapping[str, HarnessSpec]
    gitignore: tuple[str, ...] = ()
    components: tuple[str, ...] = ()


@dataclass(slots=True)
class VendorResult:
    """What an install or removal changed."""

    written: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def load_packs() -> dict[str, dict[str, Any]]:
    """Parse the vendor catalogue."""
    return tomllib.loads(pack_root().joinpath("vendor", "packs.toml").read_text(encoding="utf-8"))


def resolve_pin(
    name: str,
    *,
    version: str | None = None,
    sha256: str | None = None,
    license_sha256: str | None = None,
    catalogue: Mapping[str, Mapping[str, Any]] | None = None,
) -> PackPin:
    """The standard pin for ``name``, or an explicit version that the caller pinned by hash."""
    packs = load_packs() if catalogue is None else catalogue
    spec = packs.get(name)
    if spec is None:
        raise AgentsError(f"unknown vendor pack {name!r}; available: {', '.join(sorted(packs))}")
    if version is not None and version != spec["version"] and not sha256:
        raise AgentsError(f"--version {version} is not the standard pin; also pass --sha256 of its archive")
    chosen = version or spec["version"]
    tag = spec["tag_template"].format(version=chosen)
    standard = chosen == spec["version"]
    harnesses = {
        key: HarnessSpec(tuple(h["include"]), h["hooks_source"], h["hooks_target"], h["license_to"])
        for key, h in spec["harness"].items()
    }
    return PackPin(
        name=name,
        title=spec["title"],
        version=chosen,
        tag=tag,
        archive_url=spec["archive_url"].format(tag=tag),
        archive_sha256=(sha256 or spec["archive_sha256"]).lower(),
        archive_size=spec.get("archive_size") if standard and not sha256 else None,
        license=spec["license"],
        license_url=spec["license_url"].format(tag=tag),
        license_sha256=(license_sha256 or spec["license_sha256"]).lower(),
        hook_marker=spec["hook_marker"],
        harnesses=harnesses,
        gitignore=tuple(spec.get("gitignore", ())),
        components=tuple(spec.get("components", ())),
    )


# -------------------------------------------------------------------------------- download


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(  # noqa: PLR0917 - signature fixed by urllib
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Any:
        if not newurl.startswith("https://"):
            raise AgentsError(f"refusing non-HTTPS redirect to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def https_fetch(url: str, out: IO[bytes], limit: int) -> None:
    """Stream ``url`` into ``out`` over HTTPS, refusing more than ``limit`` bytes."""
    if not url.startswith("https://"):
        raise AgentsError(f"refusing non-HTTPS URL {url}")
    opener = urllib.request.build_opener(_HttpsOnlyRedirects)
    request = urllib.request.Request(url, headers={"User-Agent": "papita-agents"})  # noqa: S310 - https only
    with opener.open(request, timeout=60) as response:
        total = 0
        while chunk := response.read(_CHUNK):
            total += len(chunk)
            if total > limit:
                raise AgentsError(f"download from {url} exceeds {limit} bytes")
            out.write(chunk)


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _obtain(url: str, dest: Path, *, sha256: str, size: int | None, fetch: Fetcher, what: str) -> None:
    with dest.open("wb") as handle:
        fetch(url, handle, MAX_ARCHIVE_BYTES)
    actual_size = dest.stat().st_size
    if size is not None and actual_size != size:
        raise AgentsError(f"{what}: size {actual_size} does not match the pinned {size}")
    actual = _sha_file(dest)
    if actual != sha256:
        raise AgentsError(
            f"{what}: SHA-256 {actual} does not match the pinned {sha256}; nothing was installed"
        )


# --------------------------------------------------------------------------------- extract


def _safe_members(archive: zipfile.ZipFile, prefixes: tuple[str, ...]) -> list[zipfile.ZipInfo]:
    members, total = [], 0
    for info in archive.infolist():
        name = info.filename
        if info.is_dir() or not name.startswith(prefixes):
            continue
        posix = PurePosixPath(name)
        if posix.is_absolute() or ".." in posix.parts or "\\" in name:
            raise AgentsError(f"archive entry {name!r} escapes the install directory")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise AgentsError(f"archive entry {name!r} is a symlink; refusing")
        if info.file_size > 1_048_576 and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            raise AgentsError(f"archive entry {name!r} has a suspicious compression ratio")
        total += info.file_size
        if total > MAX_EXTRACTED_BYTES:
            raise AgentsError("archive expands beyond the extraction limit")
        members.append(info)
    if not members:
        raise AgentsError(f"archive has no files under {', '.join(prefixes)}")
    return members


def _merge_vendor_hooks(target: Path, source_hooks: Mapping[str, Any], marker: str, *, cursor: bool) -> bool:
    existing = _load_json(target)
    hooks = {
        event: [entry for entry in entries if marker not in json.dumps(entry)]
        for event, entries in existing.get("hooks", {}).items()
        if isinstance(entries, list)
    }
    for event, entries in source_hooks.items():
        hooks[event] = [*hooks.get(event, []), *entries]
    hooks = {event: entries for event, entries in hooks.items() if entries}
    merged = {"version": 1, **existing, "hooks": hooks} if cursor else {**existing, "hooks": hooks}
    text = _dump(merged)
    if target.is_file() and target.read_text(encoding="utf-8") == text:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return True


def _strip_vendor_hooks(target: Path, marker: str) -> bool:
    if not target.is_file():
        return False
    existing = _load_json(target)
    hooks = {
        event: kept
        for event, entries in existing.get("hooks", {}).items()
        if (kept := [entry for entry in entries if marker not in json.dumps(entry)])
    }
    if hooks == existing.get("hooks", {}):
        return False
    target.write_text(_dump({**existing, "hooks": hooks}), encoding="utf-8")
    return True


def _ensure_gitignore(root: Path, lines: tuple[str, ...], result: VendorResult) -> None:
    if not lines:
        return
    path = root / ".gitignore"
    current = path.read_text(encoding="utf-8") if path.is_file() else ""
    missing = [line for line in lines if line not in current.splitlines()]
    if not missing:
        return
    block = ("" if current.endswith("\n") or not current else "\n") + "\n# agent vendor packs\n"
    path.write_text(current + block + "\n".join(missing) + "\n", encoding="utf-8")
    result.written.append(".gitignore")


def _remove_files(root: Path, files: Mapping[str, str], result: VendorResult, *, force: bool) -> None:
    for rel, digest in sorted(files.items()):
        path = root / rel
        if not path.is_file():
            continue
        if _sha_file(path) != digest and not force:
            result.notes.append(f"{rel} was edited locally; left in place")
            continue
        path.unlink()
        result.removed.append(rel)
    for rel in sorted({str(PurePosixPath(r).parent) for r in files}, key=len, reverse=True):
        directory = root / rel
        while directory != root and directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
            directory = directory.parent


def _harnesses_for(root: Path, pin: PackPin) -> list[str]:
    selection = select(root, load_manifest(), load_project(root))
    chosen = [h for h in selection.harnesses if h in pin.harnesses]
    if not chosen:
        raise AgentsError(
            f"{pin.name} supports {', '.join(pin.harnesses)}; none is enabled in [agents].harnesses"
        )
    return chosen


def install(
    root: Path,
    pin: PackPin,
    *,
    archive: Path | None = None,
    license_file: Path | None = None,
    replace_existing: bool = False,
    fetch: Fetcher = https_fetch,
) -> VendorResult:
    """Download (or take ``archive``), verify and install ``pin`` into ``root``."""
    result = VendorResult()
    harnesses = _harnesses_for(root, pin)
    lock = read_lock(root)
    previous = lock.get("vendor", {}).get(pin.name, {})
    with tempfile.TemporaryDirectory(prefix="papita-vendor-") as tmp:
        zip_path, lic_path = _fetch_verified(Path(tmp), pin, archive, license_file, fetch)
        with zipfile.ZipFile(zip_path) as bundle:
            plan: dict[str, tuple[zipfile.ZipInfo, HarnessSpec]] = {}
            for harness in harnesses:
                spec = pin.harnesses[harness]
                for info in _safe_members(bundle, spec.include):
                    plan[info.filename] = (info, spec)
            _check_conflicts(root, pin, harnesses, previous, replace_existing=replace_existing)
            _remove_files(root, lock_files(previous.get("files")), result, force=replace_existing)
            files: dict[str, str] = {}
            for rel, (info, _spec) in sorted(plan.items()):
                data = bundle.read(info)
                dest = root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                dest.chmod(0o755 if (info.external_attr >> 16) & 0o111 else 0o644)
                files[rel] = hashlib.sha256(data).hexdigest()
                result.written.append(rel)
            license_bytes = lic_path.read_bytes()
            for harness in harnesses:
                spec = pin.harnesses[harness]
                dest = root / spec.license_to
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(license_bytes)
                files[spec.license_to] = hashlib.sha256(license_bytes).hexdigest()
                result.written.append(spec.license_to)
                source = json.loads(bundle.read(spec.hooks_source))
                if _merge_vendor_hooks(
                    root / spec.hooks_target,
                    source.get("hooks", {}),
                    pin.hook_marker,
                    cursor=harness == "cursor",
                ):
                    result.written.append(spec.hooks_target)

    _ensure_gitignore(root, pin.gitignore, result)
    lock = read_lock(root)
    lock.setdefault("schema", 1)
    lock.setdefault("vendor", {})[pin.name] = {
        "version": pin.version,
        "tag": pin.tag,
        "license": pin.license,
        "archive_sha256": pin.archive_sha256,
        "license_sha256": pin.license_sha256,
        "harnesses": harnesses,
        "hook_marker": pin.hook_marker,
        "hooks_targets": sorted({pin.harnesses[h].hooks_target for h in harnesses}),
        "files": files_for_lock(files),
    }
    (root / LOCK_FILE).write_text(_dump(lock), encoding="utf-8")
    result.written.append(LOCK_FILE)
    missing_components = [c for c in pin.components if c not in lock.get("components", [])]
    if missing_components:
        result.notes.append(
            f"run `papita agents sync` to install the framework guides for {', '.join(missing_components)}"
        )
    return result


def _fetch_verified(
    work: Path, pin: PackPin, archive: Path | None, license_file: Path | None, fetch: Fetcher
) -> tuple[Path, Path]:
    zip_path, lic_path = work / "pack.zip", work / "LICENSE"
    if archive is not None:
        shutil.copyfile(archive, zip_path)
        _obtain_local(zip_path, pin.archive_sha256, pin.archive_size, "archive")
    else:
        _obtain(
            pin.archive_url,
            zip_path,
            sha256=pin.archive_sha256,
            size=pin.archive_size,
            fetch=fetch,
            what="archive",
        )
    if license_file is not None:
        shutil.copyfile(license_file, lic_path)
        _obtain_local(lic_path, pin.license_sha256, None, "LICENSE")
    else:
        _obtain(pin.license_url, lic_path, sha256=pin.license_sha256, size=None, fetch=fetch, what="LICENSE")
    return zip_path, lic_path


def _obtain_local(path: Path, sha256: str, size: int | None, what: str) -> None:
    if size is not None and path.stat().st_size != size:
        raise AgentsError(f"{what}: size does not match the pinned {size}")
    actual = _sha_file(path)
    if actual != sha256:
        raise AgentsError(
            f"{what}: SHA-256 {actual} does not match the pinned {sha256}; nothing was installed"
        )


def _check_conflicts(
    root: Path, pin: PackPin, harnesses: list[str], previous: Mapping[str, Any], *, replace_existing: bool
) -> None:
    tracked = set(lock_files(previous.get("files")))
    for harness in harnesses:
        skill_dir = root / pin.harnesses[harness].include[0]
        if not skill_dir.exists() or replace_existing:
            continue
        untracked = [
            p.relative_to(root).as_posix()
            for p in skill_dir.rglob("*")
            if p.is_file()
            and p.relative_to(root).as_posix() not in tracked
            and "/scripts/bin/" not in p.as_posix()
        ]
        if untracked:
            raise AgentsError(
                f"{skill_dir.relative_to(root)} has files not installed by papita "
                f"(for example {untracked[0]}); re-run with --replace to overwrite that copy"
            )
    drifted = [
        rel
        for rel, digest in lock_files(previous.get("files")).items()
        if (root / rel).is_file() and _sha_file(root / rel) != digest
    ]
    if drifted and not replace_existing:
        raise AgentsError(
            f"{drifted[0]} was edited since install; re-run with --replace to discard local edits"
        )


def remove(root: Path, name: str, *, force: bool = False) -> VendorResult:
    """Uninstall a pack: its unmodified files, its hook entries and its lock entry."""
    result = VendorResult()
    lock = read_lock(root)
    entry = lock.get("vendor", {}).get(name)
    if entry is None:
        raise AgentsError(f"{name} is not installed (no entry in {LOCK_FILE})")
    _remove_files(root, lock_files(entry.get("files")), result, force=force)
    for target in entry.get("hooks_targets", []):
        if _strip_vendor_hooks(root / target, entry["hook_marker"]):
            result.written.append(target)
    del lock["vendor"][name]
    if not lock["vendor"]:
        del lock["vendor"]
    (root / LOCK_FILE).write_text(_dump(lock), encoding="utf-8")
    result.written.append(LOCK_FILE)
    return result


def verify_vendor(root: Path) -> list[str]:
    """Drift in installed packs: missing or edited files, removed hooks."""
    problems = []
    for name, entry in sorted(read_lock(root).get("vendor", {}).items()):
        for rel, digest in sorted(lock_files(entry.get("files")).items()):
            path = root / rel
            if not path.is_file():
                problems.append(f"{rel}: missing ({name})")
            elif _sha_file(path) != digest:
                problems.append(f"{rel}: modified since install ({name})")
        for target in entry.get("hooks_targets", []):
            hooks = _load_json(root / target).get("hooks", {})
            if not any(entry["hook_marker"] in json.dumps(e) for entries in hooks.values() for e in entries):
                problems.append(f"{target}: {name} hooks are missing")
    return problems


def describe_vendor(root: Path) -> list[str]:
    """One line per known pack: standard pin and what is installed."""
    installed = read_lock(root).get("vendor", {})
    lines = ["vendor packs:"]
    for name, spec in sorted(load_packs().items()):
        have = installed.get(name, {}).get("version")
        state = f"installed {have}" if have else "not installed"
        if have and have != spec["version"]:
            state += f" (standard is {spec['version']})"
        lines.append(f"  {name:<10} standard {spec['version']} ({spec['license']}), {state}")
    return lines


__all__ = [
    "HarnessSpec",
    "PackPin",
    "VendorResult",
    "describe_vendor",
    "https_fetch",
    "install",
    "load_packs",
    "remove",
    "resolve_pin",
    "verify_vendor",
]
