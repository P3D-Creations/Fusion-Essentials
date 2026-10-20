# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Start / Stop / Restart of one add-in (addinManager/reload.py), judged by isRunning.

The verdict is the state Fusion reports afterwards, not the bool stop()/run() returned: run() can
report False for an add-in that does start, and isRunning can lag a moment behind. Reload All used
to call exactly that case a failure ("1 FAILED" with the reason only in a hidden log).
"""

import importlib
import os
import sys
import types

import pytest

from conftest import install_mock_adsk

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PKG = 'feaddinactions'


@pytest.fixture(scope='module')
def reload():
    install_mock_adsk()

    def package(name, path=None):
        module = types.ModuleType(name)
        module.__path__ = [path] if path else []
        sys.modules[name] = module
        return module

    package(_PKG, REPO_ROOT)
    lib = package(f'{_PKG}.lib')
    futil = types.ModuleType(f'{_PKG}.lib.fusion360utils')
    futil.log = lambda *a, **k: None
    futil.handle_error = lambda *a, **k: None
    lib.fusion360utils = futil
    sys.modules[futil.__name__] = futil
    package(f'{_PKG}.commands', os.path.join(REPO_ROOT, 'commands'))
    package(f'{_PKG}.commands.addinManager', os.path.join(REPO_ROOT, 'commands', 'addinManager'))
    module = importlib.import_module(f'{_PKG}.commands.addinManager.reload')
    module.SETTLE_S = 0.3
    return module


class FakeScript:
    """A Script whose run()/stop() return value and isRunning lag are set per test."""

    def __init__(self, running=False, run_returns=True, stop_returns=True, starts=True,
                 stops=True, lag_reads=0, name='Dev', folder='/nowhere/Dev', id=None, on_stop=None):
        self.name, self.folder, self.id, self._on_stop = name, folder, id or folder, on_stop
        self._running, self._run_returns, self._stop_returns = running, run_returns, stop_returns
        self._starts, self._stops, self._lag = starts, stops, lag_reads
        self._pending = None
        self.calls = []

    @property
    def isRunning(self):
        if self._pending is not None:
            if self._lag > 0:
                self._lag -= 1
            else:
                self._running, self._pending = self._pending, None
        return self._running

    def run(self, _wait):
        self.calls.append('run')
        if self._starts:
            self._pending = True
        return self._run_returns

    def stop(self):
        self.calls.append('stop')
        if self._on_stop:
            self._on_stop()
        if self._stops:
            self._pending = False
        return self._stop_returns


def test_run_returning_false_but_starting_is_success(reload):
    ok, message = reload.start_script(FakeScript(run_returns=False))
    assert ok, message


def test_a_slow_start_is_waited_for(reload):
    ok, message = reload.start_script(FakeScript(lag_reads=3))
    assert ok, message


def test_an_addin_that_never_starts_fails_and_says_so(reload):
    ok, message = reload.start_script(FakeScript(starts=False, run_returns=False))
    assert not ok
    assert 'did not start' in message and 'Dev' in message


def test_stop_is_verified(reload):
    ok, message = reload.stop_script(FakeScript(running=True, stops=False))
    assert not ok and 'still running' in message


def test_restart_stops_then_starts(reload):
    script = FakeScript(running=True, run_returns=False)
    ok, message = reload.reload_script(script)
    assert ok, message
    assert script.calls == ['stop', 'run']


def test_restart_does_not_start_when_stop_failed(reload):
    script = FakeScript(running=True, stops=False)
    ok, _ = reload.reload_script(script)
    assert not ok
    assert script.calls == ['stop']


def test_purge_matches_a_symlinked_addins_real_path(reload, tmp_path):
    real = tmp_path / 'real'
    real.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(real)
    fake = types.ModuleType('fe_link_probe_mod')
    fake.__file__ = str(real / 'mod.py')
    sys.modules['fe_link_probe_mod'] = fake
    assert reload.purge_modules_under(str(link)) == 1
    assert 'fe_link_probe_mod' not in sys.modules


def _fake_module(monkeypatch, name, file):
    module = types.ModuleType(name)
    module.__file__ = file
    monkeypatch.setitem(sys.modules, name, module)


def test_a_purge_never_removes_this_add_ins_own_modules(reload, tmp_path, monkeypatch):
    # Purging a folder that holds Fusion-Essentials (or links to it) must keep the running code.
    monkeypatch.setattr(reload, 'SELF_ROOT', str(tmp_path / 'FE'))
    _fake_module(monkeypatch, 'fe_probe_self', str(tmp_path / 'FE' / 'commands' / 'x.py'))
    _fake_module(monkeypatch, 'fe_probe_other', str(tmp_path / 'Other' / 'y.py'))
    assert reload.purge_modules_under(str(tmp_path)) == 1
    assert 'fe_probe_self' in sys.modules and 'fe_probe_other' not in sys.modules
    assert reload.purge_modules_under(str(tmp_path), allow_self=True) == 1
    assert 'fe_probe_self' not in sys.modules


def test_reload_all_defers_self_reached_through_a_link(reload, tmp_path, monkeypatch):
    real = tmp_path / 'Fusion-Essentials'
    real.mkdir()
    link = tmp_path / 'AddIns-link'
    link.symlink_to(real)
    deferred = []
    monkeypatch.setattr(reload, '_schedule_self_reload', lambda folder: deferred.append(folder) or True)
    self_row = FakeScript(running=True, name='Fusion-Essentials', folder=str(link))
    other = FakeScript(running=True, name='Other', folder=str(tmp_path / 'Other'))

    result = reload.reload_all([self_row, other], str(real), scan_roots={})

    assert self_row.calls == []                     # never stopped or purged inline
    assert other.calls == ['stop', 'run']
    assert result['self_deferred'] is True and deferred == [str(real)]


def test_reload_all_skips_shipped_add_ins_without_stopping_them(reload):
    shipped = FakeScript(running=True, name='parts4cad', folder='',
                         id='_INTERNAL_ADDINS_PATH_/parts4cad/parts4cad.py')
    user = FakeScript(running=True, name='Mine', folder='/Users/me/Mine')

    result = reload.reload_all([shipped, user], '/elsewhere/Fusion-Essentials', scan_roots={})

    assert shipped.calls == [] and result['skipped'] == ['parts4cad']
    assert user.calls == ['stop', 'run'] and result['reloaded'] == ['Mine: reloaded']


def test_a_click_that_arrives_mid_reload_is_refused(reload):
    # wait_running pumps events, so a second action can arrive while the first is running.
    other = FakeScript(running=True, name='Other')
    inner = []
    first = FakeScript(running=True, on_stop=lambda: inner.append(reload.reload_script(other)))

    ok, _message = reload.reload_script(first)

    assert ok is True
    assert inner == [(False, reload.BUSY_MESSAGE)] and other.calls == []
    assert reload.reload_all([first], '/x', scan_roots={})['busy'] is False


@pytest.fixture
def check_rig(reload, monkeypatch):
    """A fresh app and a captured Timer, so a scheduled start check can be fired by hand."""
    from unittest.mock import Mock
    app, timers = Mock(), []

    class Timer:
        def __init__(self, delay, fire):
            self.delay, self.fire, self.daemon = delay, fire, False
            timers.append(self)

        def start(self):
            pass
    monkeypatch.setattr(reload, 'app', app)
    monkeypatch.setattr(reload.threading, 'Timer', Timer)
    return app, timers


def test_a_self_restart_whose_run_returned_false_fails_at_once(reload, check_rig):
    app, timers = check_rig
    script = FakeScript(running=True, starts=False, run_returns=False, name='Fusion-Essentials')
    ok, message = reload.restart_self('/x/FE', find=lambda folder: (script, ''), settle_s=0.1)
    assert ok is False and 'did not start again' in message and 'run returned False' in message
    assert script.calls == ['stop', 'run'] and timers == []


def test_a_slow_self_restart_is_starting_and_checked_later(reload, check_rig, monkeypatch):
    app, timers = check_rig
    script = FakeScript(running=True, starts=False, name='Fusion-Essentials')
    ok, message = reload.restart_self('/x/FE', find=lambda folder: (script, ''), settle_s=0.1)
    assert (ok, message) == (True, 'Fusion-Essentials is starting again (run returned True).')
    [timer] = timers
    assert timer.delay == reload.SELF_START_CHECK_S and timer.daemon is True
    handler = app.registerCustomEvent.return_value.add.call_args[0][0]

    monkeypatch.setattr(reload, 'SELF_START_CHECK_S', 0.01)    # the fire waits this long for notify
    timer.fire()                                    # the timer thread: fires the event, no UI
    app.fireCustomEvent.assert_called_once_with(reload._SELF_START_CHECK_EVENT_ID)
    assert not app.userInterface.messageBox.called and not app.log.called

    handler.notify(None)                            # the main thread: still not running -> failure
    [(shown, _title)] = [c.args for c in app.userInterface.messageBox.call_args_list]
    assert 'did not start again' in shown and 'not running after' in shown


def test_a_self_restart_that_came_up_by_the_check_reports_nothing(reload, check_rig):
    app, timers = check_rig
    script = FakeScript(running=True, starts=False, name='Fusion-Essentials')
    ok, message = reload.restart_self('/x/FE', find=lambda folder: (script, ''), settle_s=0.1)
    assert ok is True and 'is starting again' in message and len(timers) == 1
    script._running = True                          # it comes up before the check fires
    app.registerCustomEvent.return_value.add.call_args[0][0].notify(None)
    assert not app.userInterface.messageBox.called


def test_a_self_restart_whose_stop_fails_never_runs_it(reload):
    script = FakeScript(running=True, stops=False, name='Fusion-Essentials')
    ok, message = reload.restart_self('/x/FE', find=lambda folder: (script, ''), settle_s=0.1)
    assert ok is False and 'did not stop' in message
    assert script.calls == ['stop']


def test_a_self_restart_that_comes_back_is_confirmed(reload, check_rig):
    _app, timers = check_rig
    script = FakeScript(running=True, name='Fusion-Essentials')
    assert reload.restart_self('/x/FE', find=lambda folder: (script, ''), settle_s=0.1) == (
        True, 'Fusion-Essentials restarted.')
    assert timers == []


def test_a_second_restart_request_does_not_schedule_a_second_restart(reload, monkeypatch):
    timers = []

    class Timer:
        def __init__(self, delay, fire):
            timers.append(fire)

        def start(self):
            pass
    monkeypatch.setattr(reload.threading, 'Timer', Timer)
    monkeypatch.setattr(reload, '_self_reload_pending', False)
    assert reload._schedule_self_reload('/x/FE') is True
    assert reload._schedule_self_reload('/x/FE') is True
    assert len(timers) == 1
