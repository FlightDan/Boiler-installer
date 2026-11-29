"""Explicit local-session import of a resource pool; never execute its contents."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile

from .local import MAX_ARCHIVE, _copy_file, _link, _safe_path
from .manifest import MAX_MANIFEST, ProtocolError, safe_extract_archive
from .resource_pool import decoder, json_document, local, relative, validate_pool


def import_resource_pool(source, destination, *, trust_local_test=False):
    if trust_local_test is not True:
        raise ProtocolError('Explicit local-session resource trust is required')
    source, destination = _safe_path(source), _safe_path(destination)
    if not source.exists() or os.path.lexists(destination):
        raise ProtocolError('Missing source or existing resource destination')
    if source.is_dir() and (destination == source or source in destination.parents):
        raise ProtocolError('Resource destination cannot be inside its source')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.boiler-resource-import-', dir=destination.parent) as temporary:
        temporary = Path(temporary)
        if source.is_dir():
            actual = set()
            for item in source.rglob('*'):
                if _link(item):
                    raise ValueError('Linked pool member')
                if item.is_file():
                    actual.add(item.relative_to(source).as_posix())
            original = local(source, 'catalog.toon').read_bytes()
            catalog_json = local(source, 'catalog.json').read_bytes()
            if len(original) > MAX_MANIFEST or len(catalog_json) > MAX_MANIFEST:
                raise ValueError('Catalog exceeds size limit')
            anchor = hashlib.sha256(original).hexdigest()
            catalog = decoder().loads(original.decode('utf-8'), strict=True)
            if catalog != json_document(catalog_json):
                raise ValueError('Derived catalog JSON differs from TOON')
            files = catalog.get('files', [])
            expected_paths = {relative(row['path']) for row in files}
            if actual != expected_paths | {'catalog.toon', 'catalog.json'}:
                raise ValueError('Uninventoried/missing pool members')
            ready = temporary / 'verified'
            ready.mkdir()
            (ready / 'catalog.toon').write_bytes(original)
            (ready / 'catalog.json').write_bytes(catalog_json)
            for row in files:
                rel = relative(row['path'])
                target = ready / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                _copy_file(local(source, rel), target, row['size'],
                           expected_size=row['size'], expected_sha256=row['sha256'], sync=False)
            result = validate_pool(ready, expected_catalog_sha256=anchor, _verified_files=True)
        else:
            if not source.name.lower().endswith(('.zip', '.tar', '.tar.gz', '.tgz', '.tar.xz', '.txz', '.tar.bz2', '.tbz2')):
                raise ProtocolError('Use a resource folder or supported archive')
            snapshot = temporary / 'archive'
            _copy_file(source, snapshot, MAX_ARCHIVE, sync=False)
            ready = safe_extract_archive(snapshot, temporary / 'extracted')
            children = list(ready.iterdir())
            if not (ready / 'catalog.toon').is_file() and len(children) == 1 and children[0].is_dir():
                ready = children[0]
            original = local(ready, 'catalog.toon').read_bytes()
            anchor = hashlib.sha256(original).hexdigest()
            result = validate_pool(ready, expected_catalog_sha256=anchor)
        if os.path.lexists(destination):
            raise ProtocolError('Resource destination already exists')
        _safe_path(destination)
        os.rename(ready, destination)
    return dict(kind='LocalResourcePoolPreview', directory=str(destination), catalog_sha256=anchor,
                resource_count=len(result['resources']), model_count=len(result['models']),
                trust='local-session-test', deployment_available=False)
