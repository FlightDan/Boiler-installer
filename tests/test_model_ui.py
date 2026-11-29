"""The KDE wrapper preserves consent, backend review and argv boundaries."""
import copy
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maintenance.model_ui import Backend, BackendError, GtkMaintenance, KDialog, ModelUI, main
from maintenance.model_ui_locale import LANGUAGE_NAMES, desktop_entry, language, localized_label


MODEL = {'id': 'device:oxp3', 'name': {'zh': 'ONEXPLAYER 3', 'en': 'ONEXPLAYER 3'},
         'guide_url': 'https://example.test/pinned', 'components': [
             {'id': 'pl4', 'name': {'zh': 'PL4 待实现', 'en': 'PL4 pending'},
              'notes': {'zh': '尚未实现', 'en': 'Implementation pending'}}]}
CATALOG = {'source': {'repository': 'FlightDan/Boiler-devices', 'commit': 'a' * 40},
           'offline': True, 'models': [MODEL, dict(MODEL, id='device:x2-mini', name='X2 Mini')],
           'bundled_packages': [{'id': 'device:oxp3', 'version': 'test', 'manifest_sha256': 'b' * 64}]}
OPTIONS = {'executable': True, 'current': None, 'reasons': [], 'capabilities': [
    {'id': 'base', 'category': 'repairs', 'name': {'en': 'Base', 'zh': '基础'},
     'available': True, 'default': True, 'dependencies': []},
    {'id': 'fan', 'category': 'repairs', 'name': {'en': 'Fan', 'zh': '风扇'},
     'available': True, 'default': False, 'dependencies': ['base']},
    {'id': 'decky', 'category': 'plugins', 'name': {'en': 'Decky', 'zh': 'Decky'},
     'available': True, 'default': False, 'dependencies': ['base']},
    {'id': 'pl4', 'category': 'repairs', 'name': {'en': 'PL4 pending', 'zh': 'PL4 待实现'},
     'available': False, 'default': False, 'reason': {'en': 'Implementation pending', 'zh': '尚未实现'},
     'dependencies': []}]}
PLAN = {'review_sha256': 'c' * 64, 'model_id': MODEL['id'], 'action': 'apply',
        'selection': {'repairs': ['base', 'fan'], 'plugins': []},
        'scope': 'active-root-and-shared-home', 'target': {'slot': 'A'},
        'warnings': ['Local test only'], 'summary': {'added': ['fan'], 'removed': [], 'file_count': 4},
        'package': {'version': 'test'}}


class Dialog:
    def __init__(self, menus=(), checklists=(), confirms=(), review=True):
        self.menus, self.checklists, self.confirms = list(menus), list(checklists), list(confirms)
        self.menu_rows, self.checklist_rows, self.confirm_texts = [], [], []
        self.messages, self.detail_texts = [], []
        self.review = review

    def menu(self, text, rows):
        self.menu_rows.append((text, rows))
        return self.menus.pop(0) if self.menus else None

    def checklist(self, text, rows):
        self.checklist_rows.append((text, rows))
        return self.checklists.pop(0)

    def confirm(self, text):
        self.confirm_texts.append(text)
        return self.confirms.pop(0) if self.confirms else False

    def message(self, text, *, error=False):
        self.messages.append((text, error))

    def details(self, text):
        self.detail_texts.append(text)
        return self.review if 'Review this operation' in text else True


class FakeBackend:
    def __init__(self, options=None, plan=None):
        self.options = copy.deepcopy(OPTIONS if options is None else options)
        self.plan = copy.deepcopy(PLAN if plan is None else plan)
        self.calls, self.saved_plan, self.saved_path = [], None, None

    def call(self, *args):
        self.calls.append(args)
        if args[0] == 'list':
            return copy.deepcopy(CATALOG)
        if args[0] == 'options':
            return self.options
        if args[0] == 'plan':
            return self.plan
        if args[0] == 'execute':
            path = Path(args[1])
            self.saved_plan, self.saved_path = json.loads(path.read_text(encoding='utf-8')), path
            if os.name != 'nt':
                assert stat.S_IMODE(path.stat().st_mode) == 0o600
                assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
            return {'receipt_path': '/var/lib/boiler/receipt.json', 'log': '/var/log/boiler/test.log'}
        raise AssertionError(args)


class ModelUITests(unittest.TestCase):
    def ui(self, dialog, backend=None):
        backend = backend or FakeBackend()
        return ModelUI(dialog, backend, offline=True), backend

    def test_third_model_installed_component_uses_existing_recovery_commands(self):
        class RecoveryBackend(FakeBackend):
            def project(self, *args):
                self.calls.append(('project', *args))
                return {'installed_models': {'device:third': {'third:repair': {'version': '1.0', 'transaction': 'txn'}},
                                              'device:other': {'other:repair': {'version': '1.0', 'transaction': 'other'}}},
                        'pending_transactions': [], 'pending_platform_recovery': None}
            def recovery(self, *args):
                self.calls.append(args)
                return {'ok': True}
        for action in ('verify', 'restore'):
            with self.subTest(action=action):
                backend = RecoveryBackend()
                dialog = Dialog(['installed', 'third:repair', action, 'back'], confirms=[True])
                ui, _ = self.ui(dialog, backend)
                ui.model(dict(MODEL, id='device:third'), CATALOG)
                self.assertEqual(backend.calls, [('project', 'inventory'),
                    (action, 'third:repair' if action == 'verify' else 'txn')])
                self.assertEqual([row[0] for row in dialog.menu_rows[1][1]], ['third:repair'])

    def test_installed_components_refuses_pending_recovery(self):
        backend = FakeBackend()
        for barrier in ('pending_transactions', 'pending_platform_recovery', 'pending_model_recovery'):
            with self.subTest(barrier=barrier):
                backend.project = Mock(return_value={barrier: ['pending']})
                dialog = Dialog()
                ui, _ = self.ui(dialog, backend)
                ui.installed_components('device:third')
                backend.project.assert_called_once_with('inventory')
                self.assertIn('interrupted', dialog.messages[0][0])

    def test_verify_only_scripted_component_offers_static_restore(self):
        backend = FakeBackend()
        backend.project = Mock(return_value={'installed_models': {'device:third': {
            'third:repair': {'version': '1', 'transaction': 'txn', 'scripted': True, 'static_restore': True}}}})
        backend.recovery = Mock(return_value={'status': 'restored'})
        dialog = Dialog(['third:repair', 'restore'], confirms=[True])
        ui, _ = self.ui(dialog, backend)
        ui.installed_components('device:third')
        backend.recovery.assert_called_once_with('restore', 'txn')

    def test_bound_script_restore_requires_explicit_review(self):
        class ScriptBackend(FakeBackend):
            def project(self, *args):
                return {'installed_models': {'device:third': {'third:repair': {
                    'version': '1', 'transaction': 'txn', 'scripted': True, 'script_restore_available': True}}}}
            def call(self, *args):
                self.calls.append(args)
                if args[0] == 'script-restore-plan': return {'review_sha256': 'a'*64, 'transaction': 'txn'}
                if args[0] == 'script-restore-execute': return {'status': 'restored'}
                raise AssertionError(args)
        for confirm in (False, True):
            backend = ScriptBackend()
            dialog = Dialog(['third:repair', 'script-restore'], confirms=[confirm])
            dialog.input = Mock(return_value='/tmp/model package')
            ui, _ = self.ui(dialog, backend)
            ui.installed_components('device:third')
            self.assertEqual(backend.calls[0], ('script-restore-plan', 'device:third', 'third:repair', '/tmp/model package'))
            self.assertEqual(len(backend.calls), 2 if confirm else 1)
            if confirm:
                self.assertEqual(backend.calls[1][-2:], ('--reviewed-sha256', 'a'*64))

    def test_installed_components_reports_missing_receipt(self):
        backend = FakeBackend()
        backend.project = Mock(return_value={'installed_models': {}})
        dialog = Dialog()
        ui, _ = self.ui(dialog, backend)
        ui.installed_components('device:third')
        self.assertIn('No installation record', dialog.messages[0][0])

    def test_installed_model_receipts_isolate_current_ownership(self):
        from maintenance import models
        with tempfile.TemporaryDirectory() as directory:
            engine = Mock()
            engine.state_dir = Path(directory)
            engine._state.return_value = {'components': {'first:one': {'transaction': 'a'*32}, 'second:two': {'transaction': 'b'*32}, 'unrelated:three': {'transaction': 'c'*32}}}
            models.record_owned_components(engine, 'device:first', 'a'*64, ['first:one', 'missing:item'])
            models.record_owned_components(engine, 'device:second', 'b'*64, ['second:two'])
            inventory = {'first:one': {'transaction': 'a'*32}, 'second:two': {'transaction': 'b'*32},
                         'unrelated:three': {'transaction': 'three'}}
            views = models.owned_component_views(engine, inventory)
            self.assertEqual(views, {'device:first': {'first:one': inventory['first:one']},
                                     'device:second': {'second:two': inventory['second:two']}})
            del inventory['first:one']
            self.assertEqual(models.owned_component_views(engine, inventory)['device:first'], {})

    def test_gtk_model_view_only_offers_its_recorded_component_actions(self):
        ui = GtkMaintenance.__new__(GtkMaintenance)
        ui.lang, ui.body = 'en-US', Mock()
        ui.clear, ui.text, ui.button, ui.refresh, ui.line = Mock(), Mock(), Mock(), Mock(), Mock()
        result = {'installed_models': {'device:first': {'first:one': {'transaction': 'one', 'version': '1'}},
                                       'device:second': {'second:two': {'transaction': 'two', 'version': '2'}}},
                  'components': {'unrelated:three': {'transaction': 'three'}},
                  'pending_transactions': [], 'pending_platform_recovery': None}
        ui.installed_models(result)
        labels = [call.args[0] for call in ui.button.call_args_list]
        self.assertIn('Verify files: first:one', labels)
        self.assertIn('Restore: second:two', labels)
        self.assertFalse(any('unrelated:three' in label for label in labels))
        ui.button.reset_mock()
        result['pending_model_recovery'] = True
        ui.installed_models(result)
        self.assertFalse(any('Verify files:' in call.args[0] or 'Restore:' in call.args[0]
                             for call in ui.button.call_args_list))

    def test_review_displays_reviewed_component_and_package_versions(self):
        ui, _ = self.ui(Dialog())
        plan = dict(PLAN, component_versions=[dict(id='fixture:repair', version='1.0.7')],
                    package=dict(version='4.0.0'))
        review = ui.review(MODEL, OPTIONS, plan, 'Verify')
        self.assertIn('Maintenance package version 4.0.0', review)
        self.assertIn('Component version fixture:repair · 1.0.7', review)

    def test_shared_mixed_actions_bind_the_selected_installed_provider(self):
        class SharedBackend(FakeBackend):
            def call(self,*args):
                self.calls.append(args)
                if args[0] == 'shared-plan': return copy.deepcopy(PLAN)
                raise AssertionError(args)
        for action in ('verify','restore'):
            with self.subTest(action=action):
                dialog=Dialog([action,'device:gm7'],review=False)
                backend=SharedBackend()
                options=dict(OPTIONS,shared_adaptations=True,current={'repairs':['base','device:gm7'],'plugins':[]},
                    capabilities=[dict(OPTIONS['capabilities'][0]),dict(id='device:gm7',name='SSD',category='repairs',available=True)])
                ui,_=self.ui(dialog,backend);ui.actions(MODEL,options)
                plan=next(row for row in backend.calls if row[0]=='shared-plan')
                self.assertEqual(plan[-2:],('--repair','device:gm7'))
                self.assertIn(action,plan)

    def test_model_cancel_only_reads_catalog(self):
        dialog = Dialog()
        ui, backend = self.ui(dialog)
        self.assertEqual(ui.run(), 0)
        self.assertEqual(backend.calls, [('list', '--offline')])
        self.assertEqual([row[0] for row in dialog.menu_rows[0][1]],
                         ['device:oxp3','device:x2-mini','installed-models','ssd','homebrew','feedback','language'])

    def test_offline_unlisted_installed_model_is_accessible_from_text_menu(self):
        class InstalledBackend(FakeBackend):
            def project(self, *args):
                self.calls.append(('project', *args))
                return {'installed_models': {'device:offline': {'offline:repair': {'transaction':'a'*32, 'version':'1'}}}}
            def recovery(self, *args):
                self.calls.append(args)
                return {'ok':True}
        dialog = Dialog(['installed-models', 'device:offline', 'offline:repair', 'verify'])
        backend = InstalledBackend()
        ui, _ = self.ui(dialog, backend)
        self.assertEqual(ui.run(), 0)
        self.assertIn(('verify', 'offline:repair'), backend.calls)
        self.assertIn('Pinned commit', dialog.menu_rows[0][0])

    def test_trust_cancel_never_inspects_private_target(self):
        dialog = Dialog(['device:oxp3', 'options'], confirms=[False])
        ui, backend = self.ui(dialog)
        self.assertEqual(ui.run(), 0)
        self.assertEqual(backend.calls, [('list', '--offline')])
        self.assertIn('unpublished local test', dialog.confirm_texts[0])

    def test_apply_closes_dependencies_reviews_and_executes_exact_plan(self):
        dialog = Dialog(['device:oxp3', 'options', 'apply', 'back'],
                        [{'fan'}, set(), {'update-hold'}], [True, True])
        ui, backend = self.ui(dialog)
        self.assertEqual(ui.run(), 0)
        self.assertEqual(backend.saved_plan, PLAN)
        self.assertFalse(backend.saved_path.exists())
        plan_args = next(args for args in backend.calls if args[0] == 'plan')
        self.assertIn('--acknowledge-update-hold', plan_args)
        self.assertIn('--installer-language', plan_args)
        self.assertIn(('base', '--repair', 'fan'), tuple(plan_args[index:index + 3]
                                                       for index in range(len(plan_args) - 2)))
        self.assertFalse(dialog.checklist_rows[2][1][0][2])
        self.assertNotIn('pl4', {row[0] for row in dialog.checklist_rows[0][1]})
        self.assertIn('Implementation pending', dialog.detail_texts[0])
        self.assertIn('Base', dialog.detail_texts[1])
        self.assertIn('shared /home', dialog.detail_texts[1])
        self.assertIn('Files affected: 4', dialog.detail_texts[1])
        self.assertIn('/var/log/boiler/test.log', dialog.messages[-1][0])
        execute = next(args for args in backend.calls if args[0] == 'execute')
        self.assertEqual(execute[2:], ('--reviewed-sha256', 'c' * 64, '--trust-local-test'))

    def test_unchecked_hold_stops_before_plan(self):
        dialog = Dialog(['device:oxp3', 'options', 'apply', 'back'],
                        [{'base'}, set(), set()], [True])
        ui, backend = self.ui(dialog)
        self.assertEqual(ui.run(), 0)
        self.assertEqual([args[0] for args in backend.calls], ['list', 'options'])

    def test_cancel_in_each_checklist_stops_before_plan(self):
        for choices in ([None], [{'base'}, None], [{'base'}, set(), None]):
            with self.subTest(choices=choices):
                dialog = Dialog(['device:oxp3', 'options', 'apply', 'back'], choices, [True])
                ui, backend = self.ui(dialog)
                self.assertEqual(ui.run(), 0)
                self.assertNotIn('plan', [args[0] for args in backend.calls])

    def test_cancel_review_textbox_or_confirmation_never_executes(self):
        for review, confirms in ((False, [True]), (True, [True, False])):
            dialog = Dialog(['device:oxp3', 'options', 'verify', 'back'],
                            [], confirms, review=review)
            options = dict(OPTIONS, current={'repairs': ['base'], 'plugins': []})
            ui, backend = self.ui(dialog, FakeBackend(options))
            self.assertEqual(ui.run(), 0)
            self.assertNotIn('execute', [args[0] for args in backend.calls])
            self.assertFalse(dialog.checklist_rows)

    def test_verify_reviews_backend_selection_without_editable_checklists(self):
        dialog = Dialog(['device:oxp3', 'options', 'verify', 'back'], confirms=[True, False])
        options = dict(OPTIONS, current={'repairs': ['base'], 'plugins': []})
        plan = dict(PLAN, action='verify', selection={'repairs': ['base'], 'plugins': []})
        ui, backend = self.ui(dialog, FakeBackend(options, plan))
        self.assertEqual(ui.run(), 0)
        self.assertFalse(dialog.checklist_rows)
        args = next(args for args in backend.calls if args[0] == 'plan')
        self.assertNotIn('--repair', args)
        self.assertNotIn('--plugin', args)
        self.assertIn('Base', dialog.detail_texts[1])
        self.assertNotIn('Fan', dialog.detail_texts[1].split('Items (including required dependencies):')[1].split('Add:')[0])

    def test_no_current_hides_verify_and_restore_and_pending_allows_restore_only(self):
        for current, pending, expected in ((None, None, {'apply', 'guide', 'back'}),
                                           (None, {'id': 'pending'}, {'restore', 'guide', 'back'}),
                                           ({'repairs': ['base'], 'plugins': []}, None,
                                            {'apply', 'verify', 'restore', 'guide', 'back'})):
            dialog = Dialog(['device:oxp3', 'options', 'back', 'back'], confirms=[True])
            ui, _ = self.ui(dialog, FakeBackend(dict(OPTIONS, current=current, pending=pending)))
            self.assertEqual(ui.run(), 0)
            self.assertEqual({row[0] for row in dialog.menu_rows[2][1]}, expected)

    def test_legacy_installer_current_is_informational_until_boiler_installation(self):
        for lang, expected in (('zh-CN', '安装器已有配置，安装后才纳入 Boiler 维护'),
                               ('en-US', 'Install it to bring it under Boiler maintenance')):
            dialog = Dialog(['back'])
            ui = ModelUI(dialog, FakeBackend(), lang=lang)
            options = dict(OPTIONS, current={'repairs': ['base'], 'plugins': []}, current_source='legacy-installer')
            ui.actions(MODEL, options)
            text, rows = dialog.menu_rows[0]
            self.assertEqual({row[0] for row in rows}, {'apply', 'guide', 'back'})
            self.assertIn(expected, text)
        dialog = Dialog(['back'])
        ui, _ = self.ui(dialog)
        ui.actions(MODEL, dict(options, pending={'id': 'pending'}))
        self.assertEqual({row[0] for row in dialog.menu_rows[0][1]}, {'restore', 'guide', 'back'})

    def test_review_displays_actual_device_target_shape_and_files_summary(self):
        ui, _ = self.ui(Dialog())
        plan = dict(PLAN, action='restore', target={'root': '/', 'id': 'rootfs-a', 'label': 'SteamOS A',
                                                  'partuuid': 'deadbeef-1234-5678-9012-abcdef012345'},
                    summary={'files': 72})
        text = ui.review(MODEL, OPTIONS, plan, 'Restore installed adaptations')
        self.assertIn('Active slot: SteamOS A', text)
        self.assertIn('Partition PARTUUID: deadbeef-1234-5678-9012-abcdef012345', text)
        self.assertIn('Files affected: 72', text)
        self.assertNotIn('Active slot: rootfs-a', text)

    def test_review_target_label_slot_and_id_precedence(self):
        ui, _ = self.ui(Dialog())
        for target, expected in (({'label': 'Root A', 'slot': 'A', 'id': 'rootfs-a'}, 'Root A'),
                                 ({'slot': 'A', 'id': 'rootfs-a'}, 'A'), ({'id': 'rootfs-a'}, 'rootfs-a')):
            plan = dict(PLAN, target=target, summary={'slot': 'old-slot', 'files': 9, 'file_count': 10})
            text = ui.review(MODEL, OPTIONS, plan, 'Verify')
            self.assertIn('Active slot: ' + expected, text)
            self.assertIn('Files affected: 10', text)

    def test_trust_not_bypassed_when_public_catalog_omits_bundles(self):
        backend = FakeBackend()
        original = backend.call
        def call(*args):
            result = original(*args)
            if args[0] == 'list':
                result['bundled_packages'] = []
            return result
        backend.call = call
        dialog = Dialog(['device:oxp3', 'options'], confirms=[False])
        ui, _ = self.ui(dialog, backend)
        self.assertEqual(ui.run(), 0)
        self.assertEqual([args[0] for args in backend.calls], ['list'])

    def test_saved_empty_selection_does_not_reenable_defaults(self):
        options = copy.deepcopy(OPTIONS)
        options['current'] = {'repairs': [], 'plugins': ['decky']}
        dialog = Dialog(checklists=[set(), {'decky'}])
        ui, _ = self.ui(dialog)
        selection = ui.choose(options)
        self.assertFalse(dialog.checklist_rows[0][1][0][2])
        self.assertTrue(dialog.checklist_rows[1][1][0][2])
        self.assertEqual(selection, {'repairs': {'base'}, 'plugins': {'decky'}})

    def test_new_selection_uses_package_defaults(self):
        dialog = Dialog(checklists=[{'base'}, set()])
        ui, _ = self.ui(dialog)
        ui.choose(OPTIONS)
        self.assertTrue(dialog.checklist_rows[0][1][0][2])

    def test_unavailable_injected_choice_and_dependency_are_rejected(self):
        for choice, dependency in (({'pl4'}, False), ({'fan'}, True)):
            options = copy.deepcopy(OPTIONS)
            if dependency:
                options['capabilities'][1]['dependencies'] = ['pl4']
            ui, _ = self.ui(Dialog(checklists=[choice, set()]))
            with self.assertRaises(ValueError):
                ui.choose(options)

    def test_x2_guide_keeps_unavailable_rows_without_execution_actions(self):
        options = copy.deepcopy(OPTIONS)
        options['executable'] = False
        for row in options['capabilities']:
            row['available'] = False
        dialog = Dialog(['device:x2-mini', 'options', 'guide', 'back'])
        ui, backend = self.ui(dialog, FakeBackend(options))
        self.assertEqual(ui.run(), 0)
        self.assertEqual([args[0] for args in backend.calls], ['list', 'options'])
        self.assertEqual(backend.calls[1], ('options', 'device:x2-mini'))
        self.assertFalse(dialog.confirm_texts)
        self.assertIn('PL4 pending', '\n'.join(dialog.detail_texts))

    def test_x2_retained_package_requires_consent_before_inspection(self):
        for approved in (False, True):
            backend = FakeBackend(dict(OPTIONS, executable=False, retained_local_test_available=True))
            menus = ['device:x2-mini', 'options'] + (['back'] if approved else [])
            dialog = Dialog(menus, confirms=[approved])
            ui, _ = self.ui(dialog, backend)
            self.assertEqual(ui.run(), 0)
            calls = [('list', '--offline'), ('options', 'device:x2-mini')]
            if approved:
                calls.append(('options', 'device:x2-mini', '--trust-local-test'))
            self.assertEqual(backend.calls, calls)
            self.assertEqual(len(dialog.confirm_texts), 1)

    def test_unmapped_guide_entry_stays_visible(self):
        dialog = Dialog()
        ui, _ = self.ui(dialog)
        model = dict(MODEL, components=MODEL['components'] + [
            {'id': 'guide-only', 'name': 'Guide-only repair', 'notes': 'Hardware limitation'}])
        ui.unavailable(OPTIONS, model)
        self.assertIn('Guide-only repair', dialog.detail_texts[0])
        self.assertIn('no executable option', dialog.detail_texts[0])
        self.assertIn('Hardware limitation', dialog.detail_texts[0])

    def test_invalid_backend_hash_cannot_execute(self):
        dialog = Dialog(['device:oxp3', 'options', 'verify'], confirms=[True])
        ui, backend = self.ui(dialog, FakeBackend(dict(OPTIONS, current={'repairs': ['base'], 'plugins': []}),
                                                plan=dict(PLAN, review_sha256='invalid')))
        self.assertEqual(ui.run(), 1)
        self.assertNotIn('execute', [args[0] for args in backend.calls])
        self.assertTrue(dialog.messages[-1][1])

    def test_chinese_scope_and_consent(self):
        dialog = Dialog(['device:oxp3', 'options', 'apply', 'back'],
                        [{'base'}, set(), set()], [True])
        ui = ModelUI(dialog, FakeBackend(), lang='zh-CN')
        self.assertEqual(ui.run(), 0)
        self.assertIn('本地测试包', dialog.confirm_texts[0])
        self.assertIn('系统更新暂停', dialog.checklist_rows[-1][0])

    def test_verification_failure_shows_changed_paths_and_never_success(self):
        dialog = Dialog()
        ui, _ = self.ui(dialog)
        ui.receipt({'status': 'verification-failed', 'receipt_path': '/var/lib/boiler/failed.json',
                    'restart_required': False, 'result': {'ok': True, 'verified': False, 'status': 'modified',
                    'modified': ['/etc/changed.conf', {'path': '/home/deck/changed.conf'}]}}, 'verify')
        text, error = dialog.messages[-1]
        self.assertTrue(error)
        self.assertIn('Verification failed', text)
        self.assertIn('/etc/changed.conf', text)
        self.assertIn('/home/deck/changed.conf', text)
        self.assertIn('/var/lib/boiler/failed.json', text)
        self.assertNotIn('Operation completed', text)

    def test_verify_result_false_overrides_successful_envelope_status(self):
        dialog = Dialog()
        ui, _ = self.ui(dialog)
        ui.receipt({'status': 'verified', 'result': {'ok': True, 'verified': False}}, 'verify')
        self.assertTrue(dialog.messages[-1][1])
        ui.receipt({'status': 'verified', 'result': {'ok': True, 'verified': True}}, 'verify')
        self.assertFalse(dialog.messages[-1][1])

    def test_replacement_error_explains_full_restore_and_keeps_backend_reason(self):
        backend = FakeBackend()
        original = backend.call
        def call(*args):
            if args[0] == 'plan':
                raise BackendError('replacement_requires_restore: current generation is owned')
            return original(*args)
        backend.call = call
        dialog = Dialog(['device:oxp3', 'options', 'apply'], [{'fan'}, set(), {'update-hold'}], [True])
        ui, _ = self.ui(dialog, backend)
        self.assertEqual(ui.run(), 1)
        text, error = dialog.messages[-1]
        self.assertTrue(error)
        self.assertIn('fully restore the current adaptation', text)
        self.assertIn('replacement_requires_restore', text)
        self.assertIn('current generation is owned', text)


class LanguageTests(unittest.TestCase):
    def test_session_locale_aliases_and_english_fallback(self):
        values = {
            'zh_CN.UTF-8': 'zh-CN', 'en_GB.UTF-8': 'en-US', 'ja_JP.utf8': 'ja-JP',
            'ko-KR': 'ko-KR', 'de_AT.UTF-8': 'de-DE', 'fr_CA': 'fr-FR', 'es-419': 'es-ES',
            'zh-Hant-HK': 'zh-TW', 'zh_HK.UTF-8': 'zh-TW', 'zh_Hans': 'zh-CN',
            'pt_BR': 'en-US', 'C.UTF-8': 'en-US', 'ru_RU:ja_JP:en_US': 'ja-JP',
        }
        for setting, expected in values.items():
            with self.subTest(setting=setting):
                self.assertEqual(language(setting), expected)

    def test_kde_display_language_takes_precedence_over_regional_formats(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            plasma = directory / 'plasma-localerc'
            kdeglobals = directory / 'kdeglobals'
            env = {'XDG_CONFIG_HOME': temporary, 'LANGUAGE': 'es_ES', 'LC_ALL': 'en_US.UTF-8'}
            kdeglobals.write_text('[Locale]\nLanguage=de_DE\n', encoding='utf-8')
            plasma.write_text('[Formats]\nLANG=de_DE.UTF-8\n[Translations]\nLANGUAGE=ko:en_US\n', encoding='utf-8')
            self.assertEqual(language(env=env), 'ko-KR')
            self.assertEqual(language('ja-JP', env=env), 'ja-JP')
            plasma.write_text('[Translations]\nLANGUAGE=pl_PL\n', encoding='utf-8')
            self.assertEqual(language(env=env), 'en-US')
            plasma.write_text('[Formats]\nLANG=fr_FR.UTF-8\n', encoding='utf-8')
            self.assertEqual(language(env=env), 'de-DE')
            kdeglobals.write_text('malformed configuration\n', encoding='utf-8')
            self.assertEqual(language(env=env), 'es-ES')
            self.assertEqual(language(env={'LC_MESSAGES': 'ja_JP.UTF-8', 'LANG': 'de_DE'}, config_home=directory), 'ja-JP')
            self.assertEqual(language(env={}, config_home=directory), 'en-US')

    def test_label_accepts_extended_and_legacy_translations_with_english_fallback(self):
        values = {'zh': '示例', 'en': 'Sample', 'fr_FR': 'Exemple', 'zh-Hant': '範例', 'ja': 'サンプル'}
        self.assertEqual(localized_label('zh-CN', values), '示例')
        self.assertEqual(localized_label('zh-TW', values), '範例')
        self.assertEqual(localized_label('fr-FR', values), 'Exemple')
        self.assertEqual(localized_label('ja-JP', values), 'サンプル')
        self.assertEqual(localized_label('es-ES', values), 'Sample')
        self.assertEqual(localized_label('zh-TW', {'zh': '示例', 'en': 'Sample'}), 'Sample')

    def test_desktop_entry_has_names_and_comments_for_region_and_base_languages(self):
        entry = desktop_entry().decode('utf-8')
        for tag in LANGUAGE_NAMES:
            locale = tag.replace('-', '_')
            with self.subTest(locale=locale):
                self.assertIn(f'Name[{locale}]=', entry)
                self.assertIn(f'Comment[{locale}]=', entry)
        self.assertIn('Name[ja]=Boiler 修復とプロジェクトの更新', entry)
        self.assertIn('Name[zh_TW]=Boiler 修復與專案更新', entry)
        self.assertIn('Exec=/usr/local/bin/boiler-maintenance-ui\n', entry)

    def test_kdialog_switches_language_without_reloading_catalog(self):
        calls = []
        selections = iter(('language', 'ja-JP', None))
        def runner(args, **kwargs):
            calls.append(args)
            choice = next(selections)
            return subprocess.CompletedProcess(args, int(choice is None), choice or '', '')
        backend = FakeBackend()
        ui = ModelUI(KDialog('de-DE', runner), backend, lang='de-DE', offline=True)
        self.assertEqual(ui.run(), 0)
        self.assertEqual(backend.calls, [('list', '--offline')])
        self.assertIn('Boiler Wartung', calls[0])
        self.assertIn('Anzeigesprache', calls[0])
        for tag, name in LANGUAGE_NAMES.items():
            self.assertIn(tag, calls[1])
            self.assertIn(name, calls[1])
        self.assertIn('Boiler メンテナンス', calls[2])
        self.assertIn('キャンセル', calls[2])
        self.assertIn('表示言語', calls[2])

    def test_gtk_language_picker_is_at_end_of_header(self):
        gtk = Mock()
        gtk.Box.side_effect = lambda **_kwargs: Mock()
        with patch.object(GtkMaintenance, 'show_page'):
            ui = GtkMaintenance(gtk, Mock(), Mock(), 'ko-KR')
        self.addCleanup(ui.session.cleanup)
        header = ui.content.pack_start.call_args_list[0].args[0]
        header.pack_end.assert_called_once_with(ui.language_picker, False, False, 0)
        self.assertEqual([call.args for call in ui.language_picker.append.call_args_list], list(LANGUAGE_NAMES.items()))
        ui.language_picker.set_active_id.assert_called_once_with('ko-KR')

    def test_gtk_language_switch_keeps_current_selection(self):
        ui = GtkMaintenance.__new__(GtkMaintenance)
        ui.lang, ui.busy, ui.page = 'en-US', False, 'repairs'
        ui.gtk, ui.body, ui.window, ui.language_picker = Mock(), Mock(), Mock(), Mock()
        ui.nav_buttons = {'repairs': Mock()}
        ui.clear, ui.text, ui.button, ui.refresh = Mock(), Mock(), Mock(), Mock()
        checks = []
        class Check:
            def __init__(self, label):
                self.label = label
                checks.append(self)
            def set_size_request(self, *_args): pass
            def set_active(self, active): self.active = active
            def set_sensitive(self, sensitive): self.sensitive = sensitive
            def get_active(self): return self.active
        ui.gtk.CheckButton = Check
        result = {'package': {'components': [{'id': 'test:item', 'name': {'en': 'Item', 'fr': 'Élément'}, 'version': '2'}]}}
        inventory = {'components': {'test:item': {'version': '1', 'verified': True}}}
        ui.select_components('device', 'device:test', '2', result, inventory)
        self.assertTrue(checks[-1].active)
        checks[-1].set_active(False)
        ui.set_language('fr-FR')
        self.assertEqual(ui.page, 'repairs')
        self.assertFalse(checks[-1].active)
        self.assertIn('Élément', checks[-1].label)
        ui.language_picker.set_active_id.assert_called_once_with('fr-FR')
        ui.language_picker.get_accessible().set_name.assert_called_once_with('Langue de l’interface')
        ui.nav_buttons['repairs'].set_label.assert_called_once_with('Réparations et extensions')
        ui.clear.assert_called_with('Sélectionner les composants')


class InvocationTests(unittest.TestCase):
    def test_privilege_boundary_uses_fixed_argv_and_no_shell(self):
        calls = []
        def runner(args, **kwargs):
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, '{"ok":true,"result":{}}', '')
        backend = Backend(runner)
        backend.call('list')
        for action in ('options', 'plan', 'execute'):
            backend.call(action, 'file;$(touch /tmp/bad)')
        self.assertEqual(calls[0][0], ['/usr/local/bin/boiler-maintenance', '--root', '/', 'models', 'list'])
        for args, kwargs in calls[1:]:
            self.assertEqual(args[:2], ['/usr/bin/pkexec', '/usr/local/bin/boiler-maintenance'])
            self.assertEqual(args[-1], 'file;$(touch /tmp/bad)')
            self.assertNotIn('shell', kwargs)
            self.assertNotIn('env', kwargs)

    def test_error_retains_receipt_and_log_location(self):
        def runner(args, **kwargs):
            return subprocess.CompletedProcess(args, 2, json.dumps(
                {'ok': False, 'error': 'failed', 'log': '/var/log/boiler/failure.log'}), '')
        with self.assertRaisesRegex(BackendError, '/var/log/boiler/failure.log'):
            Backend(runner).call('execute', '/tmp/plan')

    def test_kdialog_confirm_defaults_cancel_and_markup_is_escaped(self):
        calls = []
        def runner(args, **kwargs):
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 1, '', '')
        dialog = KDialog('en-US', runner)
        self.assertFalse(dialog.confirm('<b>untrusted</b> $(command)'))
        args, kwargs = calls[0]
        self.assertEqual(args[args.index('--default') + 1], 'cancel')
        self.assertIn('&lt;b&gt;untrusted&lt;/b&gt;', args[args.index('--menu') + 1])
        self.assertNotIn('shell', kwargs)

    def test_kdialog_checklist_rejects_unknown_rows(self):
        def runner(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, 'hidden\n', '')
        with self.assertRaises(ValueError):
            KDialog('en-US', runner).checklist('Choose', [('safe', 'Safe', False)])

    def test_confirm_only_accepts_explicit_continue(self):
        for output, expected in (('cancel\n', False), ('continue\n', True), ('', False)):
            def runner(args, **kwargs):
                return subprocess.CompletedProcess(args, 0, output, '')
            self.assertEqual(KDialog('en-US', runner).confirm('Review'), expected)

    def test_textbox_escapes_rich_text_content(self):
        def runner(args, **kwargs):
            path = Path(args[args.index('--textbox') + 1])
            text = path.read_text(encoding='utf-8')
            self.assertIn('&lt;a href=', text)
            self.assertNotIn('<a href=', text)
            if os.name != 'nt':
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            return subprocess.CompletedProcess(args, 0, '', '')
        self.assertTrue(KDialog('en-US', runner).details('<a href="exec:bad">source</a>'))

    @patch('maintenance.model_ui.Path.is_file', return_value=False)
    @patch('maintenance.model_ui.gtk_modules', return_value=None)
    @patch('maintenance.model_ui.os.geteuid', return_value=1000, create=True)
    def test_missing_kdialog_gives_terminal_instructions(self, _geteuid, _gtk, _exists):
        with patch('sys.stderr') as stderr:
            self.assertEqual(main([]), 1)
        self.assertIn('models list --offline', ''.join(str(call) for call in stderr.write.call_args_list))


if __name__ == '__main__':
    unittest.main()
