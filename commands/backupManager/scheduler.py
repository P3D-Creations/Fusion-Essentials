# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""A periodic worker that hands its work to Fusion's main thread.

This is the ONE module in Backup Manager that owns a thread, and the reason it is isolated: the
Fusion API is only safe to touch from the main (UI) thread, so the worker thread does nothing but
sleep and fire a custom event. All the actual adsk work happens in the event handler on the main
thread. The pattern mirrors commands/mcpServer/server/task_manager.py, which carries the
live-verified rationale.

WHY A THREAD AND NOT A TIMER
    Fusion exposes no timer API. Periodic work means an ordinary daemon thread that wakes on an
    interval and calls app.fireCustomEvent. Fusion dispatches that event on the main thread only
    WHEN IT IS IDLE - so a tick that lands while the user is dragging a sketch is deferred, not
    dropped-into-a-crash. The interval is therefore a floor, never a guarantee, and the callback
    must tolerate being called late or coalesced.

HANDLER LIVENESS
    A custom-event handler that goes out of scope is garbage-collected and silently stops firing.
    The handler and the CustomEvent are stored on the class (not a local) for exactly that reason -
    the classic Fusion add-in pitfall.

RELOAD SAFETY
    registerCustomEvent raises if the id already exists, so start() unregisters first inside a bare
    try. The event id is namespaced to the add-in so it cannot collide with Fusion's own events or
    the MCP server's TaskManager event.
"""

import threading
import traceback

import adsk.core

from ...lib import fusion360utils as futil

app = adsk.core.Application.get()

#: Namespaced so it cannot collide with Autodesk's events or the MCP server's TaskManager event.
_TICK_EVENT_ID = 'GTF_Fusion-Essentials.BackupManager.Tick'


class PeriodicScheduler:
    """Fire a callback on Fusion's main thread every 'interval' seconds until stopped.

    One scheduler drives one job. The callback runs on the main thread and may touch adsk freely;
    it must not raise (a raise is logged and the schedule continues). Held as class attributes so
    neither the handler nor the thread is collected mid-session.
    """

    _event_handler = None
    _custom_event = None

    def __init__(self, callback, interval_getter, name='FE-Backup-Scheduler'):
        """callback() runs on the main thread each tick. interval_getter() returns the current
        interval in seconds, read fresh every tick so a settings change takes effect without a
        restart; a value <= 0 pauses ticking without tearing the thread down.
        """
        self._callback = callback
        self._interval_getter = interval_getter
        self._name = name
        self._stop_event = threading.Event()
        self._thread = None

    def start(self):
        """Register the main-thread event, wire the handler, and start the worker thread."""
        try:
            app.unregisterCustomEvent(_TICK_EVENT_ID)   # reload safety; harmless if not registered
        except Exception:
            pass
        try:
            PeriodicScheduler._custom_event = app.registerCustomEvent(_TICK_EVENT_ID)
            PeriodicScheduler._event_handler = _TickHandler(self._callback)
            PeriodicScheduler._custom_event.add(PeriodicScheduler._event_handler)
        except Exception:
            futil.handle_error('PeriodicScheduler.start')
            return False

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name=self._name)
        self._thread.start()
        return True

    def stop(self, timeout=5):
        """Stop ticking, join the worker, and remove the main-thread event."""
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
        try:
            if PeriodicScheduler._custom_event and PeriodicScheduler._event_handler:
                PeriodicScheduler._custom_event.remove(PeriodicScheduler._event_handler)
            app.unregisterCustomEvent(_TICK_EVENT_ID)
        except Exception:
            futil.handle_error('PeriodicScheduler.stop')
        PeriodicScheduler._custom_event = None
        PeriodicScheduler._event_handler = None

    def wake_now(self):
        """Fire one tick immediately (e.g. a manual 'back up now'), without disturbing the cadence."""
        try:
            app.fireCustomEvent(_TICK_EVENT_ID)
        except Exception:
            futil.handle_error('PeriodicScheduler.wake_now')

    def _run(self):
        """Worker thread: sleep the interval, fire the event, repeat. NEVER touches adsk directly.

        The interval is re-read each cycle so a settings change is picked up without a restart. When
        paused (interval <= 0) the thread idles in short waits rather than spinning or exiting, so
        re-enabling the feature does not require restarting the scheduler.
        """
        while not self._stop_event.is_set():
            try:
                interval = float(self._interval_getter())
            except Exception:
                interval = 0.0
            if interval <= 0:
                # Paused: wait a short, fixed slice so a later enable is picked up promptly.
                self._stop_event.wait(5.0)
                continue
            # wait() returns True the instant stop is signalled, so a shutdown never waits out a
            # long interval.
            if self._stop_event.wait(interval):
                break
            try:
                app.fireCustomEvent(_TICK_EVENT_ID)
            except Exception:
                # A failed fire is logged by the next main-thread opportunity; keep the loop alive.
                futil.log('Backup scheduler: failed to fire tick event\n' + traceback.format_exc())


class _TickHandler(adsk.core.CustomEventHandler):
    """Runs the job on Fusion's main thread. A raising job is logged, never propagated."""

    def __init__(self, callback):
        super().__init__()
        self._callback = callback

    def notify(self, args):
        try:
            self._callback()
        except Exception:
            futil.handle_error('BackupManager tick')
