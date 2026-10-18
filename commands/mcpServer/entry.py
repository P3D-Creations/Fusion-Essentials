# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""MCP Server command module for Fusion-Essentials.

Follows the Fusion-Essentials command convention (module-level CMD_ID / CMD_NAME
plus start()/stop()) so it participates in the settings-driven enablement loop in
commands/settings/entry.py. The enable checkbox for this module defaults to False
(see commands/__init__.py), so start() only runs when the user opts in and reloads.

start() hosts a local MCP server on 127.0.0.1, path /mcp, on the port the
'mcp_port' setting names (endpoint.DEFAULT_PORT unless the user changes it). The
port is this add-in's own, distinct from the one Fusion's built-in MCP server
uses, so both servers can run side by side. start() binds exactly that port: a
setting it cannot use, or a port something else answers on, is reported to the
user and nothing else is bound (see _configured_port / _report_listener).

Two settings widen that posture, both off by default and independent of each
other: binding every interface (serving a trusted LAN) and requiring a bearer
token on every request. See README.md, "Headless / network binding". The
Text Commands palette gets a throttled activity line, and busy_tracker feeds
sys_get_status / /health with whether Fusion is idle or inside a command.
"""

import importlib
import os
import pkgutil
import threading
import time

import adsk.core

from ...lib import fusion360utils as futil
from ...lib import loaded_attestation
from ... import config
from ... import shared_state
from . import endpoint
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

# Loopback by default. The port comes from the 'mcp_port' setting, read once in start(). HOST is
# also the address the post-start listener probe connects to, which is why it stays loopback even
# when the server binds every interface (0.0.0.0 accepts loopback connections too).
HOST = endpoint.HOST

# This module's own settings group (separate from the FEATURE_ENABLEMENT checkbox
# that gates the whole module). Gives the MCP server its own Settings tab where the
# high-risk execute_api_script tool can be toggled independently.
SETTINGS_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_MCP'
# The Settings tab's icon folder; the dialog draws the copy of this path the settings file holds.
ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')
_ALLOW_EXECUTE_KEY = 'allow_execute_api_script'
_BIND_ALL_KEY = 'bind_all_interfaces'
_REQUIRE_TOKEN_KEY = 'require_bearer_token'
_TOKEN_KEY = 'bearer_token'
_ACTIVITY_INTERVAL_KEY = 'activity_log_interval'

# Options for the Text Commands activity heartbeat, in seconds, plus 'off'. Strings, because the
# settings dialog's dropdown stores the selected item's NAME; parsed by _activity_interval_seconds().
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
        # The label's risk wording IS the consent signal (no separate dialog). Sourced from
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
        # The secret itself, in the per-user settings FILE (outside this repo, never tracked).
        "type": "text",
        "label": "Bearer token (generated automatically - copy it into your MCP client config)",
        "default": "",
    },
    # How often the Text Commands palette gets an "N tool call(s)" line. Throttled so a chatty
    # agent cannot flood the log, while still proving an agent actually reached the server.
    _ACTIVITY_INTERVAL_KEY: {
        "type": "dropdown",
        "label": "Text Commands activity log interval (seconds)",
        "options": _ACTIVITY_INTERVAL_OPTIONS,
        "default": _ACTIVITY_INTERVAL_DEFAULT,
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
    "family_enabled_form": {
        "type": "checkbox",
        "label": "Enable form MCP tools",
        "default": True,
    },
    "family_enabled_mesh": {
        "type": "checkbox",
        "label": "Enable mesh MCP tools",
        "default": True,
    },
    "family_enabled_pmi": {
        "type": "checkbox",
        "label": "Enable pmi MCP tools",
        "default": True,
    },
    "family_enabled_render": {
        "type": "checkbox",
        "label": "Enable render MCP tools",
        "default": True,
    },
    "family_enabled_save": {
        "type": "checkbox",
        "label": "Enable save MCP tools",
        "default": True,
    },
    "family_enabled_sheet": {
        "type": "checkbox",
        "label": "Enable sheet metal MCP tools",
        "default": True,
    },
    "family_enabled_surface": {
        "type": "checkbox",
        "label": "Enable surface MCP tools",
        "default": True,
    },
    # Drawn as a whole-number spinner bounded by min/max; start() still refuses a value it cannot
    # bind (a hand-edited file can hold anything).
    endpoint.PORT_SETTING: {
        "type": "number",
        "label": f"MCP server port ({endpoint.PORT_MIN}-{endpoint.PORT_MAX})",
        "default": endpoint.DEFAULT_PORT,
        "min": endpoint.PORT_MIN,
        "max": endpoint.PORT_MAX,
    },
}

# How the Settings dialog groups and labels these (commands/settings/layout.plan_sections). The
# stored labels above stay the full consent wording (and the tooltip); the dialog shows a short
# label with the risk spelled out in a note directly underneath.
SETTINGS_SECTIONS = [
    ('Connection', [
        (endpoint.PORT_SETTING, 'Port',
         f'{endpoint.PORT_MIN}-{endpoint.PORT_MAX}. Your MCP client URL must use the same port; '
         'reload the add-in after changing it.'),
        (_ACTIVITY_INTERVAL_KEY, 'Activity log (seconds)'),
    ]),
    ('Network access', [
        (_BIND_ALL_KEY, 'Bind to all interfaces',
         'SECURITY RISK: with this on, every host on your network can drive this Fusion session '
         'unless a bearer token is also required.'),
        (_REQUIRE_TOKEN_KEY, 'Require bearer token',
         'Clients must send "Authorization: Bearer <token>". A token is generated on the next reload '
         'if the field below is empty.'),
        (_TOKEN_KEY, 'Bearer token', 'Copy it into your MCP client config.'),
    ]),
    ('AI scripts', [
        (_ALLOW_EXECUTE_KEY, GATED_TOOLS["sys_execute_script"],
         'Lets a connected agent run arbitrary Python in this Fusion session, including changing or '
         'deleting your design and reading local files. Leave off unless you trust the agent and '
         'its client.'),
    ]),
    ('Tool families', sorted(
        ((key, row["label"].replace('Enable ', '').replace(' MCP tools', '').capitalize())
         for key, row in DEFAULT_SETTINGS.items() if key.startswith('family_enabled_')),
        key=lambda item: item[1]), {'columns': 2}),
]

# Register this module's settings group so it appears as a Settings tab.
shared_state.load_settings_init(SETTINGS_ID, 'MCP Server', DEFAULT_SETTINGS, ICON_FOLDER)


def _refresh_stored_presentation():
    """Bring this group's stored row labels and tab icon path up to the shipped ones."""
    # load_settings_init keeps an existing group's labels and img_path, and the Settings dialog
    # draws those stored copies. Only "label" and "img_path" are assigned; no "default" is.
    try:
        groups = shared_state.get_all_module_settings()
        group = groups.get(SETTINGS_ID) if isinstance(groups, dict) else None
        if not isinstance(group, dict):
            return
        changed = False
        rows = group.get("settings")
        for key, shipped in DEFAULT_SETTINGS.items():
            row = rows.get(key) if isinstance(rows, dict) else None
            if isinstance(row, dict) and row.get("label") != shipped["label"]:
                row["label"] = shipped["label"]
                changed = True
        if group.get("img_path") != ICON_FOLDER:
            group["img_path"] = ICON_FOLDER
            changed = True
        if changed:
            shared_state._write_settings(groups)
    except Exception as e:
        futil.log(f'{CMD_NAME}: stored Settings labels and icon not refreshed '
                  f'({type(e).__name__}: {e})')


_refresh_stored_presentation()


def _execute_api_script_allowed() -> bool:
    """Read the gating setting for the arbitrary-script-execution tool."""
    try:
        settings = shared_state.load_settings(SETTINGS_ID)
        return bool(settings.get(_ALLOW_EXECUTE_KEY, {}).get("default", False))
    except Exception:
        return False


def _setting(key, fallback):
    """One stored setting's value; any read failure is 'fallback' (never a raise)."""
    try:
        return shared_state.load_settings(SETTINGS_ID).get(key, {}).get("default", fallback)
    except Exception:
        return fallback


def _bind_host() -> str:
    """The address to bind: every interface only on an explicit True, else loopback."""
    return mcp_server.select_bind_host(_setting(_BIND_ALL_KEY, False) is True)


def _bearer_token_required() -> bool:
    return bool(_setting(_REQUIRE_TOKEN_KEY, False))


def _ensure_bearer_token():
    """(token, was_generated). Off -> ('', False). On with none stored -> mint one and SAVE it.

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
    """The activity-heartbeat interval in seconds; 'off' -> 0; a bad value -> the default."""
    raw = _setting(_ACTIVITY_INTERVAL_KEY, _ACTIVITY_INTERVAL_DEFAULT)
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


def _configured_port():
    """(port, None) from the 'mcp_port' setting, or (None, why start() must not bind)."""
    try:
        setting = shared_state.load_settings(SETTINGS_ID)[endpoint.PORT_SETTING]
    except Exception as e:
        return None, (f"The '{endpoint.PORT_SETTING}' setting could not be read "
                      f"({type(e).__name__}: {e}); the shipped default is {endpoint.DEFAULT_PORT}.")
    return endpoint.configured_port(setting)


# Module-level handles to the running server, torn down in stop().
# _lifecycle counts every start() and stop(); a listener report begun under an earlier count
# drops itself instead of warning in, or stopping the TaskManager of, a later one.
_lifecycle = 0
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


def _resource_catalog():
    """The static MCP Resources this server publishes: the packaged guidance, rendered whole.

    Built HERE and handed to the server, so the transport never reaches into product content. A
    document that does not load leaves the catalog EMPTY and says why in the log - the server then
    advertises no resources capability at all, rather than an address that answers with an error.
    """
    try:
        from .guidance import resources
        return resources.catalog()
    except Exception as e:
        futil.log(f'{CMD_NAME}: no MCP resource published ({e})')
        return []


def start():
    """Called when the module is enabled and the add-in starts."""
    global _http_server, _server_thread, _mcp, _lifecycle
    _lifecycle += 1
    # The TaskManager is started first and owns a registered custom event plus the pending-task
    # table, so every path that leaves without a running server must stop it again. One guard in
    # finally covers all of them - including an unexpected raise, which the blanket except below
    # otherwise reports and swallows, leaking the started TaskManager until the next add-in stop().
    # The failed-bind report is the one hand-off: its main-thread callback stops the TaskManager.
    server_running = False
    report_pending = False
    try:
        if TaskManager.start() is not True:
            futil.log(f'{CMD_NAME}: phase=task_manager_start server not started',
                      adsk.core.LogLevels.ErrorLogLevel)
            return

        # Arm the Text Commands status lines and busy tracking before anything reports through
        # them; drop counts left from a previous run (a reload calls stop() then start()).
        status_log.configure(_activity_interval_seconds())
        status_log.reset()
        busy_tracker.reset(time.monotonic())
        futil.add_handler(ui.commandStarting, _on_command_starting)
        futil.add_handler(ui.commandTerminated, _on_command_terminated)

        port, problem = _configured_port()
        if problem:
            _report_start_problem(
                f'Fusion-Essentials MCP server did not start. {problem} Edit it in the '
                f"'{CMD_NAME}' group of {shared_state.SETTINGS_FILE}, then reload "
                'Fusion-Essentials (Utilities -> Add-Ins -> Stop, then Run).'
            )
            return

        loaded_attestation.resume()
        try:
            items = _collect_items()
            resources = _resource_catalog()
        finally:
            loaded_attestation.finish()
        auth_token, token_generated = _ensure_bearer_token()
        if _bearer_token_required() and not auth_token:
            # Authentication was asked for and no token could be produced. Serving anyway would be
            # a silent downgrade to no auth - refuse to start instead.
            message = ('a bearer token is required but none could be generated or saved - '
                       'refusing to start the server unauthenticated')
            futil.log(f'{CMD_NAME}: {message}', adsk.core.LogLevels.ErrorLogLevel)
            status_log.start_failed(message)
            return

        bind_host = _bind_host()
        result = mcp_server.start_server(bind_host, port, items=items, resources=resources,
                                         attestation=loaded_attestation.attest,
                                         auth_token=auth_token)
        status = result.get("status")

        if status == mcp_server.START_OK:
            _mcp = result["mcp"]
            _http_server = result["http_server"]
            _server_thread = result["thread"]
            server_running = True
            futil.log(
                f'{CMD_NAME}: running on http://{bind_host}:{port}{endpoint.MCP_PATH} '
                f'({len(items)} item(s) registered)'
            )
            status_log.server_up(bind_host, port, endpoint.MCP_PATH, len(items))
            if token_generated:
                status_log.auth_token_generated(auth_token)
            if auth_token:
                status_log.auth_required(mcp_server.token_fingerprint(auth_token))
            if bind_host != HOST:
                futil.log(f'{CMD_NAME}: bound {bind_host} - reachable from the network'
                          f'{"" if auth_token else " with NO AUTHENTICATION"}')
                status_log.network_exposed(bind_host, port, len(items), bool(auth_token))

            # Self-check: confirm this session's server is the one answering on the port.
            _report_listener(port, bound_here=True,
                             own_session=getattr(_mcp, 'session_id', None), auth_token=auth_token)

        elif status == mcp_server.START_PORT_IN_USE:
            futil.log(f'{CMD_NAME}: server not started - could not bind {bind_host}:{port}. '
                      'Identifying who answers there.', adsk.core.LogLevels.ErrorLogLevel)
            status_log.port_conflict(port, f'could not bind {bind_host}:{port}')
            _report_listener(port, bound_here=False)
            report_pending = True
        else:
            # Some other startup failure; details already logged.
            message = result.get("message", "unknown error")
            futil.log(f'{CMD_NAME}: failed to start ({message})')
            status_log.start_failed(message)
    except Exception:
        # A failure here must never break the rest of the add-in.
        futil.handle_error(f'{CMD_NAME}.start')
    finally:
        if not server_running and not report_pending:
            TaskManager.stop()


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


def _report_listener(port, bound_here, own_session=None, auth_token=None):
    """Identify who answers on HOST:port on a worker thread, then warn on the main thread.

    The probe blocks on HTTP, so it never runs on the UI thread; the message goes back through
    TaskManager.post. After a failed bind that callback also stops the TaskManager.
    """
    lifecycle = _lifecycle

    def _probe():
        found = mcp_server.identify_listener(HOST, port, auth_token=auth_token)
        message = _conflict_message(port, found, bound_here=bound_here, own_session=own_session)
        if message is None or lifecycle != _lifecycle:
            return

        def _warn_on_main(_data):
            if lifecycle != _lifecycle:
                return
            try:
                _report_start_problem(message)
            finally:
                if not bound_here:
                    TaskManager.stop()

        posted = TaskManager.post(command="mcp_port_conflict_warning", callback=_warn_on_main,
                                  data={})
        if not posted and lifecycle == _lifecycle:
            # No way to reach the UI thread; the message still goes to the log.
            futil.log(message)

    threading.Thread(target=_probe, daemon=True, name='FE-MCP-ListenerReport').start()


def _conflict_message(port, found, bound_here=False, own_session=None):
    """The user message naming who answers on HOST:port, or None when a bound server is unshadowed."""
    kind, name = found.get("kind"), found.get("name")
    if kind == mcp_server.LISTENER_OURS:
        if bound_here and own_session and found.get("session_id") == own_session:
            return None
        who = 'The Fusion-Essentials MCP server of another Fusion session answers there.'
    elif kind == mcp_server.LISTENER_OTHER:
        who = f'Another MCP server answers there, reporting the name {name!r}.'
    elif bound_here:
        return None
    else:
        who = ('Nothing there identified itself as an MCP server: an unidentified listener '
               'holds the port, or the system reserves it.')
    lead = (f'Fusion-Essentials MCP server bound {HOST}:{port}, but its requests are answered '
            'elsewhere.' if bound_here else
            f'Fusion-Essentials MCP server did not start: it could not bind {HOST}:{port}.')
    return (
        f'{lead} {who}\n\n'
        f"Change '{endpoint.PORT_SETTING}' in the add-in's '{CMD_NAME}' settings "
        f'({shared_state.SETTINGS_FILE}) to a free port from {endpoint.PORT_MIN} to '
        f'{endpoint.PORT_MAX}, or stop the other program. Then reload Fusion-Essentials '
        "(Utilities -> Add-Ins -> Stop, then Run) and use the new port in your MCP client's "
        'server URL.'
    )


def _report_start_problem(message: str):
    """Log a startup problem and show it to the user."""
    futil.log(message, adsk.core.LogLevels.ErrorLogLevel)
    if ui:
        ui.messageBox(message, CMD_NAME)


def stop():
    """Called when the add-in stops (or the module is disabled on next load).

    Tear-down order: stop HTTP server -> join thread -> stop TaskManager.
    """
    global _http_server, _server_thread, _mcp, _lifecycle
    _lifecycle += 1
    try:
        # Remove the deferred-reload custom event (a fresh start() reinstalls it).
        try:
            from .tools import sys_reload_addin
            sys_reload_addin.uninstall_reload_event()
        except Exception:
            futil.handle_error(f'{CMD_NAME}.stop.uninstall_reload_event')
        # Report calls counted since the last heartbeat before the counters go away - a short
        # session that never reached the interval would otherwise log no activity at all.
        status_log.flush('server stopping')
        was_running = _http_server is not None or _server_thread is not None
        joined = True
        if was_running:
            joined = mcp_server.stop_server(_http_server, _server_thread)
        TaskManager.stop()
        _http_server = None
        _server_thread = None
        _mcp = None
        futil.log(f'{CMD_NAME}: stopped')
        if was_running:
            status_log.server_down('cleanly' if joined else
                                   'but the serving thread did not exit in time - the port may '
                                   'still be held')
    except Exception:
        futil.handle_error(f'{CMD_NAME}.stop')
