"""Install, remove and verify pinned third-party agent packs (for example Impeccable).

A pack is downloaded from its upstream release at the version pinned in
``papita/agent_pack/vendor/packs.toml`` (or an explicit ``--version`` plus ``--sha256``),
verified by size and SHA-256 together with the upstream LICENSE, extracted only for the
harnesses the repo uses, and recorded file by file in ``agents.lock.json``. Paths, hook markers
and hook targets always come from the catalogue, never from the lock. Stdlib only.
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
    _HOOK_MARK,
    LOCK_FILE,
    AgentsError,
    _dump,
    _load_json,
    check_no_symlinked_parent,
    check_rel_path,
    files_for_lock,
    filter_hook_entries,
    hook_section,
    load_manifest,
    load_project,
    lock_files,
    pack_root,
    read_lock,
    safe_write,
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

    def managed_paths(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Path prefixes and exact files this pack may write or delete, for every harness."""
        prefixes = tuple(prefix for spec in self.harnesses.values() for prefix in spec.include)
        return prefixes, tuple(spec.license_to for spec in self.harnesses.values())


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
    marker = spec.get("hook_marker")
    if not isinstance(marker, str) or not marker.strip() or _HOOK_MARK in marker:
        raise AgentsError(f"vendor pack {name!r} has no usable hook_marker in the catalogue")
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
        hook_marker=marker,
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


def _is_vendor_hook(marker: str) -> Callable[[Any], bool]:
    def drop(hook: Any) -> bool:
        text = json.dumps(hook)
        return marker in text and _HOOK_MARK not in text

    return drop


def _source_hooks(bundle: zipfile.ZipFile, member: str) -> dict[str, list[Any]]:
    try:
        source = json.loads(bundle.read(member))
    except KeyError as exc:
        raise AgentsError(f"archive has no {member}") from exc
    except ValueError as exc:
        raise AgentsError(f"archive {member} is not valid JSON") from exc
    if not isinstance(source, dict):
        raise AgentsError(f"archive {member} must contain a JSON object")
    return hook_section(source, f"archive {member}")


def _merged_hooks_text(
    root: Path, target: str, source: Mapping[str, list[Any]], marker: str, *, cursor: bool
) -> str:
    existing = _load_json(root / target)
    drop = _is_vendor_hook(marker)
    hooks = {
        event: filter_hook_entries(entries, drop) for event, entries in hook_section(existing, target).items()
    }
    for event, entries in source.items():
        hooks[event] = [*hooks.get(event, []), *entries]
    hooks = {event: entries for event, entries in hooks.items() if entries}
    merged = {"version": 1, **existing, "hooks": hooks} if cursor else {**existing, "hooks": hooks}
    return _dump(merged)


def _stripped_hooks_text(root: Path, target: str, marker: str) -> str | None:
    """The target without the pack's hooks (``None`` when nothing changes)."""
    path = root / target
    if not path.is_file():
        return None
    existing = _load_json(path)
    current = hook_section(existing, target)
    drop = _is_vendor_hook(marker)
    hooks = {
        event: kept for event, entries in current.items() if (kept := filter_hook_entries(entries, drop))
    }
    if hooks == current:
        return None
    return _dump({**existing, "hooks": hooks})


def _write_text(root: Path, rel: str, text: str) -> None:
    safe_write(root, rel, text.encode("utf-8"))


def _ensure_gitignore(root: Path, lines: tuple[str, ...], result: VendorResult) -> None:
    if not lines:
        return
    path = root / ".gitignore"
    current = path.read_text(encoding="utf-8") if path.is_file() else ""
    missing = [line for line in lines if line not in current.splitlines()]
    if not missing:
        return
    block = ("" if current.endswith("\n") or not current else "\n") + "\n# agent vendor packs\n"
    _write_text(root, ".gitignore", current + block + "\n".join(missing) + "\n")
    result.written.append(".gitignore")


def _check_lock_paths(root: Path, pin: PackPin, files: Mapping[str, str]) -> None:
    prefixes, exact = pin.managed_paths()
    for rel in files:
        check_rel_path(root, rel, prefixes, exact)
        check_no_symlinked_parent(root, rel)


def _remove_files(
    root: Path, pin: PackPin, files: Mapping[str, str], result: VendorResult, *, force: bool
) -> None:
    _check_lock_paths(root, pin, files)
    for rel, digest in sorted(files.items()):
        path = root / rel
        if path.is_symlink():
            if force:
                path.unlink()
                result.removed.append(rel)
            else:
                result.notes.append(f"{rel} was replaced by a symlink; left in place")
            continue
        if not path.is_file():
            continue
        if _sha_file(path) != digest and not force:
            result.notes.append(f"{rel} was edited locally; left in place")
            continue
        path.unlink()
        result.removed.append(rel)
    for rel in sorted({str(PurePosixPath(r).parent) for r in files}, key=len, reverse=True):
        directory = root / rel
        while (
            directory != root
            and not directory.is_symlink()
            and directory.is_dir()
            and not any(directory.iterdir())
        ):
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


def _vendor_lock(lock: Mapping[str, Any]) -> dict[str, Any]:
    vendor = lock.get("vendor", {})
    if not isinstance(vendor, dict):
        raise AgentsError(f"{LOCK_FILE}: 'vendor' must be a JSON object")
    return vendor


def _pack_entry(lock: Mapping[str, Any], name: str) -> dict[str, Any] | None:
    entry = _vendor_lock(lock).get(name)
    if entry is not None and not isinstance(entry, dict):
        raise AgentsError(f"{LOCK_FILE}: vendor.{name} must be a JSON object")
    return entry


def install(
    root: Path,
    pin: PackPin,
    *,
    archive: Path | None = None,
    license_file: Path | None = None,
    replace_existing: bool = False,
    fetch: Fetcher = https_fetch,
) -> VendorResult:
    """Download (or take ``archive``), verify and install ``pin`` into ``root``.

    Everything is fetched, verified, parsed, staged and checked for conflicts before the first
    file in the repo changes; each file is then replaced atomically.
    """
    try:
        return _install(
            root,
            pin,
            archive=archive,
            license_file=license_file,
            replace_existing=replace_existing,
            fetch=fetch,
        )
    except AgentsError:
        raise
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        raise AgentsError(f"cannot install {pin.name}: {exc}") from exc


def _check_destinations(
    root: Path, destinations: list[str], tracked: Mapping[str, str], *, replace_existing: bool
) -> None:
    for rel in destinations:
        check_no_symlinked_parent(root, rel)
        path = root / rel
        if path.is_symlink():
            raise AgentsError(f"{rel} is a symlink; refusing to overwrite it")
        if not path.exists():
            continue
        if not path.is_file():
            raise AgentsError(f"{rel} exists and is not a regular file; refusing to overwrite it")
        if replace_existing:
            continue
        if rel not in tracked:
            raise AgentsError(
                f"{rel} exists and was not installed by papita; re-run with --replace to overwrite that copy"
            )
        if _sha_file(path) != tracked[rel]:
            raise AgentsError(f"{rel} was edited since install; re-run with --replace to discard local edits")
    drifted = [
        rel
        for rel, digest in tracked.items()
        if rel not in destinations
        and (root / rel).is_file()
        and not (root / rel).is_symlink()
        and _sha_file(root / rel) != digest
    ]
    if drifted and not replace_existing:
        raise AgentsError(
            f"{drifted[0]} was edited since install; re-run with --replace to discard local edits"
        )


def _stage(
    root: Path, pin: PackPin, harnesses: list[str], zip_path: Path, stage: Path
) -> tuple[dict[str, int], dict[str, str]]:
    """Extract the selected trees into ``stage`` and pre-render the merged hook files."""
    prefixes, exact = pin.managed_paths()
    modes: dict[str, int] = {}
    hook_texts: dict[str, str] = {}
    with zipfile.ZipFile(zip_path) as bundle:
        for harness in harnesses:
            spec = pin.harnesses[harness]
            for info in _safe_members(bundle, spec.include):
                check_rel_path(root, info.filename, prefixes, exact)
                staged = stage / info.filename
                staged.parent.mkdir(parents=True, exist_ok=True)
                staged.write_bytes(bundle.read(info))
                modes[info.filename] = 0o755 if (info.external_attr >> 16) & 0o111 else 0o644
            source = _source_hooks(bundle, spec.hooks_source)
            check_no_symlinked_parent(root, spec.hooks_target)
            if (root / spec.hooks_target).is_symlink():
                raise AgentsError(f"{spec.hooks_target} is a symlink; refusing to rewrite it")
            hook_texts[spec.hooks_target] = _merged_hooks_text(
                root, spec.hooks_target, source, pin.hook_marker, cursor=harness == "cursor"
            )
    return modes, hook_texts


def _install(
    root: Path,
    pin: PackPin,
    *,
    archive: Path | None,
    license_file: Path | None,
    replace_existing: bool,
    fetch: Fetcher,
) -> VendorResult:
    result = VendorResult()
    harnesses = _harnesses_for(root, pin)
    lock = read_lock(root)
    previous = _pack_entry(lock, pin.name) or {}
    tracked = lock_files(previous.get("files"))
    _check_lock_paths(root, pin, tracked)
    prefixes, exact = pin.managed_paths()
    with tempfile.TemporaryDirectory(prefix="papita-vendor-") as tmp:
        work = Path(tmp)
        zip_path, lic_path = _fetch_verified(work, pin, archive, license_file, fetch)
        license_bytes = lic_path.read_bytes()
        stage = work / "stage"
        modes, hook_texts = _stage(root, pin, harnesses, zip_path, stage)
        licenses = {pin.harnesses[harness].license_to for harness in harnesses}
        for rel in licenses:
            check_rel_path(root, rel, prefixes, exact)
        destinations = sorted({*modes, *licenses})
        _check_destinations(root, destinations, tracked, replace_existing=replace_existing)

        files: dict[str, str] = {}
        for rel in sorted(modes):
            data = (stage / rel).read_bytes()
            safe_write(root, rel, data, mode=modes[rel])
            files[rel] = hashlib.sha256(data).hexdigest()
            result.written.append(rel)
        for rel in sorted(licenses):
            safe_write(root, rel, license_bytes, mode=0o644)
            files[rel] = hashlib.sha256(license_bytes).hexdigest()
            result.written.append(rel)
    stale = {rel: digest for rel, digest in tracked.items() if rel not in files}
    _remove_files(root, pin, stale, result, force=replace_existing)
    for target, text in sorted(hook_texts.items()):
        path = root / target
        if not (path.is_file() and path.read_text(encoding="utf-8") == text):
            _write_text(root, target, text)
            result.written.append(target)

    _ensure_gitignore(root, pin.gitignore, result)
    lock = read_lock(root)
    lock.setdefault("schema", 1)
    _vendor_lock(lock)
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
    _write_text(root, LOCK_FILE, _dump(lock))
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


def remove(root: Path, name: str, *, force: bool = False) -> VendorResult:
    """Uninstall a pack: its unmodified files, its hook entries and its lock entry."""
    try:
        return _remove(root, name, force=force)
    except AgentsError:
        raise
    except (OSError, KeyError, ValueError) as exc:
        raise AgentsError(f"cannot remove {name}: {exc}") from exc


def _remove(root: Path, name: str, *, force: bool) -> VendorResult:
    result = VendorResult()
    lock = read_lock(root)
    entry = _pack_entry(lock, name)
    if entry is None:
        raise AgentsError(f"{name} is not installed (no entry in {LOCK_FILE})")
    pin = resolve_pin(name)
    files = lock_files(entry.get("files"))
    _check_lock_paths(root, pin, files)
    targets = sorted({spec.hooks_target for spec in pin.harnesses.values()})
    stripped = {target: _stripped_hooks_text(root, target, pin.hook_marker) for target in targets}
    _remove_files(root, pin, files, result, force=force)
    for target, text in stripped.items():
        if text is not None:
            _write_text(root, target, text)
            result.written.append(target)
    vendor = _vendor_lock(lock)
    del vendor[name]
    if not vendor:
        del lock["vendor"]
    _write_text(root, LOCK_FILE, _dump(lock))
    result.written.append(LOCK_FILE)
    return result


def verify_vendor(root: Path) -> list[str]:
    """Drift in installed packs: missing or edited files, removed hooks."""
    problems: list[str] = []
    try:
        installed = _vendor_lock(read_lock(root))
    except AgentsError as exc:
        return [str(exc)]
    for name, entry in sorted(installed.items()):
        if not isinstance(entry, dict):
            problems.append(f"{LOCK_FILE}: vendor.{name} must be a JSON object")
            continue
        try:
            pin = resolve_pin(name)
        except AgentsError as exc:
            problems.append(str(exc))
            continue
        prefixes, exact = pin.managed_paths()
        for rel, digest in sorted(lock_files(entry.get("files")).items()):
            try:
                check_rel_path(root, rel, prefixes, exact)
            except AgentsError as exc:
                problems.append(f"{LOCK_FILE}: {exc} ({name})")
                continue
            path = root / rel
            if path.is_symlink() or not path.is_file():
                problems.append(f"{rel}: missing ({name})")
            elif _sha_file(path) != digest:
                problems.append(f"{rel}: modified since install ({name})")
        listed = entry.get("harnesses")
        harnesses = (
            [h for h in listed if h in pin.harnesses] if isinstance(listed, list) else list(pin.harnesses)
        )
        drop = _is_vendor_hook(pin.hook_marker)
        for target in sorted({pin.harnesses[h].hooks_target for h in harnesses}):
            try:
                hooks = hook_section(_load_json(root / target), target)
            except AgentsError as exc:
                problems.append(str(exc))
                continue
            if all(filter_hook_entries(entries, drop) == entries for entries in hooks.values()):
                problems.append(f"{target}: {name} hooks are missing")
    return problems


def describe_vendor(root: Path) -> list[str]:
    """One line per known pack: standard pin and what is installed."""
    try:
        installed = _vendor_lock(read_lock(root))
    except AgentsError:
        installed = {}
    lines = ["vendor packs:"]
    for name, spec in sorted(load_packs().items()):
        entry = installed.get(name)
        have = entry.get("version") if isinstance(entry, dict) else None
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
