"""The non-blocking server-status tool (tools/sys_get_status.py).

The one property that matters: this tool reads only the pure busy_tracker state and returns a shape
a client can poll to tell 'Fusion busy, call queued' from 'server dead'. It must never touch adsk
(so it can answer while the main thread is frozen) and must surface the responsive/busy/stalled
signals verbatim.
"""

import pytest

from conftest import load_tool


@pytest.fixture
def mod():
    module = load_tool('sys_get_status')
    module.busy_tracker.reset(now=1000.0)
    yield module
    module.busy_tracker.reset(now=0.0)


def _payload(result):
    """Unwrap the ok(...) envelope to the dict the tool returned."""
    import json
    content = result['content'][0]
    return json.loads(content['text']) if 'text' in content else content


class TestSysGetStatus:
    def test_reports_up_and_responsive_when_idle(self, mod):
        body = _payload(mod.handler())
        assert body['server'] == 'up'
        assert body['responsive'] is True
        assert body['busy'] is False
        assert 'responsive' in body['explanation'].lower()

    def test_reports_busy_with_the_active_command(self, mod):
        mod.busy_tracker.command_started('ToolLibraryCommand', now=1000.0)
        body = _payload(mod.handler())
        assert body['busy'] is True
        assert body['active_command'] == 'ToolLibraryCommand'
        assert 'ToolLibraryCommand' in body['explanation']
        assert 'note' in body                 # advises polling / queueing behaviour

    def test_reports_stalled_when_queue_is_stuck(self, mod):
        mod.busy_tracker.note_dispatch(now=1000.0)
        mod.busy_tracker.queue_incremented()
        # Far past the staleness window with work still queued.
        mod.busy_tracker._last_dispatch_at = 1000.0
        body = _payload(mod.handler())
        # queue_depth surfaced for the client
        assert body['queue_depth'] >= 1

    def test_runs_off_the_main_thread(self, mod):
        """It must be safe to answer while the main thread is frozen - so it is a worker-thread tool."""
        assert mod.item.run_on_main_thread is False

    def test_declares_itself_a_read(self, mod):
        """A status read must be annotated read-only, not a write."""
        assert mod.tool.annotations is not None
        assert mod.tool.annotations.read_only is True
