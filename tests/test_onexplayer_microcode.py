import sys
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'components'), str(ROOT)]
from maintenance import onexplayer_microcode as model


class OnexplayerMicrocodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blob = (ROOT / 'adaptations/common/cpu/intel/microcode/inputs/06-cc-02').read_bytes()

    def test_pinned_extended_signature_and_platform_are_required(self):
        records = model.patch_matches(self.blob)
        model.check_hardware([dict(cpu=0, signature=0xc06c2, flags=0x80, revision=0x11a)], records)
        for cpu in (dict(cpu=0, signature=0xc06c2, flags=0x02, revision=0x11a),
                    dict(cpu=0, signature=0xc06c4, flags=0x80, revision=0x11a),
                    dict(cpu=0, signature=0xc06c2, flags=0x80, revision=0x11d)):
            with self.assertRaises(model.MaintenanceError):
                model.check_hardware([cpu], records)

    def test_fixed_declaration_and_marker(self):
        component = dict(id=model.IDENTITY, microcode_boot_policy={'kind': 'onexplayer-intel-microcode-v1'},
                         optional=True, default=False, files=[dict(target=target, size=size, sha256=digest)
                             for target, (size, digest) in model.INPUTS.items()])
        model.check_component(component)
        component['microcode_boot_policy']['kind'] = 'unreviewed'
        with self.assertRaises(model.MaintenanceError):
            model.check_component(component)

    def test_changed_patch_checksum_rejected(self):
        changed = bytearray(self.blob)
        changed[100] ^= 1
        with self.assertRaises(ValueError):
            model.patch_matches(bytes(changed))

    def test_running_cpu_identity_requires_all_platform_flags(self):
        info = ('processor : 0\nvendor_id : GenuineIntel\ncpu family : 6\nmodel : 204\n'
                'stepping : 2\nmicrocode : 0x11a\n\nprocessor : 1\nvendor_id : GenuineIntel\n'
                'cpu family : 6\nmodel : 204\nstepping : 2\nmicrocode : 0x11a\n')
        def read(path, *args, **kwargs):
            if path == Path('/test/cpuinfo'):
                return info
            if str(path).endswith('processor_flags'):
                return '0x80\n'
            raise FileNotFoundError(path)
        with patch.object(Path, 'read_text', read):
            cpus = model.hardware_snapshot(Path('/test/cpuinfo'), Path('/test/sys'))
        self.assertEqual([0xc06c2, 0xc06c2], [cpu['signature'] for cpu in cpus])
        model.check_hardware(cpus, model.patch_matches(self.blob))
        cpus[1]['flags'] = 0x02
        with self.assertRaises(model.MaintenanceError):
            model.check_hardware(cpus, model.patch_matches(self.blob))

    def test_verify_binds_boot_preimage_and_pinned_record(self):
        from components import microcode_boot
        artifact = dict(original_sha256='a' * 64, original_size=10)
        proof = dict(identity='microcode:intel', artifacts={'boot/initramfs-test.img': artifact})
        files = [dict(target='boot/initramfs-test.img'),
                 dict(target=model.LICENSE_TARGET, size=model.INPUTS[model.LICENSE_TARGET][0],
                      sha256=model.INPUTS[model.LICENSE_TARGET][1])]
        journal = dict(component=dict(id=model.IDENTITY, files=files, early_boot_proof=proof),
                       operations=[dict(target='boot/initramfs-test.img', before=dict(exists=True, sha256='a'*64, size=10)),
                                   dict(target=model.LICENSE_TARGET, before=dict(exists=False))])
        engine = Mock()
        engine.verify_readonly.return_value = {'ok': True}
        engine._state.return_value = {'components': {model.IDENTITY: {'transaction': 'test'}}}
        with patch.object(model, '_read', return_value=journal), patch.object(Path, 'read_bytes', return_value=b'boot'), \
             patch.object(microcode_boot, 'verify'), patch.object(microcode_boot, '_native_member', return_value=self.blob):
            self.assertTrue(model.verify('/', engine)['ok'])
            journal['operations'][0]['before']['sha256'] = 'b' * 64
            with self.assertRaises(model.MaintenanceError):
                model.verify('/', engine)

    def test_catalogue_lock_enforced_for_manifest_prepare_and_verify(self):
        import hashlib
        import tempfile
        from components import microcode_boot

        for target in (model.BLOB_TARGET, model.LICENSE_TARGET):
            bad_rows = [
                dict(target=t, size=size, sha256=('f' * 64 if t == target else digest))
                for t, (size, digest) in model.INPUTS.items()
            ]
            component = dict(
                id=model.IDENTITY,
                microcode_boot_policy={'kind': 'onexplayer-intel-microcode-v1'},
                optional=True,
                default=False,
                files=bad_rows,
            )
            with self.assertRaisesRegex(model.MaintenanceError, 'Invalid fixed ONEXPLAYER microcode inputs'):
                model.check_component(component)

        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp)
            valid_rows = []
            for target, (size, digest) in model.INPUTS.items():
                rel = 'payload/' + Path(target).name
                raw = self.blob if target == model.BLOB_TARGET else (b'x' * size)
                (pkg / rel).parent.mkdir(parents=True, exist_ok=True)
                (pkg / rel).write_bytes(raw)
                valid_rows.append(dict(source=rel, target=target, size=size, sha256=digest, mode=0o644))
            valid_component = dict(
                id=model.IDENTITY,
                version='1.0.0',
                microcode_boot_policy={'kind': 'onexplayer-intel-microcode-v1'},
                optional=True,
                default=False,
                files=valid_rows,
            )
            with self.assertRaisesRegex(model.MaintenanceError, 'Microcode input differs from its fixed lock'):
                model.prepare('/', valid_component, pkg)

        artifact = dict(original_sha256='a' * 64, original_size=10)
        proof = dict(identity='microcode:intel', artifacts={'boot/initramfs-test.img': artifact})
        bad_license_files = [
            dict(target='boot/initramfs-test.img'),
            dict(target=model.LICENSE_TARGET, size=model.INPUTS[model.LICENSE_TARGET][0], sha256='c' * 64),
        ]
        bad_license_journal = dict(
            component=dict(id=model.IDENTITY, files=bad_license_files, early_boot_proof=proof),
            operations=[
                dict(target='boot/initramfs-test.img', before=dict(exists=True, sha256='a' * 64, size=10)),
                dict(target=model.LICENSE_TARGET, before=dict(exists=False)),
            ],
        )
        engine = Mock()
        engine.verify_readonly.return_value = {'ok': True}
        engine._state.return_value = {'components': {model.IDENTITY: {'transaction': 'test'}}}
        with patch.object(model, '_read', return_value=bad_license_journal), \
             patch.object(Path, 'read_bytes', return_value=b'boot'), \
             patch.object(microcode_boot, 'verify'), \
             patch.object(microcode_boot, '_native_member', return_value=self.blob):
            with self.assertRaisesRegex(model.MaintenanceError, 'Microcode license differs from the reviewed input'):
                model.verify('/', engine)

        good_files = [
            dict(target='boot/initramfs-test.img'),
            dict(target=model.LICENSE_TARGET, size=model.INPUTS[model.LICENSE_TARGET][0], sha256=model.INPUTS[model.LICENSE_TARGET][1]),
        ]
        good_journal = dict(
            component=dict(id=model.IDENTITY, files=good_files, early_boot_proof=proof),
            operations=[
                dict(target='boot/initramfs-test.img', before=dict(exists=True, sha256='a' * 64, size=10)),
                dict(target=model.LICENSE_TARGET, before=dict(exists=False)),
            ],
        )
        import struct
        mutated = bytearray(self.blob)
        w0, w1 = struct.unpack_from('<2I', mutated, 128)
        struct.pack_into('<2I', mutated, 128, (w0 + 1) & 0xFFFFFFFF, (w1 - 1) & 0xFFFFFFFF)
        forged_blob = bytes(mutated)
        self.assertTrue(model.patch_matches(forged_blob))
        with patch.object(model, '_read', return_value=good_journal), \
             patch.object(Path, 'read_bytes', return_value=b'boot'), \
             patch.object(microcode_boot, 'verify'), \
             patch.object(microcode_boot, '_native_member', return_value=forged_blob):
            with self.assertRaisesRegex(model.MaintenanceError, 'reviewed microcode record is missing'):
                model.verify('/', engine)


if __name__ == '__main__':
    unittest.main()
