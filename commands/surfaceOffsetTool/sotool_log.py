"""Rotating diagnostic log for the Surface Offset tool.

WHY THIS EXISTS
---------------
The first live test of the tool failed on two simple cases and the failure was
INVISIBLE: the module is full of defensive ``except Exception:`` guards that keep
a run going, and several of them swallowed the real cause. Every guarded except
in this module family now routes through :func:`log_exc`, and every ladder step
writes a line here, so a failed run can be reviewed after the fact from a single
file instead of a scrolled-away Text Commands window.

The log lives next to the tool's settings JSON:

    <shared_state.get_settings_directory()>/SurfaceOffsetTool.log

It is APPENDED to across runs and truncated to the last ~500 KB when the module
first writes in a Fusion session, so it never grows without bound.

Every function here is best-effort and NEVER raises -- logging must not be able
to break a run it is only supposed to observe.
"""

import os
import sys
import datetime
import traceback

# adsk / futil are guarded so this module can be imported offline by the tests.
try:                                    # pragma: no cover - Fusion runtime path
    from ...lib import fusion360utils as futil
except Exception:                       # pragma: no cover - offline test path
    futil = None

try:                                    # pragma: no cover - Fusion runtime path
    from ... import shared_state
except Exception:                       # pragma: no cover - offline test path
    shared_state = None


LOG_NAME = 'SurfaceOffsetTool.log'
MAX_BYTES = 500 * 1024                  # truncate to the last ~500 KB on start
_TRUNCATE_DONE = False
_RUN_ID = 0

# Fallback directory if shared_state is unavailable (offline / import failure).
_FALLBACK_DIR = os.path.dirname(os.path.abspath(__file__))


def log_path():
    """Absolute path of the log file (never raises)."""
    try:
        if shared_state is not None:
            return os.path.join(shared_state.get_settings_directory(), LOG_NAME)
    except Exception:
        pass
    return os.path.join(_FALLBACK_DIR, LOG_NAME)


def _truncate_if_large(path):
    """Keep only the tail of an oversized log. Runs once per Fusion session."""
    global _TRUNCATE_DONE
    if _TRUNCATE_DONE:
        return
    _TRUNCATE_DONE = True
    try:
        if not os.path.exists(path):
            return
        size = os.path.getsize(path)
        if size <= MAX_BYTES:
            return
        with open(path, 'rb') as f:
            f.seek(size - MAX_BYTES)
            tail = f.read()
        # Drop a partial first line so the file always starts on a boundary.
        nl = tail.find(b'\n')
        if nl >= 0:
            tail = tail[nl + 1:]
        with open(path, 'wb') as f:
            f.write(b'--- log truncated to last %d KB ---\n' % (MAX_BYTES // 1024))
            f.write(tail)
    except Exception:
        pass


def _stamp():
    try:
        return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        return '?'


# Console echo gate. Default OFF: force_console echo turned out to flood the
# Text Commands console (and anything capturing it, e.g. the MCP bridge) with
# hundreds of KB per run. The FILE log is always written; flip this True (or
# via sotool_log.CONSOLE_ECHO = True in a debug session) to also mirror lines
# to the Text Commands window. Errors (log_exc) always echo regardless.
CONSOLE_ECHO = False


def log(msg, _echo=None):
    """Write one timestamped line to the log file (always); echo to the Text
    Commands console only when CONSOLE_ECHO (or _echo) is on -- the console
    echo flooded captured output at ~KB per line on real parts."""
    line = '[%s][SO] %s' % (_stamp(), msg)
    try:
        if futil is None:
            print(line)
        elif CONSOLE_ECHO or _echo:
            futil.log(line, force_console=True)
        else:
            futil.log(line)  # visible only with config.DEBUG, still in app log
    except Exception:
        pass
    path = log_path()
    try:
        _truncate_if_large(path)
        directory = os.path.dirname(path)
        if directory and not os.path.exists(directory):
            os.makedirs(directory)
        with open(path, 'a') as f:
            f.write(line + '\n')
    except Exception:
        pass


def log_exc(context):
    """Log ``context`` plus the CURRENT exception traceback.

    Called from every guarded ``except`` in the module. Safe to call when there
    is no live exception (it then logs the context alone).
    """
    try:
        tb = traceback.format_exc()
    except Exception:
        tb = '<traceback unavailable>'
    if not tb or 'NoneType: None' in tb:
        log('EXC %s (no traceback)' % context, _echo=True)
        return
    log('EXC %s\n%s' % (context, tb.rstrip()), _echo=True)


def start_run(label=''):
    """Open a new run block in the log; returns the 1-based run id."""
    global _RUN_ID
    _RUN_ID += 1
    log('=' * 60)
    log('RUN %d START %s' % (_RUN_ID, label))
    return _RUN_ID


def end_run(label=''):
    log('RUN %d END %s' % (_RUN_ID, label))
    log('=' * 60)


def run_id():
    return _RUN_ID


def environment_banner(component=None, version=None):
    """Log the tool version, the Fusion version and the OffsetFacesFeature API.

    The offsetFacesFeatures capability is the single biggest "why did nothing
    happen" factor (it only exists on late-2025+ builds), so it is recorded at
    the top of every session's log.

    v6 fix 5: ``version`` is the TOOL's own version string. Fusion caches add-in
    modules, so a "fixed" behaviour that did not change is very often the old
    module still resident; the banner makes that provable from the log.
    """
    if version:
        log('env: Surface Offset tool version=%s' % version)
    try:
        import adsk.core
        app = adsk.core.Application.get()
        fusion_version = getattr(app, 'version', '?')
    except Exception:
        fusion_version = '?'
    log('env: Fusion version=%s python=%s'
        % (fusion_version, sys.version.split()[0]))
    log('env: log file=%s' % log_path())
    if component is not None:
        try:
            from . import modify_engine
            avail = modify_engine.offset_faces_available(component)
        except Exception:
            avail = '?'
            log_exc('environment_banner offset_faces_available')
        log('env: offsetFacesFeatures available=%s' % avail)
