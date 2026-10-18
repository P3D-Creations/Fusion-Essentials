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
                 stops=True, lag_reads=0):
        self.name, self.folder = 'Dev', '/nowhere/Dev'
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
