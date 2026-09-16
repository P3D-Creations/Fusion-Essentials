# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Operator-facing status lines for the MCP server, written to Fusion's Text Commands palette.

WHY THIS EXISTS
    The MCP server is headless: it binds a port, answers an agent, and says nothing the user can
    see. ``futil.log`` alone does not reach the Text Commands palette - it only ``print()``s unless
    ``force_console=True`` (see lib/fusion360utils/general_utils.py:44). So a user had no way to
    tell "server is up on 27182" from "Autodesk's built-in server took the port and mine never
    started", nor whether an LLM ever actually made contact.

    This module emits a small, fixed vocabulary of lines - UP / DOWN / PORT CONFLICT / SHADOWED /
    activity - all with force_console=True so they land in Text Commands.

THE THREADING RULE (the reason this file is split in two halves)
    Tool calls arrive on HTTP worker threads. Touching ``adsk.*`` from a worker thread can crash
    Fusion (see server/task_manager.py). So counting and emitting are deliberately separated:

        note_tool_call()  - PURE. Any thread. Increments counters under a lock. No adsk, no logging.
        emit_if_due()     - MAIN THREAD ONLY. Reads the counters and writes the line.

    ``emit_if_due()`` is called from inside the TaskManager callback in mcp_server, which already
    runs on the main thread. That also means the heartbeat is ACTIVITY-DRIVEN: no calls, no lines.
    A silent log is itself the signal that nothing has contacted the server.

    Consequence worth stating plainly: a tool registered with run_on_main_thread=False is counted
    but cannot itself trigger an emit - its count is folded into the next main-thread call's window.
"""

import threading
import time

from ....lib import fusion360utils as futil

# Every line this module writes starts with this, so a user can filter the Text Commands palette.
PREFIX = 'FE-MCP'

# Default seconds between activity lines. Overridden from the module's settings (see entry.py).
DEFAULT_ACTIVITY_INTERVAL_S = 60

# Sentinel interval meaning "never emit activity lines" (status lines still emit).
ACTIVITY_OFF = 0

# Floor for any non-zero interval, so no settings value can turn the palette into a per-call log.
MIN_ACTIVITY_INTERVAL_S = 5

_lock = threading.Lock()
_calls = 0                  # tool calls counted since the last emitted activity line
_last_tool = ''             # name of the most recent tool call in the current window
_window_start = 0.0         # time.monotonic() when the current window began
_interval_s = DEFAULT_ACTIVITY_INTERVAL_S


def configure(interval_seconds: int) -> None:
    """Set the activity-line interval, in seconds. ACTIVITY_OFF (0) disables activity lines.

    A negative or non-numeric value falls back to the default rather than raising - this is called
    from a settings read, and a bad setting must never break server startup.

    Any positive value below MIN_ACTIVITY_INTERVAL_S is raised to it. The dropdown cannot produce a
    smaller one, but shared_state.merge_settings preserves whatever is already in a user's settings
    file without re-validating it against the options list - so a hand-edited or migrated value of 1
    would otherwise flood the palette once a second.
    """
    global _interval_s
    try:
        value = int(interval_seconds)
    except (TypeError, ValueError):
        value = DEFAULT_ACTIVITY_INTERVAL_S
    if value < 0:
        value = DEFAULT_ACTIVITY_INTERVAL_S
    if value != ACTIVITY_OFF:
        value = max(value, MIN_ACTIVITY_INTERVAL_S)
    with _lock:
        _interval_s = value


def reset() -> None:
    """Clear the activity window. Called at server start so a restart does not inherit stale counts."""
    global _calls, _last_tool, _window_start
    with _lock:
        _calls = 0
        _last_tool = ''
        _window_start = time.monotonic()


def note_tool_call(tool_name: str) -> None:
    """Count one tool call. Safe to call from ANY thread - does no adsk work and never logs."""
    global _calls, _last_tool, _window_start
    with _lock:
        if _calls == 0:
            _window_start = time.monotonic()
        _calls += 1
        _last_tool = tool_name or '?'


def take_due(now: float = None):
    """Pop the current activity window IFF it is due to be reported; else return None.

    Returns ``(calls, last_tool, window_seconds)`` and resets the window. Pure and thread-safe -
    separated from the logging so the throttle logic is unit-testable without a Fusion session.
    Not due when: activity lines are off, no calls were counted, or the interval has not elapsed.
    """
    global _calls, _last_tool, _window_start
    moment = time.monotonic() if now is None else now
    with _lock:
        if _interval_s == ACTIVITY_OFF or _calls == 0:
            return None
        elapsed = moment - _window_start
        if elapsed < _interval_s:
            return None
        window = (_calls, _last_tool, elapsed)
        _calls = 0
        _last_tool = ''
        _window_start = moment
        return window


def _write(line: str) -> None:
    """Write one line to Text Commands. MAIN THREAD ONLY.

    force_console=True is what actually reaches the palette; without it futil.log only print()s.
    Wrapped because a logging failure must never propagate into a tool call or into start/stop.
    """
    try:
        futil.log(f'[{PREFIX}] {line}', force_console=True)
    except Exception:
        pass


def emit_if_due() -> bool:
    """Write the activity line if the window is due. MAIN THREAD ONLY. Returns whether it wrote.

    Swallows everything. This runs inside the main-thread callback that executes MCP tool calls, so
    a failure here must never surface as a tool failure; the whole body is guarded rather than only
    the write, so the guarantee holds for the throttle arithmetic too.
    """
    try:
        window = take_due()
        if window is None:
            return False
        calls, last_tool, elapsed = window
        _write(
            f'activity - {calls} tool call(s) in last {int(round(elapsed))}s '
            f'(most recent: {last_tool})'
        )
        return True
    except Exception:
        return False


def flush(reason: str = 'shutdown') -> bool:
    """Report any counted-but-unreported calls regardless of the interval. MAIN THREAD ONLY.

    Called on stop so a short session's calls are not silently discarded.
    """
    global _calls, _last_tool, _window_start
    with _lock:
        # Respects ACTIVITY_OFF as well as an empty window. note_tool_call() counts unconditionally
        # (it never reads the interval), so when activity lines are off the counter still climbs all
        # session - without this guard, stop() would print one line reporting the entire session as
        # a single window, to a user who asked for no activity lines at all.
        if _interval_s == ACTIVITY_OFF or _calls == 0:
            return False
        calls, last_tool = _calls, _last_tool
        elapsed = time.monotonic() - _window_start
        _calls = 0
        _last_tool = ''
        _window_start = time.monotonic()
    _write(
        f'activity - {calls} tool call(s) in last {int(round(elapsed))}s '
        f'(most recent: {last_tool}) [{reason}]'
    )
    return True


def server_up(host: str, port: int, path: str, tool_count: int) -> None:
    """The server bound the port and is serving. MAIN THREAD ONLY."""
    _write(f'UP - http://{host}:{port}{path} - {tool_count} tool(s) registered')


def network_exposed(host: str, port: int, tool_count: int, authenticated: bool) -> None:
    """The server bound a NON-LOOPBACK address. MAIN THREAD ONLY.

    Three lines rather than one: what changed, its blast radius, and what to do about it. Each has
    to survive on its own in a scrolling palette, and the middle line is the one a user must not be
    able to miss - without a bearer token there is nothing between the network and the tool surface.
    """
    _write(f'WARNING - bound {host}:{port} - reachable from EVERY host that can route to this machine')
    if authenticated:
        _write(f'AUTH - a bearer token is required, so a caller without it cannot reach any of the '
               f'{tool_count} enabled tool(s)')
        _write('WARNING - a stolen token is full access - scope the port to trusted hosts with a '
               'firewall rule as well')
    else:
        _write(f'WARNING - NO AUTHENTICATION - ANY host on the network can call all {tool_count} '
               f'enabled tool(s) and drive this Fusion session')
        _write('WARNING - turn on "Require bearer token" in Settings -> MCP Server, and scope the '
               'port to trusted hosts with a firewall rule')


def auth_required(fingerprint: str) -> None:
    """Bearer auth is on. MAIN THREAD ONLY. Reports the token's fingerprint, never the token."""
    _write(f'AUTH - bearer token required - clients must send "Authorization: Bearer <token>" '
           f'(token {fingerprint})')


def auth_token_generated(token: str) -> None:
    """A token was just minted. MAIN THREAD ONLY. The ONE line that prints the token in full.

    Printed once, at the start that created it, because the user has to copy it into a client
    config; every later start reports only the fingerprint (see auth_required).
    """
    _write(f'AUTH - generated a new bearer token: {token}')
    _write('AUTH - copy it into your MCP client config (Authorization: Bearer <token>); it is also '
           'shown in Settings -> MCP Server')


def server_down(detail: str = '') -> None:
    """The server stopped. MAIN THREAD ONLY."""
    _write(f'DOWN - stopped{" - " + detail if detail else ""}')


def port_conflict(port: int, detail: str = '') -> None:
    """The bind failed because something else holds the port; our server is NOT running.

    MAIN THREAD ONLY. Deliberately says NOT RUNNING - the whole point of the line is that the user
    can otherwise mistake a conflict for a working server (an agent talking to Autodesk's built-in
    server sees a different, smaller tool surface and no Fusion-Essentials tools).
    """
    tail = f' - {detail}' if detail else ''
    _write(f'PORT CONFLICT - port {port} already in use - Fusion-Essentials MCP is NOT running{tail}')


def port_busy_self(port: int, same_process: bool = True) -> None:
    """The port is held by a Fusion-Essentials server, not a foreign one. MAIN THREAD ONLY.

    Says NOT RUNNING like port_conflict, because the outcome for the user is the same - but names
    the real holder, so the repair is "stop and start the add-in again" (or close the other Fusion),
    not "go turn off a Fusion preference" that has nothing to do with it.
    """
    who = ("this session's previous Fusion-Essentials server (still closing)" if same_process
           else "a Fusion-Essentials server in another Fusion process")
    repair = ('stop the add-in, wait a moment, start it again' if same_process
              else 'close the other Fusion session, or run the server in only one of them')
    _write(f'PORT BUSY - port {port} held by {who} - Fusion-Essentials MCP is NOT running - {repair}')


def port_busy_unknown(port: int) -> None:
    """The port is held by something that does not answer /health at all. MAIN THREAD ONLY."""
    _write(f'PORT BUSY - port {port} held by a process that does not answer /health - '
           f'Fusion-Essentials MCP is NOT running - check what owns the port '
           f'(lsof -nP -iTCP:{port} -sTCP:LISTEN)')


def shadowed(port: int, answered_by: str = 'a different MCP server') -> None:
    """We bound the port, but the /health probe was answered by someone else. MAIN THREAD ONLY."""
    _write(f'SHADOWED - bound port {port} but /health was answered by {answered_by}')


def start_failed(message: str) -> None:
    """Startup failed for a reason other than a port conflict. MAIN THREAD ONLY."""
    _write(f'DOWN - failed to start - {message}')
