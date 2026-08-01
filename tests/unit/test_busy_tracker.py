"""Fusion busy-state tracking for the MCP server (server/busy_tracker.py).

Pure and injectable-clock, so the whole thing is testable without Fusion. The behaviour that matters:
a worker-thread read must correctly tell 'idle' from 'busy in a command' from 'main thread stalled
with work queued', because that is what lets a client tell a blocked server from a dead one.
"""

import pytest

from conftest import load_mcp_server


@pytest.fixture
def bt():
    module = load_mcp_server().busy_tracker
    module.reset(now=1000.0)
    yield module
    module.reset(now=0.0)


class TestActiveCommand:
    def test_idle_by_default(self, bt):
        snap = bt.snapshot(now=1000.0)
        assert not snap['busy']
        assert snap['responsive']
        assert snap['active_command'] == ''

    def test_a_real_command_reads_as_busy(self, bt):
        bt.command_started('ExtrudeCommand', now=1000.0)
        snap = bt.snapshot(now=1005.0)
        assert snap['busy']
        assert not snap['responsive']
        assert snap['active_command'] == 'ExtrudeCommand'
        assert snap['active_for_s'] == 5.0

    def test_the_neutral_select_command_is_not_busy(self, bt):
        """SelectCommand is what's 'running' when the user is doing nothing - it must read idle."""
        bt.command_started('SelectCommand', now=1000.0)
        assert not bt.snapshot(now=1001.0)['busy']

    def test_command_end_clears_busy(self, bt):
        bt.command_started('ExtrudeCommand', now=1000.0)
        bt.command_ended('ExtrudeCommand', now=1002.0)
        assert not bt.snapshot(now=1003.0)['busy']

    def test_out_of_order_end_for_a_different_command_does_not_clear(self, bt):
        """A terminate for a command that isn't the active one must not wipe a real active command."""
        bt.command_started('ExtrudeCommand', now=1000.0)
        bt.command_ended('SomeOtherCommand', now=1001.0)
        assert bt.snapshot(now=1002.0)['busy']

    def test_a_bare_end_clears_whatever_is_active(self, bt):
        bt.command_started('ExtrudeCommand', now=1000.0)
        bt.command_ended('', now=1001.0)
        assert not bt.snapshot(now=1002.0)['busy']


class TestQueueDepth:
    def test_increment_and_decrement(self, bt):
        bt.queue_incremented()
        bt.queue_incremented()
        assert bt.snapshot(now=1000.0)['queue_depth'] == 2
        bt.queue_decremented()
        assert bt.snapshot(now=1000.0)['queue_depth'] == 1

    def test_decrement_never_goes_negative(self, bt):
        bt.queue_decremented()
        bt.queue_decremented()
        assert bt.snapshot(now=1000.0)['queue_depth'] == 0


class TestStallDetection:
    def test_not_stalled_when_nothing_is_queued(self, bt):
        """A long-idle main thread with an EMPTY queue is not a problem - nothing is waiting."""
        bt.note_dispatch(now=1000.0)
        snap = bt.snapshot(now=1000.0 + 999, stale_after_s=60.0)
        assert not snap['main_thread_stalled']

    def test_stalled_when_work_is_queued_and_dispatch_is_old(self, bt):
        """Queued work + no recent main-thread dispatch = effectively blocked."""
        bt.note_dispatch(now=1000.0)
        bt.queue_incremented()
        snap = bt.snapshot(now=1000.0 + 61, stale_after_s=60.0)
        assert snap['main_thread_stalled']
        assert not snap['responsive']

    def test_recent_dispatch_with_queue_is_just_moving_not_stalled(self, bt):
        bt.note_dispatch(now=1000.0)
        bt.queue_incremented()
        snap = bt.snapshot(now=1000.0 + 5, stale_after_s=60.0)
        assert not snap['main_thread_stalled']

    def test_dispatch_resets_the_stall_clock(self, bt):
        bt.note_dispatch(now=1000.0)
        bt.queue_incremented()
        assert bt.snapshot(now=1061.0)['main_thread_stalled']
        bt.note_dispatch(now=1061.0)                 # the queue moved
        assert not bt.snapshot(now=1062.0)['main_thread_stalled']


class TestExplain:
    def test_explains_stalled(self, bt):
        bt.note_dispatch(now=1000.0)
        bt.queue_incremented()
        text = bt.explain(bt.snapshot(now=1100.0))
        assert 'blocked' in text

    def test_explains_busy(self, bt):
        bt.command_started('ToolLibraryCommand', now=1000.0)
        text = bt.explain(bt.snapshot(now=1005.0))
        assert 'ToolLibraryCommand' in text and 'busy' in text

    def test_explains_responsive(self, bt):
        assert 'responsive' in bt.explain(bt.snapshot(now=1000.0)).lower()
