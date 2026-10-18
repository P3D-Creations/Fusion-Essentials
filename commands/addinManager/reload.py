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
    event that fires after this returns - the same reason sys_reload_addin defers.

HONEST RESULTS
    The verdict is isRunning, re-read afterwards - not the bool stop()/run() return. Fusion can
    report run() as False for an add-in that does start, and an add-in can take a moment to show as
    running, so the state is polled briefly (wait_running) before anything is called a failure. An
    add-in that did not reach the wanted state is a failure, and the message says which and why.
"""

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


def purge_modules_under(root: str) -> int:
    """Delete from sys.modules every loaded module whose file lives under 'root'. Returns the count.

    Never touches adsk.*, the stdlib, or another add-in: a module with no __file__ is skipped, and
    only files genuinely under 'root' are removed. Mirrors sys_reload_addin._purge_addin_modules but
    parameterised by root so it can target any add-in, not just this one.
    """
    if not root:
        return 0
    # A symlinked add-in's modules may record either the link or the real path, so both count.
    import os
    roots = {_norm(root), _norm(os.path.realpath(root))}
    to_remove = []
    for name, module in list(sys.modules.items()):
        file = getattr(module, '__file__', None)
        if not file:
            continue
        if any(_norm(file).startswith(r + '/') for r in roots):
            to_remove.append(name)
    for name in to_remove:
        del sys.modules[name]
    return len(to_remove)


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


def start_script(script, purge: bool = True) -> tuple:
    """Start one add-in (fresh modules by default) and verify it runs. Returns (ok, message)."""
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


def reload_script(script) -> tuple:
    """Reload one add-in inline: stop -> purge its modules -> run. Returns (ok, message).

    Verifies the effect by re-reading isRunning; a stop/run that leaves the add-in down is a failure,
    not a swallowed success. Never raises - a raise is caught and returned as a failure.
    """
    name = _safe(lambda: script.name, '(unknown)')
    ok, message = stop_script(script)
    if not ok:
        return False, message
    ok, message = start_script(script, purge=True)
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

    Returns {'reloaded': [msg...], 'failed': [msg...], 'skipped': [name...], 'self_deferred': bool}.
    Other add-ins reload inline and their results are collected; self, if present and include_self,
    is scheduled on a custom event that fires after this returns (reloading self inline would kill
    this loop).
    """
    self_norm = _norm(self_folder)
    scan_roots = scan_roots if scan_roots is not None else classify.default_scan_roots()
    reloaded, failed, skipped = [], [], []
    self_seen = False

    for script in scripts:
        if not _safe(lambda: script.isRunning, False):
            continue
        folder = _safe(lambda: script.folder, '')
        if self_norm and _norm(folder) == self_norm:
            self_seen = True
            continue                    # defer self to the end
        # Same representative path the dialog classifies on: the folder, else the entry id - a
        # shipped entry carries Fusion's magic token there rather than a real folder.
        path = folder or _safe(lambda: script.id, '')
        if not is_reloadable(path, _safe(lambda: script.location, None), scan_roots):
            skipped.append(_safe(lambda: script.name, '(unknown)'))
            continue
        ok, message = reload_script(script)
        (reloaded if ok else failed).append(message)

    self_deferred = False
    if include_self and self_seen:
        self_deferred = _schedule_self_reload(self_folder)

    if skipped:
        futil.log(f'Add-in reload: skipped {len(skipped)} add-in(s) shipped with Fusion '
                  f'({", ".join(skipped)})')

    return {'reloaded': reloaded, 'failed': failed, 'skipped': skipped,
            'self_deferred': self_deferred}


def _schedule_self_reload(self_folder) -> bool:
    """Fire a deferred custom event that reloads Fusion-Essentials after the caller returns."""
    global _self_event, _self_handler, _self_script_folder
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
        try:
            app.fireCustomEvent(_SELF_RELOAD_EVENT_ID)
        except Exception:
            app.log('Add-in Manager: failed to fire self-reload event')

    threading.Timer(_SELF_RELOAD_DELAY_S, _fire).start()
    return True


class _SelfReloadHandler(adsk.core.CustomEventHandler):
    """Reloads Fusion-Essentials on the main thread, after the triggering call has returned."""

    def notify(self, args):
        try:
            folder = _self_script_folder
            script = _find_script_by_folder(folder)
            if script is None:
                app.log('Add-in Manager self-reload: could not locate own Script object')
                return
            script.stop()
            purge_modules_under(folder)
            script.run(False)
        except Exception:
            app.log('Add-in Manager self-reload failed\n' + traceback.format_exc())


def _find_script_by_folder(folder):
    try:
        found = app.scripts.itemByPath(folder)
        if found is not None:
            return found
    except Exception:
        pass
    target = _norm(folder)
    try:
        for i in range(app.scripts.count):
            script = app.scripts.item(i)
            if _norm(_safe(lambda: script.folder, '')) == target:
                return script
    except Exception:
        pass
    return None


def _norm(path: str) -> str:
    if not path:
        return ''
    return path.replace('\\', '/').rstrip('/').lower()


def _safe(getter, default):
    try:
        value = getter()
        return value if value is not None else default
    except Exception:
        return default
