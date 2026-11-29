import contextlib
import io
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from maintenance import homebrew_repair
from maintenance.engine import MaintenanceError
from maintenance.model_ui import Backend, ModelUI


@unittest.skipUnless(os.name == 'posix' and os.geteuid() == 0, 'requires Linux root and temporary directories')
class TargetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        os.chmod(self.temp.name, 0o711)
        self.parent = os.open(self.temp.name, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.parent)
        self.path = Path(self.temp.name) / 'homebrew'

    def test_repair_and_already_healthy_preserve_contents(self):
        self.path.mkdir(mode=0o755)
        child = self.path / 'content'
        child.write_text('unchanged')
        before_parent, before_child, before_dir = os.fstat(self.parent), child.stat(), self.path.stat()
        result = homebrew_repair._repair_target(self.parent, 1234, 1235)
        self.assertEqual(result['status'], 'repaired')
        self.assertEqual(result['before'], {'uid': 0, 'gid': 0, 'mode': 0o755})
        self.assertEqual(result['after'], {'uid': 1234, 'gid': 1235, 'mode': 0o755})
        info = self.path.stat()
        self.assertEqual((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)), (1234, 1235, 0o755))
        self.assertEqual((info.st_dev, info.st_ino), (before_dir.st_dev, before_dir.st_ino))
        for before, after in ((before_parent, os.fstat(self.parent)), (before_child, child.stat())):
            self.assertEqual((before.st_uid, before.st_gid, before.st_mode, before.st_ino),
                             (after.st_uid, after.st_gid, after.st_mode, after.st_ino))
        self.assertEqual(child.read_text(), 'unchanged')
        pid = os.fork()
        if pid == 0:
            try:
                os.setgid(1235); os.setuid(1234)
                (self.path / 'deck-write').write_text('ok')
                os._exit(0)
            except Exception:
                os._exit(1)
        self.assertEqual(os.waitpid(pid, 0)[1], 0)
        self.assertEqual(homebrew_repair._repair_target(self.parent, 1234, 1235)['status'], 'healthy')
        self.path.chmod(0o700)
        self.assertEqual(homebrew_repair._repair_target(self.parent, 1234, 1235)['status'], 'healthy')
        self.path.chmod(0o500)
        with self.assertRaises(MaintenanceError): homebrew_repair._repair_target(self.parent, 1234, 1235)

    def test_refuses_missing_symlink_foreign_and_wrong_mode(self):
        with self.assertRaises(OSError): homebrew_repair._repair_target(self.parent, 1234, 1235)
        self.path.symlink_to(self.temp.name, target_is_directory=True)
        with self.assertRaises(OSError): homebrew_repair._repair_target(self.parent, 1234, 1235)
        self.path.unlink()
        self.path.mkdir(mode=0o755)
        os.chown(self.path, 4321, 4321)
        with self.assertRaises(MaintenanceError): homebrew_repair._repair_target(self.parent, 1234, 1235)
        os.chown(self.path, 0, 0)
        self.path.chmod(0o775)
        with self.assertRaises(MaintenanceError): homebrew_repair._repair_target(self.parent, 1234, 1235)
        self.assertEqual(self.path.stat().st_uid, 0)


class EntryTests(unittest.TestCase):
    def test_backend_calls_only_fixed_action(self):
        runner = mock.Mock(return_value=mock.Mock(returncode=0, stdout='{"ok":true,"result":{"status":"healthy"}}'))
        self.assertEqual(Backend(runner).homebrew()['status'], 'healthy')
        self.assertEqual(runner.call_args.args[0], ['/usr/bin/pkexec', '/usr/local/bin/boiler-maintenance', '--root', '/', 'repair-homebrew'])

    def test_cli_rejects_non_live_root_and_dispatches(self):
        from maintenance.__main__ import main
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['--root', '/tmp', 'repair-homebrew']), 2)
            with mock.patch('maintenance.homebrew_repair.repair', return_value={'status':'healthy'}) as handler:
                self.assertEqual(main(['--root', '/', 'repair-homebrew']), 0)
                handler.assert_called_once_with()

    def test_invalid_account_and_other_os_version_are_refused(self):
        account = [b'deck:x:1000:1000::/home/deck:/bin/bash\n']
        @contextlib.contextmanager
        def files(path):
            raw = (account[0] if str(path).endswith('passwd')
                   else b'ID=steamos\nVERSION_ID=3.9\n')
            yield io.BytesIO(raw), mock.Mock(st_size=len(raw))
        with mock.patch.object(homebrew_repair, '_check_host'), \
             mock.patch.object(homebrew_repair, '_file', files), \
             mock.patch.object(homebrew_repair, '_directory') as directory:
            for uid in (b'-1', b'0', b'4294967295', b'4294967296', b'abc'):
                account[0] = b'deck:x:' + uid + b':1000::/home/deck:/bin/bash\n'
                with self.assertRaisesRegex(MaintenanceError, 'UID or GID'): homebrew_repair.repair()
            account[0] = b'deck:x:1000:1000::/home/deck:/bin/bash\n'
            with self.assertRaisesRegex(MaintenanceError, '3.10'): homebrew_repair.repair()
            directory.assert_not_called()

    def test_dialog_fallback_cancel_and_confirm(self):
        dialog, backend = mock.Mock(), mock.Mock()
        ui = ModelUI(dialog, backend, lang='en-US', feedback=mock.Mock())
        dialog.confirm.return_value = False
        ui.homebrew_action()
        backend.homebrew.assert_not_called()
        dialog.confirm.return_value = True
        backend.homebrew.return_value = {'status': 'repaired'}
        ui.homebrew_action()
        backend.homebrew.assert_called_once_with()
        dialog.message.assert_called_once()

    def test_fallback_menu_offers_action(self):
        dialog, backend = mock.Mock(), mock.Mock()
        backend.call.return_value = {'models': []}
        dialog.menu.side_effect = ['homebrew', None]
        dialog.confirm.return_value = False
        ui = ModelUI(dialog, backend, lang='en-US', feedback=mock.Mock())
        self.assertEqual(ui.run(), 0)
        self.assertIn('homebrew', [row[0] for row in dialog.menu.call_args_list[0].args[1]])
        backend.homebrew.assert_not_called()

    def test_bootstrap_repair_dispatches_without_install(self):
        from scripts import maintenance_bootstrap
        flags = mock.Mock(isolated=1, no_user_site=1)
        with mock.patch.object(maintenance_bootstrap.sys, 'flags', flags), \
             mock.patch.object(maintenance_bootstrap.os, 'name', 'posix'), \
             mock.patch.object(maintenance_bootstrap.os, 'geteuid', return_value=0, create=True), \
             mock.patch.object(homebrew_repair, 'repair', return_value={'status': 'healthy'}) as handler, \
             mock.patch.object(maintenance_bootstrap, 'install') as install, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(maintenance_bootstrap.main(['--repair-homebrew']), 0)
            handler.assert_called_once_with()
            install.assert_not_called()
