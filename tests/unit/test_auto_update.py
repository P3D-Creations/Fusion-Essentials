# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The self-updater's pure engine (commands/autoUpdate/updater.py).

What must hold: a version is only "newer" when it really is; a release archive can never write
outside its staging folder; the installed folder is swapped whole (old kept as .previous); and a git
checkout or a symlinked dev install is never touched.
"""

import importlib.util
import io
import json
import os
import zipfile

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_spec = importlib.util.spec_from_file_location(
    'fe_updater', os.path.join(REPO_ROOT, 'commands', 'autoUpdate', 'updater.py'))
updater = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(updater)


def _zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def _release_zip(version='2.0.0', top='P3D-Creations-Fusion-Essentials-abc123'):
    return _zip({
        f'{top}/Fusion-Essentials.manifest': json.dumps({'version': version}),
        f'{top}/Fusion-Essentials.py': 'NEW = True\n',
        f'{top}/commands/__init__.py': '',
    })


def _install(tmp_path, version='1.0.0', name='Fusion-Essentials-P3D'):
    root = tmp_path / name
    (root / 'commands').mkdir(parents=True)
    (root / f'{name}.manifest').write_text(json.dumps({'version': version}))
    (root / f'{name}.py').write_text('OLD = True\n')
    return root


class TestVersions:
    @pytest.mark.parametrize('remote, local, newer', [
        ('1.0.1', '1.0.0', True), ('v1.1', '1.0.9', True), ('2.0.0', '10.0.0', False),
        ('1.0.0', '1.0.0', False), ('1.0', '1.0.0', False), ('1.0.0', '', True),
        ('2026.10.17', '2026.9.30', True), ('1.2.0-beta', '1.1.9', True),
    ])
    def test_is_newer(self, remote, local, newer):
        assert updater.is_newer(remote, local) is newer

    def test_installed_version_reads_the_manifest(self, tmp_path):
        assert updater.installed_version(str(_install(tmp_path, '1.4.2'))) == '1.4.2'


class TestLatestRelease:
    def test_prefers_a_zip_asset(self):
        payload = {'tag_name': 'v1.2.0', 'html_url': 'page', 'body': 'notes',
                   'zipball_url': 'zipball',
                   'assets': [{'name': 'Fusion-Essentials-P3D.zip', 'browser_download_url': 'asset'}]}
        release = updater.latest_release(get=lambda url, accept=None: json.dumps(payload).encode())
        assert release == {'version': '1.2.0', 'zip_url': 'asset', 'page': 'page', 'notes': 'notes'}

    def test_falls_back_to_the_zipball(self):
        payload = {'tag_name': '1.2.0', 'zipball_url': 'zipball', 'assets': []}
        release = updater.latest_release(get=lambda url, accept=None: json.dumps(payload).encode())
        assert release['zip_url'] == 'zipball'

    def test_no_releases_is_none(self):
        def missing(url, accept=None):
            raise RuntimeError('HTTP Error 404: Not Found')
        assert updater.latest_release(get=missing) is None


class TestStageAndSwap:
    def test_stage_then_swap_replaces_the_install_and_keeps_the_old(self, tmp_path):
        root = _install(tmp_path)
        staged = updater.stage(_release_zip(), str(root))
        # Entry files are renamed to the install folder's name, as Fusion requires.
        assert sorted(os.listdir(staged)) == ['Fusion-Essentials-P3D.manifest',
                                              'Fusion-Essentials-P3D.py', 'commands']
        assert (root / 'Fusion-Essentials-P3D.py').read_text() == 'OLD = True\n'   # live untouched

        previous = updater.swap_in(str(root))
        assert (root / 'Fusion-Essentials-P3D.py').read_text() == 'NEW = True\n'
        assert updater.installed_version(str(root)) == '2.0.0'
        assert open(os.path.join(previous, 'Fusion-Essentials-P3D.py')).read() == 'OLD = True\n'
        assert not os.path.exists(str(root) + '.staging')

    def test_zip_slip_is_refused(self, tmp_path):
        root = _install(tmp_path)
        evil = _zip({'../../escape.txt': 'x', 'a/commands/__init__.py': '',
                     'a/x.manifest': '{}'})
        with pytest.raises(ValueError):
            updater.stage(evil, str(root))
        assert not (tmp_path / 'escape.txt').exists()

    def test_an_archive_without_the_addin_is_refused(self, tmp_path):
        root = _install(tmp_path)
        with pytest.raises(ValueError):
            updater.stage(_zip({'readme.txt': 'hi'}), str(root))
        assert updater.installed_version(str(root)) == '1.0.0'

    def test_swap_with_nothing_staged_raises_and_changes_nothing(self, tmp_path):
        root = _install(tmp_path)
        with pytest.raises(ValueError):
            updater.swap_in(str(root))
        assert updater.installed_version(str(root)) == '1.0.0'


class TestNeverTouchADevInstall:
    def test_git_checkout_is_blocked(self, tmp_path):
        root = _install(tmp_path)
        (root / '.git').mkdir()
        assert 'git' in updater.self_update_blocker(str(root))

    def test_symlinked_install_is_blocked(self, tmp_path):
        real = _install(tmp_path, name='real')
        link = tmp_path / 'Fusion-Essentials-P3D'
        link.symlink_to(real)
        assert 'symlink' in updater.self_update_blocker(str(link))

    def test_plain_install_is_allowed(self, tmp_path):
        assert updater.self_update_blocker(str(_install(tmp_path))) == ''
