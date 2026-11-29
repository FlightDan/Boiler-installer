"""Fixed game HDR policy. No executable catalog hooks or arbitrary parameters."""
import copy
import hashlib
import json
from pathlib import Path
import re

KIND = 'gamma22-hdr-game-v1'
IDENTITY = 'resource:gamma22-hdr-game'
TARGET = 'home/deck/.config/gamescope/scripts/'
LOCK_PATH = 'components/hdr-contract.lock.json'
PROFILES = {
    'oxp3': dict(full_frame=472, peak=1100, vendor='SDC', model='AMS881KB01-0', timing='oxp3-public'),
    'x2-mini': dict(full_frame=472, peak=1100, vendor=None, model=None, timing=None),
}
VERSION = '1.0.0-hdr.local2'
LEGACY_PROFILES = dict(PROFILES, **{'x2-mini': dict(PROFILES['x2-mini'], full_frame=475, peak=700)})
FACTS = dict(gamescope_version=['3.16.30-1'], gamescope_user=['deck'], hdr_session=['game'],
             hdr_existing_override=['absent'])
_HEX64 = re.compile(r'[0-9a-f]{64}\Z')


def _load_lock() -> dict:
    fs_path = Path(__file__).resolve().parents[1] / LOCK_PATH
    if fs_path.is_file():
        raw = fs_path.read_bytes()
    else:
        archive = getattr(__loader__, 'archive', None)
        if not archive:
            raise FileNotFoundError(LOCK_PATH)
        import zipfile
        with zipfile.ZipFile(archive) as zf:
            try:
                raw = zf.read(LOCK_PATH)
            except KeyError as error:
                raise FileNotFoundError(LOCK_PATH) from error
    lock = json.loads(raw)
    if lock.get('schema_version') != 1 or lock.get('kind') != 'BoilerHdrContractLock' or lock.get('resource') != IDENTITY:
        raise ValueError('Invalid HDR contract lock')
    return lock


def _locked_file(lock, path):
    rows = [row for row in lock.get('files', []) if isinstance(row, dict) and row.get('path') == path]
    if len(rows) == 1:
        size, digest = rows[0].get('size'), rows[0].get('sha256')
        if type(size) is int and size > 0 and isinstance(digest, str) and _HEX64.fullmatch(digest):
            return size, digest
    raise ValueError('Invalid HDR lock entry: ' + path)


_LOCK = _load_lock()
SOURCE = _LOCK['source']
COMMON_SIZE, COMMON_SHA256 = _locked_file(_LOCK, 'payload/game/common.lua')
LICENSE_SIZE, LICENSE_SHA256 = _locked_file(_LOCK, 'licenses/HDR-MIT.txt')


def _valid_profile(key, profile):
    if not isinstance(key, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]*', key) or not isinstance(profile, dict):
        return False
    if set(profile) != {'full_frame', 'peak', 'vendor', 'model', 'timing'}:
        return False
    if type(profile['full_frame']) is not int or type(profile['peak']) is not int:
        return False
    if not (0 < profile['full_frame'] <= profile['peak'] <= 10000):
        return False
    for field in ('vendor', 'model'):
        val = profile[field]
        if val is not None and (not isinstance(val, str) or not val):
            return False
    return profile['timing'] in (None, 'oxp3-public')


def profile_bytes(key, profiles=PROFILES):
    def lua(value): return 'nil' if value is None else json.dumps(value)
    fields=dict(id=key,**profiles[key])
    return ('-- Fixed model parameters; luminance is software mapping, not a measured panel value.\nboiler_hdr_profile = {'+
        ','.join(k+'='+lua(v) for k,v in fields.items())+'}\nif boiler_hdr_register ~= nil then boiler_hdr_register(boiler_hdr_profile) end\n').encode()


def validate_contract(resource):
    baseline = {VERSION: PROFILES, '1.0.0-hdr.local1': LEGACY_PROFILES}.get(resource.get('version'))
    profiles = resource.get('profiles')
    valid_profiles = (isinstance(profiles, dict) and bool(profiles)
                      and all(_valid_profile(k, v) for k, v in profiles.items())
                      and (baseline is None or all(profiles.get(k) == v for k, v in baseline.items())))
    if (resource.get('id') != IDENTITY or resource.get('install', {}).get('kind') != KIND
            or resource.get('verify') != {'kind':'sha256-v1'}
            or resource.get('restore') != {'kind':'transaction-backup-v1'}
            or resource.get('hooks') or resource.get('dynamic_handler')
            or resource.get('dependencies') != []
            or baseline is None or not valid_profiles or resource.get('hardware_requires') != FACTS):
        raise ValueError('Unsupported fixed game HDR contract')
    expected = [dict(source='payload/game/common.lua', target=TARGET+'98-boiler-gamma22.lua', scope='shared-home', mode=420)]
    # The profile target is rendered by trusted code, never an arbitrary path.
    if resource['install'].get('files') != expected:
        raise ValueError('Invalid HDR installation targets')
    expected_paths = {'payload/game/common.lua', *(f'payload/game/{key}.lua' for key in profiles)}
    if len(resource['payload']['files']) != len(expected_paths) or {e['path'] for e in resource['payload']['files']} != expected_paths:
        raise ValueError('Invalid HDR payload inventory')
    entries={e['path']:e for e in resource['payload']['files']}
    common=entries['payload/game/common.lua']
    if common.get('size') != COMMON_SIZE or common.get('sha256') != COMMON_SHA256:
        raise ValueError('HDR common implementation differs from the reviewed fixed handler')
    for key in profiles:
        raw=profile_bytes(key, profiles);entry=entries['payload/game/'+key+'.lua']
        if entry['size']!=len(raw) or entry['sha256']!=hashlib.sha256(raw).hexdigest():
            raise ValueError('HDR profile bytes do not encode the fixed parameters')
    return resource


def render(resource, parameters):
    validate_contract(resource)
    profiles = resource['profiles']
    if not isinstance(parameters,dict) or set(parameters) != {'profile'} or parameters['profile'] not in profiles:
        raise ValueError('HDR requires one explicit fixed profile parameter')
    key = parameters['profile']; profile = profiles[key]
    result = copy.deepcopy(resource)
    result['install']['kind'] = 'files-v1'
    result['install']['files'].append(dict(source='payload/game/'+key+'.lua',
        target=TARGET+'00-boiler-hdr-profile.lua', scope='shared-home', mode=420))
    # The unknown X2 selector is a missing fact, never a guessed EDID product ID.
    result['hardware_requires'].update(gamescope_display_vendor=[profile['vendor']],
        gamescope_display_model=[profile['model']], hdr_panel_policy=[profile['timing']])
    result['hdr_selected_profile'] = key
    return result
