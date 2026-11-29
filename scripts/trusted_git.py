"""Explicit trusted Git executable resolution and batch committed-blob readers.

Never fall back to PATH lookup or unverified system Git installations on Windows.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]


def _redirected(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def _validate_executable(value: str, source: str) -> str:
    candidate = Path(value)
    if not candidate.is_absolute() or _redirected(candidate) or not candidate.is_file():
        raise ValueError(f'{source} must name an existing non-redirected absolute Git executable')
    for ancestor in candidate.parents:
        if _redirected(ancestor):
            raise ValueError(f'{source} cannot traverse symlink or junction ancestors')
    return str(candidate)


def resolve_git_executable() -> str:
    """Resolve an explicit trusted Git binary from caller env or trusted host config only."""
    configured = os.environ.get('BOILER_GIT_EXE')
    if configured:
        return _validate_executable(configured, 'BOILER_GIT_EXE')
    config_path = (ROOT / '.local/host-tools.json').absolute()
    if not any(_redirected(part) for part in (config_path, *config_path.parents)) and config_path.is_file():
        data = json.loads(config_path.read_text(encoding='utf-8'))
        if isinstance(data, dict) and isinstance(data.get('git_exe'), str) and data['git_exe']:
            return _validate_executable(data['git_exe'], str(config_path))
    if os.name == 'posix':
        posix_git = Path('/usr/bin/git')
        if not _redirected(posix_git) and posix_git.is_file() and os.access(posix_git, os.X_OK):
            return str(posix_git)
    raise ValueError(
        'Set BOILER_GIT_EXE (or .local/host-tools.json git_exe) to the explicit trusted Git executable; '
        'bare PATH lookup is disabled'
    )


def read_commit_tree_entries(repo: Path, revision: str, *, git_exe: str | None = None) -> dict[str, tuple[str, str]]:
    """Return {path: (mode, oid)} for all regular blobs in revision, rejecting links/submodules."""
    exe = git_exe or resolve_git_executable()
    raw = subprocess.check_output([exe, '-C', str(repo), 'ls-tree', '-rz', revision], stderr=subprocess.PIPE)
    entries: dict[str, tuple[str, str]] = {}
    for row in raw.split(b'\x00'):
        if not row:
            continue
        metadata, name_bytes = row.split(b'\t', 1)
        mode, kind, oid = metadata.decode('ascii').split()
        if mode not in ('100644', '100755') or kind != 'blob':
            raise ValueError('Source links and submodules are forbidden')
        entries[name_bytes.decode('utf-8')] = (mode, oid)
    return entries


def read_commit_blobs(
    repo: Path,
    revision: str,
    names: Iterable[str] | None = None,
    *,
    git_exe: str | None = None,
    require_exact_tree: bool = False,
) -> dict[str, bytes]:
    """Read committed file blobs in a single `git cat-file --batch` invocation."""
    exe = git_exe or resolve_git_executable()
    entries = read_commit_tree_entries(repo, revision, git_exe=exe)
    if names is None:
        requested = sorted(entries)
    else:
        requested = list(names)
        if require_exact_tree and set(entries) != set(requested):
            raise ValueError('Committed source differs from the explicit source whitelist')
        for name in requested:
            if name not in entries:
                raise ValueError('Committed source is missing: ' + name)
    unique_oids = list(dict.fromkeys(entries[name][1] for name in requested))
    blobs: dict[str, bytes] = {}
    if unique_oids:
        request = ''.join(oid + '\n' for oid in unique_oids).encode('ascii')
        proc = subprocess.Popen(
            [exe, '-C', str(repo), 'cat-file', '--batch'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout, stderr = proc.communicate(request)
        if proc.returncode != 0:
            raise subprocess.CalledProcessError(proc.returncode, proc.args, output=stdout, stderr=stderr)
        pos = 0
        for oid in unique_oids:
            newline = stdout.find(b'\n', pos)
            if newline < 0:
                raise ValueError('Truncated git cat-file --batch header')
            header = stdout[pos:newline].decode('ascii').split()
            if len(header) != 3 or header[0] != oid or header[1] != 'blob':
                raise ValueError('Unexpected git cat-file --batch object header: ' + ' '.join(header))
            size = int(header[2])
            start = newline + 1
            end = start + size
            if end + 1 > len(stdout) or stdout[end:end + 1] != b'\n':
                raise ValueError('Truncated git cat-file --batch object body: ' + oid)
            blobs[oid] = stdout[start:end]
            pos = end + 1
        if pos != len(stdout):
            raise ValueError('Trailing data in git cat-file --batch stream')
    return {name: blobs[entries[name][1]] for name in requested}
