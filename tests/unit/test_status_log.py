"""Throttle logic for the MCP server's Text Commands status lines (server/status_log.py).

Only the PURE half is tested here - the counting and the "is this window due yet" decision. The
emitting half writes through futil to Fusion's Text Commands palette and is main-thread-only, so
it is exercised by driving take_due()/flush() directly rather than by capturing log output.

The property that matters: note_tool_call() runs on HTTP worker threads, so it must be safe under
concurrency and must never lose or double-count a call. The concurrency test asserts exactly that.
"""

import threading

import pytest

from conftest import load_mcp_server


@pytest.fixture
def status_log():
    """The real status_log module, with its counters reset so tests cannot leak into each other."""
    # Reached through mcp_server rather than imported directly: conftest loads the server package
    # under a synthetic name so its `from ....lib import fusion360utils` resolves to the stub, and a
    # plain `from mcpServer.server import status_log` would bypass that and fail the relative import.
    module = load_mcp_server().status_log

    module.configure(module.DEFAULT_ACTIVITY_INTERVAL_S)
    module.reset()
    yield module
    module.configure(module.DEFAULT_ACTIVITY_INTERVAL_S)
    module.reset()


def test_no_calls_is_never_due(status_log):
    """A silent server emits nothing - the absence of a line is itself the signal."""
    assert status_log.take_due(now=1e9) is None


def test_not_due_before_the_interval_elapses(status_log):
    status_log.configure(60)
    status_log.reset()
    status_log.note_tool_call('cam_get')
    # Far less than 60s of monotonic time has passed since reset().
    assert status_log.take_due() is None


def test_due_after_the_interval_and_reports_count_and_last_tool(status_log):
    status_log.configure(30)
    status_log.reset()
    status_log.note_tool_call('workspace_orient')
    status_log.note_tool_call('cam_get')
    status_log.note_tool_call('doc_save')

    window = status_log.take_due(now=_monotonic_plus(31))
    assert window is not None
    calls, last_tool, elapsed = window
    assert calls == 3
    assert last_tool == 'doc_save'          # most recent, not first
    assert elapsed >= 30


def test_window_resets_after_being_taken(status_log):
    """Taking a window must zero the counter, or every later line double-reports the same calls."""
    status_log.configure(30)
    status_log.reset()
    status_log.note_tool_call('cam_get')
    assert status_log.take_due(now=_monotonic_plus(31)) is not None
    # Nothing new since; even long after the interval there is nothing to report.
    assert status_log.take_due(now=_monotonic_plus(120)) is None


def test_off_suppresses_activity_lines_entirely(status_log):
    status_log.configure(status_log.ACTIVITY_OFF)
    status_log.reset()
    for _ in range(50):
        status_log.note_tool_call('cam_get')
    assert status_log.take_due(now=_monotonic_plus(3600)) is None


def test_off_also_suppresses_the_shutdown_flush(status_log):
    """flush() must honour 'off' too.

    note_tool_call() counts unconditionally, so with activity lines off the counter climbs all
    session. Without a guard in flush(), every stop()/reload would print one line reporting the whole
    session as a single window - to a user who asked for no activity lines.
    """
    status_log.configure(status_log.ACTIVITY_OFF)
    status_log.reset()
    for _ in range(10):
        status_log.note_tool_call('cam_get')
    assert status_log.flush('server stopping') is False


def test_flush_reports_counted_calls_that_never_reached_the_interval(status_log):
    """A short session's calls must not be silently discarded at shutdown."""
    status_log.configure(3600)
    status_log.reset()
    status_log.note_tool_call('doc_save')
    assert status_log.take_due() is None      # nowhere near due
    assert status_log.flush('server stopping') is True
    assert status_log.flush('server stopping') is False   # nothing left to report


def test_interval_is_floored_so_settings_cannot_flood_the_palette(status_log):
    """The dropdown cannot produce 1, but merge_settings preserves an existing value unvalidated."""
    status_log.configure(1)
    status_log.reset()
    status_log.note_tool_call('cam_get')
    assert status_log.take_due(now=_monotonic_plus(2)) is None
    assert status_log.take_due(now=_monotonic_plus(status_log.MIN_ACTIVITY_INTERVAL_S + 1)) is not None


def test_bad_interval_falls_back_to_default_rather_than_raising(status_log):
    """A settings read can hand us anything; a bad value must not break the server."""
    for bad in (None, 'sixty', -5, object()):
        status_log.configure(bad)
        status_log.reset()
        status_log.note_tool_call('cam_get')
        window = status_log.take_due(now=_monotonic_plus(status_log.DEFAULT_ACTIVITY_INTERVAL_S + 1))
        assert window is not None, f'{bad!r} should have fallen back to the default interval'


def test_concurrent_note_tool_call_loses_no_counts(status_log):
    """note_tool_call() is called from HTTP worker threads - the count must be exact."""
    status_log.configure(30)
    status_log.reset()

    threads = [
        threading.Thread(target=lambda: [status_log.note_tool_call('cam_get') for _ in range(200)])
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    window = status_log.take_due(now=_monotonic_plus(31))
    assert window is not None
    assert window[0] == 8 * 200


def _monotonic_plus(seconds: float) -> float:
    """A time.monotonic() reading 'seconds' ahead of now, so take_due() runs without sleeping."""
    import time
    return time.monotonic() + seconds
