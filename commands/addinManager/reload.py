# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Reload one or many add-ins: stop -> purge cached modules -> run, with self handled last.

The stop/run pair alone reloads NOTHING - Fusion caches the add-in's Python modules, so run() just
re-imports the stale objects. The fix (verified in mcpServer/tools/sys_reload_addin.py) is to purge
the target's modules from sys.modules BETWEEN stop and run. That purge must be scoped to each target
add-in's own folder, so this generalises it with a per-root purge.

SELF IS SPECIAL
    Reloading Fusion-Essentials itself tears down the very code running this loop, so it cannot be
    done inline. Other add-ins reload inline; Fusion-Essentials (if asked) is deferred to a custom
    event that fires after this returns - the same reason sys_reload_addin defers. Self is found by
    resolved path (a dev symlink and its target are the same add-in), and an inline purge never
    removes this add-in's own modules, whatever folder it was asked to purge. A self-restart whose
    run returned True but is not running yet is checked again SELF_START_CHECK_S later.

HONEST RESULTS
    The verdict is isRunning, re-read afterwards - not the bool stop()/run() return. Fusion can
    report run() as False for an add-in that does start, and an add-in can take a moment to show as
    running, so the state is polled briefly (wait_running) before anything is called a failure. An
    add-in that did not reach the wanted state is a failure, and the message says which and why.

ONE AT A TIME
    wait_running pumps Fusion's events, so a second click can arrive mid-reload. Every entry point
    holds a busy flag; a call that finds it set is refused with that reason instead of running.
"""

import os
import posixpath
import sys
import threading
import time
import traceback

import adsk.core

from ...lib import fusion360utils as futil
from . import classify

app = adsk.core.Application.get()

#: Namespaced; distinct from the MCP server's reload event and the Backup scheduler's tick event.
_SELF_RELOAD_EVENT_ID = 'GTF_Fusion-Essentials.AddinManager.SelfReload'
_SELF_RELOAD_DELAY_S = 0.5

_self_event = None
_self_handler = None
_self_script_folder = None
_self_reload_pending = False

#: A self-restart not yet running at the settle is looked at again on this event, this much later.
_SELF_START_CHECK_EVENT_ID = 'GTF_Fusion-Essentials.AddinManager.SelfStartCheck'
SELF_START_CHECK_S = 30.0

#: The Fusion-Essentials root (this file is <root>/commands/addinManager/reload.py).
SELF_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_busy = False
BUSY_MESSAGE = 'Another add-in reload is still running. Wait for it to finish, then try again.'

#: Messages from timer threads, which must not call into adsk; logged on the next main-thread call.
_deferred_logs = []


def _roots_of(path):
    """The normalised folder as written and with links resolved (a dev symlink records either)."""
    return {r for r in (_norm(path), _norm(_realpath(path))) if r}


def _under_any(file, roots):
    normalised = {_norm(file), _norm(_realpath(file))}
    return any(f == r or f.startswith(r + '/') for f in normalised for r in roots)


def purge_modules_under(root: str, allow_self: bool = False) -> int:
    """Delete from sys.modules every loaded module whose file lives under 'root'. Returns the count.

    Never touches adsk.*, the stdlib, or another add-in: a module with no __file__ is skipped, and
    only files genuinely under 'root' are removed. Fusion-Essentials' own modules are kept unless
    'allow_self' (only the deferred self-reload passes it), so a reload of a folder that holds or
    links to this add-in cannot pull the running code out from under itself.
    """
    if not root:
        return 0
    roots = _roots_of(root)
    own = set() if allow_self else _roots_of(SELF_ROOT)
    to_remove = []
    for name, module in list(sys.modules.items()):
        file = getattr(module, '__file__', None)
        if not file or not _under_any(file, roots):
            continue
        if own and _under_any(file, own):
            continue
        to_remove.append(name)
    for name in to_remove:
        del sys.modules[name]
    return len(to_remove)


def is_self_folder(folder, self_folder) -> bool:
    """Whether 'folder' is Fusion-Essentials, compared as written and with links resolved."""
    mine = _roots_of(self_folder)
    return bool(mine) and bool(_roots_of(folder) & mine)


def _exclusive(action):
    """Run action() with the busy flag held; (False, BUSY_MESSAGE) when another call holds it."""
    global _busy
    if _busy:
        return False, BUSY_MESSAGE
    _busy = True
    try:
        _flush_deferred_logs()
        return action()
    finally:
        _busy = False


def _flush_deferred_logs():
    while _deferred_logs:
        futil.log(_deferred_logs.pop(0), force_console=True)


#: How long a start/stop may take to show in isRunning before it is called a failure.
SETTLE_S = 3.0


def wait_running(script, want: bool, timeout: float = None) -> bool:
    """Poll script.isRunning (pumping Fusion's events) until it equals 'want' or time runs out."""
    deadline = time.monotonic() + (SETTLE_S if timeout is None else timeout)
    while True:
        if _safe(lambda: script.isRunning, not want) == want:
            return True
        if time.monotonic() >= deadline:
            return False
        try:
            adsk.doEvents()
        except Exception:
            pass
        time.sleep(0.05)


def stop_script(script) -> tuple:
    """Stop one add-in and verify it stopped. Returns (ok, message); never raises."""
    return _exclusive(lambda: _stop(script))


def start_script(script, purge: bool = True) -> tuple:
    """Start one add-in (fresh modules by default) and verify it runs. Returns (ok, message)."""
    return _exclusive(lambda: _start(script, purge))


def reload_script(script) -> tuple:
    """Reload one add-in inline: stop -> purge its modules -> run. Returns (ok, message).

    Verifies the effect by re-reading isRunning; a stop/run that leaves the add-in down is a failure,
    not a swallowed success. Never raises - a raise is caught and returned as a failure.
    """
    return _exclusive(lambda: _reload(script))


def _stop(script) -> tuple:
    name = _safe(lambda: script.name, '(unknown)')
    try:
        if not _safe(lambda: script.isRunning, False):
            return True, f'{name}: was not running'
        returned = script.stop()
        if wait_running(script, False):
            return True, f'{name}: stopped'
        return False, f'{name}: still running after stop() (stop returned {returned!r})'
    except Exception as e:
        futil.log(f'Add-in stop failed for {name}\n' + traceback.format_exc())
        return False, f'{name}: stop raised {type(e).__name__}: {e}'


def _start(script, purge: bool = True) -> tuple:
    name = _safe(lambda: script.name, '(unknown)')
    try:
        if _safe(lambda: script.isRunning, False):
            return True, f'{name}: already running'
        purged = purge_modules_under(_safe(lambda: script.folder, '')) if purge else 0
        returned = script.run(False)
        if wait_running(script, True):
            return True, f'{name}: started ({purged} cached module(s) purged)'
        return False, (f'{name}: did not start (run returned {returned!r}) - the add-in\'s own '
                       'run() may have raised; see the Text Commands log')
    except Exception as e:
        futil.log(f'Add-in start failed for {name}\n' + traceback.format_exc())
        return False, f'{name}: run raised {type(e).__name__}: {e}'


def _reload(script) -> tuple:
    name = _safe(lambda: script.name, '(unknown)')
    ok, message = _stop(script)
    if not ok:
        return False, message
    ok, message = _start(script, purge=True)
    if not ok:
        return False, message
    return True, f'{name}: reloaded'


def is_reloadable(path: str, location=None, scan_roots=None) -> bool:
    """Whether an entry is a USER add-in - one we may legitimately stop and start again.

    Fusion's own internal and sample add-ins appear in app.scripts alongside the user's, and they
    refuse stop(). Feeding them to the reload loop turns every one of them into a reported failure,
    which buries the failures that are real: a machine with two user add-ins reporting "11 FAILED"
    is describing Fusion's shipped content, not the user's. Shipped entries are skipped, not tried.
    """
    return not classify.is_shipped(classify.classify(path, location, scan_roots).kind)


def reload_all(scripts, self_folder, include_self=True, scan_roots=None) -> dict:
    """Reload every running USER add-in in 'scripts'. Fusion-Essentials (self_folder) goes last.

    'scripts' may be the whole app.scripts collection; Fusion's shipped internal/sample entries are
    filtered out here (is_reloadable) rather than attempted and counted as failures.

    Returns {'reloaded': [msg...], 'failed': [msg...], 'skipped': [name...], 'self_deferred': bool,
    'busy': bool}. Other add-ins reload inline and their results are collected; self (matched by
    resolved path, so a dev link and its target both count) is never reloaded inline: if present
    and include_self, it is scheduled on a custom event that fires after this returns.
    """
    outcome = {}

    def run():
        outcome.update(_reload_all(scripts, self_folder, include_self, scan_roots))
        return True, ''

    ok, _message = _exclusive(run)
    if not ok:
        return {'reloaded': [], 'failed': [], 'skipped': [], 'self_deferred': False, 'busy': True}
    return outcome


def _reload_all(scripts, self_folder, include_self, scan_roots) -> dict:
    scan_roots = scan_roots if scan_roots is not None else classify.default_scan_roots()
    reloaded, failed, skipped = [], [], []
    self_seen = False

    for script in scripts:
        if not _safe(lambda: script.isRunning, False):
            continue
        folder = _safe(lambda: script.folder, '')
        if self_folder and folder and is_self_folder(folder, self_folder):
            self_seen = True
            continue                    # defer self to the end
        # Same representative path the dialog classifies on: the folder, else the entry id - a
        # shipped entry carries Fusion's magic token there rather than a real folder.
        path = folder or _safe(lambda: script.id, '')
        if not is_reloadable(path, _safe(lambda: script.location, None), scan_roots):
            skipped.append(_safe(lambda: script.name, '(unknown)'))
            continue
        ok, message = _reload(script)
        (reloaded if ok else failed).append(message)

    self_deferred = False
    if include_self and self_seen:
        self_deferred = _schedule_self_reload(self_folder)

    if skipped:
        futil.log(f'Add-in reload: skipped {len(skipped)} add-in(s) shipped with Fusion '
                  f'({", ".join(skipped)})')

    return {'reloaded': reloaded, 'failed': failed, 'skipped': skipped,
            'self_deferred': self_deferred, 'busy': False}


def _schedule_self_reload(self_folder) -> bool:
    """Fire a deferred custom event that reloads Fusion-Essentials after the caller returns."""
    global _self_event, _self_handler, _self_script_folder, _self_reload_pending
    _flush_deferred_logs()
    if _self_reload_pending:
        return True                     # one restart is already on its way; a second would race it
    _self_script_folder = self_folder
    try:
        app.unregisterCustomEvent(_SELF_RELOAD_EVENT_ID)
    except Exception:
        pass
    try:
        _self_event = app.registerCustomEvent(_SELF_RELOAD_EVENT_ID)
        _self_handler = _SelfReloadHandler()
        _self_event.add(_self_handler)
    except Exception:
        futil.handle_error('addinManager._schedule_self_reload')
        return False

    def _fire():
        global _self_reload_pending
        try:
            app.fireCustomEvent(_SELF_RELOAD_EVENT_ID)
        except Exception:
            _self_reload_pending = False
            message = 'Add-in Manager: the Fusion-Essentials restart could not be started.'
            print(message)
            _deferred_logs.append(message)

    _self_reload_pending = True
    threading.Timer(_SELF_RELOAD_DELAY_S, _fire).start()
    return True


class _SelfReloadHandler(adsk.core.CustomEventHandler):
    """Reloads Fusion-Essentials on the main thread, after the triggering call has returned."""

    def notify(self, args):
        global _self_reload_pending
        _self_reload_pending = False
        ok, message = restart_self(_self_script_folder)
        if not ok:
            _report_self_failure(message)


def restart_self(folder, find=None, settle_s=None) -> tuple:
    """Stop Fusion-Essentials, purge its modules, run it, and confirm isRunning. (ok, message)."""
    try:
        script, problem = (find or _find_script_by_folder)(folder)
        if script is None:
            return False, f'Fusion-Essentials could not restart: {problem}'
        script.stop()
        if not _poll_running(script, False, settle_s):
            return False, ('Fusion-Essentials did not stop, so it was not restarted. It is still '
                           'running the code it had loaded.')
        purge_modules_under(folder, allow_self=True)
        returned = script.run(False)
        if _poll_running(script, True, settle_s):
            return True, 'Fusion-Essentials restarted.'
        if returned is not True:
            return False, _not_started(f'run returned {returned!r}')
        if not _schedule_start_check(folder, find):
            return False, ('Fusion-Essentials was not running yet after the restart (run returned '
                           'True), and the later check could not be scheduled. If it does not come '
                           'up, start it from Scripts and Add-Ins.')
        return True, 'Fusion-Essentials is starting again (run returned True).'
    except Exception as e:
        print('Add-in Manager self-restart\n' + traceback.format_exc())
        return False, (f'Fusion-Essentials restart failed ({type(e).__name__}: {e}). Start it from '
                       'Scripts and Add-Ins.')


def _poll_running(script, want, settle_s=None) -> bool:
    """Read isRunning until it equals 'want' or time runs out, without pumping events."""
    deadline = time.monotonic() + (SETTLE_S if settle_s is None else settle_s)
    while True:
        if bool(_safe(lambda: script.isRunning, not want)) == want:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _not_started(why):
    return (f'Fusion-Essentials did not start again after the restart ({why}). Start it from '
            'Scripts and Add-Ins; the Text Commands log may show why.')


def _schedule_start_check(folder, find=None) -> bool:
    """Look at isRunning again SELF_START_CHECK_S from now, on the main thread via a custom event."""
    try:
        app.unregisterCustomEvent(_SELF_START_CHECK_EVENT_ID)
    except Exception:
        pass
    try:
        event = app.registerCustomEvent(_SELF_START_CHECK_EVENT_ID)
        handler = _StartCheckHandler(folder, find)
        event.add(handler)
        held = (event, handler)
    except Exception:
        print('Add-in Manager self-start check\n' + traceback.format_exc())
        return False

    def _fire():
        # The restart purges this module, so this thread holds event and handler until it ran.
        # Only the fire call reaches adsk here; the handler reads and reports on the main thread.
        try:
            app.fireCustomEvent(_SELF_START_CHECK_EVENT_ID)
        except Exception:
            print('Add-in Manager: the Fusion-Essentials start check could not be fired.')
            return
        held[1].done.wait(SELF_START_CHECK_S)

    timer = threading.Timer(SELF_START_CHECK_S, _fire)
    timer.daemon = True
    timer.start()
    return True


class _StartCheckHandler(adsk.core.CustomEventHandler):
    """Reports a self-restart that is still not running when the start check fires."""

    def __init__(self, folder, find=None):
        super().__init__()
        self._folder, self._find = folder, find
        self.done = threading.Event()

    def notify(self, args):
        try:
            message = check_started(self._folder, self._find)
            if message:
                _report_self_failure(message)
        finally:
            self.done.set()


def check_started(folder, find=None):
    """None when Fusion-Essentials is running now, else the failure message to report."""
    script, problem = _safe(lambda: (find or _find_script_by_folder)(folder), (None, 'lookup raised'))
    if script is not None and _safe(lambda: script.isRunning, False):
        return None
    why = f'run returned True, not running after {SELF_START_CHECK_S:g} s'
    return _not_started(why if script is not None else f'{why}; {problem}')


def _report_self_failure(message):
    try:
        app.log(message)
        app.userInterface.messageBox(message, 'Add-in Manager')
    except Exception:
        print(message)


def _find_script_by_folder(folder):
    """(Script, '') for this add-in's entry, else (None, why). A dev link lists it twice, so the
    one running is taken; two running entries are refused as ambiguous."""
    found = _safe(lambda: app.scripts.itemByPath(folder), None)
    if found is not None and _safe(lambda: found.isRunning, False):
        return found, ''
    matches = []
    try:
        for i in range(app.scripts.count):
            script = app.scripts.item(i)
            if is_self_folder(_safe(lambda: script.folder, ''), folder):
                matches.append(script)
    except Exception:
        pass
    running = [s for s in matches if _safe(lambda: s.isRunning, False)]
    if len(running) == 1:
        return running[0], ''
    if len(running) > 1:
        return None, (f'{len(running)} running entries in Scripts and Add-Ins point at {folder}. '
                      'Stop the extra one there, then restart.')
    if found is not None:
        return found, ''
    return None, f'no entry in Scripts and Add-Ins points at {folder}.'


def _realpath(path):
    """Links resolved for an absolute path; a relative one (a shipped entry's token) as given."""
    if not path or not os.path.isabs(path):
        return path or ''
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def _norm(path: str) -> str:
    if not path:
        return ''
    return posixpath.normpath(path.replace('\\', '/')).rstrip('/').lower()


def _safe(getter, default):
    try:
        value = getter()
        return value if value is not None else default
    except Exception:
        return default
