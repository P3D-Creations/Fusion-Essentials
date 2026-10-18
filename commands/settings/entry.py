import json
import adsk.core, adsk.fusion, adsk.cam, traceback
import os
from ...lib import fusion360utils as futil
from ... import config
from ... import shared_state
from ..genPanels import entry as genPanels
from . import icon_paths
from . import layout
import time
import random
from typing import List
import math

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Settings'
CMD_NAME = 'Fusion Essentials Settings'
CMD_Description = 'Change the settings and default behavior of Fusion Essentials'
IS_PROMOTED = True

WORKSPACE_ID = 'FusionSolidEnvironment'
PANEL_ID = config.tools_panel_id
COMMAND_BESIDE_ID = ''

ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

# This file is <addin_root>/commands/settings/entry.py, so the add-in root is three levels up. Every
# stored img_path is repaired against it, because a settings file written before the add-in folder
# moved still points at the OLD absolute location (see icon_paths).
ADDIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_ICON_FOLDER = os.path.join(ADDIN_ROOT, 'commands', 'resources', 'default', '')
# The shared Design Tools page (Clean Chamfer + Color Holes + Surface Offset) has its own tab icon.
DESIGN_TOOLS_ICON_FOLDER = os.path.join(ADDIN_ROOT, 'commands', 'resources', 'designTools', '')

MODULE_PREFIX = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_'

# Local list of event handlers used to maintain a reference so
# they are not released and garbage collected.
local_handlers = []

running_commands = []
current_commands = []

#: The command modules, kept so the dialog can read each one's SETTINGS_SECTIONS and current labels.
_modules = []


def start(commands: List):
    _modules[:] = list(commands)
    current_commands[:] = list(commands)
    cmd_def = (ui.commandDefinitions.itemById(CMD_ID)
               or ui.commandDefinitions.addButtonDefinition(CMD_ID, CMD_NAME, CMD_Description,
                                                            ICON_FOLDER))
    futil.add_handler(cmd_def.commandCreated, command_created)
    # Settings is workspace-agnostic: place it in the add-in panel in both Design and Manufacture.
    genPanels.add_command_control(cmd_def, is_promoted=IS_PROMOTED, cam=True)
    feature_settings = shared_state.load_settings("FEATURE_ENABLEMENT")
    enabled = []
    for command in commands:
        entry = feature_settings.get(command.CMD_ID.replace(" ", "_"))
        if isinstance(entry, dict) and entry.get("default"):
            enabled.append(command)
    failed = start_each(enabled)
    if failed:
        _report_start_failures(failed)


def start_each(commands) -> list:
    """Start each command on its own; one that raises is stopped again and the rest still start.

    Returns [(command name, error text)] for the ones that did not start.
    """
    failed = []
    for command in commands:
        try:
            command.start()
            running_commands.append(command)
        except Exception as e:
            futil.log(f'{CMD_NAME}: {_name(command)} did not start\n' + traceback.format_exc(),
                      adsk.core.LogLevels.ErrorLogLevel, force_console=True)
            failed.append((_name(command), f'{type(e).__name__}: {e}'))
            stop_each([command])
    return failed


def stop_each(commands) -> list:
    """Stop each command on its own, so one that raises does not leave the rest registered.

    Returns [(command name, error text)] for the ones whose stop raised.
    """
    failed = []
    for command in commands:
        try:
            command.stop()
        except Exception as e:
            futil.log(f'{CMD_NAME}: {_name(command)} did not stop cleanly\n' + traceback.format_exc(),
                      adsk.core.LogLevels.ErrorLogLevel, force_console=True)
            failed.append((_name(command), f'{type(e).__name__}: {e}'))
    return failed


def _name(command):
    return str(getattr(command, 'CMD_NAME', None) or getattr(command, 'CMD_ID', None) or command)


def _report_start_failures(failed):
    lines = '\n'.join(f'- {name}: {error}' for name, error in failed)
    message = (f'Fusion-Essentials started, but {len(failed)} command(s) did not:\n{lines}\n'
               'The other commands are available. The Text Commands log has the details.')
    try:
        ui.messageBox(message, CMD_NAME)
    except Exception:
        futil.log(message, force_console=True)


def stop():
    stop_each(list(running_commands))
    running_commands.clear()
    current_commands.clear()
    try:
        # Remove the Settings control from every add-in panel it was placed in (Design + Manufacture).
        genPanels.remove_command_control(CMD_ID, cam=True)
        command_definition = ui.commandDefinitions.itemById(CMD_ID)
        if command_definition:
            command_definition.deleteMe()
    except Exception:
        futil.handle_error(f'{CMD_NAME}.stop')

def correct_path_relative(path: str) -> str:
    """Rebase a stored icon folder onto THIS install, falling back to one that exists.

    The last 'commands' segment is the split point, exactly as before - but on the path SEGMENT, so
    a path stored with either separator repairs on either platform, and the result is verified on
    disk. Handing Fusion a resource folder that does not exist is what makes the whole dialog fail
    to open, so an unverifiable path becomes the add-in's own default icon instead.
    """
    return icon_paths.repair_icon_path(path, ADDIN_ROOT, DEFAULT_ICON_FOLDER)

# Dialog geometry. Fusion remembers a size the user drags to, so this only sets the first-open
# size and a floor - wide enough that the longest short label and its control sit on one line.
DIALOG_WIDTH = 580
DIALOG_HEIGHT = 640
DIALOG_MIN_WIDTH = 440
DIALOG_MIN_HEIGHT = 320

# input id -> (module_id, setting_key). Input ids are generated, not the raw setting key, because two
# modules sharing one page may both own a key of the same name, and ids must be unique per dialog.
_input_map = {}


def command_created(args):
    try:
        event_args = adsk.core.CommandCreatedEventArgs.cast(args)
        cmd = event_args.command
        inputs = cmd.commandInputs
        _input_map.clear()
        try:
            cmd.setDialogInitialSize(DIALOG_WIDTH, DIALOG_HEIGHT)
            cmd.setDialogMinimumSize(DIALOG_MIN_WIDTH, DIALOG_MIN_HEIGHT)
        except Exception:
            futil.log(f'{CMD_NAME}: could not size the dialog\n' + traceback.format_exc())

        all_module_settings = shared_state.get_all_module_settings()
        pages = layout.plan_pages(list(all_module_settings.keys()), MODULE_PREFIX)

        # Each page is built independently: one module whose stored block is malformed (no settings
        # dict, a setting with no label/default) loses ITS section and is logged, instead of raising
        # out of the handler and leaving the user with a traceback box and no settings at all.
        for page_id, page_title, members in pages:
            try:
                usable = [m for m in members if _well_formed(all_module_settings.get(m))]
                if not usable:
                    futil.log(f'{CMD_NAME}: skipping malformed settings block(s) {members!r}')
                    continue
                first = all_module_settings[usable[0]]
                title = page_title or first.get("name", usable[0])
                icon = _page_icon(page_id, first)
                tab = inputs.addTabCommandInput(f'page_{page_id}', title, icon)

                if page_id == layout.FEATURE_PAGE_ID:
                    _build_feature_page(tab.children, first["settings"])
                    continue

                for index, module_id in enumerate(usable):
                    module_data = all_module_settings[module_id]
                    if len(usable) > 1:
                        # A shared page: each module under its own heading, a divider between.
                        if index > 0:
                            tab.children.addSeparatorCommandInput(f'sep_{page_id}_{index}')
                        heading = tab.children.addTextBoxCommandInput(
                            f'head_{page_id}_{index}', '',
                            f'<b>{module_data.get("name", module_id)}</b>', 1, True)
                        heading.isFullWidth = True
                    _build_section(tab.children, module_id, module_data["settings"])
            except Exception:
                futil.log(f'{CMD_NAME}: settings page {page_id!r} failed to build\n' + traceback.format_exc())

        futil.add_handler(args.command.inputChanged, input_changed_handler, local_handlers=local_handlers)
        futil.add_handler(args.command.destroy, command_destroy, local_handlers=local_handlers)

    except:
        ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


def command_destroy(args):
    """The dialog closed: release its handlers so they do not pile up across openings."""
    local_handlers.clear()
    _input_map.clear()


def _well_formed(module_data):
    return isinstance(module_data, dict) and isinstance(module_data.get("settings"), dict)


def _page_icon(page_id, module_data):
    if page_id == 'DESIGN_TOOLS':
        return DESIGN_TOOLS_ICON_FOLDER if os.path.isdir(DESIGN_TOOLS_ICON_FOLDER) else DEFAULT_ICON_FOLDER
    return correct_path_relative(module_data.get("img_path", ""))


def _next_id(module_id, setting_key):
    input_id = f'set_{len(_input_map)}'
    _input_map[input_id] = (module_id, setting_key)
    return input_id


def _build_feature_page(children, settings):
    """The feature on/off checkboxes, split into two columns, sorted by name."""
    note = children.addTextBoxCommandInput(
        'feature_note', '',
        'Turn each tool on or off. Changes take effect the next time Fusion-Essentials starts '
        '(restart Fusion, or use Reload All Add-ins).', 2, True)
    note.isFullWidth = True
    rows = [(key, _feature_name(meta), meta) for key, meta in settings.items() if isinstance(meta, dict)]
    rows.sort(key=lambda row: row[1].lower())
    _checkbox_grid(children, layout.FEATURE_PAGE_ID, rows, 'feature_table')


def _feature_name(meta):
    label = str(meta.get("label", ""))
    return label[len('Enable '):] if label.startswith('Enable ') else label


def _checkbox_grid(children, module_id, rows, table_id):
    """Checkboxes in a two-column table: [box | name | box | name], filled down then across.

    A table cell shows a control but not its name, so each checkbox sits beside a text cell.
    rows: [(key, display name, stored metadata)].
    """
    cells = layout.two_columns(rows)
    table = children.addTableCommandInput(table_id, '', 4, '1:7:1:7')
    table.hasGrid = False
    try:
        table.tablePresentationStyle = adsk.core.TablePresentationStyles.transparentBackgroundTablePresentationStyle
    except Exception:
        pass
    count = max(1, max((row for row, _col, _item in cells), default=0) + 1)
    # Maximum first: Fusion rejects a minimum larger than the current maximum.
    table.maximumVisibleRows = count
    table.minimumVisibleRows = count
    for row, col, (key, name, meta) in cells:
        box = children.addBoolValueInput(_next_id(module_id, key), '', True, '',
                                         bool(meta.get("default", False)))
        box.tooltip = str(meta.get("label", name))
        text = children.addTextBoxCommandInput(f'{table_id}_name_{row}_{col}', '', name, 1, True)
        table.addCommandInput(box, row, col * 2)
        table.addCommandInput(text, row, col * 2 + 1)


def _module_for(module_id):
    """The command module that owns a settings group (by CMD_ID or SETTINGS_ID), or None."""
    for module in _modules:
        if module_id in (getattr(module, 'SETTINGS_ID', None), getattr(module, 'CMD_ID', None)):
            return module
    return None


def _build_section(children, module_id, settings):
    """One module's settings: under its declared subheadings, in its declared order.

    Labels and notes come from the module's code when it declares them (SETTINGS_SECTIONS), so a
    settings file written by an older version never shows a stale label; the full stored label is
    the tooltip either way.
    """
    module = _module_for(module_id)
    sections = getattr(module, 'SETTINGS_SECTIONS', None)
    shipped = getattr(module, 'DEFAULT_SETTINGS', {}) or {}
    keys = [k for k, meta in settings.items() if isinstance(meta, dict)]
    for index, (heading, columns, rows) in enumerate(layout.plan_sections(keys, sections)):
        if heading:
            if index > 0:
                children.addSeparatorCommandInput(f'sep_{module_id}_{index}')
            head = children.addTextBoxCommandInput(f'sub_{module_id}_{index}', '',
                                                   f'<b>{heading}</b>', 1, True)
            head.isFullWidth = True
        if columns == 2:
            grid = [(key, label or _feature_name(shipped.get(key) or settings[key]), settings[key])
                    for key, label, _note in rows]
            _checkbox_grid(children, module_id, grid, f'grid_{len(_input_map)}')
            continue
        for key, label, note in rows:
            meta = settings[key]
            full = str((shipped.get(key) or {}).get("label") or meta.get("label", key))
            _add_control(children, module_id, key, meta, label or full, full)
            if note:
                text = children.addTextBoxCommandInput(f'note_{len(_input_map)}', '', note,
                                                       layout.wrap_rows(note), True)
                text.isFullWidth = True


def _add_control(children, module_id, key, meta, name, tooltip):
    """One setting's input, named 'name'. Returns the control, or None for an unknown type."""
    setting_type = meta.get("type")
    input_id = _next_id(module_id, key)
    if setting_type in ("button", "checkbox"):
        control = children.addBoolValueInput(input_id, name, setting_type == "checkbox", "",
                                             bool(meta.get("default", False)))
    elif setting_type == "dropdown":
        control = children.addDropDownCommandInput(input_id, name, adsk.core.DropDownStyles.TextListDropDownStyle)
        for option in meta.get("options", []):
            control.listItems.add(option, option == meta.get("default"))
    elif setting_type == "text":
        # A free-text value (e.g. the MCP server's bearer token): shown so the user can copy it into
        # a client config, and editable so they can paste their own.
        control = children.addStringValueInput(input_id, name, str(meta.get("default", "")))
    elif setting_type == "number":
        # A whole number (e.g. the MCP server port), bounded by the row's own "min"/"max"; the
        # module still validates what it reads.
        value = meta.get("default", 0)
        value = value if type(value) is int else 0
        low, high = int(meta.get("min", 0)), int(meta.get("max", 65535))
        control = children.addIntegerSpinnerCommandInput(input_id, name, low, high, 1,
                                                         min(max(value, low), high))
    else:
        _input_map.pop(input_id, None)
        return None
    control.tooltip = tooltip
    return control


def input_changed_handler(args: adsk.core.InputChangedEventArgs):
    try:
        changed_input = args.input
        target = _input_map.get(changed_input.id)
        if target is None:
            return                      # a heading, label, or table - nothing to save
        module_name, setting_key = target

        module_settings = shared_state.load_settings(module_name)
        if setting_key not in module_settings or not isinstance(module_settings[setting_key], dict):
            futil.log(f'{CMD_NAME}: {module_name}.{setting_key} is not in the settings file - not saved')
            return

        if isinstance(changed_input, adsk.core.DropDownCommandInput):
            selected_item = changed_input.selectedItem
            if selected_item:
                module_settings[setting_key]["default"] = selected_item.name
        elif isinstance(changed_input, adsk.core.StringValueCommandInput):
            module_settings[setting_key]["default"] = changed_input.value
        elif isinstance(changed_input, adsk.core.IntegerSpinnerCommandInput):
            module_settings[setting_key]["default"] = int(changed_input.value)
        elif isinstance(changed_input, adsk.core.BoolValueCommandInput):
            module_settings[setting_key]["default"] = changed_input.value

        shared_state.save_settings(module_name, module_settings)

    except:
        ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))
