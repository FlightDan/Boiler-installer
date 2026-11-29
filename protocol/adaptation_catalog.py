"""Schema checks for the pinned adaptation registry and component catalog."""
import re
from graphlib import CycleError, TopologicalSorter

from .manifest import ProtocolError, _VERSION, relative_path


INDEX = 'index.json'
DEVICES = 'device.json'
MODEL_TOON = re.compile(r'devices/([a-z][a-z0-9-]*)/([a-z][a-z0-9-]*)\.toon\Z')
COMPONENT_PATH = re.compile(r'(?:common|brands)/(?:[a-zA-Z0-9][a-zA-Z0-9_.-]*/)+component\.json\Z')
IDENTITY = re.compile(r'[a-z][a-z0-9-]*:[a-z0-9][a-z0-9_.-]*\Z')
CATEGORIES = ('wireless', 'cpu', 'gpu', 'hardware', 'plugins', 'repairs')
TEST_FIELDS = ('version', 'hardware', 'test', 'result')
SUMMARY_FIELDS = {'id', 'name', 'category', 'description', 'path', 'installation', 'tests'}
MAX_COMPONENTS = 1024


def _record(value, kind, fields):
    if (not isinstance(value, dict) or not fields <= value.keys()
            or type(value['schema_version']) is not int or value['schema_version'] != 1 or value['kind'] != kind):
        raise ProtocolError('Invalid ' + kind)
    return value


def _identity(value):
    return isinstance(value, str) and len(value) <= 128 and IDENTITY.fullmatch(value) is not None


def _localized(value):
    return (isinstance(value, dict) and set(value) == {'en', 'zh'}
            and all(isinstance(text, str) and 0 < len(text) <= 2048 and text.strip() for text in value.values()))


def device_rows(value):
    rows = _record(value, 'BoilerDeviceRegistry', {'schema_version', 'kind', 'devices'})['devices']
    if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
        raise ProtocolError('Invalid device registry size')
    identities = set()
    paths = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'id', 'source'}:
            raise ProtocolError('Invalid device registry entry')
        path = relative_path(row['source'])
        match = MODEL_TOON.fullmatch(path)
        if not match or row['id'] != 'device:' + '-'.join(match.groups()) or row['id'] in identities or path in paths:
            raise ProtocolError('Invalid or duplicate device registry entry: ' + path)
        paths.add(path)
        identities.add(row['id'])
    return rows


def _installation_summary(value):
    if not isinstance(value, dict):
        raise ProtocolError('Invalid catalog installation method')
    kind = value.get('kind')
    if kind in ('source-only', 'engine-hooks-v1'):
        return {'kind': kind}
    deps = value.get('dependencies')
    if (kind != 'installer-option' or value.get('group') not in ('repairs', 'plugins')
            or type(value.get('default')) is not bool or not isinstance(deps, list)
            or not all(_identity(dep) for dep in deps) or len(set(deps)) != len(deps)):
        raise ProtocolError('Invalid catalog installer option')
    return {key: value[key] for key in ('kind', 'group', 'default', 'dependencies')}


def _tests(value):
    if not isinstance(value, list) or len(value) > 128:
        raise ProtocolError('Invalid component test list')
    summary = []
    for row in value:
        if (not isinstance(row, dict) or any(not isinstance(row.get(key), str)
                or not row[key].strip() or len(row[key]) > 1024 for key in TEST_FIELDS)):
            raise ProtocolError('Invalid component test record')
        summary.append({key: row[key] for key in TEST_FIELDS})
    return summary


def _summary(value, path):
    if (not _identity(value.get('id')) or value.get('category') not in CATEGORIES
            or not _localized(value.get('name')) or not _localized(value.get('description'))
            or not COMPONENT_PATH.fullmatch(relative_path(path))):
        raise ProtocolError('Invalid component summary')
    return dict(id=value['id'], name=value['name'], category=value['category'], description=value['description'], path=path,
                installation=_installation_summary(value.get('installation')), tests=_tests(value.get('tests')))


def component_rows(value):
    rows = _record(value, 'BoilerComponentCatalog', {'schema_version', 'kind', 'components'})['components']
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_COMPONENTS:
        raise ProtocolError('Invalid component catalog size')
    index, paths = {}, set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != SUMMARY_FIELDS or row != _summary(row, row['path'])
                or row['id'] in index or row['path'].casefold() in paths):
            raise ProtocolError('Invalid or duplicate component summary')
        index[row['id']] = row
        paths.add(row['path'].casefold())
    dependencies = {row['id']: row['installation'].get('dependencies', []) for row in rows}
    for row in rows:
        deps = dependencies[row['id']]
        if row['id'] in deps or any(dep not in index for dep in deps):
            raise ProtocolError('Unknown or recursive option dependency')
    try:
        TopologicalSorter(dependencies).prepare()
    except CycleError as error:
        raise ProtocolError('Cyclic component catalog dependency') from error
    return index


def verify_detail(value, summary):
    details = _record(value, 'BoilerComponentDescriptor', {
        'schema_version', 'kind', 'id', 'name', 'category', 'description', 'applicability',
        'references', 'installation', 'tests',
    })
    refs = details['references']
    if (not isinstance(details['applicability'], dict) or not isinstance(refs, list)
            or any(relative_path(path) != path for path in refs) or len(set(refs)) != len(refs)
            or _summary(details, summary['path']) != summary):
        raise ProtocolError('Component detail differs from its pinned summary')
    installation = details['installation']
    if installation['kind'] == 'engine-hooks-v1' and (
            installation.get('script') != 'install.sh' or installation.get('phases') != ['apply', 'verify', 'restore']
            or any(not isinstance(installation.get(key), str) or not installation[key].strip()
                   for key in ('source', 'version', 'provenance')) or not _VERSION.fullmatch(installation['version'])):
        raise ProtocolError('Invalid catalog script lifecycle')
    return details
