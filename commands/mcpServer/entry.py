# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""MCP Server command module for Fusion-Essentials.

Follows the Fusion-Essentials command convention (module-level CMD_ID / CMD_NAME
plus start()/stop()) so it participates in the settings-driven enablement loop in
commands/settings/entry.py. The enable checkbox for this module defaults to False
(see commands/__init__.py), so start() only runs when the user opts in and reloads.

start() hosts an MCP server on 127.0.0.1:27182 path /mcp -- the same well-known
endpoint Fusion's built-in MCP server uses -- but only when that built-in server
is OFF (otherwise the port is taken and we report it). 27182 is Fusion's
preferred default port; whichever server binds first wins, and if ours loses we
detect it and guide the user (see _start_ownership_check / start()).

Two settings widen that posture, both off by default and independent of each
other: binding every interface (serving a trusted LAN) and requiring a bearer
token on every request. See README.md, "Headless / network binding".
"""

import importlib
import os
import pkgutil

import adsk.core

from ...lib import fusion360utils as futil
from ... import config
from ... import shared_state
import time

from .server import mcp_server
from .server import status_log
from .server import busy_tracker
from .server.task_manager import TaskManager
from .mcp_primitives import registry
from .mcp_primitives import GATEABLE_FAMILIES, GATED_TOOLS, family_of, unregister

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_MCP_Server'
CMD_NAME = 'MCP Server'
CMD_Description = (
    'Host a Model Context Protocol (MCP) server so AI agents (e.g. Claude) '
    'can interact with your Fusion session. Off by default; loopback unless you '
    'opt in to binding every interface.'
)

# Loopback by default, on Fusion's well-known MCP port/path so clients configured for the
# standard Fusion MCP endpoint reach us unchanged. HOST is ALSO the address the post-start
# ownership probe connects to, which is why it stays loopback even when the server binds
# every interface (see _bind_host / _start_ownership_check).
HOST = mcp_server.HOST_LOOPBACK
PORT = 27182

# This module's own settings group (separate from the FEATURE_ENABLEMENT checkbox
# that gates the whole module). Gives the MCP server its own Settings tab where the
# high-risk execute_api_script tool, the network bind, and bearer auth are toggled
# independently.
SETTINGS_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_MCP'
_ALLOW_EXECUTE_KEY = 'allow_execute_api_script'
_BIND_ALL_KEY = 'bind_all_interfaces'
_REQUIRE_TOKEN_KEY = 'require_bearer_token'
_TOKEN_KEY = 'bearer_token'
_ACTIVITY_INTERVAL_KEY = 'activity_log_interval'

# Options for the Text Commands activity heartbeat, in seconds, plus an 'off' choice. Strings
# because the settings dialog's dropdown stores the selected item's NAME (see
# commands/settings/entry.py:131) - parsed back to an int by _activity_interval_seconds().
_ACTIVITY_INTERVAL_OPTIONS = ['15', '30', '60', '120', 'off']
_ACTIVITY_INTERVAL_DEFAULT = '60'

# Tool modules that are NOT auto-registered by the pkgutil sweep in _collect_items(): each is
# registered explicitly, only when the user opts in, elsewhere in this file. Derived from
# mcp_primitives.GATED_TOOLS (the single source of truth also read by sys_capability_map) rather
# than a second hand-typed set here.
_GATED_TOOL_MODULES = frozenset(GATED_TOOLS)

DEFAULT_SETTINGS = {
    _ALLOW_EXECUTE_KEY: {
        "type": "checkbox",
        # High-risk: lets a connected AI run arbitrary Python in the live session.
        # The "security risk" label IS the consent signal (no separate dialog). Sourced from
        # GATED_TOOLS so sys_capability_map's gated-tool report can never quote a stale label.
        "label": GATED_TOOLS["sys_execute_script"],
        "default": False,
    },
    _BIND_ALL_KEY: {
        "type": "checkbox",
        # High-risk in the same way the script hatch is: the label IS the consent signal, so it
        # states the exposure rather than just the address. Off means loopback, the shipped posture.
        "label": ('Bind to all interfaces (0.0.0.0) - SECURITY RISK: every host on your network '
                  'can drive this Fusion session unless you also require a bearer token'),
        "default": False,
    },
    _REQUIRE_TOKEN_KEY: {
        "type": "checkbox",
        "label": ('Require bearer token - clients must send "Authorization: Bearer <token>" '
                  '(a token is generated on the next reload if the field below is empty)'),
        "default": False,
    },
    _TOKEN_KEY: {
        # The secret itself. It lives in the same per-user settings FILE as every other setting -
        # AppData on Windows, Application Support on macOS (shared_state.get_settings_directory) -
        # which is outside this repo and never tracked by git.
        "type": "text",
        "label": "Bearer token (generated automatically - copy it into your MCP client config)",
        "default": "",
    },
    # One checkbox per GATEABLE_FAMILIES member, default True so an existing user's tool surface is
    # unchanged until they opt out. shared_state.load_settings_init merge-adds these keys for users
    # who already have a settings file (see shared_state.merge_settings), so upgrading is silent.
    "family_enabled_appearance": {
        "type": "checkbox",
        "label": "Enable appearance MCP tools",
        "default": True,
    },
    "family_enabled_cam": {
        "type": "checkbox",
        "label": "Enable cam MCP tools",
        "default": True,
    },
    "family_enabled_data": {
        "type": "checkbox",
        "label": "Enable data MCP tools",
        "default": True,
    },
    "family_enabled_drawing": {
        "type": "checkbox",
        "label": "Enable drawing MCP tools",
        "default": True,
    },
    "family_enabled_mesh": {
        "type": "checkbox",
        "label": "Enable mesh MCP tools",
        "default": True,
    },
    "family_enabled_save": {
        "type": "checkbox",
        "label": "Enable save MCP tools",
        "default": True,
    },
    "family_enabled_surface": {
        "type": "checkbox",
        "label": "Enable surface MCP tools",
        "default": True,
    },
    # How often the Text Commands palette gets an "N tool call(s)" line. Throttled so a chatty
    # agent cannot flood the log, while still proving an LLM actually reached the server.
    _ACTIVITY_INTERVAL_KEY: {
        "type": "dropdown",
        "label": "Text Commands activity log interval (seconds)",
        "options": _ACTIVITY_INTERVAL_OPTIONS,
        "default": _ACTIVITY_INTERVAL_DEFAULT,
    },
}

# Register this module's settings group so it appears as a Settings tab.
# The Settings tab's icon folder (the same name upstream uses, to keep the merge clean).
ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')
shared_state.load_settings_init(SETTINGS_ID, 'MCP Server', DEFAULT_SETTINGS, ICON_FOLDER)


def _execute_api_script_allowed() -> bool:
    """Read the gating setting for the arbitrary-script-execution tool."""
    try:
        settings = shared_state.load_settings(SETTINGS_ID)
        return bool(settings.get(_ALLOW_EXECUTE_KEY, {}).get("default", False))
    except Exception:
        return False


def _bind_all_interfaces() -> bool:
    """Read the bind-to-all-interfaces setting.

    Same defensive read style as _execute_api_script_allowed(): a missing file, a missing key, or a
    read error all mean OFF, so no settings problem can ever widen the bind to the network.
    """
    try:
        settings = shared_state.load_settings(SETTINGS_ID)
        return bool(settings.get(_BIND_ALL_KEY, {}).get("default", False))
    except Exception:
        return False


def _bind_host() -> str:
    """The address to bind: every interface only on an explicit opt-in, else loopback."""
    return mcp_server.select_bind_host(_bind_all_interfaces())


def _bearer_token_required() -> bool:
    """Read the require-bearer-token setting. Any read failure means OFF (the shipped default)."""
    try:
        settings = shared_state.load_settings(SETTINGS_ID)
        return bool(settings.get(_REQUIRE_TOKEN_KEY, {}).get("default", False))
    except Exception:
        return False


def _ensure_bearer_token():
    """Return (token, was_generated) for the configured bearer token.

    Off -> ('', False). On with a token already stored -> that token. On with none stored -> mint
    one with mcp_server.generate_token() and SAVE it, so the user can copy it out of the settings
    tab and the next reload keeps the same token. A token the add-in mints is 256 bits of entropy;
    one a user invents to paste into two config files is not.

    Returns ('', False) if the token cannot be read or persisted - start() treats that as a refusal
    to start, never as a reason to serve unauthenticated.
    """
    if not _bearer_token_required():
        return '', False
    try:
        settings = shared_state.load_settings(SETTINGS_ID)
        stored = str((settings.get(_TOKEN_KEY) or {}).get("default", "") or "").strip()
        if stored:
            return stored, False
        token = mcp_server.generate_token()
        if not isinstance(settings.get(_TOKEN_KEY), dict):
            settings[_TOKEN_KEY] = dict(DEFAULT_SETTINGS[_TOKEN_KEY])
        settings[_TOKEN_KEY]["default"] = token
        shared_state.save_settings(SETTINGS_ID, settings)
        return token, True
    except Exception:
        futil.handle_error(f'{CMD_NAME}._ensure_bearer_token')
        return '', False


def _activity_interval_seconds() -> int:
    """Read the activity-heartbeat interval setting, in seconds; 'off' (or any bad value) -> 0.

    Same defensive read style as the other settings readers here: a missing file, a missing key, or
    a value that no longer matches the options list must never break server startup, so every
    failure falls back to the default interval rather than raising.
    """
    try:
        settings = shared_state.load_settings(SETTINGS_ID)
        raw = settings.get(_ACTIVITY_INTERVAL_KEY, {}).get("default", _ACTIVITY_INTERVAL_DEFAULT)
    except Exception:
        raw = _ACTIVITY_INTERVAL_DEFAULT
    if str(raw).strip().lower() == 'off':
        return status_log.ACTIVITY_OFF
    try:
        return int(raw)
    except (TypeError, ValueError):
        return int(_ACTIVITY_INTERVAL_DEFAULT)


def _disabled_families() -> set:
    """Read the family_enabled_<fam> checkboxes: the set of GATEABLE_FAMILIES the user turned OFF.

    Same defensive read style as _execute_api_script_allowed(): a missing settings file, a missing
    key, or any read error all mean ENABLED - a family is only disabled by an explicit False, never
    by a settings read failure.
    """
    disabled = set()
    try:
        settings = shared_state.load_settings(SETTINGS_ID)
    except Exception:
        return disabled
    for fam in GATEABLE_FAMILIES:
        try:
            enabled = bool(settings.get(f"family_enabled_{fam}", {}).get("default", True))
        except Exception:
            enabled = True
        if not enabled:
            disabled.add(fam)
    return disabled

# Module-level handles to the running server, torn down in stop().
_http_server = None
_server_thread = None
_mcp = None


def _collect_items():
    """Reset the registry and AUTO-DISCOVER every tool, registering each freshly.

    Tools live one-per-module under ``tools/`` and expose a ``register_tool()`` (a few self-register on
    import; ``register_tool()`` is then a harmless no-op). Rather than hand-maintain a parallel list of
    ~64 ``tools.X.register_tool()`` calls here AND a parallel import list in ``tools/__init__.py`` - two
    registries that drift whenever a tool is added - we sweep the package with ``pkgutil`` and call each
    module's ``register_tool()``. The registry's name-collision guard makes a double-register loud, and
    a module without ``register_tool()`` (a ``_``-prefixed helper) is skipped.

    Two cases stay explicit: the GATED arbitrary-script tool registers only when the user opts in, and
    ``sys_reload_addin`` also installs its dedicated reload custom event (a side-effect beyond
    registration).
    """
    registry.reset_registry()
    from . import tools  # the package whose modules we sweep

    registered = []
    for mod_info in pkgutil.iter_modules(tools.__path__):
        name = mod_info.name
        if name.startswith('_') or name in _GATED_TOOL_MODULES:
            continue
        try:
            mod = importlib.import_module(f'{tools.__name__}.{name}')
        except Exception as e:
            futil.log(f'{CMD_NAME}: tool module {name!r} failed to import: {e}')
            continue
        reg = getattr(mod, 'register_tool', None)
        if callable(reg):
            try:
                reg()
                registered.append(name)
            except Exception as e:
                futil.log(f'{CMD_NAME}: {name}.register_tool() failed: {e}')

    # reload_addin is registered by the sweep above; it ALSO needs its dedicated deferred-reload custom
    # event installed (a side-effect beyond registration). Import it explicitly (don't rely on it being
    # a bound attribute of the tools package) and install the event.
    try:
        from .tools import sys_reload_addin
        sys_reload_addin.install_reload_event()
    except Exception as e:
        futil.log(f'{CMD_NAME}: sys_reload_addin.install_reload_event() failed: {e}')

    # The high-risk arbitrary-script tool is gated and SKIPPED by the sweep - import it explicitly and
    # register it ONLY when the user has opted in.
    if _execute_api_script_allowed():
        try:
            from .tools import sys_execute_script
            sys_execute_script.register_tool()
            futil.log(f'{CMD_NAME}: execute_api_script ENABLED (user opted in)')
        except Exception as e:
            futil.log(f'{CMD_NAME}: sys_execute_script.register_tool() failed: {e}')

    # FAMILY GATING: purge by TOOL NAME, after the sweep - a module's filename prefix does not always
    # match its registered tools' families (mesh_export.py registers save_as_mesh, family "save"), so
    # skipping modules by filename would miss that. Walk the now-fully-populated registry instead and
    # drop anything whose family the user disabled.
    disabled = _disabled_families()
    if disabled:
        purged = 0
        for item in list(registry.get_tools()):
            if family_of(item.get_name()) in disabled:
                if unregister(item.get_name()):
                    purged += 1
        futil.log(f'{CMD_NAME}: disabled families ({", ".join(sorted(disabled))}) - purged {purged} tool(s)')

    futil.log(f'{CMD_NAME}: registered {len(registered)} tool modules (auto-discovered)')
    return registry.get_tools()


def start():
    """Called when the module is enabled and the add-in starts."""
    global _http_server, _server_thread, _mcp
    try:
        TaskManager.start()

        # Arm the Text Commands status lines before anything can be reported through them, and drop
        # any counts left over from a previous run (a reload calls stop() then start()).
        status_log.configure(_activity_interval_seconds())
        status_log.reset()

        # Arm busy-tracking so sys_get_status can report whether Fusion is idle or in a command, and
        # start watching command start/end. Handlers live on the global list, cleared at add-in stop.
        busy_tracker.reset(time.monotonic())
        futil.add_handler(ui.commandStarting, _on_command_starting)
        futil.add_handler(ui.commandTerminated, _on_command_terminated)

        items = _collect_items()

        auth_token, token_generated = _ensure_bearer_token()
        if _bearer_token_required() and not auth_token:
            # The user asked for authentication and we could not produce a token. Serving anyway
            # would be a silent downgrade to no auth - refuse to start instead.
            TaskManager.stop()
            message = ('a bearer token is required but none could be generated or saved - '
                       'refusing to start the server unauthenticated')
            futil.log(f'{CMD_NAME}: {message}')
            status_log.start_failed(message)
            return

        bind_host = _bind_host()
        result = mcp_server.start_server(bind_host, PORT, items=items, auth_token=auth_token)
        status = result.get("status")

        if status == mcp_server.START_OK:
            _mcp = result["mcp"]
            _http_server = result["http_server"]
            _server_thread = result["thread"]
            futil.log(
                f'{CMD_NAME}: running on http://{bind_host}:{PORT}/mcp '
                f'({len(items)} item(s) registered)'
            )
            status_log.server_up(bind_host, PORT, mcp_server.MCP_PATH, len(items))
            if token_generated:
                status_log.auth_token_generated(auth_token)
            if auth_token:
                status_log.auth_required(mcp_server.token_fingerprint(auth_token))
            if bind_host != HOST:
                futil.log(f'{CMD_NAME}: bound {bind_host} - reachable from the network'
                          f'{"" if auth_token else " with NO AUTHENTICATION"}')
                status_log.network_exposed(bind_host, PORT, len(items), bool(auth_token))

            # Layer-2 self-check: confirm WE are the server answering on the port.
            # If a foreign server replies, Autodesk's built-in server won the race
            # for 27182 and ours is effectively shadowed -> guide the user to fix it.
            #
            # The probe is a blocking HTTP GET, so it must NOT run here on the main
            # (UI) thread or it would stall Fusion startup. Run it on a short-lived
            # background thread; if it finds a foreign server, marshal the user-facing
            # warning back to the main thread via TaskManager (UI calls must be on it).
            _start_ownership_check()

        elif status == mcp_server.START_PORT_IN_USE:
            # Something holds the port; WHO decides what the user is told. Only a genuinely foreign
            # server is a conflict worth a dialog - our own leftover listener is a reload artifact,
            # and sending the user to a Preferences toggle for it is advice that cannot help.
            TaskManager.stop()
            _report_port_in_use(result.get("holder", mcp_server.HOLDER_SILENT))
        else:
            # Some other startup failure; details already logged.
            TaskManager.stop()
            message = result.get("message", "unknown error")
            futil.log(f'{CMD_NAME}: failed to start ({message})')
            status_log.start_failed(message)
    except Exception:
        # A failure here must never break the rest of the add-in.
        futil.handle_error(f'{CMD_NAME}.start')


def _on_command_starting(args):
    """Feed busy_tracker when any Fusion command begins. Main thread; must never raise."""
    try:
        busy_tracker.command_started(getattr(args, 'commandId', '') or '', time.monotonic())
    except Exception:
        pass


def _on_command_terminated(args):
    """Feed busy_tracker when a Fusion command ends. Main thread; must never raise."""
    try:
        busy_tracker.command_ended(getattr(args, 'commandId', '') or '', time.monotonic())
    except Exception:
        pass


def _start_ownership_check():
    """Probe the port on a background thread; warn (on the main thread) if foreign.

    Runs off the UI thread so the blocking HTTP probe never stalls Fusion startup.
    If a different MCP server answers, the warning touches the UI, so it is posted
    back to the main thread via TaskManager rather than shown from the worker thread.

    The probe targets HOST (loopback) whatever the server bound: a 0.0.0.0 bind accepts loopback
    connections too, and 0.0.0.0 is not an address to connect TO. /health carries no bearer-token
    requirement, so the probe also works with authentication on.
    """
    import threading

    def _probe():
        try:
            ownership = mcp_server.verify_ownership(HOST, PORT)
        except Exception:
            return
        if ownership != "foreign":
            # "ours" -> all good; "unreachable" -> inconclusive, leave server running.
            return
        futil.log(f'{CMD_NAME}: port {PORT} answered by a different MCP server')

        def _warn_on_main(_data):
            # On the main thread now, so the Text Commands line is safe to write here (not from
            # the probe thread above).
            status_log.shadowed(PORT, "a different MCP server (likely Fusion's built-in one)")
            _warn_port_conflict(
                f'Another MCP server is already answering on port {PORT} '
                "(most likely Fusion's built-in MCP server)."
            )

        if TaskManager.is_running():
            TaskManager.post(command="mcp_port_conflict_warning", callback=_warn_on_main, data={})
        else:
            # No way to safely reach the UI thread; at least it's logged above.
            futil.log(f'{CMD_NAME}: could not show port-conflict warning (TaskManager down)')

    threading.Thread(target=_probe, daemon=True, name='FE-MCP-OwnershipCheck').start()


def _report_port_in_use(holder: str):
    """Report a failed bind according to WHO holds the port. Main thread (start() calls it).

    Only HOLDER_FOREIGN gets the dialog that opens Preferences: that advice is specific to
    Autodesk's built-in MCP server, and it is actively misleading for every other holder. Our own
    leftover listener, a second Fusion, and a silent holder each get their own Text Commands line
    and no modal - a reload artifact must not interrupt the user with a dialog.
    """
    if holder == mcp_server.HOLDER_FOREIGN:
        status_log.port_conflict(PORT, "likely Fusion's built-in MCP server")
        _warn_port_conflict(
            f'Fusion-Essentials MCP server could not start: port {PORT} is already in use.'
        )
        return

    if holder == mcp_server.HOLDER_SELF_PROCESS:
        status_log.port_busy_self(PORT, same_process=True)
    elif holder == mcp_server.HOLDER_OTHER_FUSION:
        status_log.port_busy_self(PORT, same_process=False)
    else:
        status_log.port_busy_unknown(PORT)
    futil.log(f'{CMD_NAME}: port {PORT} in use (holder: {holder}) - server not started')


def _warn_port_conflict(reason: str):
    """Tell the user Fusion's built-in MCP server is conflicting, and open Preferences.

    We cannot toggle Autodesk's built-in MCP setting via the API (no such API
    exists), so we explain what to do and open the Preferences dialog so the user
    lands where they can uncheck it.
    """
    msg = (
        f'{reason}\n\n'
        "To use the Fusion-Essentials MCP server instead, turn OFF Fusion's "
        'built-in "Fusion MCP Server" setting in Preferences, then reload '
        'Fusion-Essentials (Utilities -> Add-Ins -> Stop, then Run).\n\n'
        'Opening Preferences now...'
    )
    futil.log(msg)
    if ui:
        ui.messageBox(msg, CMD_NAME)
        _open_preferences()


def _open_preferences():
    """Open Fusion's Preferences dialog (best-effort)."""
    try:
        pref_cmd = ui.commandDefinitions.itemById('PreferencesCommand')
        if pref_cmd:
            pref_cmd.execute()
    except Exception:
        # Non-fatal: the message box already told the user where to go.
        futil.handle_error(f'{CMD_NAME}._open_preferences')


def stop():
    """Called when the add-in stops (or the module is disabled on next load).

    Tear-down order: stop HTTP server -> join thread -> stop TaskManager.
    """
    global _http_server, _server_thread, _mcp
    try:
        # Remove the deferred-reload custom event (a fresh start() reinstalls it).
        try:
            from .tools import sys_reload_addin
            sys_reload_addin.uninstall_reload_event()
        except Exception:
            futil.handle_error(f'{CMD_NAME}.stop.uninstall_reload_event')
        # Report any calls counted since the last heartbeat before the counters go away - a short
        # session that never reached the interval would otherwise log no activity at all.
        status_log.flush('server stopping')
        was_running = _http_server is not None or _server_thread is not None
        joined = True
        if was_running:
            # stop_server returns whether the serving thread actually joined inside its timeout;
            # a thread still alive after shutdown means the port may not be free yet, which is
            # exactly what the user needs to know before reloading the add-in.
            joined = mcp_server.stop_server(_http_server, _server_thread)
        TaskManager.stop()
        _http_server = None
        _server_thread = None
        _mcp = None
        futil.log(f'{CMD_NAME}: stopped')
        if was_running:
            # Report the PORT, not just the thread: a joined thread with the port still taken is
            # exactly the state that makes the next start look like a conflict, so say so here
            # rather than leaving the user to read it as one a second later.
            if not joined:
                detail = f'but the serving thread did not exit in time - port {PORT} may still be held'
            elif mcp_server.port_is_free(HOST, PORT):
                detail = f'cleanly - port {PORT} released'
            else:
                detail = f'but port {PORT} is not free yet - a restart retries the bind'
            status_log.server_down(detail)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.stop')
