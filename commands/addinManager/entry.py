# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Add-in Manager command: reload running add-ins and clean up the Scripts and Add-Ins list.

Fusion-side wiring only; the classification of each entry (and what removing it means) is delegated
to the pure, tested classify module, and the reload sequence to reload.py. The list is read live
from app.scripts, so what the dialog shows is always the real state, never a cached file.

TWO BUTTONS, ONE MACHINE
    The manager button opens the dialog. Beside it sits a second command definition, Reload All
    Add-ins, which is the dialog's reload action with the dialog taken away: it defines no command
    inputs, so Fusion auto-executes it (Command.isAutoExecute defaults true when a command declares
    no inputs) and the reload happens on the single click. Both routes call the same
    reload.reload_all, so there is one reload sequence to be right, not two.

WHAT THE DIALOG OFFERS, AND THE HONESTY BEHIND EACH CONTROL
    Every control acts the moment it is clicked (there is no OK to apply), and the status line then
    reports what Fusion actually did, read back rather than assumed.
    - Reload all running add-ins: stop/purge/run each, Fusion-Essentials deferred to last.
    - Run on startup (per add-in): a toggle switch over Script.isRunOnStartup. The switch is set from
      the value Fusion reports after the change, so a refused change shows as unchanged.
    - Remove (per add-in): asks first, then does what actually stops Fusion finding it again - see
      removal.py. A user-added add-in is unlinked and its files are left alone; one in Fusion's own
      add-ins folder (or an App Store bundle) has its folder moved to the Trash, never deleted
      outright. Shipped add-ins and Fusion-Essentials itself are refused with the reason.
"""

import os
import traceback

import adsk.core

from ...lib import fusion360utils as futil
from ... import config
from ..genPanels import entry as genPanels
from . import classify
from . import reload as _reload
from . import removal

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_addinManager'
CMD_NAME = 'Add-in Manager'
CMD_Description = (
    'Reload all running add-ins to pick up code changes, and clean up the Scripts and Add-Ins list '
    '- disable add-ins at startup or remove stale user-added entries.'
)
IS_PROMOTED = True

WORKSPACE_ID = 'FusionSolidEnvironment'
PANEL_ID = config.tools_panel_id
COMMAND_BESIDE_ID = ''

ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

# The one-click sibling: same reload machinery, no dialog. Its own definition (not a second control
# on the same one) so it can carry its own icon, tooltip, and place in the toolbar.
RELOAD_CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_addinManagerReloadAll'
RELOAD_CMD_NAME = 'Reload All Add-ins'
RELOAD_CMD_Description = (
    'Reload every running add-in in one click - stop, purge its cached Python modules, and run it '
    'again - so code changes take effect without restarting Fusion. Fusion-Essentials reloads last. '
    'The result is reported on the status bar; per-add-in detail goes to the Text Commands log.'
)
RELOAD_IS_PROMOTED = True
RELOAD_ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  'resources', 'reloadAll', '')

local_handlers = []
reload_handlers = []

#: Display-ordered live Script objects, built when the dialog opens; row index -> Script. Held for
#: the dialog's lifetime so execute() can act on the same objects the user saw.
_rows = []


def _button_definition(cmd_id, name, description, icon_folder):
    """The command definition 'cmd_id', created only when a stopped run did not leave one behind."""
    definitions = ui.commandDefinitions
    return definitions.itemById(cmd_id) or definitions.addButtonDefinition(
        cmd_id, name, description, icon_folder)


def start():
    cmd_def = _button_definition(CMD_ID, CMD_NAME, CMD_Description, ICON_FOLDER)
    futil.add_handler(cmd_def.commandCreated, command_created)
    # Add-in Manager is workspace-agnostic: place it in Design AND Manufacture.
    genPanels.add_command_control(cmd_def, is_promoted=IS_PROMOTED, cam=True)

    reload_def = _button_definition(
        RELOAD_CMD_ID, RELOAD_CMD_NAME, RELOAD_CMD_Description, RELOAD_ICON_FOLDER)
    futil.add_handler(reload_def.commandCreated, reload_all_created)
    genPanels.add_command_control(reload_def, is_promoted=RELOAD_IS_PROMOTED, cam=True,
                                  beside=CMD_ID)


def stop():
    for cmd_id in (RELOAD_CMD_ID, CMD_ID):
        try:
            genPanels.remove_command_control(cmd_id, cam=True)
            command_definition = ui.commandDefinitions.itemById(cmd_id)
            if command_definition:
                command_definition.deleteMe()
        except Exception:
            futil.handle_error(f'{CMD_NAME}.stop({cmd_id})')


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------
_INPUT_RELOAD_ALL = 'reload_all'
_INPUT_TABLE = 'addin_table'
_INPUT_STATUS = 'status'
_INPUT_SHOW_SHIPPED = 'show_shipped'

_RESOURCES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources')
TOGGLE_ON_ICON = os.path.join(_RESOURCES, 'toggleOn', '')
TOGGLE_OFF_ICON = os.path.join(_RESOURCES, 'toggleOff', '')
REMOVE_ICON = os.path.join(_RESOURCES, 'remove', '')
START_ICON = os.path.join(_RESOURCES, 'start', '')
STOP_ICON = os.path.join(_RESOURCES, 'stop', '')
RESTART_ICON = os.path.join(_RESOURCES, 'restart', '')

# First-open size; Fusion remembers whatever the user drags it to after that.
DIALOG_WIDTH = 780
DIALOG_HEIGHT = 560
DIALOG_MIN_WIDTH = 560
DIALOG_MIN_HEIGHT = 360


def command_created(args: adsk.core.CommandCreatedEventArgs):
    try:
        cmd = args.command
        futil.add_handler(cmd.inputChanged, command_input_changed, local_handlers=local_handlers)
        futil.add_handler(cmd.execute, command_execute, local_handlers=local_handlers)
        futil.add_handler(cmd.destroy, command_destroy, local_handlers=local_handlers)
        # Every control acts the moment it is clicked, so there is nothing for OK to apply.
        cmd.isOKButtonVisible = False
        cmd.cancelButtonText = 'Close'
        try:
            cmd.setDialogInitialSize(DIALOG_WIDTH, DIALOG_HEIGHT)
            cmd.setDialogMinimumSize(DIALOG_MIN_WIDTH, DIALOG_MIN_HEIGHT)
        except Exception:
            futil.log(f'{CMD_NAME}: could not size the dialog')

        inputs = cmd.commandInputs
        inputs.addBoolValueInput(_INPUT_RELOAD_ALL, 'Reload all running add-ins', False,
                                 RELOAD_ICON_FOLDER, False)
        inputs.addBoolValueInput(_INPUT_SHOW_SHIPPED, 'Also show Fusion internal/sample add-ins',
                                 True, '', False)
        status = inputs.addTextBoxCommandInput(_INPUT_STATUS, '', 'Loading add-ins...', 3, True)
        status.isFullWidth = True

        _build_table(inputs, show_shipped=False)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_created')


def _build_table(inputs, show_shipped, note=''):
    """(Re)build the add-in table from the live app.scripts collection."""
    global _rows
    _rows = []

    existing = inputs.itemById(_INPUT_TABLE)
    if existing:
        existing.deleteMe()

    table = inputs.addTableCommandInput(_INPUT_TABLE, 'Add-ins', len(_COLUMNS), _COLUMN_RATIO)
    table.maximumVisibleRows = 16
    table.minimumVisibleRows = 6
    table.isFullWidth = True
    _add_header(table, inputs)

    scan_roots = classify.default_scan_roots(os.environ.get('APPDATA', ''))
    entries = _live_entries(scan_roots)
    shown = 0
    for entry in entries:
        if not show_shipped and classify.is_shipped(entry['classification'].kind):
            continue
        _add_row(table, inputs, entry, len(_rows))
        _rows.append(entry)
        shown += 1

    dup = classify.is_duplicate_group([e for e in entries])
    summary = f'{shown} add-in(s) shown.'
    if dup:
        summary += ' Duplicates: ' + ', '.join(f'{name} x{len(g)}' for (name, _k), g in dup.items())
    _set_status(inputs, (note + '\n' + summary) if note else summary)


def _set_status(inputs, text):
    box = inputs.itemById(_INPUT_STATUS)
    if box:
        box.text = text


_COLUMNS = ['Add-in (kind)', 'Running', 'Start', 'Stop', 'Restart', 'Run on startup', 'Remove']
_COLUMN_RATIO = '6:2:1:1:1:2:1'


def _add_header(table, inputs):
    for col, text in enumerate(_COLUMNS):
        cell = inputs.addTextBoxCommandInput(f'hdr_{col}', '', f'<b>{text}</b>', 1, True)
        table.addCommandInput(cell, 0, col)


def _add_row(table, inputs, entry, row_index):
    row = table.rowCount
    classification = entry['classification']

    label = f"{entry['name']}  ({classification.kind.replace('_', ' ')})"
    name_cell = inputs.addTextBoxCommandInput(f'name_{row_index}', '', label, 1, True)
    name_cell.tooltip = entry['path'] or entry['name']
    running_cell = inputs.addTextBoxCommandInput(
        f'run_{row_index}', '', 'yes' if entry['is_running'] else 'no', 1, True)

    # A toggle switch: a button-style bool whose icon shows the state. Clicking it sets
    # run-on-startup immediately (see _toggle_startup).
    on = bool(entry['run_on_startup'])
    toggle = inputs.addBoolValueInput(f'toggle_{row_index}', '', False,
                                      TOGGLE_ON_ICON if on else TOGGLE_OFF_ICON, on)
    toggle.tooltip = _toggle_tooltip(on)

    shipped = classify.is_shipped(classification.kind)
    remove = inputs.addBoolValueInput(f'remove_{row_index}', '', False, REMOVE_ICON, False)
    remove.tooltip = classification.purge_meaning if shipped else 'Remove this add-in from Fusion'
    remove.isEnabled = not shipped

    # Start / Stop / Restart. Shipped add-ins refuse stop(), so none of the three is offered for
    # them; Fusion-Essentials cannot stop the code running this dialog, so its Stop is disabled
    # (its Restart is the deferred self-reload).
    running = bool(entry['is_running'])
    is_self = entry['is_self']
    start = inputs.addBoolValueInput(f'start_{row_index}', '', False, START_ICON, False)
    start.tooltip = 'Start this add-in'
    start.isEnabled = not shipped and not running
    stop = inputs.addBoolValueInput(f'stop_{row_index}', '', False, STOP_ICON, False)
    stop.tooltip = ('Fusion-Essentials cannot stop itself from its own dialog - use Restart, or '
                    "Fusion's Scripts and Add-Ins dialog" if is_self else 'Stop this add-in')
    stop.isEnabled = not shipped and running and not is_self
    restart = inputs.addBoolValueInput(f'restart_{row_index}', '', False, RESTART_ICON, False)
    restart.tooltip = ('Restart Fusion-Essentials (this dialog closes)' if is_self else
                       'Stop, reload its code, and start this add-in again')
    restart.isEnabled = not shipped and running

    for col, cell in enumerate((name_cell, running_cell, start, stop, restart, toggle, remove)):
        table.addCommandInput(cell, row, col)


def _toggle_tooltip(on):
    return ('Runs when Fusion starts - click to stop it running at startup' if on
            else 'Does not run at startup - click to run it when Fusion starts')


def command_input_changed(args: adsk.core.InputChangedEventArgs):
    try:
        changed = args.input
        cid = changed.id
        if cid == _INPUT_RELOAD_ALL and changed.value:
            _do_reload_all(args.inputs)
            changed.value = False
        elif cid == _INPUT_SHOW_SHIPPED:
            _build_table(args.inputs, show_shipped=changed.value)
        elif cid.startswith('toggle_'):
            _toggle_startup(args.inputs, changed, int(cid.split('_', 1)[1]))
        elif cid.startswith('remove_') and changed.value:
            changed.value = False
            _remove(args.inputs, int(cid.split('_', 1)[1]))
        elif cid.split('_', 1)[0] in ('start', 'stop', 'restart') and changed.value:
            changed.value = False
            action, index = cid.split('_', 1)
            _run_action(args.inputs, action, int(index))
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_input_changed')


def _run_action(inputs, action, index):
    """Start, stop, or restart one add-in, then rebuild the table from Fusion's real state."""
    if index >= len(_rows):
        return
    entry = _rows[index]
    script = entry['script']
    if entry['is_self']:
        if action == 'restart':
            ok = _reload._schedule_self_reload(_fusion_essentials_folder())
            _set_status(inputs, 'Fusion-Essentials is restarting - this dialog will close.' if ok
                        else 'Fusion-Essentials could not schedule its own restart - see the log.')
        return
    if action == 'start':
        ok, message = _reload.start_script(script)
    elif action == 'stop':
        ok, message = _reload.stop_script(script)
    else:
        ok, message = _reload.reload_script(script)
    message = message if ok else f'FAILED - {message}'
    futil.log(f'{CMD_NAME}: {message}', force_console=not ok)
    _refresh_row(inputs, index)
    _set_status(inputs, message)


def _toggle_startup(inputs, toggle, index):
    """Apply the toggle to Script.isRunOnStartup, then show what Fusion actually reports."""
    if index >= len(_rows):
        return
    entry = _rows[index]
    want = bool(toggle.value)
    _set_run_on_startup(entry['script'], want)
    actual = bool(_safe(lambda: entry['script'].isRunOnStartup, not want))
    entry['run_on_startup'] = actual
    toggle.value = actual
    toggle.resourceFolder = TOGGLE_ON_ICON if actual else TOGGLE_OFF_ICON
    toggle.tooltip = _toggle_tooltip(actual)
    if actual == want:
        message = f"{entry['name']}: {'runs' if actual else 'will not run'} at startup."
    else:
        message = f"{entry['name']}: Fusion did not accept the change - run on startup is still {'on' if actual else 'off'}."
    futil.log(f'{CMD_NAME}: {message}')
    _set_status(inputs, message)


def _remove(inputs, index):
    """Confirm, then unlink (user-added) or move to the Trash (Fusion's own folders)."""
    if index >= len(_rows):
        return
    entry = _rows[index]
    scan_roots = classify.default_scan_roots(os.environ.get('APPDATA', ''))
    linked = _is_linked(entry['script'])
    scan_link = '' if linked else removal.find_scan_link(entry['path'], scan_roots)
    plan = removal.plan_removal(entry['name'], entry['path'], entry['kind'], scan_roots,
                                _fusion_essentials_folder(), linked=linked, scan_link=scan_link)
    if plan.action == removal.ACTION_REFUSE:
        _set_status(inputs, f'Not removed - {plan.summary}')
        futil.log(f'{CMD_NAME}: remove refused - {plan.summary}')
        return

    answer = ui.messageBox(plan.summary + '\n\nContinue?', f'Remove {entry["name"]}',
                           adsk.core.MessageBoxButtonTypes.YesNoButtonType,
                           adsk.core.MessageBoxIconTypes.QuestionIconType)
    if answer != adsk.core.DialogResults.DialogYes:
        _set_status(inputs, f"{entry['name']}: not removed.")
        return

    script = entry['script']
    if _safe(lambda: script.isRunning, False):
        _safe(lambda: script.stop(), False)

    if plan.action == removal.ACTION_UNLINK:
        done = _unlink(script) and not _still_listed(entry['path'])
        removed_ok = done
        message = (f"{entry['name']} removed from Fusion's list; its files were not touched." if done
                   else f"{entry['name']}: Fusion refused to unlink it - nothing changed. See the Text Commands log.")
    else:
        # Off the startup list first, so if the move fails it at least stops loading. Only a
        # "+"-linked entry can be unlinked; Fusion raises for any other.
        _set_run_on_startup(script, False)
        if linked:
            _safe(lambda: script.unlink(), False)
        moved, detail = removal.move_to_trash(plan.target)
        removed_ok = moved
        message = (f"{entry['name']} removed - its folder was {detail}. Fusion will not find it again."
                   if moved else
                   f"{entry['name']}: NOT removed - {detail}. Run on startup was turned off.")
    futil.log(f'{CMD_NAME}: {message}', force_console=True)
    if removed_ok:
        _mark_removed(inputs, index)
    else:
        _refresh_row(inputs, index)
    _set_status(inputs, message)


def _is_linked(script):
    """Whether Fusion holds this entry as a "+"-linked add-in - the only kind unlink() accepts."""
    linked = getattr(adsk.core.ScriptSourceLocations, 'LinkedScriptSourceLocation', 5)
    return _safe(lambda: script.location, None) == linked


# The table is never deleted or rebuilt from inside a click on one of its own cells: destroying the
# input whose event is running leaves Fusion's dialog unresponsive (seen live after Remove). Rows
# are updated in place instead; only the 'show shipped' checkbox, outside the table, rebuilds it.
def _refresh_row(inputs, index):
    """Re-read one add-in's state from Fusion and update its row's cells in place."""
    if index >= len(_rows):
        return
    entry = _rows[index]
    script = entry['script']
    running = bool(_safe(lambda: script.isRunning, False))
    entry['is_running'] = running
    shipped = classify.is_shipped(entry['classification'].kind)
    cell = inputs.itemById(f'run_{index}')
    if cell:
        cell.text = 'yes' if running else 'no'
    start, stop, restart = (inputs.itemById(f'{kind}_{index}') for kind in ('start', 'stop', 'restart'))
    if start:
        start.isEnabled = not shipped and not running
    if stop:
        stop.isEnabled = not shipped and running and not entry['is_self']
    if restart:
        restart.isEnabled = not shipped and running
    toggle = inputs.itemById(f'toggle_{index}')
    if toggle:
        on = bool(_safe(lambda: script.isRunOnStartup, False))
        toggle.value = on
        toggle.resourceFolder = TOGGLE_ON_ICON if on else TOGGLE_OFF_ICON


def _mark_removed(inputs, index):
    """Grey out a removed add-in's row: struck-through name, every control disabled."""
    entry = _rows[index]
    name = inputs.itemById(f'name_{index}')
    if name:
        name.formattedText = f"<s>{entry['name']}</s>  (removed)"
    run = inputs.itemById(f'run_{index}')
    if run:
        run.text = '-'
    for kind in ('start', 'stop', 'restart', 'toggle', 'remove'):
        control = inputs.itemById(f'{kind}_{index}')
        if control:
            control.isEnabled = False


def _still_listed(path):
    target = (path or '').replace('\\', '/').rstrip('/').lower()
    for script in _all_scripts():
        if (_script_path(script) or '').replace('\\', '/').rstrip('/').lower() == target:
            return True
    return False


def command_execute(args: adsk.core.CommandEventArgs):
    """Nothing to apply: every control in this dialog takes effect when it is clicked."""


def command_destroy(args: adsk.core.CommandEventArgs):
    global _rows
    local_handlers.clear()
    _rows = []


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------
def _reload_all_now() -> str:
    """Run the reload over every running add-in and return a one-line summary.

    The single place the reload is driven from - the dialog button and the toolbar button both come
    here, so there is one sequence to get right. Every per-add-in failure is logged individually;
    the returned line is the headline only.
    """
    result = _reload.reload_all(_all_scripts(), _fusion_essentials_folder(), include_self=True)
    if result.get('busy'):
        futil.log(f'{CMD_NAME}: {_reload.BUSY_MESSAGE}', force_console=True)
        return f'Reload all: {_reload.BUSY_MESSAGE}'

    parts = []
    if result['reloaded']:
        parts.append(f"reloaded {len(result['reloaded'])}")
    if result['failed']:
        parts.append(f"{len(result['failed'])} FAILED")
    if result['self_deferred']:
        parts.append('Fusion-Essentials reloading last (~1s)')
    summary = 'Reload all: ' + (', '.join(parts) if parts else 'nothing running to reload')

    for message in result['reloaded']:
        futil.log(f'{CMD_NAME}: {message}')
    # A failure must name itself where the user looks: the Text Commands palette and the headline.
    for message in result['failed']:
        futil.log(f'{CMD_NAME}: reload FAILED - {message}', force_console=True)
    if result['failed']:
        summary += ' (' + '; '.join(result['failed']) + ')'
    futil.log(f'{CMD_NAME}: {summary}', force_console=True)
    return summary


def _do_reload_all(inputs):
    summary = _reload_all_now()
    for index in range(len(_rows)):
        _refresh_row(inputs, index)
    _set_status(inputs, summary)


# ---------------------------------------------------------------------------
# Reload All Add-ins (the one-click toolbar button)
# ---------------------------------------------------------------------------
def reload_all_created(args: adsk.core.CommandCreatedEventArgs):
    """No command inputs are added, so Fusion auto-executes: one click, no dialog."""
    try:
        cmd = args.command
        cmd.isAutoExecute = True
        futil.add_handler(cmd.execute, reload_all_execute, local_handlers=reload_handlers)
        futil.add_handler(cmd.destroy, reload_all_destroy, local_handlers=reload_handlers)
    except Exception:
        futil.handle_error(f'{RELOAD_CMD_NAME}.commandCreated')


def reload_all_execute(args: adsk.core.CommandEventArgs):
    try:
        summary = _reload_all_now()
    except Exception:
        futil.handle_error(f'{RELOAD_CMD_NAME}.execute')
        summary = 'Reload all: FAILED - see the Text Commands log'
    # The status bar is the only feedback a no-dialog command has; doEvents forces it to paint
    # before the reload's own work blocks the UI thread again.
    try:
        ui.statusMessage = f'{RELOAD_CMD_NAME}: {summary}'
        adsk.doEvents()
    except Exception:
        futil.log(f'{RELOAD_CMD_NAME}: could not update the status bar - {summary}')


def reload_all_destroy(args: adsk.core.CommandEventArgs):
    reload_handlers.clear()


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
            'run_on_startup': _safe(lambda: script.isRunOnStartup, False),
            'is_self': _reload.is_self_folder(path, _fusion_essentials_folder()),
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
