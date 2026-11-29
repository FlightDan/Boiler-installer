"""Validate contributor descriptors and generate deterministic catalog and model views."""
import argparse
import importlib.util
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('identity', ROOT/'scripts/model-identity.py')
identity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(identity)
DESCRIPTOR_PATH = re.compile(r'(?:common|brands)/(?:[a-zA-Z0-9][a-zA-Z0-9_.-]*/)+component\.json\Z')
ID = re.compile(r'[a-z][a-z0-9-]*:[a-z0-9][a-z0-9-]*\Z')
CATEGORIES = {'wireless', 'cpu', 'gpu', 'hardware', 'plugins', 'repairs'}
# Match the installer's component package version grammar.
VERSION = re.compile(r'[0-9]+(?:\.[0-9]+){1,3}(?:[-+][A-Za-z0-9.+-]+)?\Z')

def string(value):
    return isinstance(value, str) and bool(value.strip())

def localized(value):
    return isinstance(value, dict) and set(value) == {'en', 'zh'} and all(string(v) for v in value.values())

def generate(root=ROOT, check=False):
    root = Path(root).resolve()
    rows, ids, paths = [], {}, set()
    for base in ('common', 'brands'):
        for path in sorted((root/base).rglob('component.json')):
            name = path.relative_to(root).as_posix()
            if not DESCRIPTOR_PATH.fullmatch(name) or name.casefold() in paths:
                raise ValueError('Invalid or duplicate component descriptor path: ' + name)
            paths.add(name.casefold())
            try:
                d = json.loads(identity.adaptations.local(root, name).read_text(encoding='utf-8'))
            except (OSError, ValueError) as error:
                raise ValueError(f'Cannot read component descriptor {name}: {error}') from error
            required = {'schema_version','kind','id','name','category','description','applicability','references','installation','tests'}
            if not isinstance(d, dict):
                raise ValueError('Expected a component descriptor object: ' + name)
            if missing := sorted(required - d.keys()):
                raise ValueError(f'Missing component fields in {name}: {", ".join(missing)}')
            if (set(d) != required or type(d['schema_version']) is not int or d['schema_version'] != 1
                    or d['kind'] != 'BoilerComponentDescriptor' or not isinstance(d['id'], str) or not ID.fullmatch(d['id'])
                    or not localized(d['name']) or not localized(d['description'])
                    or not isinstance(d['category'], str) or d['category'] not in CATEGORIES
                    or not isinstance(d['applicability'], dict) or not isinstance(d['references'], list)
                    or not all(string(ref) for ref in d['references']) or len(set(d['references'])) != len(d['references'])
                    or not isinstance(d['tests'], list)):
                raise ValueError('Invalid component descriptor: ' + name)
            component_id = d['id'].casefold()
            if component_id in ids:
                raise ValueError(f'Duplicate component ID {component_id}: {ids[component_id]} and {name}')
            ids[component_id] = name
            for ref in d['references']:
                try:
                    target = identity.adaptations.local(root, ref)
                except ValueError as error:
                    raise ValueError(f'Invalid component reference in {name}: {error}') from error
                if not target.is_file():
                    raise ValueError(f'Missing component reference in {name}: {ref}')
            summaries = []
            for test in d['tests']:
                if (not isinstance(test, dict) or not {'version','hardware','test','result'} <= set(test)
                        or not all(string(test[k]) for k in ('version','hardware','test','result'))):
                    raise ValueError('Invalid test evidence: '+name)
                summaries.append({k:test[k] for k in ('version','hardware','test','result')})
            install = d['installation']
            if not isinstance(install, dict):
                raise ValueError('Invalid installation: '+name)
            kind = install.get('kind')
            if kind == 'installer-option':
                if (set(install) != {'kind','group','default','dependencies'} or install['group'] not in ('repairs','plugins')
                        or type(install['default']) is not bool or not isinstance(install['dependencies'], list)
                        or any(not isinstance(x,str) or not ID.fullmatch(x) for x in install['dependencies'])
                        or len(set(install['dependencies'])) != len(install['dependencies'])):
                    raise ValueError('Invalid installer option: '+name)
                projection = dict(install)
            elif kind == 'source-only':
                if set(install) != {'kind'}: raise ValueError('Invalid source-only installation: '+name)
                projection = {'kind':kind}
            elif kind == 'engine-hooks-v1':
                if (set(install) != {'kind','script','phases','source','version','provenance'}
                        or install['script'] != 'install.sh' or install['phases'] != ['apply','verify','restore']
                        or not all(string(install[k]) for k in ('source','version','provenance'))
                        or not VERSION.fullmatch(install['version'])
                        or not identity.adaptations.local(root, (path.parent/'install.sh').relative_to(root).as_posix()).is_file()):
                    raise ValueError('Invalid engine hooks: '+name)
                projection = {'kind':kind}
            else:
                raise ValueError('Unknown installation kind: '+name)
            rows.append(dict(id=d['id'],name=d['name'],category=d['category'],description=d['description'],path=name,installation=projection,tests=summaries))
    rows.sort(key=lambda row:row['id'])
    found, outputs, _ = identity._project(root)
    for name, model in found:
        refs = model.get('catalog_components')
        if not isinstance(refs,list) or any(not isinstance(x,str) or x.casefold() not in ids for x in refs) or len(set(refs)) != len(refs):
            raise ValueError('Unknown or invalid model catalog references: '+name)
        mappings = [c['catalog_id'] for c in model['components'] if 'catalog_id' in c]
        if (any(not isinstance(x,str) or x.casefold() not in ids or x not in refs for x in mappings)
                or len(set(mappings)) != len(mappings)):
            raise ValueError('Unknown or duplicate model component mapping: '+name)
    outputs['index.json'] = identity.json_bytes(dict(schema_version=1,kind='BoilerComponentCatalog',components=rows))
    for name, raw in outputs.items():
        path = identity.adaptations.local(root,name)
        if check:
            if not path.is_file() or path.read_bytes() != raw: raise ValueError('Generated view differs: '+name)
        else:
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(raw)
    return len(rows)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('action', nargs='?', choices=('write', 'check'))
    mode.add_argument('--check', action='store_true', help='Verify generated files without writing them')
    args = parser.parse_args()
    try:
        print('Components:', generate(check=args.check or args.action == 'check'))
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')
