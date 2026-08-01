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
    stop() and run() each return a bool, and isRunning is re-readable afterward, so unlike a pure
    self-reload this CAN verify its effect: a reload is only reported ok when the add-in is running
    again. A False from stop()/run(), or an add-in that did not come back, is reported as a failure.
"""

import sys
import threading
import traceback

import adsk.core

from ...lib import fusion360utils as futil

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
    root_norm = _norm(root)
    to_remove = []
    for name, module in list(sys.modules.items()):
        file = getattr(module, '__file__', None)
        if not file:
            continue
        if _norm(file).startswith(root_norm + '/'):
            to_remove.append(name)
    for name in to_remove:
        del sys.modules[name]
    return len(to_remove)


def reload_script(script) -> tuple:
    """Reload one add-in inline: stop -> purge its modules -> run. Returns (ok, message).

    Verifies the effect by re-reading isRunning; a stop/run that leaves the add-in down is a failure,
    not a swallowed success. Never raises - a raise is caught and returned as a failure.
    """
    name = _safe(lambda: script.name, '(unknown)')
    try:
        was_running = _safe(lambda: script.isRunning, False)
        if was_running and not script.stop():
            return False, f'{name}: stop() returned false'
        purged = purge_modules_under(_safe(lambda: script.folder, ''))
        if not script.run(False):
            return False, f'{name}: run() returned false (purged {purged} module(s))'
        if not _safe(lambda: script.isRunning, False):
            return False, f'{name}: did not come back up after reload'
        return True, f'{name}: reloaded ({purged} module(s) purged)'
    except Exception:
        futil.log(f'Add-in reload failed for {name}\n' + traceback.format_exc())
        return False, f'{name}: reload raised - see Text Commands log'


def reload_all(scripts, self_folder, include_self=True) -> dict:
    """Reload every running add-in in 'scripts'. Fusion-Essentials (self_folder) is deferred to last.

    Returns {'reloaded': [msg...], 'failed': [msg...], 'self_deferred': bool}. Other add-ins reload
    inline and their results are collected; self, if present and include_self, is scheduled on a
    custom event that fires after this returns (reloading self inline would kill this loop).
    """
    self_norm = _norm(self_folder)
    reloaded, failed = [], []
    self_seen = False

    for script in scripts:
        if not _safe(lambda: script.isRunning, False):
            continue
        folder = _safe(lambda: script.folder, '')
        if self_norm and _norm(folder) == self_norm:
            self_seen = True
            continue                    # defer self to the end
        ok, message = reload_script(script)
        (reloaded if ok else failed).append(message)

    self_deferred = False
    if include_self and self_seen:
        self_deferred = _schedule_self_reload(self_folder)

    return {'reloaded': reloaded, 'failed': failed, 'self_deferred': self_deferred}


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
