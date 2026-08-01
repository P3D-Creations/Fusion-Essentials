# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Add-in Manager command: reload running add-ins and clean up the Scripts and Add-Ins list.

Fusion-side wiring only; the classification of each entry (and what removing it means) is delegated
to the pure, tested classify module, and the reload sequence to reload.py. The list is read live
from app.scripts, so what the dialog shows is always the real state, never a cached file.

WHAT THE DIALOG OFFERS, AND THE HONESTY BEHIND EACH CONTROL
    - Reload all running add-ins: stop/purge/run each, Fusion-Essentials deferred to last.
    - Disable at startup (per add-in): sets Script.isRunOnStartup = False. Works for every kind, and
      is the honest "make it stop coming back" action for a default-folder/bundle add-in that a list
      removal cannot get rid of.
    - Remove from list (per add-in): Script.unlink(). Offered only where it is a REAL removal (a
      user-added path); for a rescanned default-folder/bundle add-in the classify verdict says so and
      the control is disabled with the reason, rather than silently doing nothing that sticks.
"""

import os
import traceback

import adsk.core

from ...lib import fusion360utils as futil
from ... import config
from ..genPanels import entry as genPanels
from . import classify
from . import reload as _reload

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_addinManager'
CMD_NAME = 'Add-in Manager'
CMD_Description = (
    'Reload all running add-ins to pick up code changes, and clean up the Scripts and Add-Ins list '
    '- disable add-ins at startup or remove stale user-added entries.'
)
IS_PROMOTED = False

WORKSPACE_ID = 'FusionSolidEnvironment'
PANEL_ID = config.tools_panel_id
COMMAND_BESIDE_ID = ''

ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

local_handlers = []

#: Display-ordered live Script objects, built when the dialog opens; row index -> Script. Held for
#: the dialog's lifetime so execute() can act on the same objects the user saw.
_rows = []


def start():
    cmd_def = ui.commandDefinitions.addButtonDefinition(CMD_ID, CMD_NAME, CMD_Description, ICON_FOLDER)
    futil.add_handler(cmd_def.commandCreated, command_created)
    # Add-in Manager is workspace-agnostic: place it in Design AND Manufacture.
    genPanels.add_command_control(cmd_def, is_promoted=IS_PROMOTED, cam=True)


def stop():
    genPanels.remove_command_control(CMD_ID, cam=True)
    command_definition = ui.commandDefinitions.itemById(CMD_ID)
    if command_definition:
        command_definition.deleteMe()


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------
_INPUT_RELOAD_ALL = 'reload_all'
_INPUT_TABLE = 'addin_table'
_INPUT_STATUS = 'status'
_INPUT_SHOW_SHIPPED = 'show_shipped'


def command_created(args: adsk.core.CommandCreatedEventArgs):
    try:
        cmd = args.command
        futil.add_handler(cmd.inputChanged, command_input_changed, local_handlers=local_handlers)
        futil.add_handler(cmd.execute, command_execute, local_handlers=local_handlers)
        futil.add_handler(cmd.destroy, command_destroy, local_handlers=local_handlers)

        inputs = cmd.commandInputs
        inputs.addBoolValueInput(_INPUT_RELOAD_ALL, 'Reload all running add-ins', False, '', False)
        inputs.addBoolValueInput(_INPUT_SHOW_SHIPPED, 'Also show Fusion internal/sample add-ins',
                                 True, '', False)
        status = inputs.addTextBoxCommandInput(_INPUT_STATUS, '', 'Loading add-ins...', 2, True)
        status.isFullWidth = True

        _build_table(inputs, show_shipped=False)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_created')


def _build_table(inputs, show_shipped):
    """(Re)build the add-in table from the live app.scripts collection."""
    global _rows
    _rows = []

    existing = inputs.itemById(_INPUT_TABLE)
    if existing:
        existing.deleteMe()

    table = inputs.addTableCommandInput(_INPUT_TABLE, 'Add-ins', 4, '3:1:1:1')
    table.maximumVisibleRows = 16
    table.minimumVisibleRows = 6
    _add_header(table, inputs)

    scan_roots = classify.default_scan_roots(os.environ.get('APPDATA', ''))
    entries = _live_entries(scan_roots)
    shown = 0
    for entry in entries:
        if not show_shipped and entry['classification'].kind in (classify.KIND_INTERNAL,
                                                                  classify.KIND_SAMPLE):
            continue
        _add_row(table, inputs, entry, len(_rows))
        _rows.append(entry)
        shown += 1

    dup = classify.is_duplicate_group([e for e in entries])
    note = f'{shown} add-in(s) shown.'
    if dup:
        note += ' Duplicates: ' + ', '.join(f'{name} x{len(g)}' for (name, _k), g in dup.items())
    box = inputs.itemById(_INPUT_STATUS)
    if box:
        box.text = note


def _add_header(table, inputs):
    labels = ['Add-in (kind)', 'Running', 'Disable startup', 'Remove']
    for col, text in enumerate(labels):
        cell = inputs.addTextBoxCommandInput(f'hdr_{col}', '', f'<b>{text}</b>', 1, True)
        table.addCommandInput(cell, 0, col)


def _add_row(table, inputs, entry, row_index):
    row = table.rowCount
    script = entry['script']
    classification = entry['classification']

    label = f"{entry['name']}  ({classification.kind.replace('_', ' ')})"
    name_cell = inputs.addTextBoxCommandInput(f'name_{row_index}', '', label, 1, True)
    running_cell = inputs.addTextBoxCommandInput(
        f'run_{row_index}', '', 'yes' if entry['is_running'] else 'no', 1, True)

    disable_cell = inputs.addBoolValueInput(f'disable_{row_index}', '', True, '', False)
    disable_cell.tooltip = 'Turn OFF run-on-startup for this add-in'

    remove_cell = inputs.addBoolValueInput(f'remove_{row_index}', '', True, '', False)
    if classification.unlink_suffices:
        remove_cell.tooltip = classification.purge_meaning
    else:
        # Not a clean removal - show why, and leave the box (the execute step refuses it with the
        # reason rather than doing something that will not stick).
        remove_cell.tooltip = classification.purge_meaning

    table.addCommandInput(name_cell, row, 0)
    table.addCommandInput(running_cell, row, 1)
    table.addCommandInput(disable_cell, row, 2)
    table.addCommandInput(remove_cell, row, 3)


def command_input_changed(args: adsk.core.InputChangedEventArgs):
    try:
        changed = args.input
        if changed.id == _INPUT_RELOAD_ALL and changed.value:
            _do_reload_all(args.inputs)
            changed.value = False
        elif changed.id == _INPUT_SHOW_SHIPPED:
            _build_table(args.inputs, show_shipped=changed.value)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_input_changed')


def command_execute(args: adsk.core.CommandEventArgs):
    """Apply the per-add-in disable/remove checkboxes on OK."""
    try:
        inputs = args.command.commandInputs
        disabled, removed, refused = [], [], []
        for i, entry in enumerate(_rows):
            script = entry['script']
            classification = entry['classification']
            disable_in = inputs.itemById(f'disable_{i}')
            remove_in = inputs.itemById(f'remove_{i}')

            if disable_in and disable_in.value:
                if _set_run_on_startup(script, False):
                    disabled.append(entry['name'])

            if remove_in and remove_in.value:
                if not classification.purgeable or not classification.unlink_suffices:
                    refused.append(f"{entry['name']} ({classification.purge_meaning})")
                elif _unlink(script):
                    removed.append(entry['name'])

        _report_apply(disabled, removed, refused)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_execute')


def command_destroy(args: adsk.core.CommandEventArgs):
    global local_handlers, _rows
    local_handlers = []
    _rows = []


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------
def _do_reload_all(inputs):
    self_folder = _fusion_essentials_folder()
    scripts = _all_scripts()
    result = _reload.reload_all(scripts, self_folder, include_self=True)

    parts = []
    if result['reloaded']:
        parts.append(f"reloaded {len(result['reloaded'])}")
    if result['failed']:
        parts.append(f"{len(result['failed'])} FAILED")
    if result['self_deferred']:
        parts.append('Fusion-Essentials reloading last (~1s)')
    summary = 'Reload all: ' + (', '.join(parts) if parts else 'nothing running to reload')
    futil.log(f'{CMD_NAME}: {summary}', force_console=True)
    for message in result['failed']:
        futil.log(f'{CMD_NAME}: reload failed - {message}')

    box = inputs.itemById(_INPUT_STATUS)
    if box:
        box.text = summary


def _report_apply(disabled, removed, refused):
    parts = []
    if disabled:
        parts.append(f'disabled at startup: {", ".join(disabled)}')
    if removed:
        parts.append(f'removed from list: {", ".join(removed)}')
    if refused:
        parts.append(f'NOT removed (would be re-added): {"; ".join(refused)}')
    message = '\n'.join(parts) if parts else 'No changes.'
    futil.log(f'{CMD_NAME}: {message}', force_console=True)
    if (removed or refused) and ui:
        ui.messageBox(message, CMD_NAME)


# ---------------------------------------------------------------------------
# Live add-in enumeration
# ---------------------------------------------------------------------------
def _all_scripts():
    scripts = []
    try:
        collection = app.scripts
        for i in range(collection.count):
            scripts.append(collection.item(i))
    except Exception:
        futil.log(f'{CMD_NAME}: could not enumerate scripts\n' + traceback.format_exc())
    return scripts


def _live_entries(scan_roots):
    """Build classified entries for every add-in (not plain scripts) Fusion knows about."""
    entries = []
    for script in _all_scripts():
        is_addin = _safe(lambda: script.isAddIn, False)
        if not is_addin:
            continue
        path = _script_path(script)
        classification = classify.classify(path, location=_safe(lambda: script.location, None),
                                            scan_roots=scan_roots)
        entries.append({
            'script': script,
            'name': _safe(lambda: script.name, '(unknown)'),
            'path': path,
            'is_running': _safe(lambda: script.isRunning, False),
            'kind': classification.kind,
            'classification': classification,
        })
    return entries


def _script_path(script):
    """A representative path for classification: the folder, else the manifest/entry path."""
    folder = _safe(lambda: script.folder, '')
    return folder or _safe(lambda: script.id, '')


def _fusion_essentials_folder():
    """The Fusion-Essentials add-in root (this file is commands/addinManager/entry.py)."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _set_run_on_startup(script, value):
    try:
        script.isRunOnStartup = value
        return True
    except Exception:
        futil.log(f'{CMD_NAME}: could not set run-on-startup\n' + traceback.format_exc())
        return False


def _unlink(script):
    try:
        return bool(script.unlink())
    except Exception:
        futil.log(f'{CMD_NAME}: unlink failed\n' + traceback.format_exc())
        return False


def _safe(getter, default):
    try:
        value = getter()
        return value if value is not None else default
    except Exception:
        return default
