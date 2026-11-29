"""Read-only verification of Boiler generic component files in prepared A/B images."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
sys.path.insert(0, '/mnt/payload/components')
sys.path.insert(0, '/mnt/payload')
from offload_mounts import mount_etc, mount_opt
from maintenance import Engine
from payload_lock import checked
from integration import verify_device_components, validate_options, authenticate_model_efi, device_plan, release, selected_ssd_provider_owner, SSD_REPAIR
import system_presets
import graphics
import graphics_boot
import microcode
import microcode_boot
import cpufreq
import steam_dns

# Phase timing is plain log output; nothing below reads these values.
_boiler_clock = time.monotonic()
def _mark(name):
    print('BOILER_TIMING=integration-verify:%s:%.3f' % (name, time.monotonic() - _boiler_clock), flush=True)

if Path('/sys/class/dmi/id/sys_vendor').read_text().strip() != 'QEMU':
    raise RuntimeError('Managed VM required')
if Path('/sys/class/block/vdc/ro').read_text().strip() != '1':
    raise RuntimeError('Verification image must be readonly at the virtual block device')


def guest_marker(name, content):
    descriptor = os.open('/run/' + name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
            raise RuntimeError('Untrusted managed guest marker')
        os.fchmod(stream.fileno(), 0o600); stream.truncate(0); stream.write(content)
options = json.loads(Path('/mnt/payload/selection.json').read_text())
validate_options(options)
ssd_context = options.pop('_ssd_binding', None)
ssd_identity = options.pop('_ssd_component', None)
ssd_selected = ssd_identity is not None
model_needed = 'oxp3:split-lock' in (options.get('device_legacy_options') or {}).get('repairs', [])
if ssd_selected and (not isinstance(ssd_identity, str) or ssd_identity not in options.get('repairs', []) + (options.get('device_components') or [])):
    raise RuntimeError('SSD component is not explicitly selected')
if ssd_selected and (not isinstance(ssd_context, dict) or ssd_context.get('kind') != 'physical'):
    raise RuntimeError('SSD verification requires reviewed physical destination context')
if not ssd_selected and ssd_context is not None:
    raise RuntimeError('Unexpected SSD repair context')
if options.get('install_mode') == 'imported':
    print('OXP_INTEGRATION_VERIFIED=preserved-image', flush=True)
    raise SystemExit(0)
empty = not any(options.get(key) for key in ('repairs','plugins','wireless','device_components','graphics_profile')) and not system_presets.selected(options)
table = json.loads(subprocess.check_output(['sfdisk', '--json', '/dev/vdc']))['partitiontable']
parts = {p.get('name'): p['node'] for p in table['partitions']}
root = Path('/mnt/integration-verify-root'); root.mkdir(exist_ok=True)
for slot in ('A', 'B'):
    mounts = []
    _mark('slot-' + slot)
    def mount(node, path, *flags):
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(['mount', *flags, node, str(path)], check=True); mounts.append(path)
    try:
        mount(parts['rootfs-' + slot], root, '-t', 'btrfs', '-o', 'ro,rescue=nologreplay')
        if subprocess.check_output(['btrfs', 'property', 'get', '-ts', str(root), 'ro'], text=True).strip() != 'ro=true':
            raise RuntimeError('Prepared root protection missing')
        mount(parts['var-' + slot], root / 'var', '-t', 'ext4', '-o', 'ro,noload')
        mount(parts['home'], root / 'home', '-t', 'ext4', '-o', 'ro,noload')
        if not mount_etc(root, mounts, readonly=True):
            raise RuntimeError('SteamOS persistent /etc is required to verify first-boot DNS')
        dns_baseline = steam_dns.verify(root)
        print('OXP_STEAM_DNS_VERIFIED=' + slot, flush=True)
        if not empty:
            mount_opt(root, mounts, readonly=True)
        if options.get('device_package') or ssd_selected or model_needed:
            mount(parts['efi-' + slot], root / 'efi', '-t', 'vfat', '-o', 'ro')
            guest_marker('boiler-guest-context', 'managed-qemu-integration\n')
            guest_marker('boiler-install-slot', slot + '\n')
        _mark('mount-' + slot)
        if not options.get('device_package'):
            for relative in ('etc/oxp3-installer/update-hold', 'etc/systemd/system/atomupd.service.d/90-oxp3-update-hold.conf',
                             'etc/modprobe.d/xe-oxp3.conf', 'usr/local/lib/oxp3-integration'):
                if (root / relative).exists() or (root / relative).is_symlink():
                    raise RuntimeError('Unexpected model policy in generic image: ' + relative)
            print('OXP_GENERIC_POLICY_VERIFIED='+slot+':no-model-update-hold', flush=True)
        if empty:
            for relative in ('var/lib/boiler', 'home/.boiler', 'etc/systemd/system/plugin_loader.service'):
                if (root / relative).exists() or (root / relative).is_symlink(): raise RuntimeError('Vanilla received an unselected component')
            print('OXP_INTEGRATION_VERIFIED='+slot+':no-components-selected', flush=True)
            print('OXP_INTEGRATION_VERIFY='+json.dumps(dict(slot=slot,readonly=True)), flush=True)
            continue
        result = json.loads((root / 'home/.boiler/integration' / slot / 'result.json').read_text())
        if result['install_plan'].get('steam_dns') != dns_baseline:
            raise RuntimeError('SteamOS DNS verification differs from the installed plan')
        if result['options'] != {key: value for key,value in options.items() if key != '_target_disk'}:
            raise RuntimeError('Verification selection differs from installed request')
        graphics_profile = graphics.selected(options)
        microcode_profile = microcode.selected(options)
        cpufreq_profile = cpufreq.selected(options)
        if cpufreq_profile:
            expected = cpufreq.metadata(Path('/mnt/payload'))[cpufreq_profile]['component']
            installed = result['components'].get(cpufreq_profile, {})
            component = next((item for item in result['install_plan']['components'] if item['id'] == cpufreq_profile), None)
            if component != expected or installed.get('activation') != 'first_boot_required' or installed.get('runtime') != 'not_validated':
                raise RuntimeError('CPU frequency scaling startup component differs from selection')
        if graphics_profile:
            if graphics_profile not in result['components']:
                raise RuntimeError('Selected graphics profile is missing from installed results')
            graphics.verify_inventory(root, result['components'][graphics_profile])
            if not microcode_profile:
                graphics_boot.verify(root, result['components'][graphics_profile]['early_boot_proof'])
        if microcode_profile:
            if microcode_profile not in result['components']:
                raise RuntimeError('Selected CPU microcode is missing from installed results')
            boot = result['install_plan'].get('firmware_boot', {})
            if boot.get('component') != 'core:firmware-boot' or boot.get('cpu') != microcode_profile or boot.get('graphics') != graphics_profile:
                raise RuntimeError('CPU microcode early boot transaction differs from selection')
            microcode_boot.verify(root, boot['proof'])
            if not Engine(root, root / 'var/lib/boiler/maintenance', read_only=True).verify_readonly('core:firmware-boot')['ok']:
                raise RuntimeError('CPU/graphics shared boot files differ')
        review_kwargs = {}
        if model_needed:
            authenticated = authenticate_model_efi(root, '/mnt/payload', options)
            review_path = '/run/boiler-oxp3-efi-' + slot + '.json'
            context = dict(source=authenticated['source'], selection=authenticated['selection'],
                           host_context=ssd_context if ssd_selected else {'kind':'nonphysical'}, plan={}, sibling_root=None)
            descriptor = os.open(review_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, 'w') as stream:
                json.dump(context, stream); stream.flush(); os.fsync(stream.fileno())
            review_kwargs['model_review_path'] = review_path
        device_ids = verify_device_components(root, '/mnt/payload', options, slot, result['components'], **review_kwargs)
        language = system_presets.verify(root, options, Engine(root, root / 'var/lib/boiler/maintenance', read_only=True))
        if options.get('automatic_system_language') and result['components'].get(system_presets.IDENTITY, {}).get('language') != language:
            raise RuntimeError('Installed system language differs from image verification')
        seed = result['components'].get(system_presets.IDENTITY, {}).get('steam_language_seed')
        if seed is not None:
            system_presets.verify_steam_seed(root, language, seed)
        for identity, component in result['components'].items():
            if component['status'] != 'files_installed': raise RuntimeError('Component was not installed: ' + identity)
            if identity == ssd_identity:
                if not ssd_selected: raise RuntimeError('Unexpected SSD repair result')
                from maintenance.ssd_boot import SSD
                owner=None
                if ssd_identity in (options.get('device_components') or []):
                    _,parts_selected,_,descriptor=device_plan(Path('/mnt/payload'),options,release(root))
                    owner=selected_ssd_provider_owner(ssd_identity,parts_selected,descriptor)
                proof = SSD(root, installer_context=ssd_context, provider_owner=owner).plan('verify')
                if (proof['target'] != component.get('target') or proof.get('provider_owner') != owner
                        or result['install_plan']['ssd_repair'].get('provider_owner') != owner):
                    raise RuntimeError('SSD target or authenticated provider evidence changed after installation')
                print('OXP_SSD_REPAIR_VERIFIED=' + slot, flush=True)
            elif identity == 'core:decky':
                from plugin_installer import verify_decky_home
                verify_decky_home(root)
                manifest = json.loads(Path('/mnt/payload/integration/manifest.json').read_text())['components'][identity]
                binary = checked('/mnt/payload/integration', manifest['files'][0])
                if (root / 'var/lib/boiler/decky/runtime/services/PluginLoader').read_bytes() != binary:
                    raise RuntimeError('Decky executable differs from lock')
                unit = (root / 'etc/systemd/system/plugin_loader.service').read_text()
                if 'PRIVILEGED_PATH=/var/lib/boiler/decky/runtime' not in unit: raise RuntimeError('Decky ownership runtime differs')
                from maintenance.plugins import PluginMaintenance
                if not PluginMaintenance(root).verify('decky')['ok']:
                    raise RuntimeError('Decky transaction files or ownership differ')
            elif identity not in device_ids:
                # Engine.verify only reads state and targets. It does not recover
                # or acquire a write lock during this read-only verification.
                proof = Engine(root, root / 'var/lib/boiler/maintenance', read_only=True).verify_readonly(identity)
                if not proof['ok']: raise RuntimeError('Component files differ: ' + identity)
        if ssd_selected and ssd_identity not in result['components']:
            raise RuntimeError('Selected SSD repair result is missing')
        print('OXP_INTEGRATION_VERIFIED=' + slot, flush=True)
        print('OXP_INTEGRATION_VERIFY=' + json.dumps(dict(slot=slot, readonly=True)), flush=True)
        _mark('verified-' + slot)
    finally:
        for path in reversed(mounts): subprocess.run(['umount', str(path)], check=True)
_mark('done')
