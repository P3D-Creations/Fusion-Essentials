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
import sys
import threading
import time
import types
import zipfile
from unittest.mock import Mock

import pytest

from conftest import install_mock_adsk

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

    @pytest.mark.parametrize('remote, local, newer', [
        ('1.2.3', '1.2.3-rc1', True), ('1.2.3-rc1', '1.2.3', False),
        ('1.2.3-rc2', '1.2.3-rc1', True), ('1.2.3-rc10', '1.2.3-rc9', True),
        ('1.2.3-beta', '1.2.3-alpha', True), ('1.2.3-rc1', '1.2.3-rc1', False),
        ('1.2.3-rc1', '1.2.2', True), ('1.2.3+build7', '1.2.3', False),
    ])
    def test_a_pre_release_sorts_before_its_release(self, remote, local, newer):
        assert updater.is_newer(remote, local) is newer

    def test_an_unreadable_local_version_is_unknown_not_equal(self):
        assert updater.parse_version('garbage') is None
        assert updater.is_newer('0.0.1', 'garbage') is True

    def test_an_unreadable_release_version_is_refused(self):
        with pytest.raises(ValueError, match="'latest' is not a version number"):
            updater.is_newer('latest', '1.0.0')

    def test_installed_version_reads_the_manifest(self, tmp_path):
        assert updater.installed_version(str(_install(tmp_path, '1.4.2'))) == '1.4.2'

    def test_the_manifest_is_chosen_by_its_exact_name(self, tmp_path):
        root = _install(tmp_path, '1.0.0')
        # Sorts before the real one, so a first-by-name choice would read this file.
        (root / 'AAA-stray.manifest').write_text(json.dumps({'version': '9.9.9'}))
        assert updater.installed_version(str(root)) == '1.0.0'

    def test_a_folder_without_its_named_manifest_has_no_version(self, tmp_path):
        root = tmp_path / 'Somewhere'
        root.mkdir()
        (root / 'other.manifest').write_text(json.dumps({'version': '9.9.9'}))
        assert updater.installed_version(str(root)) == ''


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

    def test_the_asset_is_chosen_by_its_exact_name(self):
        payload = {'tag_name': 'v1.2.0', 'zipball_url': 'zipball',
                   'assets': [{'name': 'debug-symbols.zip', 'browser_download_url': 'wrong'},
                              {'name': updater.RELEASE_ASSET, 'browser_download_url': 'right'}]}
        release = updater.latest_release(get=lambda url, accept=None: json.dumps(payload).encode())
        assert release['zip_url'] == 'right'

    def test_an_unexpected_zip_asset_is_not_installed(self):
        payload = {'tag_name': 'v1.2.0', 'zipball_url': 'zipball',
                   'assets': [{'name': 'Other-Thing.zip', 'browser_download_url': 'wrong'}]}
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

    def test_a_damaged_archive_is_refused_before_anything_is_unpacked(self, tmp_path):
        root = _install(tmp_path)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_STORED) as archive:
            archive.writestr('a/Fusion-Essentials.manifest', '{"version": "2.0.0"}')
            archive.writestr('a/commands/__init__.py', 'PAYLOAD_BYTES_HERE')
        # Same length, different bytes: the stored CRC no longer matches the member's data.
        damaged = buffer.getvalue().replace(b'PAYLOAD_BYTES_HERE', b'PAYLOAD_BYTES_HERX')
        with pytest.raises(ValueError, match='damaged'):
            updater.stage(damaged, str(root))
        assert not os.path.exists(str(root) + '.staging')
        assert updater.installed_version(str(root)) == '1.0.0'

    def test_swap_with_nothing_staged_raises_and_changes_nothing(self, tmp_path):
        root = _install(tmp_path)
        with pytest.raises(updater.InstallError, match='Nothing was changed'):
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


def _tree(folder):
    """{relative path: text} of every file under 'folder'."""
    found = {}
    for current, _dirs, files in os.walk(folder):
        for name in files:
            path = os.path.join(current, name)
            with open(path, encoding='utf-8') as f:
                found[os.path.relpath(path, folder).replace(os.sep, '/')] = f.read()
    return found


def _renames_failing(monkeypatch, install, fail_on):
    """Make updater._rename refuse the live folder itself (as Windows does for a running add-in)
    and raise OSError(message) for each (source, destination) pair in 'fail_on'."""
    real = updater._rename

    def rename(src, dst):
        if os.path.abspath(src) == os.path.abspath(str(install)):
            raise PermissionError(13, 'in use', src)
        for (s, d), message in fail_on.items():
            if os.path.abspath(src) == os.path.abspath(s) and os.path.abspath(dst) == os.path.abspath(d):
                raise OSError(message)
        return real(src, dst)
    monkeypatch.setattr(updater, '_rename', rename)


class TestSwapWhenTheFolderCannotBeRenamed:
    def test_the_contents_are_swapped_whole_and_dropped_files_are_removed(self, tmp_path, monkeypatch):
        root = _install(tmp_path)
        (root / 'obsolete.py').write_text('GONE = True\n')
        updater.stage(_release_zip(), str(root))
        _renames_failing(monkeypatch, root, {})

        previous = updater.swap_in(str(root))

        assert _tree(root) == {'Fusion-Essentials-P3D.manifest': json.dumps({'version': '2.0.0'}),
                               'Fusion-Essentials-P3D.py': 'NEW = True\n',
                               'commands/__init__.py': ''}
        assert _tree(previous)['obsolete.py'] == 'GONE = True\n'
        assert not os.path.exists(str(root) + '.staging')
        assert not os.path.exists(str(root) + '.outgoing')

    def test_a_failure_part_way_puts_every_installed_file_back(self, tmp_path, monkeypatch):
        root = _install(tmp_path)
        (root / 'obsolete.py').write_text('GONE = True\n')
        before = _tree(root)
        staging = updater.stage(_release_zip(), str(root))
        # A file only the release has, moved in before 'commands' fails: it must come out again.
        with open(os.path.join(staging, 'NEW_ONLY.py'), 'w', encoding='utf-8') as f:
            f.write('NEW = True\n')
        _renames_failing(monkeypatch, root, {
            (os.path.join(staging, 'commands'), os.path.join(str(root), 'commands')): 'disk full'})

        with pytest.raises(updater.InstallError, match='disk full.*put back, so nothing was changed'):
            updater.swap_in(str(root))

        assert _tree(root) == before

    def test_a_failed_put_back_names_both_errors_and_both_folders(self, tmp_path, monkeypatch):
        root = _install(tmp_path)
        staging = updater.stage(_release_zip(), str(root))
        outgoing = str(root) + '.outgoing'
        _renames_failing(monkeypatch, root, {
            (os.path.join(staging, 'commands'), os.path.join(str(root), 'commands')): 'disk full',
            (os.path.join(outgoing, 'commands'), os.path.join(str(root), 'commands')): 'locked'})

        with pytest.raises(updater.InstallError) as raised:
            updater.swap_in(str(root))

        message = str(raised.value)
        assert 'disk full' in message and 'locked' in message
        assert str(root) in message and str(root) + '.previous' in message and outgoing in message
        assert os.path.isdir(outgoing)              # the files moved out are kept, not discarded


class TestSwapRollbackWhenTheFolderCanBeRenamed:
    def test_a_failed_put_back_names_both_errors_and_where_the_install_is(self, tmp_path, monkeypatch):
        root = _install(tmp_path)
        staging = updater.stage(_release_zip(), str(root))
        previous = str(root) + '.previous'
        real = updater._rename

        def rename(src, dst):
            if src == staging:
                raise OSError('move in refused')
            if src == previous:
                raise OSError('move back refused')
            return real(src, dst)
        monkeypatch.setattr(updater, '_rename', rename)

        with pytest.raises(updater.InstallError) as raised:
            updater.swap_in(str(root))

        message = str(raised.value)
        assert 'move in refused' in message and 'move back refused' in message
        assert f'{root} is missing' in message and previous in message

    def test_a_failed_move_in_puts_the_install_back(self, tmp_path, monkeypatch):
        root = _install(tmp_path)
        staging = updater.stage(_release_zip(), str(root))
        real = updater._rename

        def rename(src, dst):
            if src == staging:
                raise OSError('move in refused')
            return real(src, dst)
        monkeypatch.setattr(updater, '_rename', rename)

        with pytest.raises(updater.InstallError, match='put back'):
            updater.swap_in(str(root))
        assert updater.installed_version(str(root)) == '1.0.0'


class TestTheLock:
    def test_a_second_holder_is_refused_until_the_first_lets_go(self, tmp_path):
        lock = str(tmp_path / 'update.lock')
        with updater.exclusive(lock) as first:
            with updater.exclusive(lock) as second:
                assert (first, second) == (True, False)
        with updater.exclusive(lock) as again:
            assert again is True
        assert not os.path.exists(lock)

    def test_two_threads_racing_get_one_lock(self, tmp_path):
        lock = str(tmp_path / 'update.lock')
        barrier = threading.Barrier(8)
        held = []

        def contend():
            barrier.wait()
            with updater.exclusive(lock) as got:
                held.append(got)
                time.sleep(0.05)
        threads = [threading.Thread(target=contend) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert held.count(True) == 1 and held.count(False) == 7

    def test_a_lock_left_by_a_crash_is_taken_over(self, tmp_path):
        lock = tmp_path / 'update.lock'
        lock.write_text('12345')
        old = time.time() - updater.LOCK_STALE_S - 5
        os.utime(lock, (old, old))
        with updater.exclusive(str(lock)) as held:
            assert held is True


class TestStateFile:
    def test_a_failed_write_leaves_the_file_as_it_was(self, tmp_path):
        path = str(tmp_path / 'state.json')
        assert updater.save_state(path, last_check=1.0) == ''
        reason = updater.save_state(path, last_check=object())
        assert 'could not be written' in reason
        assert updater.load_state(path) == {'last_check': 1.0}
        assert os.listdir(str(tmp_path)) == ['state.json']      # no temp file left behind

    def test_concurrent_writers_lose_no_key(self, tmp_path):
        path = str(tmp_path / 'state.json')
        barrier = threading.Barrier(16)

        def write(i):
            barrier.wait()
            assert updater.save_state(path, **{f'k{i}': i}) == ''
        threads = [threading.Thread(target=write, args=(i,)) for i in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert updater.load_state(path) == {f'k{i}': i for i in range(16)}

    @pytest.mark.parametrize('state, due', [
        ({}, True), ({'last_check': 'not a time'}, True), ({'last_check': None}, True),
        ({'last_check': 2000.0}, True),                     # in the future: the clock was set back
        ({'last_check': 1000.0 - 100}, True),              # exactly the interval: due
        ({'last_check': 1000.0 - 99}, False),
    ])
    def test_is_due(self, state, due):
        assert updater.is_due(state, 100, 1000.0) is due


@pytest.fixture
def wiring(tmp_path, monkeypatch):
    """The REAL autoUpdate/entry.py over a mock Fusion; settings, state and lock under tmp_path."""
    install_mock_adsk()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    pkg = 'feautoupdatewiring'

    def package(name, paths=()):
        module = types.ModuleType(name)
        module.__path__ = list(paths)
        monkeypatch.setitem(sys.modules, name, module)
        return module

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        return module

    root = package(pkg, [REPO_ROOT])
    logged = []
    futil = types.ModuleType(f'{pkg}.lib.fusion360utils')
    futil.log = lambda message, *a, **k: logged.append((threading.current_thread().name, message))
    futil.handle_error = lambda *a, **k: None
    futil.add_handler = lambda *a, **k: None
    package(f'{pkg}.lib').fusion360utils = futil
    monkeypatch.setitem(sys.modules, futil.__name__, futil)
    root.config = load(f'{pkg}.config', os.path.join(REPO_ROOT, 'config.py'))
    root.shared_state = load(f'{pkg}.shared_state', os.path.join(REPO_ROOT, 'shared_state.py'))
    package(f'{pkg}.commands', [os.path.join(REPO_ROOT, 'commands')])
    gen = types.ModuleType(f'{pkg}.commands.genPanels.entry')
    package(f'{pkg}.commands.genPanels').entry = gen
    monkeypatch.setitem(sys.modules, gen.__name__, gen)
    package(f'{pkg}.commands.autoUpdate', [os.path.join(REPO_ROOT, 'commands', 'autoUpdate')])
    entry = load(f'{pkg}.commands.autoUpdate.entry',
                 os.path.join(REPO_ROOT, 'commands', 'autoUpdate', 'entry.py'))
    assert entry.STATE_FILE.startswith(str(tmp_path))      # never the user's real state file
    monkeypatch.setattr(entry, 'app', Mock())
    return types.SimpleNamespace(entry=entry, updater=entry.updater, logged=logged)


def _fired(wiring):
    (event_id, payload), _kw = wiring.entry.app.fireCustomEvent.call_args
    return json.loads(payload)


class TestTheCheckWiring:
    def test_a_failed_check_records_no_check_time(self, wiring, monkeypatch):
        def offline():
            raise RuntimeError('network is unreachable')
        monkeypatch.setattr(wiring.updater, 'latest_release', offline)
        result = wiring.entry.run_check({'logs': []}, manual=False)
        assert result['kind'] == 'error' and 'unreachable' in result['error']
        assert 'last_check' not in wiring.updater.load_state(wiring.entry.STATE_FILE)
        assert wiring.entry._due() is True

    def test_a_finished_check_records_its_time(self, wiring, monkeypatch):
        monkeypatch.setattr(wiring.updater, 'latest_release', lambda: None)
        result = wiring.entry.run_check({'logs': []}, manual=False, now=lambda: 1234.5)
        assert result['kind'] == 'none'
        assert wiring.updater.load_state(wiring.entry.STATE_FILE)['last_check'] == 1234.5

    def test_a_corrupt_check_time_reads_as_never_checked(self, wiring):
        with open(wiring.entry.STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump({'last_check': 'yesterday'}, f)
        assert wiring.entry._due() is True

    def test_the_worker_thread_never_logs(self, wiring, monkeypatch):
        def offline():
            raise RuntimeError('network is unreachable')
        monkeypatch.setattr(wiring.updater, 'latest_release', offline)
        worker = threading.Thread(target=wiring.entry._worker, args=(True,), name='worker-under-test')
        worker.start()
        worker.join()
        assert wiring.logged == []
        result = _fired(wiring)
        assert result['kind'] == 'error'
        assert any('check failed' in line and 'unreachable' in line for line in result['logs'])

    def test_a_check_while_another_holds_the_lock_reports_busy(self, wiring, monkeypatch):
        calls = []
        monkeypatch.setattr(wiring.updater, 'latest_release', lambda: calls.append(1))
        with wiring.updater.exclusive(wiring.entry.LOCK_FILE) as held:
            assert held is True
            wiring.entry._worker(True)
        assert _fired(wiring)['kind'] == 'busy'
        assert calls == []

    def test_an_install_while_a_check_runs_changes_nothing(self, wiring):
        message = wiring.entry.install_message('2.0.0', held=False)
        assert 'Nothing was changed' in message and message.endswith('Try again in a moment.')
