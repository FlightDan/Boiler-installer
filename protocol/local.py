"""Explicit session-only local package intake. Import never executes package code."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from .manifest import (
    MAX_MANIFEST,
    ProtocolError,
    _cache_validated_package,
    _decode_json,
    _filesystem_path,
    _publish_directory,
    _validate_staged_package,
    confined,
    relative_path,
    safe_extract_archive,
    validate_manifest,
    validate_package,
)


MAX_SCRIPT = 8 * 1024**2
MAX_ARCHIVE = 8 * 1024**3
SCRIPT_HELP = ("Use the Boiler script contract: UTF-8/LF Bash, '# boiler-script: 1', "
               "and arguments PHASE (apply/verify/restore), TARGET_ROOT. "
               "See docs/DEVICE_PACKAGES.md.")


def _link(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _safe_path(path):
    """Inspect the lexical path before resolve can hide a link or junction."""
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        if _link(_filesystem_path(part)):
            raise ProtocolError("Local package paths cannot contain links or junctions")
    return path


@contextlib.contextmanager
def _regular_file(path):
    path = _safe_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ProtocolError("Local package input must be a regular file")
        yield stream


def _copy_file(source, destination, maximum, *, expected_size=None, expected_sha256=None, sync=False):
    with _regular_file(source) as stream, destination.open("xb") as target:
        size = os.fstat(stream.fileno()).st_size
        if size > maximum:
            raise ProtocolError("Local package input exceeds size limit")
        if expected_size is not None and size != expected_size:
            raise ProtocolError("File missing or size mismatch")
        digest = hashlib.sha256() if expected_sha256 is not None else None
        copied = 0
        while block := stream.read(min(1024**2, maximum + 1 - copied)):
            copied += len(block)
            if copied > maximum:
                raise ProtocolError("Local package input exceeds size limit")
            if digest is not None:
                digest.update(block)
            target.write(block)
        if copied != size:
            raise ProtocolError("Local package input changed while copying")
        if digest is not None and digest.hexdigest() != expected_sha256:
            raise ProtocolError("File hash mismatch")
        target.flush()
        if sync:
            os.fsync(target.fileno())


def _script_name(raw, fallback):
    if len(raw) > MAX_SCRIPT:
        raise ProtocolError("Script exceeds size limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise ProtocolError(SCRIPT_HELP) from exc
    lines = text.splitlines()
    if (not lines or lines[0] not in ("#!/bin/bash", "#!/usr/bin/env bash")
            or b"\r" in raw or b"\x00" in raw):
        raise ProtocolError(SCRIPT_HELP)
    headers = {}
    for line in lines[1:64]:
        if not line.strip():
            continue
        if not line.startswith("#"):
            break
        for key in ("boiler-script", "boiler-name"):
            prefix = "# " + key + ":"
            if line.startswith(prefix):
                if key in headers:
                    raise ProtocolError("Duplicate script declaration. " + SCRIPT_HELP)
                headers[key] = line[len(prefix):].strip()
    if headers.get("boiler-script") != "1":
        raise ProtocolError(SCRIPT_HELP)
    name = headers.get("boiler-name", fallback)
    if not name or len(name) > 256 or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in name):
        raise ProtocolError("Invalid boiler-name declaration")
    return name


def _script_wrapper(phase):
    return ("#!/bin/bash\nset -euo pipefail\n"
            '[[ "$#" -eq 1 && "$1" = /* && -d "$1" ]] || { echo "Expected an absolute target root" >&2; exit 2; }\n'
            'script_dir="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"\n'
            'exec /bin/bash "$script_dir/device.sh" ' + phase + ' "$1"\n').encode("utf-8")


def _script_package(source, destination):
    with _regular_file(source) as stream:
        raw = stream.read(MAX_SCRIPT + 1)
    name = _script_name(raw, source.stem)
    digest = hashlib.sha256(raw).hexdigest()
    scripts = destination / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "device.sh").write_bytes(raw)
    hooks = {}
    for phase in ("apply", "verify", "restore"):
        relative = "scripts/" + phase + ".sh"
        hooks[phase] = relative
        (destination / relative).write_bytes(_script_wrapper(phase))
    inventory = []
    for file in sorted(scripts.iterdir()):
        data = file.read_bytes()
        inventory.append({"path": file.relative_to(destination).as_posix(),
                          "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    compatibility = {"architectures": ["x86_64"]}
    manifest = {"schema_version": 1, "kind": "DevicePackage", "id": "device:local-" + digest[:24],
                "version": "0.1.0", "name": name, "status": "experimental",
                "trust": {"status": "unsigned-development", "official_release": False},
                "source": {"kind": "local", "path": source.name}, "compatibility": compatibility,
                "notes": ["Local script imported with explicit session trust. The author is responsible for OS compatibility, read-only verify, and complete restore. No hardware acceptance or automatic maintenance upgrade is declared."],
                "files": inventory,
                "components": [{"schema_version": 1, "kind": "ComponentManifest",
                                "id": "local-script:" + digest[:24], "version": "0.1.0", "name": name,
                                "default": True, "compatibility": compatibility, "files": [], "hooks": hooks}]}
    (destination / "manifest.json").write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _copy_package(source, destination):
    total = count = 0
    actual = set()
    for path in source.rglob("*"):
        if _link(path):
            raise ProtocolError("Package contains a link or junction")
        info = path.stat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ProtocolError("Package contains a special file")
        count += 1
        total += info.st_size
        if count > 100000 or total > MAX_ARCHIVE:
            raise ProtocolError("Package inventory exceeds size limit")
        actual.add(path.relative_to(source).as_posix())
    manifest_file = source / "manifest.json"
    if not manifest_file.is_file() or _link(manifest_file):
        raise ProtocolError("File missing or size mismatch")
    with _regular_file(manifest_file) as stream:
        raw = stream.read(min(MAX_SCRIPT, MAX_MANIFEST) + 1)
    if len(raw) > min(MAX_SCRIPT, MAX_MANIFEST):
        raise ProtocolError("Manifest exceeds size limit")
    expected = hashlib.sha256(raw).hexdigest()
    parsed = validate_manifest(_decode_json(raw), "DevicePackage")
    inventory = {relative_path(entry["path"]): entry for entry in parsed.get("files", [])}
    if actual != {"manifest.json", *inventory}:
        raise ProtocolError("Package inventory does not match directory")
    destination.mkdir()
    for name, entry in inventory.items():
        target = confined(destination, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy_file(confined(source, name), target, entry["size"])
    (destination / "manifest.json").write_bytes(raw)
    manifest = validate_package(destination, expected_manifest_sha256=expected)
    return expected, manifest


def import_local(source, destination, *, developer=False):
    """Copy into a verified generation; developer=True authorizes intake, never execution.

    The caller must separately obtain session trust before selecting an unsigned
    package for privileged guest installation. This function persists no trust.
    """
    if developer is not True:
        raise ProtocolError("Local import requires explicit developer session trust")
    source, destination = _safe_path(source), _safe_path(destination)
    display_destination = destination
    source, destination = _filesystem_path(source), _filesystem_path(destination)
    if os.path.lexists(destination):
        raise ProtocolError("Package destination already exists")
    if not source.exists():
        raise ProtocolError("Local package source does not exist")
    if source.is_dir() and (destination == source or source in destination.parents):
        raise ProtocolError("Package destination cannot be inside source")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".local-device-", dir=destination.parent) as temporary:
        temporary = Path(temporary)
        ready = temporary / "verified"
        if source.is_dir():
            kind = "directory"
            expected, manifest = _copy_package(source, ready)
        elif source.suffix.lower() == ".sh":
            kind = "script"
            _script_package(source, ready)
            raw = (ready / "manifest.json").read_bytes()
            expected = hashlib.sha256(raw).hexdigest()
            manifest = validate_package(ready, expected_manifest_sha256=expected)
        else:
            if not source.name.lower().endswith((".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2")):
                raise ProtocolError("Use a .sh script, package folder, ZIP, or tar archive")
            kind = "archive"
            snapshot = temporary / "archive"
            _copy_file(source, snapshot, MAX_ARCHIVE, sync=False)
            tree = safe_extract_archive(snapshot, temporary / "extracted")
            children = list(tree.iterdir())
            ready = tree
            if not (tree / "manifest.json").is_file() and len(children) == 1 and children[0].is_dir():
                ready = children[0]
            manifest_file = ready / "manifest.json"
            if not manifest_file.is_file() or _link(manifest_file):
                raise ProtocolError("File missing or size mismatch")
            with _regular_file(manifest_file) as stream:
                raw = stream.read(min(MAX_SCRIPT, MAX_MANIFEST) + 1)
            if len(raw) > min(MAX_SCRIPT, MAX_MANIFEST):
                raise ProtocolError("Manifest exceeds size limit")
            expected = hashlib.sha256(raw).hexdigest()
            manifest = validate_package(ready, expected_manifest_sha256=expected)
        _publish_directory(ready, destination, os.rename, guard=_safe_path)
        _cache_validated_package(destination, expected, manifest)
    return {"package": manifest, "directory": str(display_destination),
            "manifest_sha256": expected, "kind": kind}
