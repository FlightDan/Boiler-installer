import ast
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'guest'), str(ROOT / 'components')]
from integration_emit import emit_slot


class IntegrationEmitTests(unittest.TestCase):
    def test_device_plan_checks_build_compatibility_against_actual_source(self):
        from integration import device_plan, install_plan
        from protocol.manifest import ProtocolError
        from test_protocol import package

        source = dict(ID='steamos', VERSION_ID='3.10', BUILD_ID='20260924.1000', KERNELS=['known-kernel'])
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            folder = payload / 'device-packages/test'
            folder.mkdir(parents=True)
            model = package(folder)
            model['compatibility'] = {'os_builds': [source['BUILD_ID']]}
            selected = model['components'][0]
            selected['compatibility'] = model['compatibility']
            raw = json.dumps(model).encode('utf-8')
            (folder / 'manifest.json').write_bytes(raw)
            options = dict(device_package='test', device_manifest_sha256=hashlib.sha256(raw).hexdigest(),
                           device_components=[selected['id']], device_trust='developer-session')

            _, components, environment, _ = device_plan(payload, options, source)
            self.assertEqual(components, [selected])
            self.assertEqual(environment['os_build'], source['BUILD_ID'])
            self.assertEqual(install_plan(options, source, 'A')['environment']['os_build'], source['BUILD_ID'])
            for other in (dict(source, BUILD_ID='another-build'), dict(source, BUILD_ID=None)):
                with self.subTest(build=other['BUILD_ID']), self.assertRaisesRegex(ValueError, 'incompatible with the actual image'):
                    device_plan(payload, options, other)

            model.pop('compatibility')
            raw = json.dumps(model).encode('utf-8')
            (folder / 'manifest.json').write_bytes(raw)
            options['device_manifest_sha256'] = hashlib.sha256(raw).hexdigest()
            with self.assertRaisesRegex(ProtocolError, 'Incompatible component'):
                device_plan(payload, options, dict(source, BUILD_ID='another-build'))

    def test_resource_coordinator_uses_the_build_from_each_slot(self):
        import integration
        import resource_coordinator as coordinator
        from maintenance import engine
        from protocol.manifest import compatible

        model, resource = 'device:fixture', 'resource:fixture'
        reference = {'resource': resource}
        pool = SimpleNamespace(root=Path('payload'), local_test=False, catalog={
            'models': [{'id': model, 'resources': [reference]}], 'resources': [{'id': resource}],
        })
        authority = SimpleNamespace(pool=pool, hardware={'manufacturer': 'Fixture'}, revalidate=mock.Mock())
        options = {'plugins': ['core:maintenance'], 'resource_selection': {
            'schema_version': 1, 'model_id': model, 'catalog_sha256': '0' * 64,
            'components': [resource], 'trust': 'authenticated',
        }}
        roots = {slot: Path(slot) for slot in ('A', 'B')}
        mounts = SimpleNamespace(roots=roots, home=Path('home'), opt_offload=dict.fromkeys(roots, False))
        table = dict(device=coordinator.DISK, label='gpt', partitions=[
            dict(name=name, node=coordinator.DISK + str(i)) for i, name in enumerate(sorted(coordinator.REQUIRED), 1)
        ])
        sysfs = {'/sys/class/dmi/id/sys_vendor': 'QEMU', '/sys/class/block/vdc/ro': '1'}

        def fixture_path(value):
            return SimpleNamespace(read_text=lambda: sysfs[value]) if value in sysfs else Path(value)

        def release(root):
            return dict(ID='steamos', VERSION_ID='3.10', BUILD_ID='build-' + root.name, KERNELS=['fixture-kernel'])

        with mock.patch.object(coordinator, 'Path', side_effect=fixture_path), \
             mock.patch.object(coordinator.subprocess, 'check_output', return_value=json.dumps({'partitiontable': table})), \
             mock.patch.object(coordinator, 'resolve', return_value=[{'id': resource}]), \
             mock.patch.object(coordinator, 'PreparedMounts', return_value=contextlib.nullcontext(mounts)), \
             mock.patch.object(coordinator, 'ResourceSession') as session, \
             mock.patch.object(engine, 'Engine') as retained_engine, \
             mock.patch.object(integration, 'release', side_effect=release):
            retained_engine.return_value.verify_readonly.return_value = {'ok': True}
            session.return_value.verify.return_value = [{'ok': True}]
            coordinator.execute('payload', options, readonly=True, authorize=lambda *_: contextlib.nullcontext(authority))
        for slot, target in session.call_args.args[1].items():
            restricted = {'compatibility': {'os_builds': ['build-' + slot]}}
            self.assertTrue(compatible(restricted, target['environment']), slot)

    def test_emit_slot_prints_one_result_one_plan_and_component_rows(self):
        result = {'install_plan': {'slot': 'A'}, 'components': {
            'core:maintenance': {'status': 'files_installed'},
            'oxp3:microphone': {'status': 'files_installed'},
        }}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            emit_slot('A', result)
        lines = output.getvalue().splitlines()
        self.assertTrue(lines[0].startswith('OXP_INTEGRATION_RESULT='))
        self.assertEqual(lines[1], 'BOILER_INSTALL_PLAN_JSON=' + json.dumps(result['install_plan']))
        rows = [json.loads(line.removeprefix('OXP_COMPONENT_RESULT=')) for line in lines[2:]]
        self.assertEqual([row['id'] for row in rows], ['core:maintenance', 'oxp3:microphone'])
        self.assertTrue(all(row['slot'] == 'A' for row in rows))
        self.assertEqual(len(lines), 4)

    def test_deferred_plan_and_ssd_rows_do_not_duplicate_other_components(self):
        identity = 'x2-mini:ssd-gm7-boot-repair'
        result = {'install_plan': {'slot': 'A'},
                  'components': {'core:maintenance': {'status': 'files_installed'}}}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            emit_slot('A', result, include_result=False, include_plan=False)
            # complete_ssd adds its row and destination-bound plan only later.
            result['install_plan']['ssd_repair'] = {'id': identity}
            result['components'][identity] = {'status': 'files_installed'}
            emit_slot('A', result, only=identity)
        lines = output.getvalue().splitlines()
        rows = [json.loads(line.split('=', 1)[1]) for line in lines
                if line.startswith('OXP_COMPONENT_RESULT=')]
        self.assertEqual([row['id'] for row in rows], ['core:maintenance', identity])
        self.assertEqual(sum(line.startswith('BOILER_INSTALL_PLAN_JSON=') for line in lines), 1)
        self.assertEqual(sum(line.startswith('OXP_INTEGRATION_RESULT=') for line in lines), 1)

    def run_model_orchestration(self, *, ssd=False, fail_b=False):
        # Execute the actual production orchestration statements, not a rewritten
        # simulation. Only mounts/review-file IO and component work are mocked.
        from types import SimpleNamespace
        source = (ROOT / 'guest/integration-image.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        branch = next(node for node in tree.body
                      if isinstance(node, ast.If) and ast.unparse(node.test) == 'model_plans')
        body = next(node.body for node in branch.body if isinstance(node, ast.Try))
        first = next(i for i, node in enumerate(body) if isinstance(node, ast.For)
                     and any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                             and call.func.id == 'stage' for call in ast.walk(node)))
        program = ast.Module(body=body[first:], type_ignores=[])
        staged = []
        identity = 'x2-mini:ssd-gm7-boot-repair' if ssd else None

        def stage(root, payload, options, slot, password_hash, **kwargs):
            print('TEST_STAGE=' + slot)
            if fail_b and slot == 'B':
                raise RuntimeError('synthetic stage-B failure')
            self.assertEqual(kwargs['defer_ssd'], ssd)
            staged.append(slot)
            return {'install_plan': {'slot': slot}, 'components': {
                'core:maintenance': {'status': 'files_installed'},
                'oxp3:microphone': {'status': 'files_installed'}}}

        def complete(root, result, context, plan, component, **kwargs):
            self.assertEqual(staged, ['A', 'B'], 'SSD must not complete before both stages')
            slot = result['install_plan']['slot']
            print('TEST_COMPLETE=' + slot)
            result['install_plan']['ssd_repair'] = {'id': component}
            result['components'][component] = {'status': 'files_installed'}

        class FakePath:
            def __init__(self, path):
                pass
            def write_text(self, text):
                pass

        namespace = dict(roots=['root-A', 'root-B'], model_source={}, model_selection={},
                         model_context={}, model_plans={'A': {}, 'B': {}},
                         ssd_previews={'A': {}, 'B': {}}, ssd_identity=identity,
                         ssd_context={}, ssd_provider_owner=None, options={},
                         password_hash=None, target_disk=None, results={},
                         dns_baselines={'A': None, 'B': None}, json=json,
                         Path=FakePath, stage=stage, emit_slot=emit_slot,
                         complete_ssd=complete, save_result=lambda *args: None,
                         installer_model_ssd_plan=lambda *args, **kwargs: {},
                         _mark=lambda name: print('BOILER_TIMING=integration:' + name + ':1.000'),
                         os=SimpleNamespace(O_WRONLY=1, O_CREAT=2, O_EXCL=4, O_NOFOLLOW=8,
                                            open=lambda *args: 1, fdopen=lambda *args: io.StringIO(),
                                            fsync=lambda *args: None))
        # StringIO has no real file descriptor; the production flush/fsync order
        # still runs against this inert review-file object.
        class ReviewFile(io.StringIO):
            def fileno(self):
                return 1
        namespace['os'].fdopen = lambda *args: ReviewFile()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            try:
                exec(compile(program, 'integration-image.py:model', 'exec'), namespace)
            except RuntimeError:
                if not fail_b:
                    raise
        return output.getvalue().splitlines()

    def assert_model_order(self, ssd):
        lines = self.run_model_orchestration(ssd=ssd)
        components = [(i, json.loads(line.split('=', 1)[1])) for i, line in enumerate(lines)
                      if line.startswith('OXP_COMPONENT_RESULT=')]
        plans = [(i, json.loads(line.split('=', 1)[1])) for i, line in enumerate(lines)
                 if line.startswith('BOILER_INSTALL_PLAN_JSON=')]
        self.assertEqual([row['slot'] for _, row in plans], ['A', 'B'])
        self.assertEqual(len({(row['slot'], row['id']) for _, row in components}), len(components))
        expected = {'core:maintenance', 'oxp3:microphone'}
        if ssd:
            expected.add('x2-mini:ssd-gm7-boot-repair')
        for slot in ('A', 'B'):
            self.assertEqual({row['id'] for _, row in components if row['slot'] == slot}, expected)
        first_b = lines.index('TEST_STAGE=B')
        self.assertTrue(all(i < first_b for i, row in components
                            if row['slot'] == 'A' and row['id'] != 'x2-mini:ssd-gm7-boot-repair'))
        if ssd:
            complete_b = lines.index('TEST_COMPLETE=B')
            self.assertTrue(all(i > complete_b and 'ssd_repair' in row for i, row in plans))
            self.assertTrue(all(i > complete_b for i, row in components
                                if row['id'] == 'x2-mini:ssd-gm7-boot-repair'))
        else:
            self.assertLess(plans[0][0], first_b)

    def test_production_model_orchestration_non_ssd_order(self):
        self.assert_model_order(False)

    def test_production_model_orchestration_deferred_ssd_order(self):
        self.assert_model_order(True)

    def test_stage_b_failure_never_emits_destination_bound_final_plan(self):
        lines = self.run_model_orchestration(ssd=True, fail_b=True)
        self.assertTrue(any(line.startswith('OXP_COMPONENT_RESULT=') for line in lines))
        self.assertFalse(any(line.startswith('BOILER_INSTALL_PLAN_JSON=') for line in lines))
        self.assertFalse(any(line.startswith('TEST_COMPLETE=') for line in lines))


if __name__ == '__main__':
    unittest.main()
