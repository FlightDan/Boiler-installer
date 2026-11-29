"""Model TOON sources, deterministic legacy JSON views and fixed build dispatch.

The official pinned TOON decoder owns syntax. This module owns project semantics.
It never interprets shell commands, loads model code, signs or deploys anything.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ADAPTATIONS = ROOT/'adaptations'
ADAPTERS = {
    'toon-package-v1': (None, {}),
    'shared-v1': ('adaptations/brands/onexplayer/oxp3/bridge/scripts/build-shared-adaptations.py',
                  {'base':'--base','inputs':'--inputs'}),
    'oxp3-upstream-v1': ('adaptations/scripts/build-upstream-repairs.py',
                       {'base':'--base','decky':'--decky','xevma':'--xevma'}),
    'x2-current-v1': ('adaptations/brands/onexplayer/x2-mini/bridge/scripts/build.py', {}),
    'x2-complete-v1': ('adaptations/scripts/build-x2-complete.py',
        {'base':'--base','bridge_overlay':'--bridge-overlay','hdr_overlay':'--hdr-overlay'}),
    'oxp3-current-v1': ('adaptations/scripts/build-current-opti.py',
        {'base':'--base','plugin_zip':'--plugin-zip','plugin_lock':'--plugin-lock','decky':'--decky','xevma':'--xevma',
         'historical_plugin_zip':'--historical-plugin-zip','optiscaler_094':'--optiscaler-094',
         'optiscaler_079':'--optiscaler-079','optiscaler_nightly':'--optiscaler-nightly'}),
}

def adapter(model):
    return ADAPTERS[model['build']['adapter']]


def catalog_module(name):
    """Load the single implementation from the installer's pinned source snapshot."""
    path = local(ADAPTATIONS, 'scripts/' + name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def device_sources(adaptations):
    adaptations = Path(adaptations)
    registry = local(adaptations, 'device.json')
    if registry.is_file():
        from protocol.adaptation_catalog import device_rows
        return sorted(local(adaptations, row['source']) for row in device_rows(json_document(registry.read_bytes())))
    return sorted(adaptations.glob('devices/*/*.toon'))


OXP_CURRENT_VERSION='0.1.0-localtest.20261030.4'
OXP_CURRENT_ANCHOR='a56006b425522d1c753254d3e0b9d11f7e79aea21c221a4a481830508c410393'
OXP_BASE_ANCHOR='510342dec0bfe6ce39389f5e13cae0d504755aa4072d90b73641b4dd2d5aead9'
OXP_SHARED_VERSION='0.1.0-localtest.20261030.3'
HISTORICAL_INPUT_LOCK='adaptations/records/oxp3-shared-base/opti031-inputs.json'
HISTORICAL_INPUT_LOCK_SHA256='f8cf3f4007e1ff6f436b0b914bf10762fe3737c0ec013d2bacc36bcd222abfa6'
OXP_SHARED_ANCHOR='c80efd9cce07d35c5f8828d17b5fab8c15fbc177a10476754cfac04db3f27485'
OXP_FULL_ANCHOR='cb39c94bbe7eb351221c380ebdb7a875a097b52c17e90bfb0f1edc22b12ab684'
class CatalogError(ValueError):
    pass


def require(value, message):
    if not value: raise CatalogError(message)


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''): digest.update(block)
    return digest.hexdigest()


def json_bytes(value):
    return (json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf-8')


def _relative_syntax(value):
    require(isinstance(value,str) and 0 < len(value) <= 4096 and '\\' not in value and ':' not in value
        and not value.startswith('/') and not any(ord(c)<32 or ord(c)==127 for c in value)
        and all(p not in ('','.','..') and not p.endswith(('.',' ')) for p in value.split('/')), 'Unsafe relative path')
    reserved = {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}
    require(not any(p.split('.')[0].upper() in reserved for p in value.split('/')), 'Reserved path')
    return value


def relative(value):
    _relative_syntax(value)
    require(not any(p.casefold() in {'.local','.git','.codex','.agents','.aws'} for p in value.split('/')),
        'Private/internal paths cannot be model inputs')
    return value


def guest_target(value):
    """Guest desktop paths are distinct from private project input paths."""
    _relative_syntax(value)
    parts=value.split('/')
    for index,part in enumerate(parts):
        require(part.casefold() not in {'.git','.codex','.agents','.aws'},'Private/internal guest target')
        if part.casefold()=='.local':
            require(index==2 and parts[:3]==['home','deck','.local'],'Unsupported guest .local target')
    return value


def local(root, name):
    root = Path(root).absolute(); current = root
    require(not root.is_symlink() and not getattr(root,'is_junction',lambda:False)(),'Linked root')
    for part in relative(name).split('/'):
        current = current/part
        require(not current.is_symlink() and not getattr(current,'is_junction',lambda:False)(), 'Linked source path: '+name)
    require(current.resolve().is_relative_to(root.resolve()),'Path escapes root')
    return current


def json_document(raw):
    def pairs(entries):
        result = {}
        for key,value in entries:
            require(key not in result,'Duplicate JSON key'); result[key]=value
        return result
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda v: (_ for _ in ()).throw(CatalogError('Invalid JSON constant')))


_DECODER_CACHE = {}
FINGERPRINT_PRE_RELOCATION_LOCK_SHA256 = 'e21c367747cd4e2055b54cbf2eb9ca1b7b5c2c40f0ca2f75fc1f080feaba7285'
FINGERPRINT_CANONICAL_LOCK_SHA256 = 'a08e1cad9a5d9586c80a0db968fef4f3a7cb10e789d9c352ee25b2897d59c0b7'


def _decoder_stamp(adaptations):
    lock_path = adaptations/'toon-parser-lock.json'
    vendor = (adaptations/'vendor').absolute()
    if not lock_path.is_file() or not vendor.is_dir():
        return None
    lock_stat = lock_path.stat()
    members = []
    for path in vendor.rglob('*'):
        if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
            return None
        if path.is_file() and path.suffix != '.pyc' and '__pycache__' not in path.parts:
            st = path.stat()
            members.append((path.relative_to(vendor).as_posix(), st.st_size, st.st_mtime_ns))
    members.sort()
    return (str(adaptations.resolve()), lock_stat.st_size, lock_stat.st_mtime_ns, tuple(members))


def decoder(adaptations=ADAPTATIONS):
    """Authenticate the vendored release files before loading executable code."""
    adaptations = Path(adaptations)
    stamp = _decoder_stamp(adaptations)
    cached = _DECODER_CACHE.get(stamp) if stamp is not None else None
    if cached is not None and sys.modules.get('toon_format') is cached:
        return cached
    lock = json_document((adaptations/'toon-parser-lock.json').read_bytes())
    require(lock.get('package')=='toon-format' and lock.get('version')=='1.2.0'
        and lock.get('spec')=='4.4','Unsupported TOON parser lock')
    vendor = (adaptations/'vendor').absolute()
    authenticated_sources = {}
    for row in lock['files']:
        path = local(vendor,row['path'])
        require(path.is_file(), 'Missing vendored TOON parser member: '+row['path'])
        raw = path.read_bytes()
        require(len(raw)==row['size'] and hashlib.sha256(raw).hexdigest()==row['sha256'],
            'Vendored TOON parser differs from pinned release: '+row['path'])
        if path.suffix == '.py': authenticated_sources[str(path)] = raw
    expected = {row['path'] for row in lock['files']}
    actual = {p.relative_to(vendor).as_posix() for p in vendor.rglob('*') if p.is_file() and p.suffix!='.pyc' and '__pycache__' not in p.parts}
    if 'toon-parser-lock.json' in actual:
        require(json_document((vendor/'toon-parser-lock.json').read_bytes())==lock,'Vendored parser lock differs')
        actual.remove('toon-parser-lock.json')
    require(actual==expected,'Uninventoried TOON parser member')
    # Python -B suppresses cache writes, but still reads .pyc. Load only the
    # authenticated source snapshots, including package submodules; never
    # execute cache bytecode or reuse modules loaded by a previous importer.
    class VerifiedSourceLoader(importlib.machinery.SourceFileLoader):
        def get_code(self, fullname):
            return compile(authenticated_sources[self.path], self.path, 'exec', dont_inherit=True)

    class VerifiedSourceFinder:
        def find_spec(self, fullname, path=None, target=None):
            if fullname != 'toon_format' and not fullname.startswith('toon_format.'):
                return None
            member = vendor.joinpath(*fullname.split('.'))
            source = member/'__init__.py' if member.is_dir() else member.with_suffix('.py')
            require(str(source) in authenticated_sources, 'Uninventoried TOON import: '+fullname)
            return importlib.util.spec_from_file_location(fullname, source,
                loader=VerifiedSourceLoader(fullname, str(source)))

    for name in list(sys.modules):
        if name == 'toon_format' or name.startswith('toon_format.'):
            del sys.modules[name]
    # Upstream __version__ uses importlib.metadata to read the pinned dist-info.
    sys.path.insert(0,str(vendor))
    finder = VerifiedSourceFinder()
    sys.meta_path.insert(0,finder)
    try:
        import toon_format
    finally:
        sys.meta_path.remove(finder)
    require(toon_format.__version__=='1.2.0' and toon_format.__toon_spec__=='4.4','Unexpected TOON implementation')
    if stamp is not None:
        _DECODER_CACHE[stamp] = toon_format
    return toon_format


def load(path, adaptations=ADAPTATIONS):
    path = Path(path)
    require(path.is_file() and path.stat().st_size<=1024*1024,'Missing/oversized TOON source')
    raw = path.read_text(encoding='utf-8')
    # strict=True enforces official lengths, indentation, escapes and key rules.
    model = decoder(adaptations).loads(raw,strict=True)
    require(isinstance(model,dict),'Model TOON must contain an object')
    return model


def expand_package(model, adaptations):
    """Resolve explicit, hash-pinned reusable component data, never code."""
    assembly=model.get('package')
    if not isinstance(assembly,dict) or assembly.get('kind')!='BoilerPackageAssembly': return model
    require(set(assembly)=={'kind','metadata','components'} and isinstance(assembly['metadata'],dict)
        and 'components' not in assembly['metadata'] and isinstance(assembly['components'],list),'Invalid package assembly')
    # JSON cloning deliberately accepts only the JSON/TOON data model.
    package=json_document(json.dumps(assembly['metadata'],ensure_ascii=False))
    package['components']=[]
    for row in assembly['components']:
        require(isinstance(row,dict) and set(row)=={'id','definition','key','sha256'},'Invalid component definition reference')
        path=local(adaptations,row['definition'])
        require(isinstance(row['sha256'],str) and re.fullmatch('[0-9a-f]{64}',row['sha256'])
            and path.is_file() and sha(path)==row['sha256'],'Component definition lock differs')
        definitions=load(path,adaptations)
        require(set(definitions)=={'schema_version','kind','definitions'} and definitions['schema_version']==1
            and definitions['kind']=='BoilerComponentDefinitions' and isinstance(definitions['definitions'],dict),
            'Invalid reusable component definitions')
        require(row['key'] in definitions['definitions'],'Missing reusable component definition')
        component=json_document(json.dumps(definitions['definitions'][row['key']],ensure_ascii=False))
        require(isinstance(component,dict) and 'id' not in component,'Reusable component identity belongs to the model')
        component['id']=row['id']; package['components'].append(component)
    model=dict(model,package=package)
    return model


def definition_sources(adaptations=ADAPTATIONS):
    names=set()
    paths = device_sources(adaptations) or [path for path in (Path(adaptations)/'brands').glob('*/*/*.toon')
                                            if path.name == path.parent.name+'.toon']
    for path in paths:
        model=load(path,adaptations); package=model.get('package',{})
        if package.get('kind')=='BoilerPackageAssembly':
            for row in package.get('components',[]): names.add(relative(row['definition']))
    return names


def expand_generic_package(model, adaptations):
    """Derive package inventory and file digests from selected catalog sources."""
    build=model.get('build',{})
    if build.get('adapter')!='toon-package-v1': return model
    require(model.get('source_inventory')=='model-source-files.json', 'Generic package requires canonical source inventory')
    index=json_document(local(adaptations,model['source_inventory']).read_bytes())
    require(index.get('kind')=='CanonicalAdaptationSourceFiles' and index.get('schema_version')==1
        and isinstance(index.get('files'),list),'Invalid canonical source inventory')
    inventory={}
    for item in index['files']:
        require(isinstance(item,dict) and {'path','size','sha256'}<=set(item),'Invalid source inventory member')
        name=relative(item['path'])
        require(name not in inventory and type(item['size']) is int and item['size']>=0
            and isinstance(item['sha256'],str) and re.fullmatch('[0-9a-f]{64}',item['sha256']),
            'Invalid or duplicate source inventory member')
        inventory[name]=item
    mappings=build.get('sources')
    require(isinstance(mappings,list) and mappings,'Generic package source mappings required')
    mappings=list(mappings)
    def include(name):
        name=relative(name)
        rows=[row for row in mappings if row.get('source')==name]
        require(not rows or len(rows)==1 and rows[0].get('path')==name,'Conflicting automatic source mapping')
        if not rows: mappings.append(dict(source=name,path=name))
    refs=model.get('resource_model',{}).get('common_references',{})
    for ref in refs.get('resources',[]):
        name=relative(ref['source']); include(name)
        require(name in inventory,'Common source is absent from inventory')
        record=load(local(adaptations,name),adaptations)
        require(record.get('kind')=='BoilerCommonDeviceSource' and record.get('source_only') is True
            and record.get('id')==ref['id'],'Invalid source-only common reference')
        base=Path(name).parent
        for item in record.get('files',[]):
            if item.get('availability')!='checked-in': continue
            member=(base/relative(item['path'])).as_posix()
            if any(row.get('path')==member for row in mappings):
                require(member in inventory and all(item[k]==inventory[member][k] for k in ('size','sha256')),
                    'Common source file differs from inventory: '+member)
        for license in record.get('licenses',[]): include((base/relative(license)).as_posix())
    for policy in refs.get('boot_policies',[]): include(policy['source'])
    for binding in build.get('resource_bindings',[]): include(binding['definition'])
    build=dict(build,sources=mappings)
    files={}
    for row in mappings:
        require(isinstance(row,dict) and set(row)=={'source','path'},'Invalid generic package source mapping')
        name=relative(row['source']); path=relative(row['path'])
        require(name.casefold() not in {n.casefold() for n in files} and path in inventory,
            'Duplicate package source or uninventoried catalog source')
        entry=inventory[path]
        files[name]=dict(path=name,size=entry['size'],sha256=entry['sha256'])
    package=json_document(json.dumps(model.get('package'),ensure_ascii=False))
    require(isinstance(package,dict) and package.get('kind')=='DevicePackage' and 'files' not in package,
        'Generic package must declare a DevicePackage without a generated inventory')
    require('source' not in package,'Generic package provenance is generated by the builder')
    package['source']=dict(kind='local',repository='contributor-catalog')
    require('trust' not in package,'Generic package trust is generated by the builder')
    package['trust']=dict(status='unsigned-development',official_release=False)
    for component in package.get('components',[]):
        for entry in component.get('files',[]):
            require(isinstance(entry,dict) and 'size' not in entry and 'sha256' not in entry,
                'Generic component file digest is derived from source inventory')
            source=entry.get('source'); require(source in files,'Component source lacks mapping')
            entry.update(size=files[source]['size'],sha256=files[source]['sha256'])
        require(all(path in files for path in component.get('hooks',{}).values()),'Hook source lacks mapping')
    package['files']=[files[name] for name in sorted(files)]
    return dict(model,package=package,build=build)


def runtime_metadata(model, manifest):
    value=model['runtime']
    require(isinstance(value,dict) and set(value)=={'id','name','hardware_matching'}
        and value['id']=='device:'+model['id'].split(':',1)[1],'Invalid model runtime identity')
    def text(value,maximum=512):
        return isinstance(value,str) and 0<len(value)<=maximum and value.strip() and not any(ord(c)<32 or 127<=ord(c)<=159 for c in value)
    require(isinstance(value['name'],dict) and set(value['name'])=={'en','zh'}
        and all(text(v) for v in value['name'].values()),'Invalid bilingual runtime model name')
    hardware=value['hardware_matching']
    require(isinstance(hardware,dict) and set(hardware)=={'mode','pairs'} and hardware['mode']=='advisory-exact-dmi-v1'
        and isinstance(hardware['pairs'],list) and 1<=len(hardware['pairs'])<=32,'Invalid advisory runtime hardware metadata')
    seen=set()
    for pair in hardware['pairs']:
        require(isinstance(pair,dict) and set(pair)=={'manufacturer','model'} and all(text(v,256) for v in pair.values()),'Invalid runtime DMI pair')
        key=(pair['manufacturer'],pair['model'])
        require(key not in seen,'Duplicate runtime DMI pair'); seen.add(key)
    return dict(value,guide_id=model['id'],manifest=manifest)


def validate_model(model, path):
    required = {'schema_version','kind','id','name','installable','guide','source_inventory','source_revision','components','package','build','runtime'}
    v2 = 'canonical_id' in model
    if v2:
        required |= {'canonical_id','legacy_aliases','device_record','device_record_path','resource_model'}
    allowed = {'resource_model', 'catalog_components'} if v2 else {'resource_model'}
    require(required <= set(model) <= required | allowed, 'Unknown or missing model fields: '+str(path))
    from protocol.adaptation_catalog import IDENTITY
    references = model.get('catalog_components', [])
    require(isinstance(references, list) and all(isinstance(value, str) and IDENTITY.fullmatch(value) for value in references)
        and len(set(references)) == len(references), 'Invalid model catalog component references')
    if 'resource_model' in model:
        resource=model['resource_model']
        if v2:
            runtime=model['runtime']
            require(isinstance(runtime,dict) and isinstance(runtime.get('name'),dict), 'Invalid runtime projection')
            require('name' not in resource and 'hardware_matching' not in resource, 'Duplicate resource runtime metadata')
            resource=dict(resource,name=runtime['name'].get('en'),hardware_matching=runtime.get('hardware_matching'))
        resource=validate_resource_model_source(resource,path,allow_empty=model.get('build',{}).get('adapter')=='toon-package-v1')
        require(resource['id']==model.get('id','').replace('guide:','device:',1),'Resource/guide identity differs')
    require(type(model['schema_version']) is int and model['schema_version']==1 and model['kind']=='ModelInstallGuide'
        and model['installable'] is False,'Source guide must remain non-installable')
    require(isinstance(model['id'],str) and re.fullmatch('guide:[a-z0-9][a-z0-9-]*',model['id']),'Invalid model ID')
    parts = path.parts
    if len(parts) == 3 and parts[0] == 'devices' and path.suffix == '.toon':
        require(v2, 'Device model source must declare a branded identity')
        parts = ('brands', parts[1], path.stem, path.name)
    require(len(parts)==4 and parts[0]=='brands' and parts[3]==parts[2]+'.toon','Expected devices/vendor/model.toon or a historical model path')
    require(all(re.fullmatch('[a-z][a-z0-9-]*',part) for part in parts[1:3]),'Invalid vendor/model directory')
    if v2:
        canonical='device:'+parts[1]+'-'+parts[2]
        aliases=model['legacy_aliases']
        require(model['canonical_id']==canonical and isinstance(aliases,dict) and set(aliases)=={'guide','package'},'Invalid canonical identity')
        legacy={('onexplayer','oxp3'):('guide:oxp3','device:oxp3'),('onexplayer','x2-mini'):('guide:x2-mini','device:x2-mini')}.get((parts[1],parts[2]))
        require(aliases==({'guide':[legacy[0]],'package':[legacy[1]]} if legacy else {'guide':[],'package':[]}),'Invalid legacy aliases')
        expected_guide=legacy[0] if legacy else 'guide:'+parts[1]+'-'+parts[2]
        require(model['runtime']['id']==(legacy[1] if legacy else canonical),'Runtime identity differs')
    else: expected_guide='guide:'+parts[2]
    require(model['id']==expected_guide and model['guide']=='/'.join(parts[:3])+'/model.md','Model identity/path mismatch')
    runtime_metadata(model,Path(model['guide']).with_name('manifest.json').as_posix())
    relative(model['source_inventory']); relative(model['guide'])
    source=model['source_revision']
    require(isinstance(source,dict) and source.get('kind')=='github' and isinstance(source.get('repository'),str)
        and re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',source['repository'])
        and re.fullmatch('[0-9a-f]{40}',source.get('commit','')),'Exact public source provenance required')
    require(isinstance(model['components'],list) and model['components'],'Component list required')
    components={}
    fields={'id','name','recommendation','default','dependencies','sources','status','notes'}
    valid_choice = catalog_module('model-identity').valid_component_choice
    for row in model['components']:
        require(isinstance(row,dict) and (set(row)==fields or v2 and set(row)==fields|{'catalog_id'}
            and row['catalog_id'] in references), 'Invalid component fields')
        require(isinstance(row['id'],str) and re.fullmatch('[a-z][a-z0-9-]*',row['id']) and row['id'] not in components,'Duplicate/invalid component ID')
        require(valid_choice(model['id'], row), 'Guide recommendation cannot enable installation defaults')
        require(all(isinstance(row[k],str) and row[k] for k in ('name','status','notes')),'Missing component description/status')
        for key in ('dependencies','sources'):
            require(isinstance(row[key],list) and all(isinstance(v,str) for v in row[key]) and len(set(row[key]))==len(row[key]),'Invalid component '+key)
        for name in row['sources']: relative(name)
        require(row['recommendation']!='pending' or not row['sources'],'Missing implementation cannot claim sources')
        components[row['id']]=row
    catalog_ids = [row['catalog_id'] for row in components.values() if 'catalog_id' in row]
    require(len(catalog_ids) == len(set(catalog_ids)), 'Duplicate model catalog component mapping')
    for row in components.values():
        for name in row['dependencies']:
            require(name in components and components[name]['recommendation']!='excluded','Missing/excluded component dependency')
    visiting,done=set(),set()
    def visit(name):
        require(name not in visiting,'Cyclic component dependencies')
        if name in done: return
        visiting.add(name)
        for dep in components[name]['dependencies']: visit(dep)
        visiting.remove(name); done.add(name)
    for name in components: visit(name)
    build=model['build']
    require(isinstance(build,dict) and build.get('adapter') in ADAPTERS,'Invalid build adapter')
    expected_fields={'adapter','complete','missing','materials','inputs'}
    if isinstance(build,dict) and build.get('adapter')=='oxp3-current-v1': expected_fields.add('plugin_pins')
    if isinstance(build,dict) and build.get('adapter')=='toon-package-v1': expected_fields.add('sources')
    require(isinstance(build,dict) and (set(build)==expected_fields or
        (build.get('adapter')=='toon-package-v1' and set(build)==expected_fields|{'resource_bindings'})),'Invalid build fields')
    require(build['adapter'] in ADAPTERS and type(build['complete']) is bool and isinstance(build['missing'],list)
        and all(isinstance(v,str) and v for v in build['missing']),'Invalid build adapter/completeness')
    require(not build['complete'] or not build['missing'],'Complete model cannot declare missing implementation')
    if build['adapter']=='oxp3-current-v1':
        pins=build['plugin_pins']
        require(isinstance(pins,dict) and set(pins)=={'lock_sha256','sha256','source_commit','size'}
            and all(isinstance(pins[k],str) and re.fullmatch('[0-9a-f]{64}',pins[k]) for k in ('lock_sha256','sha256'))
            and isinstance(pins['source_commit'],str) and re.fullmatch('[0-9a-f]{40}',pins['source_commit'])
            and type(pins['size']) is int and pins['size']>0,'Invalid independent plugin pins')
    if build['adapter'] in ('x2-current-v1','x2-complete-v1'):
        require(parts[1:3]==('onexplayer','x2-mini'),'X2 adapter requires the ONEXPLAYER X2 Mini model')
    if parts[1:3]==('onexplayer','x2-mini'):
        require(build['adapter'] in ('shared-v1','x2-current-v1','x2-complete-v1'),'Invalid X2 build adapter')
        if build['adapter'] != 'x2-complete-v1':
            require(build['complete'] is False and build['missing'],'Partial X2 package must declare missing features')
        else:
            require(build['complete'] is True and not build['missing'],'Complete X2 adapter must declare its full scope')
    require(isinstance(build['materials'],list) and (build['materials'] or build['adapter']=='toon-package-v1'),'Locked source material required')
    locks=set()
    for row in build['materials']:
        require(isinstance(row,dict) and set(row)=={'scope','lock','sha256'},'Invalid material record')
        require(row['scope'] in ('common','brand','model','external'),'Invalid material scope')
        relative(row['lock']); require(re.fullmatch('[0-9a-f]{64}',row['sha256']),'Invalid material digest')
        require(row['lock'] not in locks,'Duplicate material lock'); locks.add(row['lock'])
    expected=ADAPTERS[build['adapter']][1]
    require(isinstance(build['inputs'],list) and len(build['inputs'])==len(expected),'Adapter input inventory mismatch')
    names=set()
    for row in build['inputs']:
        require(isinstance(row,dict) and set(row)=={'name','kind','path','lock','sha256','note'},'Invalid artifact input fields')
        require(row['name'] in expected and row['name'] not in names,'Unknown/duplicate adapter input')
        names.add(row['name']); relative(row['path']); relative(row['lock'])
        require(row['kind'] in ('package','file','locked-directory') and re.fullmatch('[0-9a-f]{64}',row['sha256'])
            and isinstance(row['note'],str) and row['note'],'Unpinned artifact input')
    if build['adapter']=='oxp3-current-v1':
        by_name={row['name']:row for row in build['inputs']}
        require(by_name['base']['kind']=='package' and by_name['base']['sha256']==OXP_BASE_ANCHOR,
            'Current OXP3 pipeline must start from the reviewed .2 shared base, never a prebuilt .3 or .4')
        require(all(by_name[name]['sha256']==build['plugin_pins']['lock_sha256'] for name in ('plugin_zip','plugin_lock')),
            'Plugin input lock and independent TOON pin differ')
        require(all(by_name[name]['kind']=='file' and by_name[name]['lock']==HISTORICAL_INPUT_LOCK
            and by_name[name]['sha256']==HISTORICAL_INPUT_LOCK_SHA256
            for name in ('historical_plugin_zip','optiscaler_094','optiscaler_079','optiscaler_nightly')),
            'Historical public artifact inputs must use the reviewed public lock')
    if build['adapter']=='x2-complete-v1':
        by_name={row['name']:row for row in build['inputs']}
        require(parts[1:3]==('onexplayer','x2-mini') and by_name['base']['kind']=='package'
            and by_name['base']['sha256']==OXP_FULL_ANCHOR,
            'Complete X2 build requires the reviewed full OXP3 base')
        require(all(by_name[name]['kind']=='locked-directory'
            and by_name[name]['lock']==by_name[name]['path']+'/overlay-lock.json'
            for name in ('bridge_overlay','hdr_overlay')),
            'Complete X2 build requires explicit locked overlays')
    package=model['package']
    require(isinstance(package,dict),'Executable package definition or inherited component references required')
    identity=model['runtime']['id'] if v2 else 'device:'+parts[2]
    if package.get('kind')=='DevicePackage':
        require(package.get('id')==identity and package.get('schema_version')==1 and isinstance(package.get('components'),list)
            and package['components'],'Invalid executable package definition')
        ids=set(); package_targets=set()
        for component in package['components']:
            require(isinstance(component,dict) and component.get('kind')=='ComponentManifest'
                and isinstance(component.get('id'),str) and (build['adapter']=='toon-package-v1' or component['id'].startswith(parts[2]+':'))
                and re.fullmatch('[a-z0-9-]+:[a-z0-9-]+',component['id']) and component['id'] not in ids,
                'Duplicate/invalid executable component')
            ids.add(component['id'])
            if build['adapter']!='toon-package-v1':
                require(not component.get('hooks') and component.get('default') is False,'TOON package uses static opt-in components')
            if component.get('dynamic_handler') or (parts[1:3]==('onexplayer','x2-mini') and component['id']=='x2-mini:keyboard'):
                sys.path.insert(0,str(ROOT))
                from maintenance.keyboard_contract import check
                check(component)
            else:
                require(isinstance(component.get('files'),list) and (component['files'] or (build['adapter']=='toon-package-v1' and (component.get('hooks') or component.get('ssd_boot_policy')))),'Executable file records required')
            targets=set()
            for row in component['files']:
                require(isinstance(row,dict) and {'source','target','size','sha256'}<=set(row),'Invalid executable file record')
                relative(row['source']); guest_target(row['target'])
                require(row['target'].casefold() not in targets and type(row['size']) is int and row['size']>=0
                    and isinstance(row['sha256'],str) and re.fullmatch('[0-9a-f]{64}',row['sha256'])
                    and type(row.get('mode',420)) is int and 0<=row.get('mode',420)<=0o777,'Invalid executable target/hash/mode')
                require(row['target'].casefold() not in package_targets,'Duplicate executable target across components')
                targets.add(row['target'].casefold())
                package_targets.add(row['target'].casefold())
        require(not build['complete'] or package.get('delivery_scope')!='partial-shared-adaptations','Partial package cannot be a complete model')
    else:
        require(set(package)=={'kind','base_input','inherited_components','inherited_legacy_capabilities','definitions'}
            and package['kind']=='BoilerInheritedPackageDefinition' and package['base_input'] in names,'Invalid inherited package definition')
        for key in ('inherited_components','inherited_legacy_capabilities'):
            require(isinstance(package[key],list) and all(isinstance(v,str) and re.fullmatch('[a-z0-9-]+:[a-z0-9-]+',v) for v in package[key])
                and len(set(package[key]))==len(package[key]),'Invalid inherited component references')
        for row in package['definitions']:
            require(isinstance(row,dict) and set(row)=={'id','source','lock','sha256'},'Invalid reusable component definition reference')
            relative(row['source']); relative(row['lock'])
            require(re.fullmatch('[a-z0-9-]+:[a-z0-9-]+',row['id']) and re.fullmatch('[0-9a-f]{64}',row['sha256']),
                'Invalid reusable component definition identity/lock')
        if build['adapter']=='x2-complete-v1':
            require(package['base_input']=='base' and not package['definitions'],
                'Complete X2 build inherits the full base package')
            require(all(name.startswith('oxp3:') and name.split(':',1)[1] in components
                for name in package['inherited_legacy_capabilities']),
                'Every inherited OXP3 capability must be listed in the X2 model guide')
    return model


def validate_resource_model_source(value, path, allow_empty=False):
    required={'schema_version','kind','id','name','hardware_matching','parameters','resources'}
    require(isinstance(value,dict) and required <= set(value) and not set(value)-required-{'hdr','common_references'}, 'Invalid model resource source fields: '+str(path))
    require(type(value['schema_version']) is int and value['schema_version']==1 and value['kind']=='BoilerModelResourceSource', 'Invalid model resource source schema: '+str(path))
    require(isinstance(value['id'],str) and re.fullmatch(r'device:[a-z][a-z0-9-]*',value['id']) and isinstance(value['name'],str) and value['name'].strip() and isinstance(value['parameters'],dict), 'Invalid resource model identity')
    matching=value['hardware_matching'];require(isinstance(matching,dict) and set(matching)=={'mode','pairs'} and matching['mode']=='advisory-exact-dmi-v1' and isinstance(matching['pairs'],list) and len(matching['pairs'])<=32 and all(isinstance(x,dict) and set(x)=={'manufacturer','model'} and all(isinstance(x[k],str) and x[k].strip() for k in ('manufacturer','model')) for x in matching['pairs']), 'Invalid advisory model names')
    from protocol.component_versions import validate_model_requests
    try:
        if not (allow_empty and value['resources']==[]): validate_model_requests(value['resources'])
    except ValueError as error:
        raise CatalogError(str(error)) from error
    if 'hdr' in value:
        hdr=value['hdr'];require(isinstance(hdr,dict) and set(hdr)=={'profile','full_frame','peak'} and isinstance(hdr['profile'],str) and type(hdr['full_frame']) is int and type(hdr['peak']) is int, 'Invalid resource HDR settings')
    return value


def models(adaptations=ADAPTATIONS):
    adaptations=Path(adaptations); result=[]; seen=set(); resource_seen=set()
    root=adaptations/'brands'
    current=device_sources(adaptations)
    if current:
        for path in current:
            name=path.relative_to(adaptations)
            local(adaptations,name.as_posix())
            model=validate_model(expand_generic_package(expand_package(load(path,adaptations),adaptations),adaptations),name)
            reference=model['resource_model'].get('common_references')
            reference_path=Path(model['guide']).with_name('common-device-sources.toon').as_posix()
            if reference is not None:
                require(load(local(adaptations,reference_path),adaptations)==reference,
                        'Generated common references differ from model TOON')
            ids={model['id'],model['canonical_id'],*model['legacy_aliases']['package']}
            require(not ids.intersection(seen),'Conflicting canonical or package identity')
            seen.update(ids)
            result.append((name.as_posix(),model))
        require(not any(p.name == p.parent.name+'.toon' for p in root.glob('*/*/*.toon')),
                'Both current and historical model sources are present')
        index=load(local(adaptations,'models.toon'),adaptations)
        expected=[dict(id=model['canonical_id'],source=name) for name,model in result]
        require(index==dict(schema_version=2,kind='BoilerModelSourceIndex',generated=True,models=expected),
                'Model TOON index differs from device sources')
        return result
    # A differently nested/renamed model TOON must fail visibly, rather than silently
    # disappearing from the generated catalog.
    for path in sorted(root.rglob('*.toon')):
        relative_name=path.relative_to(adaptations)
        if (len(relative_name.parts)==4 and relative_name.parts[2:] == ('common','components.toon')):
            continue
        local(adaptations,relative_name.as_posix())
        if len(relative_name.parts)==4 and relative_name.name=='common-device-sources.toon':
            guide_name=relative_name.with_name(relative_name.parts[2]+'.toon')
            guide=load(adaptations/guide_name,adaptations)
            require(load(path,adaptations)==guide.get('resource_model',{}).get('common_references'),
                'Generated common references differ from model TOON')
            continue
        model=validate_model(expand_generic_package(expand_package(load(path,adaptations),adaptations),adaptations),relative_name)
        if (adaptations/'model-source-files.json').is_file():
            require('resource_model' in model,'Canonical model lacks resource declarations')
        require(model['id'] not in seen,'Duplicate model identity'); seen.add(model['id'])
        if 'canonical_id' in model:
            identities={model['canonical_id'],*model['legacy_aliases']['package']}
            require(not identities.intersection(resource_seen),'Conflicting canonical or package identity')
            resource_seen.update(identities)
        result.append((relative_name.as_posix(),model))
    require(result,'No model TOON sources found')
    return result


def check_sources(root, model, adaptations=None):
    """Source guide validation never requires binary installation artifacts."""
    root=Path(root); adaptations=Path(adaptations) if adaptations is not None else root/'adaptations'; sources=set(); locks={}
    if model['build']['adapter']=='toon-package-v1':
        # The guide identifies the authors' upstream revision. Release provenance
        # is bound separately by verified_git_source to the reviewed catalog commit.
        declared={row['path'] for row in model['build']['sources']}
        inventory={row['path']:row for row in model['package']['files']}
        for row in model['build']['sources']:
            expected=inventory[row['source']]; actual=local(adaptations,row['path'])
            require(actual.is_file() and actual.stat().st_size==expected['size'] and sha(actual)==expected['sha256'],
                'Package source differs from canonical inventory: '+row['path'])
        requested={row['id'] for row in model['resource_model']['resources']}
        provided=model['package'].get('resources',[])
        require(isinstance(provided,list) and all(isinstance(row,dict) and set(row)=={'id','path'} for row in provided),
            'Invalid package resource declarations')
        bindings=model['build'].get('resource_bindings',[])
        require(isinstance(bindings,list) and all(isinstance(row,dict) and set(row)=={'id','definition','key','component'} for row in bindings),
            'Invalid resource bindings')
        ids=[row['id'] for row in bindings]+[row['id'] for row in provided]
        require(len(ids)==len(set(ids)) and set(ids)==requested,
            'Requested model resources are not all provided by the package')
        refs=model['resource_model'].get('common_references',{})
        common=refs.get('resources',[])
        require(isinstance(common,list) and all(isinstance(row,dict) and set(row)=={'id','source'} for row in common),
            'Invalid common resource references')
        require(len({row['id'] for row in common})==len(common),'Duplicate common resource reference')
        mapping={row['source']:row['path'] for row in model['build']['sources']}
        for binding in bindings:
            definition=load(local(adaptations,binding['definition']),adaptations)
            require(definition.get('kind')=='BoilerComponentDefinitions' and definition.get('schema_version')==1
                and binding['key'] in definition.get('definitions',{}),'Invalid locked reusable component definition')
            expected=dict(definition['definitions'][binding['key']],id=binding['component'])
            component=next((c for c in model['package']['components'] if c['id']==binding['component']),None)
            require(component==expected,'Resource component differs from complete locked definition')
            require(component.get('resource_id')==binding['id'], 'Reusable definition resource identity differs')
            require(component.get('files') or component.get('hooks'),'Reusable resource requires a deployable lifecycle')
            licenses=component.get('license_files')
            require(isinstance(licenses,list) and licenses and all(name in mapping for name in licenses),
                'Reusable resource license files must be mapped')
        policies=refs.get('boot_policies',[])
        require(isinstance(policies,list),'Invalid common boot policies')
        for policy in policies:
            require(policy==dict(id='ssd:gm7-boot-repair',version=1,source='common/ssd/acer/gm7/components.toon',
                component_ref='ssd-gm7-boot-repair'),'Unsupported common boot policy')
            definition=load(local(adaptations,policy['source']),adaptations)
            expected=definition['definitions'][policy['component_ref']]
            providers=[c for c in model['package']['components'] if c.get('ssd_boot_policy')=={'id':policy['id'],'version':1}]
            require(len(providers)==1 and {k:v for k,v in providers[0].items() if k!='id'}==expected,
                'GM7 policy requires its exact fixed provider definition')
        for provided_resource in provided:
            require(provided_resource['id']=='resource:intel-be201-firmware',
                'Package resource requires a supported fixed provider')
            require(dict(id='resource:intel-be201-firmware',source='common/network/intel/be201/source.toon') in common,
                'BE201 requires its canonical common source reference')
            source_name='common/network/intel/be201/source.toon'
            require(source_name in declared, 'Common resource source is not included in the package')
            source=load(local(adaptations,source_name),adaptations)
            require(source.get('id')=='resource:intel-be201-firmware' and source.get('source_only') is True,
                'Invalid BE201 common source')
            path=provided_resource['path']
            require(path in mapping, 'Resource record lacks source mapping')
            resource=load(local(adaptations,mapping[path]),adaptations)
            expected=sorted(row['sha256'] for row in source.get('files',[]) if row.get('path','').startswith('inputs/'))
            actual=sorted(row['sha256'] for row in resource.get('payload',{}).get('files',[]))
            require(len(expected)==9 and expected==actual,'Firmware resource differs from canonical source inputs')
        from protocol.manifest import validate_manifest
        validate_manifest(model['package'],'DevicePackage')
        for component in model['components']:
            require(set(component['sources']) <= declared,'Unmapped component source')
        for row in model['build']['materials']:
            path=(local(adaptations,row['lock'].removeprefix('adaptations/'))
                if row['lock'].startswith('adaptations/') else local(root,row['lock']))
            require(path.is_file() and sha(path)==row['sha256'],'Missing/changed source lock: '+row['lock'])
        return True
    # Current canonical snapshots preserve historical lock bytes and record
    # approved source relocations (BMI260 and FTE3600 sensor model paths).
    relocation={}
    canonical_inventory={}
    index_path=adaptations/'model-source-files.json'
    if index_path.is_file():
        index=json_document(index_path.read_bytes())
        require(index.get('kind')=='CanonicalAdaptationSourceFiles' and index.get('schema_version')==1,'Invalid canonical source inventory')
        for item in index['files']:
            original=local(adaptations,item['path'])
            require(original.is_file() and original.stat().st_size==item['size'] and sha(original)==item['sha256'],
                'Canonical source differs from inventory: '+item['path'])
            sources.add(item['path'])
            canonical_inventory[item['path']]=item['sha256']
        migration=json_document(local(adaptations,'records/migrations/bmi260-source-relocation-20261103.json').read_bytes())
        require(migration.get('kind')=='BoilerSourceRelocation' and migration.get('schema_version')==1,'Invalid BMI source relocation')
        for item in migration['files']:
            old=item['old_path'];new=item['new_path']
            require(old.startswith('brands/onexplayer/common/scripts/gyro/') and new=='common/sensors/bosch/bmi260/gyro/sources/'+old.rsplit('/',1)[1]
                and old not in relocation and not local(adaptations,old).exists(),'Invalid BMI source relocation member')
            target=local(adaptations,new)
            require(target.is_file() and target.stat().st_size==item['size'] and sha(target)==item['sha256'],'BMI relocation bytes differ')
            relocation[old]=new
    for row in model['build']['materials']:
        path=(local(adaptations,row['lock'].removeprefix('adaptations/'))
              if row['lock'].startswith('adaptations/') else local(root,row['lock']))
        expected_sha=row['sha256']
        if (row['lock']=='adaptations/fingerprint-source-lock.json'
                and expected_sha==FINGERPRINT_PRE_RELOCATION_LOCK_SHA256
                and canonical_inventory.get('fingerprint-source-lock.json')==FINGERPRINT_CANONICAL_LOCK_SHA256
                and 'records/migrations/fingerprint-sensor-model-paths-20261121.md' in canonical_inventory):
            expected_sha=FINGERPRINT_CANONICAL_LOCK_SHA256
        require(path.is_file() and sha(path)==expected_sha,'Missing/changed source lock: '+row['lock'])
        lock=json_document(path.read_bytes()); locks[row['lock']]=lock
        # Reviewed inventories use paths relative to adaptations. No recursive
        # scan imports sibling sources or changes the fixed public CPU baseline.
        for item in lock.get('files',[]):
            if isinstance(item,dict) and {'path','size','sha256'}<=set(item):
                original=local(adaptations,relocation.get(item['path'],item['path']))
                require(type(item['size']) is int and original.is_file() and original.stat().st_size==item['size']
                    and sha(original)==item['sha256'],'Source differs from reviewed inventory: '+item['path'])
                sources.add(item['path'])
        if lock.get('kind')=='X2SharedSourceLock':
            require(isinstance(lock.get('inputs'),list) and lock['inputs'],'X2 byte source inventory required')
            for item in lock['inputs']:
                require(isinstance(item,dict) and {'location','source','output','size','sha256'}<=set(item)
                    and item['location'] in ('project','bridge'),'Invalid X2 source lock input')
                base=root if item['location']=='project' else path.parent
                original=local(base,item['source']); relative(item['output'])
                require(type(item['size']) is int and original.is_file() and original.stat().st_size==item['size']
                    and sha(original)==item['sha256'],'X2 source differs from byte inventory: '+item['source'])
                if original.is_relative_to(adaptations): sources.add(original.relative_to(adaptations).as_posix())
        if lock.get('kind')=='KeyboardRuntimeSourceInventory':
            for item in lock.get('runtime_sources',[]):
                original=local(root,item['source'])
                require(original.is_file() and original.stat().st_size==item['size'] and sha(original)==item['sha256'],
                    'Keyboard host runtime differs from reviewed inventory: '+item['source'])
    baseline=locks.get('adaptations/source-lock.json')
    require(baseline is not None and baseline.get('source')==model['source_revision'],'Guide/source provenance mismatch')
    for component in model['components']:
        for source in component['sources']:
            require(source in sources,'Uninventoried component source: '+source)
    if model['package']['kind']=='BoilerInheritedPackageDefinition':
        for definition in model['package']['definitions']:
            require(definition['lock'] in locks,'Unreviewed reusable component definition lock')
            source=definition['source']
            require(source.startswith('adaptations/') and source.removeprefix('adaptations/') in sources,
                'Reusable component definition is outside reviewed source inventory')
            lock_path=local(adaptations,definition['lock'].removeprefix('adaptations/'))
            require(sha(lock_path)==definition['sha256'],'Reusable definition lock differs')
            record=json_document(local(adaptations,source.removeprefix('adaptations/')).read_bytes())
            require(record.get('id')==definition['id'],'Reusable component definition identity differs')
    return True


def views(adaptations=ADAPTATIONS):
    return catalog_module('model-identity').views(adaptations)


def generate(adaptations=ADAPTATIONS,check=False):
    outputs=views(adaptations)
    for name,raw in outputs.items():
        path=local(adaptations,name)
        if check: require(path.is_file() and path.read_bytes()==raw,'Generated view is stale: '+name)
        else:
            path.parent.mkdir(parents=True,exist_ok=True); path.write_bytes(raw)
    return dict(models=len(models(adaptations)),generated=len(outputs),checked=check)


def artifact_path(value):
    """Explicit CLI artifacts may live elsewhere; their anchors stay mandatory."""
    path=Path(value).absolute()
    require(not any(p.is_symlink() or getattr(p,'is_junction',lambda:False)() for p in (path,*path.parents)),
        'Linked explicit artifact input')
    return path


def check_directory_input(row, path, lock, root):
    """Fail before the expensive first stage when fixed native inputs are absent."""
    pin=json_document(lock.read_bytes())
    if row['name']=='decky':
        manifest=artifact_path(path/'manifest.json')
        require(manifest.is_file(),'Prepared Decky manifest missing; run scripts/prepare-decky.py with the explicit raw input first')
        metadata=json_document(manifest.read_bytes())
        require(metadata.get('id')=='core:decky' and metadata.get('available') is True and metadata.get('version')==pin['version'],
            'Prepared Decky identity/version differs from reviewed lock')
        expected={'decky/PluginLoader':pin['file']}
        expected.update({'sources/'+entry['source']:entry for entry in pin['notices']})
        license=local(root,'components/licenses/decky/LICENSE')
        expected['sources/LICENSE']=dict(size=license.stat().st_size,sha256=sha(license))
        records=metadata.get('files',[])+metadata.get('notices',[])
        require(len(records)==len(expected) and {entry['source'] for entry in records}==set(expected),'Prepared Decky inventory differs')
        for entry in records:
            data=local(path,entry['source']); original=expected[entry['source']]
            require(entry['size']==original['size'] and entry['sha256']==original['sha256'] and data.is_file()
                and data.stat().st_size==original['size'] and sha(data)==original['sha256'],'Prepared Decky bytes differ: '+entry['source'])
    elif row['name']=='xevma':
        module=pin['module']; name=relative(module['file']); data=artifact_path(path/name)
        require(data.is_file() and data.stat().st_size==module['size'] and sha(data)==module['sha256'],
            'Exact xevma module is missing or differs from reviewed lock')


def preflight(root, model, complete=True, input_paths=None, adaptations=None):
    errors=[]; build=model['build']; resolved={}
    input_paths=input_paths or {}
    known={row['name'] for row in build['inputs']}
    require(set(input_paths)<=known,'Unknown explicit input mapping')
    overrides={name:artifact_path(value if Path(value).is_absolute() else Path(root)/value) for name,value in input_paths.items()}
    aliases={row['path']:overrides[row['name']] for row in build['inputs'] if row['name'] in overrides}
    if build['adapter'] in ('oxp3-current-v1','x2-complete-v1'):
        errors+=['Explicit --input mapping required: '+name for name in sorted(known-set(overrides))]
    if complete and not build['complete']: errors+=['Missing implementation: '+v for v in build['missing']]
    scripts=[] if build['adapter']=='toon-package-v1' else [adapter(model)[0]]
    if build['adapter']=='oxp3-current-v1': scripts += ['adaptations/scripts/build-upstream-repairs.py','adaptations/scripts/build-shared-base.py']
    for name in scripts:
        if not local(root,name).is_file(): errors.append('Missing reviewed fixed build entry: '+name)
    try: check_sources(root,model,adaptations)
    except (OSError,ValueError) as exc: errors.append(str(exc))
    for row in build['inputs']:
        try:
            path=overrides.get(row['name']) or local(root,row['path'])
            if row['kind']=='package' and row['lock']==row['path']+'/manifest.json':
                lock=artifact_path(path/'manifest.json')
            elif (build['adapter']=='x2-complete-v1' and row['kind']=='locked-directory'
                  and row['lock']==row['path']+'/overlay-lock.json'):
                lock=artifact_path(path/'overlay-lock.json')
            else:
                lock=aliases.get(row['lock']) or local(root,row['lock'])
            require(lock.is_file() and sha(lock)==row['sha256'],'Missing/changed input lock: '+row['lock'])
            require(path.is_file() if row['kind']=='file' else path.is_dir(),'Missing explicit artifact: '+row['path']+'; '+row['note'])
            if row['kind']=='package':
                require((path/'manifest.json').resolve()==lock.resolve(),'Package lock must be its exact manifest')
                sys.path.insert(0,str(root))
                from protocol.manifest import validate_package
                validate_package(path,expected_manifest_sha256=row['sha256'])
            elif row['kind']=='locked-directory':
                check_directory_input(row,path,lock,root)
            resolved[row['name']]=path
        except (OSError,ValueError) as exc: errors.append(str(exc))
    if build['adapter']=='oxp3-current-v1' and 'plugin_zip' in resolved:
        pins=build['plugin_pins']; path=resolved['plugin_zip']
        if path.stat().st_size!=pins['size'] or sha(path)!=pins['sha256']:
            errors.append('Plugin ZIP differs from independent TOON size/SHA-256 pin')
    if build['adapter']=='oxp3-current-v1':
        try:
            lock=local(root,HISTORICAL_INPUT_LOCK)
            require(sha(lock)==HISTORICAL_INPUT_LOCK_SHA256,'Historical public input lock differs')
            pins=json_document(lock.read_bytes())
            expected={'historical_plugin_zip':pins['plugin_archive']}
            expected.update(dict(zip(('optiscaler_094','optiscaler_079','optiscaler_nightly'),pins['optiscaler_release']['archives'])))
            for name,pin in expected.items():
                if name in resolved:
                    path=resolved[name]
                    require(path.stat().st_size==pin['size_bytes'] and sha(path)==pin['sha256'],
                        'Historical public artifact size/SHA-256 differs: '+name)
        except (OSError,ValueError) as exc: errors.append(str(exc))
    return resolved,errors


def build(root, model, output, complete=True, executor=None, input_paths=None, adaptations=None, source_commit=None):
    root=Path(root).absolute(); output=Path(output).absolute()
    require(not output.exists() and not output.is_symlink(),'Use a new output directory')
    require(not any(p.is_symlink() or getattr(p,'is_junction',lambda:False)() for p in (output,*output.parents)),'Linked output path')
    resolved,errors=preflight(root,model,complete,input_paths=input_paths,adaptations=adaptations)
    require(not errors,'\n'.join(errors))
    if model['build']['adapter']=='toon-package-v1':
        require(executor is None,'Generic package must validate its actual output')
        if source_commit is not None:
            model=verified_git_source(model,adaptations or root/'adaptations',source_commit)
        elif model.get('catalog_components'):
            from protocol.adaptation_catalog import component_rows
            index = component_rows(json_document(local(adaptations or root/'adaptations', 'index.json').read_bytes()))
            require(all(index.get(identity, {}).get('installation', {}).get('kind') != 'engine-hooks-v1'
                        for identity in model['catalog_components']), 'Catalog hook packaging requires an exact canonical source commit')
        return build_generic(root,model,output,adaptations or root/'adaptations')
    script,arguments=adapter(model)
    command=[sys.executable,'-I','-B',str(local(root,script))]
    if model['build']['adapter'] in ('x2-current-v1','x2-complete-v1'): command+=['--project-root',str(root)]
    for name,flag in arguments.items(): command += [flag,str(resolved[name])]
    command += ['--output',str(output)]
    if model['build']['adapter']=='oxp3-current-v1':
        require(executor is None,'Pipeline execution must verify its actual intermediate package')
        pins=model['build']['plugin_pins']
        output.mkdir(parents=True)
        historical=[sys.executable,'-I','-B',str(local(root,'adaptations/scripts/build-shared-base.py')),
            '--project-root',str(root),'--base',str(resolved['base']),
            '--plugin-zip',str(resolved['historical_plugin_zip'])]
        for name in ('optiscaler_094','optiscaler_079','optiscaler_nightly'):
            historical+=['--optiscaler-archive',str(resolved[name])]
        historical+=['--output',str(output/'shared')]
        subprocess.run(historical,cwd=root,check=True)
        sys.path.insert(0,str(root))
        from protocol.manifest import validate_package
        shared=output/'shared/package'
        package=validate_package(shared,expected_manifest_sha256=OXP_SHARED_ANCHOR)
        require(package['id']=='device:oxp3' and package['version']==OXP_SHARED_VERSION,'Unexpected shared .3 intermediate')
        first=[sys.executable,'-I','-B',str(local(root,script)),'--project-root',str(root),
            '--base',str(shared),'--plugin-zip',str(resolved['plugin_zip']),
            '--plugin-lock',str(resolved['plugin_lock']),'--version',OXP_CURRENT_VERSION,
            '--expected-plugin-lock-sha256',pins['lock_sha256'],'--expected-plugin-sha256',pins['sha256'],
            '--expected-plugin-source-commit',pins['source_commit'],'--output',str(output/'opti')]
        subprocess.run(first,cwd=root,check=True)
        sys.path.insert(0,str(root))
        from protocol.manifest import validate_package
        intermediate=output/'opti/package'
        package=validate_package(intermediate,expected_manifest_sha256=OXP_CURRENT_ANCHOR)
        require(package['id']=='device:oxp3' and package['version']==OXP_CURRENT_VERSION,'Unexpected current Opti intermediate')
        second=[sys.executable,'-I','-B',str(local(root,'adaptations/scripts/build-upstream-repairs.py')),
            '--base',str(intermediate),'--decky',str(resolved['decky']),'--xevma',str(resolved['xevma']),
            '--output',str(output/'final')]
        subprocess.run(second,cwd=root,check=True)
        report_path=output/'final/verification.json'
    else:
        if executor is not None: return executor(command,root)
        subprocess.run(command,cwd=root,check=True)
        report_path=output/'verification.json'
    # Existing adapters verify/import their ZIPs, but this boundary also binds
    # the selected model to the actual report and exact final archive bytes.
    report=json_document(report_path.read_bytes())
    candidates=report.get('packages',[report])
    identity='device:'+model['id'].split(':',1)[1]
    candidates=[row for row in candidates if row.get('id',identity)==identity]
    require(len(candidates)==1,'Builder did not produce exactly one selected model')
    selected=candidates[0]
    if model['build']['adapter'] in ('x2-current-v1','x2-complete-v1'):
        if model['build']['adapter']=='x2-complete-v1':
            require(selected.get('full_x2_adaptation_complete') is True,'X2 complete builder must prove its scope')
        else:
            require(selected.get('full_x2_adaptation_complete') is False,'X2 builder must preserve incomplete scope')
        selected=dict(selected,directory=str(output/'package'),path=str(output/relative(selected['archive'])))
    directory=Path(selected['directory']).absolute(); archive=Path(selected['path']).absolute()
    require(directory.is_relative_to(output) and archive.is_relative_to(output),'Builder output escapes destination')
    local(output,directory.relative_to(output).as_posix()); local(output,archive.relative_to(output).as_posix())
    require(archive.is_file() and archive.stat().st_size==selected['size'] and sha(archive)==selected['sha256'],'Built archive differs from report')
    sys.path.insert(0,str(root))
    from protocol.manifest import validate_package
    manifest=validate_package(directory,expected_manifest_sha256=selected['manifest_sha256'])
    require(manifest['id']==identity,'Built model identity differs')
    definition=model['package']
    if definition['kind']=='DevicePackage':
        require(manifest['components']==definition['components'],'Built executable components/files differ from authoritative TOON')
    else:
        expected=set(definition['inherited_components'])|{row['id'] for row in definition['definitions']}
        require({row['id'] for row in manifest['components']}==expected,'Built inherited/reusable component set differs from TOON')
        require({row['id'] for row in manifest.get('legacy_capabilities',[])}==set(definition['inherited_legacy_capabilities']),
            'Built legacy capability set differs from TOON')
    result=dict(status='built',id=identity,version=manifest['version'],complete=model['build']['complete'],
        official_release=False,hardware_accepted=False,adapter=model['build']['adapter'],
        directory=directory.relative_to(output).as_posix(),archive=archive.relative_to(output).as_posix(),
        size=selected['size'],sha256=selected['sha256'],manifest_sha256=selected['manifest_sha256'])
    (output/'model-build-result.json').write_bytes(json_bytes(result))
    return result


def verified_git_source(model, adaptations, commit):
    """Bind the unsigned candidate to exact committed canonical source bytes."""
    require(isinstance(commit,str) and re.fullmatch('[0-9a-f]{40}',commit),'Source commit must be a full Git commit')
    adaptations=Path(adaptations).absolute()
    from scripts.trusted_git import read_commit_blobs, resolve_git_executable
    git=resolve_git_executable()
    def run(*args):
        return subprocess.check_output([str(git),'-C',str(adaptations),*args],stderr=subprocess.PIPE)
    try:
        top=Path(os.fsdecode(run('rev-parse','--show-toplevel').strip())).resolve()
        require(top==adaptations.resolve(),'Catalog root must be the Git checkout root')
        require(run('rev-parse','HEAD').decode('ascii').strip()==commit,'Source commit must be checkout HEAD')
        origin=run('remote','get-url','origin').decode('utf-8').strip()
        require(origin in ('https://github.com/FlightDan/Boiler-adaptations.git',
            'https://github.com/FlightDan/Boiler-adaptations',
            'git@github.com:FlightDan/Boiler-adaptations.git'), 'Canonical Git origin required')
        selected=[]
        for path in device_sources(adaptations):
            candidate=load(path,adaptations)
            if candidate.get('id')==model['id']: selected.append((path,candidate))
        require(len(selected)==1,'Selected TOON source not found in checkout')
        path,raw=selected[0]
        names={path.relative_to(adaptations).as_posix(),model['source_inventory']}
        if local(adaptations, 'device.json').is_file():
            names.add('device.json')
        names.update(relative(row['path']) for row in model['build']['sources'])
        for row in raw.get('package',{}).get('components',[]):
            if isinstance(row,dict) and 'definition' in row: names.add(relative(row['definition']))
        for row in model['build']['materials']:
            require(row['lock'].startswith('adaptations/'),'Git-bound source lock must be in canonical checkout')
            names.add(relative(row['lock'].removeprefix('adaptations/')))
        blobs=read_commit_blobs(adaptations,commit,sorted(names),git_exe=str(git))
        for name in names:
            require(blobs[name]==local(adaptations,name).read_bytes(),
                'Catalog file differs from exact Git commit: '+name)
        hooks = catalog_hook_sources(adaptations, commit, git, raw.get('catalog_components', []),
                                     json_document(blobs[model['source_inventory']]))
    except (subprocess.CalledProcessError,UnicodeError,ValueError) as exc:
        if isinstance(exc,CatalogError): raise
        raise CatalogError('Cannot verify canonical Git source') from exc
    package=dict(model['package'],source=dict(kind='github',repository='FlightDan/Boiler-adaptations',commit=commit))
    package['trust']=dict(status='index-signature-required',official_release=False)
    return dict(model,package=package,catalog_hook_sources=hooks)


def catalog_hook_sources(checkout, commit, git, references, inventory):
    """Read only the explicitly requested, inventory-bound hooks from committed blobs."""
    if not references:
        return []
    from protocol.adaptation_catalog import INDEX, component_rows, verify_detail
    from protocol.local import _script_name
    from scripts.trusted_git import read_commit_blobs
    files = {row['path']: row for row in inventory['files']}

    def read(names):
        result = read_commit_blobs(checkout, commit, sorted(names), git_exe=git)
        for name, raw in result.items():
            row = files.get(name)
            require(row and len(raw) == row['size'] and hashlib.sha256(raw).hexdigest() == row['sha256'],
                    'Catalog hook source differs from its canonical inventory: ' + name)
        return result

    index = component_rows(json_document(read([INDEX])[INDEX]))
    require(all(identity in index for identity in references), 'Unknown catalog component selected by model')
    entries = [index[identity] for identity in references if index[identity]['installation']['kind'] == 'engine-hooks-v1']
    if not entries:
        return []
    descriptors = read(entry['path'] for entry in entries)
    result = []
    for entry in entries:
        detail = verify_detail(json_document(descriptors[entry['path']]), entry)
        install = detail['installation']
        path = entry['path'].removesuffix('component.json') + install['script']
        raw = read([path])[path]
        _script_name(raw, entry['name']['en'])
        result.append((entry['id'], entry['name'], install['version'], raw))
    return result


def stage_catalog_hooks(package, manifest, hooks, model_components):
    from protocol.local import _script_wrapper
    inventory = list(manifest['files'])
    components = list(manifest['components'])
    guides = {row['id']: row for row in model_components}
    declarations = {row['catalog_id']: row for row in model_components if 'catalog_id' in row}
    packaged = {row['id'] for row in components}
    available = packaged | {identity for identity, _, _, _ in hooks}

    def package_dependency(name):
        catalog_id = guides[name].get('catalog_id')
        if catalog_id in available:
            return catalog_id
        # Legacy guides use the unqualified ID of a component already in the package definition.
        matches = [identity for identity in packaged if identity.split(':', 1)[-1] == name]
        require(len(matches) == 1, 'Missing or ambiguous packaged catalog hook dependency: ' + name)
        return matches[0]

    for identity, name, version, script in hooks:
        require(all(row['id'] != identity for row in components), 'Duplicate catalog hook in model package: ' + identity)
        declaration = declarations.get(identity, {})
        dependencies = [package_dependency(name) for name in declaration.get('dependencies', [])]
        folder = 'scripts/catalog/' + identity.replace(':', '/') + '/'
        entrypoints = {phase: folder + phase + '.sh' for phase in ('apply', 'verify', 'restore')}
        sources = {folder+'device.sh':script, **{name:_script_wrapper(phase) for phase,name in entrypoints.items()}}
        for path, raw in sources.items():
            destination = local(package, path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open('xb') as stream:
                stream.write(raw)
            inventory.append(dict(path=path, size=len(raw), sha256=hashlib.sha256(raw).hexdigest()))
        component = dict(schema_version=1, kind='ComponentManifest', id=identity, name=name,
            version=version, default=declaration.get('default', True), optional=True, files=[], hooks=entrypoints)
        if dependencies:
            component['requires'] = dependencies
        components.append(component)
    return dict(manifest, files=inventory, components=components)


def build_generic(root, model, output, adaptations):
    """Create and re-import a local unsigned package from selected source bytes."""
    import shutil
    package=output/'package'
    output.mkdir(parents=True)
    package.mkdir()
    for row in model['build']['sources']:
        target=local(package,row['source']); target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(local(adaptations,row['path']),target)
    manifest = model['package']
    if model.get('catalog_hook_sources'):
        manifest = stage_catalog_hooks(package, manifest, model['catalog_hook_sources'], model['components'])
    (package/'manifest.json').write_bytes(json_bytes(manifest))
    from protocol.manifest import validate_package
    manifest=validate_package(package,allow_unsigned=True)
    spec=importlib.util.spec_from_file_location('_generic_package_builder',local(root,'scripts/build-device-package.py'))
    implementation=importlib.util.module_from_spec(spec);spec.loader.exec_module(implementation)
    archive=implementation.build(package,output/'package.zip')
    result=dict(status='built',id=manifest['id'],version=manifest['version'],complete=model['build']['complete'],
        official_release=False,hardware_accepted=False,adapter='toon-package-v1',directory='package',
        archive='package.zip',size=archive['size'],sha256=archive['sha256'],manifest_sha256=archive['manifest_sha256'],
        trust=dict(status='index-signature-required' if manifest['source']['kind']=='github' else 'unsigned-development',
            official_release=False))
    (output/'model-build-result.json').write_bytes(json_bytes(result))
    return result


def canonical_build(root, model, output, input_paths, base_manifest_sha256, version=None, adaptations=None, source_commit=None):
    """Build one local DevicePackage from the selected authoritative guide."""
    root=Path(root).resolve();output=Path(output).absolute()
    if model.get('build',{}).get('adapter')=='toon-package-v1':
        require(not input_paths and base_manifest_sha256 is None,'Generic build does not use base or external inputs')
        require(version is None or version==model['package']['version'],'Version must match the model TOON')
        return build(root,model,output,input_paths=input_paths,adaptations=adaptations,source_commit=source_commit)
    require(source_commit is None,'Source commit is only supported by the generic builder')
    require(set(input_paths)=={'base','stage','public-installer'},
        'Canonical build requires explicit base, stage and public-installer inputs')
    require(isinstance(base_manifest_sha256,str) and re.fullmatch('[0-9a-f]{64}',base_manifest_sha256),
        'Canonical build requires the exact base manifest SHA-256')
    check_sources(root,model)
    sys.path[:0]=[str(root),str(root/'scripts')]
    from resources import model_source
    model_source.sources(root)
    from protocol.manifest import validate_package
    base=artifact_path(input_paths['base']);stage=artifact_path(input_paths['stage']);public=artifact_path(input_paths['public-installer'])
    identity=model['resource_model']['id']
    require(validate_package(base,expected_manifest_sha256=base_manifest_sha256)['id']==identity,
        'Selected guide and base package identity differ')
    spec=importlib.util.spec_from_file_location('_canonical_model_finalizer',local(root,'scripts/finalize-canonical-model.py'))
    implementation=importlib.util.module_from_spec(spec);spec.loader.exec_module(implementation)
    content,stage_proof=implementation.stage_snapshot(stage)
    snapshot=json_document(local(root,model_source.SNAPSHOT).read_bytes())
    require(stage_proof.get('source_commit')==snapshot['commit'],
        'Canonical build requires the current canonical snapshot stage')
    reference,_=implementation.stage_reference(content,identity)
    require(reference==model['resource_model']['common_references'],'Selected guide and canonical stage differ')
    options={} if version is None else {'version':version}
    result=implementation.build(base,base_manifest_sha256,stage,public,output,**options)
    require(result.get('id')==identity and result.get('official_release') is False,
        'Canonical builder returned a different model or trust state')
    return result


def main():
    if sys.argv[1:2] == ['index-candidate']:
        return catalog_module('build-index').main(sys.argv[2:])
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('generate','check','legacy-json','index-candidate','preflight','build','canonical-build'))
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--catalog-root',type=Path,default=ADAPTATIONS)
    parser.add_argument('--model',help='Canonical device ID or declared historical guide/package ID')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--allow-incomplete',action='store_true')
    parser.add_argument('--base-manifest-sha256')
    parser.add_argument('--version')
    parser.add_argument('--source-commit',help='Bind generic candidate to an exact canonical checkout HEAD')
    parser.add_argument('--input',action='append',default=[],metavar='NAME=PATH',
        help='Explicit authenticated artifact mapping; never persisted to TOON')
    args=parser.parse_args()
    input_paths={}
    for item in args.input:
        require('=' in item,'Expected --input NAME=PATH')
        name,path=item.split('=',1)
        require(name and path and name not in input_paths,'Empty/duplicate explicit input mapping')
        input_paths[name]=path
    if args.action == 'legacy-json':
        require(args.output is not None,'Legacy JSON generation requires --output')
        output=artifact_path(args.output)
        require(not output.exists(),'Use a fresh legacy output directory')
        result=catalog_module('model-identity').protocol_views(args.catalog_root)
        output.mkdir(parents=True)
        for name, raw in result.items():
            path=local(output,name)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(raw)
        result={'generated':sorted(result)}
    elif args.action in ('generate','check'):
        result=generate(args.catalog_root,check=args.action=='check')
        if args.action=='check':
            for _,model in models(args.catalog_root): check_sources(args.root,model,args.catalog_root)
    else:
        selected=[]
        for name,model in models(args.catalog_root):
            identities={model['id']}
            if 'canonical_id' in model:
                identities.add(model['canonical_id'])
                identities.update(model['legacy_aliases']['guide'])
                identities.update(model['legacy_aliases']['package'])
            else:
                legacy={'brands/onexplayer/oxp3/oxp3.toon':'device:oxp3',
                        'brands/onexplayer/x2-mini/x2-mini.toon':'device:x2-mini'}
                if name in legacy: identities.add(legacy[name])
            if args.model in identities: selected.append(model)
        require(len(selected)==1,'Select one uniquely known --model identity')
        if args.action=='canonical-build':
            require(args.output is not None,'Canonical build requires --output')
            require(selected[0]['build']['adapter']=='toon-package-v1' or (Path(args.root).resolve()==ROOT.resolve() and Path(args.catalog_root).resolve()==ADAPTATIONS.resolve()),
                'Canonical build must use the current checked source snapshot')
            result=canonical_build(args.root,selected[0],args.output,input_paths,args.base_manifest_sha256,version=args.version,adaptations=args.catalog_root,source_commit=args.source_commit)
            print(json.dumps(result,ensure_ascii=False,indent=2));return 0
        if args.action=='preflight':
            _,errors=preflight(args.root,selected[0],complete=not args.allow_incomplete,input_paths=input_paths,adaptations=args.catalog_root)
            if args.source_commit is not None and not errors:
                try:
                    require(selected[0]['build']['adapter']=='toon-package-v1','Source commit is only supported by the generic builder')
                    verified_git_source(selected[0],args.catalog_root,args.source_commit)
                except (OSError,ValueError) as exc:
                    errors.append(str(exc))
            result=dict(ready=not errors,blockers=errors)
            print(json.dumps(result,ensure_ascii=False,indent=2)); return 1 if errors else 0
        require(args.output is not None,'Build requires --output')
        result=build(args.root,selected[0],args.output,complete=not args.allow_incomplete,input_paths=input_paths,adaptations=args.catalog_root,source_commit=args.source_commit)
    print(json.dumps(result,ensure_ascii=False,indent=2)); return 0


if __name__=='__main__':
    try: raise SystemExit(main())
    except (OSError,ValueError,subprocess.CalledProcessError) as exc:
        print(str(exc),file=sys.stderr); raise SystemExit(1)
