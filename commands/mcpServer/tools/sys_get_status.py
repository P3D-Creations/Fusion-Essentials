# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""MCP building block: is the server up, and is Fusion responsive or busy/blocked right now.

This tool is deliberately run_on_main_thread=False - it reads only the plain-Python busy_tracker
state, never adsk. That is the whole point: it answers instantly even while Fusion's main thread is
frozen in a modal command, so a client can tell 'Fusion is busy, my call is queued' apart from 'the
server is dead'. Every other main-thread tool would itself block in that situation.
"""

import time

from ._common import ok
from ..mcp_primitives.tool import Tool
from ..mcp_primitives.item import Item
from ..mcp_primitives.registry import register
from ..server import busy_tracker


def handler() -> dict:
    """See TOOL_DESCRIPTION."""
    now = time.monotonic()
    snap = busy_tracker.snapshot(now)
    result = dict(snap)
    result['server'] = 'up'
    result['explanation'] = busy_tracker.explain(snap)
    if snap['busy'] or snap['main_thread_stalled']:
        result['note'] = (
            'Main-thread tools (everything except this status read and the registry reads) will '
            'QUEUE until Fusion goes idle. Poll this tool to see when responsive becomes true, then '
            'retry. Reads/writes are not lost while queued - they run when the command dialog closes.'
        )
    return ok(result)


TOOL_DESCRIPTION = (
    "Is the server up and Fusion responsive right now, or busy in a command so main-thread tools "
    "will queue? Never blocks (does not touch the main thread), so it answers when other tools time "
    "out. Returns responsive, busy, active_command, queue_depth, main_thread_stalled. Poll it to "
    "see when Fusion is reachable again instead of blindly retrying a 30s-timeout call."
)

tool = (
    Tool.create_simple(name="sys_get_status", description=TOOL_DESCRIPTION)
    .strict_schema()
)
item = Item.create_tool_item(tool=tool, write="read", handler=handler, run_on_main_thread=False)


def register_tool():
    register(item)
