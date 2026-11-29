"""Unit tests for explicit trusted Git resolution and batch committed-blob reads."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import trusted_git


class TrustedGitTests(unittest.TestCase):
    def test_rejects_relative_or_missing_env_git(self):
        with mock.patch.object(os, 'environ', dict(os.environ, BOILER_GIT_EXE='git')):
            with self.assertRaisesRegex(ValueError, 'absolute Git executable'):
                trusted_git.resolve_git_executable()
        with mock.patch.object(os, 'environ', dict(os.environ, BOILER_GIT_EXE=r'C:\nonexistent-boiler-git\git.exe')):
            with self.assertRaisesRegex(ValueError, 'absolute Git executable'):
                trusted_git.resolve_git_executable()

    def test_fails_closed_on_windows_without_env_or_local_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_root = Path(tmp)
            env = {k: v for k, v in os.environ.items() if k != 'BOILER_GIT_EXE'}
            with mock.patch.object(os, 'environ', env), \
                 mock.patch.object(trusted_git, 'ROOT', empty_root), \
                 mock.patch.object(trusted_git.os, 'name', 'nt'):
                with self.assertRaisesRegex(ValueError, 'bare PATH lookup is disabled'):
                    trusted_git.resolve_git_executable()

    def test_untrusted_checkout_host_tools_config_is_never_consulted(self):
        git_exe = trusted_git.resolve_git_executable()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            empty_host_root = base / 'host-root'
            empty_host_root.mkdir()
            checkout = base / 'untrusted-checkout'
            checkout.mkdir()
            subprocess.check_call([git_exe, '-C', str(checkout), 'init', '-q'])
            subprocess.check_call([git_exe, '-C', str(checkout), 'config', 'core.autocrlf', 'false'])
            subprocess.check_call([git_exe, '-C', str(checkout), 'config', 'user.name', 'Fixture'])
            subprocess.check_call([git_exe, '-C', str(checkout), 'config', 'user.email', 'fixture@example.invalid'])
            (checkout / 'hello.txt').write_bytes(b'clean\n')
            subprocess.check_call([git_exe, '-C', str(checkout), 'add', 'hello.txt'])
            subprocess.check_call([git_exe, '-C', str(checkout), 'commit', '-qm', 'Initial'])
            commit = subprocess.check_output([git_exe, '-C', str(checkout), 'rev-parse', 'HEAD']).decode().strip()

            trojan = checkout / ('trojan-git.cmd' if os.name == 'nt' else 'trojan-git')
            trojan.write_bytes(b'@echo off\r\nexit /b 99\r\n' if os.name == 'nt' else b'#!/bin/sh\nexit 99\n')
            if os.name != 'nt':
                trojan.chmod(0o755)
            (checkout / '.local').mkdir()
            (checkout / '.local/host-tools.json').write_text(
                json.dumps({'git_exe': str(trojan)}) + '\n',
                encoding='utf-8',
            )

            env_no_git = {k: v for k, v in os.environ.items() if k != 'BOILER_GIT_EXE'}
            with mock.patch.object(os, 'environ', env_no_git), \
                 mock.patch.object(trusted_git, 'ROOT', empty_host_root), \
                 mock.patch.object(trusted_git.os, 'name', 'nt'):
                with self.assertRaisesRegex(ValueError, 'bare PATH lookup is disabled'):
                    trusted_git.read_commit_tree_entries(checkout, commit)
                with self.assertRaisesRegex(ValueError, 'bare PATH lookup is disabled'):
                    trusted_git.read_commit_blobs(checkout, commit, ['hello.txt'])

            with mock.patch.object(os, 'environ', dict(env_no_git, BOILER_GIT_EXE=git_exe)), \
                 mock.patch.object(trusted_git, 'ROOT', empty_host_root):
                blobs = trusted_git.read_commit_blobs(checkout, commit, ['hello.txt'])
                self.assertEqual(blobs['hello.txt'], b'clean\n')

    def test_batch_commit_blobs_matches_committed_bytes_and_enforces_exact_tree(self):
        git_exe = trusted_git.resolve_git_executable()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            def git(*args: str) -> str:
                return subprocess.check_output([git_exe, '-C', str(repo), *args], stderr=subprocess.PIPE).decode().strip()
            git('init', '-q')
            git('config', 'core.autocrlf', 'false')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            (repo / 'alpha.txt').write_bytes(b'line1\nline2\n')
            (repo / 'nested').mkdir()
            (repo / 'nested/beta.bin').write_bytes(b'\x00\xffboiler\n')
            git('add', '.')
            git('commit', '-qm', 'Initial')
            commit = git('rev-parse', 'HEAD')
            # Mutate working copy to confirm batch reader reads exact committed blobs.
            (repo / 'alpha.txt').write_bytes(b'dirty')
            blobs = trusted_git.read_commit_blobs(
                repo, commit, ['alpha.txt', 'nested/beta.bin'], git_exe=git_exe, require_exact_tree=True
            )
            self.assertEqual(blobs['alpha.txt'], b'line1\nline2\n')
            self.assertEqual(blobs['nested/beta.bin'], b'\x00\xffboiler\n')
            with self.assertRaisesRegex(ValueError, 'whitelist'):
                trusted_git.read_commit_blobs(repo, commit, ['alpha.txt'], git_exe=git_exe, require_exact_tree=True)


if __name__ == '__main__':
    unittest.main()
