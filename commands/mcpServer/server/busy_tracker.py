# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Track whether Fusion is busy, so an MCP client can tell 'blocked' from 'broken'.

Pure and thread-safe: plain state behind a lock, no adsk, no logging. This is the piece that makes
the blockage LEGIBLE. The problem it solves: every main-thread MCP tool depends on Fusion going idle
to dispatch its queued custom event, so while the user is inside a command dialog those calls just
time out - and a bare 30s timeout is indistinguishable from a dead server.

TWO SIGNALS, WRITTEN FROM THE MAIN THREAD, READ FROM ANY THREAD
    - active command: ui.commandStarting/commandTerminated handlers (main thread) record the command
      id currently running. A non-empty id means a modal-ish command is up and main-thread tasks
      will queue rather than run.
    - last main-thread dispatch: every time a task callback actually runs on the main thread, it
      stamps the clock here. The AGE of that stamp is how a worker thread distinguishes 'the queue
      is merely deferred' (recent dispatch) from 'the main thread has not run anything in minutes'
      (deferred-or-dropped, effectively blocked).

    Both are read by a status tool registered run_on_main_thread=False, so the read itself can never
    block - it answers instantly even while the main thread is frozen. That is the whole trick: the
    signal lives in plain Python that a worker thread may touch.

TIME IS INJECTED, NOT READ FROM A WALL CLOCK HERE
    Callers pass monotonic seconds in (Fusion forbids some clock calls in some contexts, and tests
    need determinism). This module never calls time itself.
"""

import threading

_lock = threading.Lock()

# Commands treated as 'idle' - the neutral selection command is what is 'running' when the user is
# doing nothing, so it must not read as busy.
_IDLE_COMMANDS = frozenset({'', 'SelectCommand'})

_active_command = ''
_active_since = None            # monotonic seconds the active command started, or None
_last_dispatch_at = None        # monotonic seconds a task last ran on the main thread, or None
_queue_depth = 0                # tasks posted to the main thread but not yet run


def reset(now=None):
    """Clear all state. Called at server start so a restart does not inherit stale readings."""
    global _active_command, _active_since, _last_dispatch_at, _queue_depth
    with _lock:
        _active_command = ''
        _active_since = None
        _last_dispatch_at = now
        _queue_depth = 0


def command_started(command_id, now):
    """Record that a Fusion command began. MAIN THREAD (from a commandStarting handler)."""
    global _active_command, _active_since
    with _lock:
        _active_command = command_id or ''
        _active_since = now if command_id and command_id not in _IDLE_COMMANDS else None


def command_ended(command_id, now):
    """Record that a Fusion command ended. MAIN THREAD (from a commandTerminated handler).

    Only clears if the ending command is the one currently tracked, so an out-of-order terminate for
    a command that was never the active one cannot wipe a genuinely-active command.
    """
    global _active_command, _active_since
    with _lock:
        if not command_id or command_id == _active_command:
            _active_command = ''
            _active_since = None


def note_dispatch(now):
    """Stamp that a task just ran on the main thread. MAIN THREAD (from the task callback)."""
    global _last_dispatch_at
    with _lock:
        _last_dispatch_at = now


def queue_incremented():
    """A task was posted to the main thread. Any thread."""
    global _queue_depth
    with _lock:
        _queue_depth += 1


def queue_decremented():
    """A posted task finished or was cancelled. Any thread. Never goes below zero."""
    global _queue_depth
    with _lock:
        _queue_depth = max(0, _queue_depth - 1)


def snapshot(now, stale_after_s=60.0):
    """A consistent read of the busy state. Any thread; never blocks on Fusion.

    Returns a dict:
      busy               a non-idle command is currently running
      active_command     its id ('' when idle)
      active_for_s       how long it has been running, or None
      queue_depth        main-thread tasks posted but not yet run
      last_dispatch_age  seconds since the main thread last ran a task, or None if it never has
      main_thread_stalled  last_dispatch_age exceeds stale_after_s AND something is queued -
                           the signal that queued calls are effectively blocked, not just slow
      responsive         a plain-English yes/no for a client: not busy and not stalled
    """
    with _lock:
        active = _active_command
        since = _active_since
        last = _last_dispatch_at
        depth = _queue_depth

    busy = bool(active) and active not in _IDLE_COMMANDS
    active_for = (now - since) if since is not None else None
    dispatch_age = (now - last) if last is not None else None
    stalled = bool(depth) and dispatch_age is not None and dispatch_age > stale_after_s
    return {
        'busy': busy,
        'active_command': active,
        'active_for_s': _round(active_for),
        'queue_depth': depth,
        'last_dispatch_age_s': _round(dispatch_age),
        'main_thread_stalled': stalled,
        'responsive': not busy and not stalled,
    }


def explain(snap):
    """One line describing the busy state, for a timeout message or a status readout."""
    if snap['main_thread_stalled']:
        return (f"Fusion's main thread has not run a queued task in "
                f"{snap['last_dispatch_age_s']}s with {snap['queue_depth']} call(s) waiting - "
                'it appears blocked (a modal dialog, or a long operation).')
    if snap['busy']:
        return (f"Fusion is busy in command {snap['active_command']!r} "
                f"(for {snap['active_for_s']}s) - queued calls run when it goes idle.")
    return 'Fusion is responsive.'


def _round(value):
    return None if value is None else round(value, 1)
