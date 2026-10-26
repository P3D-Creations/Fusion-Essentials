# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync: keep the document's tools and the tool libraries in step, both ways, with a review.

ONE PAGE DOES THE WHOLE JOB
    resources/toolsync.html runs in a Fusion palette: choose the job (Update from Library / Update
    Library / Limit Spindle Speed / Clean Unused Tools / Deduplicate Tools), the operations (setups
    stacked in browser order, each with its machine), the libraries (a folder tree), the match
    method and the fields; preview every tool before/after; apply; see each row's outcome; go
    again without closing. Internally the first three are the modes pull / push / audit.
    Pull    library -> document: each operation's tool is replaced by the chosen library tool,
            with the selected fields, in the checked operations or every operation using it.
    Push    document -> libraries: each document tool (optionally carrying its operations' current
            cutting values in its presets) is copied into every matching library tool checked,
            limited to the machine folder's maximum spindle speed.
    Audit   presets above their machine folder's maximum spindle speed are limited (feedrates
            scaled, feed per tooth held).
    Clean   document tools no operation uses are removed (document_tools.plan_clean).
    Dedupe  identical document tools are merged; near ones merged or renumbered, as chosen.
    Preset  one operation's cutting values are saved into its tool's preset (presets engine);
            Save and Update Library then writes that tool's presets into the matching library
            tools (the push path), only after the document write is verified.
    What is written is exactly the plan's JSON for the final choices (plan.resolve_*); every
    library write is re-read and compared (library.save_library), every relink read back.

MESSAGES (page <-> Python; all JSON, every request carries 'rid', every reply echoes it)
    page -> Python   adsk.fusionSendData(action, json): 'init', 'plan', 'apply', 'selection',
                     'cancel'. 'plan' and 'apply' take a mode from app_data.MODES. The reply is
                     returned ONCE, as returnData (the promise fusionSendData returns); a plan's
                     drawings travel once, as its 'svgs' map (app_data.Thumbs).
    Python -> page   sendInfoToHTML('preselect', json) when an entry point opens the page while
                     it is already loaded. Shapes are documented in app_data and the page.
    Every adsk call runs inside the incomingFromHTML handler, on Fusion's main thread.

WHERE THE ENTRY POINTS ARE
    Tool Sync in the Manufacture toolbar (Manage panel and the Fusion-Essentials panel); an
    operation's right-click menu (Update Tool from Library / Update Tool in Library / Save Preset);
    and, when Fusion still offers the hidden SandvikIntegration API (integration.py, Settings >
    Operation dialog), two operation-dialog buttons with Fusion's fixed labels: Select
    Assembly... = Update Tool from Library, Get Cutting Data = Save Preset. A button or
    right-click entry opens straight into its view when app_data.dialog_route can resolve it.

MACHINE FOLDERS
    Settings > Tool Sync lists every machine folder found in the hub (hub://<Hub>/<Machine>/...);
    each has a maximum spindle speed (0 = no limit), read at plan time, and optional match terms.
    The page
    suggests (pre-selects) the folder whose name matches the setups' machine (machines.suggest_machines
    on library.machine_facts); 'init' carries the per-machine suggestions, 'plan' notes picked
    libraries that sit outside them.

MATCHING
    matching.rank scores every library tool; Settings > Tool Sync > Matching holds whether the
    best match is selected automatically and at which rank, the libraries matching skips, and the
    master libraries whose presets Update from Library can offer, limited to the machine.
"""

import json
import os
import sys
import traceback

import adsk.cam
import adsk.core

from ...lib import fusion360utils as futil
from ... import config
from ... import shared_state
from . import app_data, dialog_labels, integration, library, machines, matching, sync, toolrecord

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Update_Tools_from_Libraries'
CMD_NAME = 'Tool Sync'
CMD_Description = ('Updates document tools from a Tool Library, updates library tools from the '
                   'document, limits preset spindle speeds per machine, and removes unused or '
                   'duplicate document tools. Every change is previewed before it is applied.')
IS_PROMOTED = True
PULL_CMD_ID = f'{CMD_ID}_pull'
PUSH_CMD_ID = f'{CMD_ID}_push'
PRESET_CMD_ID = f'{CMD_ID}_preset'
REPLACE_CMD_ID = f'{CMD_ID}_replace'
#: Right-click entries on an operation: (command id, name, page mode, tooltip).
CONTEXT_ENTRIES = (
    (PULL_CMD_ID, 'Update Tool from Library', 'pull',
     "Opens Tool Sync to update the selected operations' tool from a Tool Library."),
    (PUSH_CMD_ID, 'Update Tool in Library', 'push',
     "Opens Tool Sync to update the matching library tools from the selected operations' tool."),
    (REPLACE_CMD_ID, 'Replace Tool', 'replace',
     "Opens Tool Sync to replace the selected operations' tool with a different tool."),
    (PRESET_CMD_ID, 'Save Preset', 'preset',
     "Opens Tool Sync to save the selected operation's cutting values as a preset of its tool."))

WORKSPACE_ID = 'CAMEnvironment'
PANEL_ID = 'CAMManagePanel'
ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')
PALETTE_ID = f'{CMD_ID}_palette'
PALETTE_NAME = 'Tool Sync'
PALETTE_WIDTH, PALETTE_HEIGHT = 1180, 820
_HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', 'toolsync.html')
# A palette needs a URL; a raw Windows path's backslashes become %5C and the page fails to load.
PALETTE_URL = 'file:///' + _HTML_PATH.replace('\\', '/').lstrip('/')
THUMB_HEIGHT_PX = 150

DEFAULT_SETTINGS = {
    'match_method': {
        'type': 'dropdown',
        'label': 'How a document tool and a library tool are matched. Change it in Tool Sync for '
                 'each preview.',
        'options': [matching.METHOD_LABELS[m] for m in matching.METHODS],
        'default': matching.METHOD_LABELS[matching.DEFAULT_METHOD],
    },
    app_data.AUTO_SELECT_KEY: {
        'type': 'checkbox', 'default': True,
        'label': 'Selects a library tool in the preview when it is the one clear match at the '
                 'minimum rank. Clear it to select every match yourself.',
    },
    app_data.THRESHOLD_KEY: {
        'type': 'dropdown',
        'label': 'The lowest rank a match needs to be selected automatically. Best: Product ID '
                 'and geometry agree. Likely: Product ID, or geometry and description, agree.',
        'options': [app_data.TIER_LABELS['certain'], app_data.TIER_LABELS['likely']],
        'default': app_data.TIER_LABELS['certain'],
    },
    app_data.EXCLUDED_KEY: {
        'type': 'text', 'default': '',
        'label': 'Libraries and folders that matching skips, as paths separated by commas, for '
                 'example Shop Hub/Archive. A name alone matches that folder or library anywhere. '
                 'They stay in the library list, marked Excluded.',
    },
    app_data.MASTER_KEY: {
        'type': 'text', 'default': '',
        'label': 'Libraries or folders that hold each tool at its ideal cutting values, as paths '
                 'separated by commas, for example Shop Hub/All Tools. Update from Library can '
                 "take a machine copy's presets from its master copy, limited to the machine's "
                 'maximum spindle speed.',
    },
    app_data.MIRROR_KEY: {
        'type': 'text', 'default': '',
        'label': 'Hub libraries mirrored to a cloud copy, one per line as HUB_URL => CLOUD_URL. '
                 'The hub is the master; Sync mirrors in Tool Sync copies each hub onto its cloud '
                 'mirror, one way. A cloud copy has none of a hub library\'s write and offline '
                 'limits, so it is a usable fallback.',
    },
    'dialog_buttons': {
        'type': 'checkbox', 'label': 'Add buttons to the operation dialog', 'default': True,
    },
    'dialog_labels': {
        'type': 'checkbox', 'default': True,
        'label': 'Relabel the operation dialog buttons for Tool Sync (macOS). At start, Tool Sync '
                 'asks once per Fusion build to change Select Assembly... and Get Cutting Data to '
                 'Update Tool and Save Preset and to blank the Powered by CoroPlus caption. '
                 'Restart Fusion after the change. A Fusion update restores the original labels.',
    },
}
#: A plain string in the settings file (the Settings dialog shows only dict rows): the build whose
#: relabel prompt was cancelled.
DECLINED_BUILD_KEY = 'dialog_labels_declined_build'
shared_state.load_settings_init(CMD_ID, CMD_NAME, DEFAULT_SETTINGS, ICON_FOLDER)
# The machine sections stay at indices 1 and 2: _walk_libraries fills them in place.
RPM_SECTION = 'Maximum spindle speed (rpm, 0 = no limit)'
MATCH_SECTION = 'Machine folder match terms'
SETTINGS_SECTIONS = [
    ('Matching', [('match_method', 'Method'),
                  (app_data.AUTO_SELECT_KEY, 'Select the best match automatically'),
                  (app_data.THRESHOLD_KEY, 'Minimum rank'),
                  (app_data.EXCLUDED_KEY, 'Excluded from matching'),
                  (app_data.MASTER_KEY, 'Master libraries')]),
    (RPM_SECTION, []),
    (MATCH_SECTION, []),
    ('Operation dialog', [('dialog_buttons', 'Add buttons to the operation dialog',
                           'Select Assembly... opens Update Tool from Library; '
                           'Get Cutting Data opens Save Preset. Fusion draws those labels unless '
                           'they are relabeled below. Takes effect the next time an operation '
                           'dialog opens.'),
                          ('dialog_labels', 'Relabel the operation dialog buttons (macOS)',
                           'Asks at start, once per Fusion build, to relabel the buttons Update '
                           'Tool and Save Preset and blank the Powered by CoroPlus caption. Restart '
                           'Fusion after relabeling; a Fusion update restores the original labels.')]),
    ('Library mirror (hub -> cloud)',
     [(app_data.MIRROR_KEY, 'Hub to cloud mirrors',
       'One per line as HUB_URL => CLOUD_URL. The hub is the master; Sync mirrors in Tool Sync '
       'copies each hub onto its cloud mirror, one way.')]),
]

local_handlers = []
_palette_handlers = []
_library_pairs = None           # [(url, display)] from the last walk this session
_library_notes = []
_pending_preselect = None       # what a right-click entry asked for, until the page reads it
_session = {'plan_id': 0, 'state': None, 'document': '', 'libraries': None}


# ---------------------------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------------------------
def start():
    cmd_def = ui.commandDefinitions.addButtonDefinition(CMD_ID, CMD_NAME, CMD_Description, ICON_FOLDER)
    futil.add_handler(cmd_def.commandCreated, command_created)
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    panel = workspace.toolbarPanels.itemById(PANEL_ID) if workspace else None
    if panel and panel.controls.itemById(CMD_ID) is None:
        panel.controls.addCommand(cmd_def, '', False).isPromoted = IS_PROMOTED
    fe_panel = workspace.toolbarPanels.itemById(config.cam_panel_id) if workspace else None
    if fe_panel and fe_panel.controls.itemById(CMD_ID) is None:
        fe_panel.controls.addCommand(cmd_def, '', False).isPromoted = IS_PROMOTED

    for cmd_id, name, mode, tooltip in CONTEXT_ENTRIES:
        definition = ui.commandDefinitions.itemById(cmd_id) or \
            ui.commandDefinitions.addButtonDefinition(cmd_id, name, tooltip, ICON_FOLDER)
        futil.add_handler(definition.commandCreated, _context_entry(mode))
    futil.add_handler(ui.markingMenuDisplaying, _marking_menu)
    integration.start(_open_palette, _dialog_buttons_enabled,
                      lambda text: futil.log(text, force_console=True))
    _offer_dialog_labels()
    # The library walk is a network read of up to MAX_FOLDERS folders: it waits for the first
    # palette open (_on_init); Settings shows the machine rows stored by an earlier walk.
    _refresh_machine_sections()


def _dialog_buttons_enabled():
    value = (_settings().get('dialog_buttons') or {}).get('default', True)
    return value is not False


def _offer_dialog_labels():
    """On macOS, offer once per Fusion build to relabel the operation dialog buttons
    (dialog_labels). Never raises: a failure is logged and start goes on."""
    try:
        settings = _settings()
        # adsk.__file__ is None inside Fusion (a namespace package); sys.executable is the app.
        root = (dialog_labels.contents_root_from(os.path.realpath(sys.executable))
                if sys.platform == 'darwin' else None)
        state = dialog_labels.status(root)['state'] if root else dialog_labels.MISSING
        build = dialog_labels.build_id(root) if root else ''
        enabled = (settings.get('dialog_labels') or {}).get('default', True) is not False
        declined = settings.get(DECLINED_BUILD_KEY)
        if not dialog_labels.should_prompt(sys.platform, enabled and _dialog_buttons_enabled(),
                                           state, build, declined):
            return
        answer = ui.messageBox(
            'This Fusion build still shows the Sandvik labels on the operation dialog buttons '
            'Tool Sync uses: Select Assembly..., Get Cutting Data and Powered by CoroPlus.\n\n'
            'Click OK to relabel them Update Tool and Save Preset and blank the caption. Fusion '
            'must be restarted to show the new labels. A Fusion update restores the original '
            'labels.\n\n'
            'Click Cancel to keep the Sandvik labels in this build.',
            CMD_NAME, adsk.core.MessageBoxButtonTypes.OKCancelButtonType,
            adsk.core.MessageBoxIconTypes.QuestionIconType)
        if answer != adsk.core.DialogResults.DialogOK:
            # Read again without _settings' fallback: saving its {} would erase every setting.
            stored = shared_state.load_settings(CMD_ID)
            stored[DECLINED_BUILD_KEY] = build
            shared_state.save_settings(CMD_ID, stored)
            return
        _relabel_dialog_buttons(root)
    except Exception:
        futil.log(f'{CMD_NAME}: the operation dialog relabel check failed\n'
                  + traceback.format_exc(), force_console=True)


def _relabel_dialog_buttons(root):
    """Apply dialog_labels to root and tell the user the outcome in one message box."""
    try:
        report = dialog_labels.apply(root)
        if report.get('state') != dialog_labels.PATCHED:
            raise RuntimeError(f"the libraries read as {report.get('state')} after the write: "
                               f"{report.get('libraries')}")
    except Exception as failure:
        futil.log(f'{CMD_NAME}: the operation dialog buttons were not relabeled\n'
                  + traceback.format_exc(), force_console=True)
        ui.messageBox(f'The operation dialog buttons were not relabeled.\n\n{failure}', CMD_NAME,
                      adsk.core.MessageBoxButtonTypes.OKButtonType,
                      adsk.core.MessageBoxIconTypes.WarningIconType)
        return
    futil.log(f'{CMD_NAME}: operation dialog buttons relabeled in {root}', force_console=True)
    ui.messageBox('Restart Fusion to see the new labels.', CMD_NAME)


def stop():
    integration.stop()
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    for panel_id in (PANEL_ID, config.cam_panel_id):
        panel = workspace.toolbarPanels.itemById(panel_id) if workspace else None
        control = panel.controls.itemById(CMD_ID) if panel else None
        if control:
            control.deleteMe()
    for cmd_id in (CMD_ID, PULL_CMD_ID, PUSH_CMD_ID, PRESET_CMD_ID):
        definition = ui.commandDefinitions.itemById(cmd_id)
        if definition:
            definition.deleteMe()
    palette = ui.palettes.itemById(PALETTE_ID)
    if palette:
        palette.deleteMe()
    _palette_handlers.clear()
    _session['state'] = None


def _walk_libraries():
    """Walk the library locations (budgeted) and add an rpm-cap row and a setup-match row per
    machine folder; the Settings sections are rebuilt from the stored rows either way, so
    folders known from an earlier walk still show under their headings if this walk fails."""
    global _library_pairs, _library_notes
    walked = False
    try:
        _library_pairs, _library_notes = library.list_libraries()
        walked = True
        for note in _library_notes:
            futil.log(f'{CMD_NAME}: {note}')
    except Exception:
        _library_pairs, _library_notes = [], ['The libraries could not be read. See the Text '
                                              'Commands window.']
        futil.log(f'{CMD_NAME}: library walk failed\n' + traceback.format_exc())
    _refresh_machine_sections(_library_pairs if walked else ())


def _refresh_machine_sections(pairs=()):
    """Add a settings row pair for each machine folder in pairs, give stored rows the current
    wording (_current_wording), then rebuild the Settings sections from every stored row (no
    network read)."""
    try:
        rows = {}
        for machine_id, name in app_data.machine_folders(pairs):
            rows.setdefault(machines.rpm_key(machine_id), machines.rpm_row(name))
            rows.setdefault(machines.match_key(machine_id), machines.match_row(name))
        if rows:
            shared_state.load_settings_init(CMD_ID, CMD_NAME, rows, ICON_FOLDER)
        stored = shared_state.load_settings(CMD_ID)
        if _current_wording(stored):
            shared_state.save_settings(CMD_ID, stored)
        SETTINGS_SECTIONS[1] = (RPM_SECTION, machines.section_items(stored, machines.RPM_KEY_PREFIX))
        SETTINGS_SECTIONS[2] = (MATCH_SECTION,
                                machines.section_items(stored, machines.MATCH_KEY_PREFIX))
    except Exception:
        futil.log(f'{CMD_NAME}: machine list not refreshed\n' + traceback.format_exc())


def _current_wording(stored):
    """Give stored Settings rows the code's wording: a stored row keeps the label and options it
    was created with. The match method's options become the current labels and its value the
    same method's current label, except that a row stored before Automatic existed moves from
    Product ID (the earlier default) to Automatic once. Returns True when anything changed."""
    changed = machines.relabel(stored)
    row = stored.get('match_method') if isinstance(stored, dict) else None
    if isinstance(row, dict):
        labels = [matching.METHOD_LABELS[m] for m in matching.METHODS]
        value = matching.METHOD_LABELS[matching.method_from_label(row.get('default'),
                                                                  row.get('options'))]
        if len(row.get('options') or ()) == len(matching.LEGACY_METHODS) and \
                value == matching.METHOD_LABELS['product_id']:
            value = matching.METHOD_LABELS['auto']
        if row.get('options') != labels or row.get('default') != value:
            row['options'], row['default'] = labels, value
            changed = True
    return changed


# ---------------------------------------------------------------------------------------------
# Entry points: toolbar button and right-click entries open the palette
# ---------------------------------------------------------------------------------------------
def command_created(args: adsk.core.CommandCreatedEventArgs):
    """The toolbar button: open the page; operations selected in the browser are preselected."""
    try:
        ids = [str(op.operationId) for op in library.selected_operations()]
        _open_palette({'mode': None, 'scope': 'selected', 'operation_ids': ids} if ids else None)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_created')


def _context_entry(mode):
    def created(args):
        try:
            # Read the selection now: the browser selection is what the right-click was on.
            ids = [str(op.operationId) for op in library.selected_operations()]
            _open_palette({'mode': mode, 'scope': 'selected', 'operation_ids': ids,
                           'source': 'context_menu'})
        except Exception:
            futil.handle_error(f'{CMD_NAME}.context')
    return created


def _marking_menu(args):
    """Offer the Tool Sync entries on the right-click menu when every selected entity is an
    operation."""
    try:
        entities = [args.selectedEntities.item(i) for i in range(args.selectedEntities.count)] \
            if args.selectedEntities else []
        if not entities or any(e.classType() != 'adsk::cam::Operation' for e in entities):
            return
        menu = args.linearMarkingMenu.controls
        menu.addSeparator(f'{CMD_ID}_sep')
        for cmd_id, _name, _mode, _tooltip in CONTEXT_ENTRIES:
            definition = ui.commandDefinitions.itemById(cmd_id)
            if definition:
                menu.addCommand(definition)
    except Exception:
        futil.log(f'{CMD_NAME}: context menu not added\n' + traceback.format_exc())


def _open_palette(preselect):
    global _pending_preselect
    _pending_preselect = preselect
    palette = ui.palettes.itemById(PALETTE_ID)
    if palette is None:
        palette = ui.palettes.add(PALETTE_ID, PALETTE_NAME, PALETTE_URL, True, True, True,
                                  PALETTE_WIDTH, PALETTE_HEIGHT)
        futil.add_handler(palette.incomingFromHTML, _from_palette, local_handlers=_palette_handlers)
        try:
            palette.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateFloating
        except Exception:
            pass
        try:
            # Keep it floating: docking makes it snap to the browser and the window edges.
            palette.dockingOption = adsk.core.PaletteDockingOptions.PaletteDockOptionsNone
        except Exception:
            pass
        try:
            palette.setMinimumSize(420, 360)
        except Exception:
            pass
        return      # the page asks for 'init' when it loads and receives the preselection there
    if not _palette_handlers:
        # A palette left over by an earlier load of the add-in (its stop() did not delete it)
        # has no handler in this load: without one every page request goes unanswered.
        futil.add_handler(palette.incomingFromHTML, _from_palette, local_handlers=_palette_handlers)
    try:
        palette.dockingOption = adsk.core.PaletteDockingOptions.PaletteDockOptionsNone
    except Exception:
        pass
    palette.isVisible = True
    if preselect is not None:
        try:
            palette.sendInfoToHTML('preselect', json.dumps(preselect))
        except Exception:
            futil.log(f'{CMD_NAME}: preselection not sent\n' + traceback.format_exc())


# ---------------------------------------------------------------------------------------------
# Page messages
# ---------------------------------------------------------------------------------------------
#: A page action as the page's own button names it, for an error the page shows.
ACTION_WORDS = {'init': 'Refresh', 'plan': 'Preview', 'apply': 'Apply',
                'selection': 'Reading the browser selection', 'cancel': 'Close'}


def _from_palette(args: adsk.core.HTMLEventArgs):
    action = args.action
    try:
        data = json.loads(args.data or '{}')
    except ValueError:
        data = {}
    rid = data.get('rid') if isinstance(data, dict) else None
    try:
        handler = _HANDLERS.get(action)
        if handler is None:
            reply = {'ok': True} if action in ('cancel', 'htmlLoaded') else \
                {'ok': False, 'error': f'Unknown page action {action!r}.'}
        else:
            reply = handler(data if isinstance(data, dict) else {})
    except app_data.PageError as refusal:
        reply = {'ok': False, 'error': str(refusal)}
    except Exception as e:
        futil.log(f'{CMD_NAME}: {action} failed\n' + traceback.format_exc(), force_console=True)
        reply = {'ok': False, 'error': f'{ACTION_WORDS.get(action, action)} failed '
                                       f'({type(e).__name__}: {e}). See the Text Commands window.'}
    reply['rid'] = rid
    reply['action'] = action
    try:
        args.returnData = json.dumps(reply)
    except Exception:
        futil.log(f'{CMD_NAME}: reply not sent\n' + traceback.format_exc(), force_console=True)


def _settings():
    try:
        return shared_state.load_settings(CMD_ID)
    except Exception:
        return {}


def _default_method(settings):
    row = settings.get('match_method') or {}
    return matching.method_from_label(row.get('default'), row.get('options'))


def _document_ops():
    return library.operation_rows(library.document_operations())


def _svg(tool_json):
    """A drawing of the tool; app_data turns a raise into the 'no drawing' placeholder."""
    from ..setupSheets import tool_json as converter
    from ..setupSheets import tool_renderer
    return tool_renderer.render_tool_svg(converter.from_tool_json(tool_json),
                                         height_px=THUMB_HEIGHT_PX)


def _on_init(data):
    global _pending_preselect
    _session['libraries'] = None        # Refresh reads the libraries Save Preset holds again
    if data.get('refresh_libraries') or _library_pairs is None:
        _walk_libraries()
    settings = _settings()
    cam = library.get_cam()
    op_rows = _document_ops() if cam is not None else []
    preselect, _pending_preselect = _pending_preselect, None
    selected = (preselect or {}).get('operation_ids') or []
    facts = app_data.document_facts(op_rows, selected, _setup_rows(cam))
    suggestions = app_data.machine_suggestions(op_rows, _library_pairs or [], settings)
    tree = app_data.library_tree(_library_pairs or [], settings)
    remembered = data.get('remembered_libraries')
    return {
        'ok': True,
        'document': {'name': library.document_name(), 'has_cam': cam is not None},
        'facts': facts,
        'suggestions': suggestions,
        'libraries': {'tree': tree, 'count': len(_library_pairs or []),
                      'notes': list(_library_notes)},
        'settings': {
            'method': _default_method(settings),
            'methods': [{'key': k, 'label': matching.METHOD_LABELS[k]} for k in matching.METHODS],
            'groups': [{'key': g, 'label': sync.GROUP_LABELS[g]} for g in sync.GROUPS],
            'default_groups': sync.DEFAULT_GROUPS,
            'columns': [{'key': k, 'label': label} for k, label in app_data.CANDIDATE_COLUMNS],
        },
        'dialog_buttons': [list(pair) for pair in app_data.DIALOG_BUTTONS],
        'engine': _engine_status(),
        'preselect': preselect,
        'route': app_data.dialog_route(preselect, facts, suggestions, tree,
                                       remembered if isinstance(remembered, dict) else None),
    }


def _setup_rows(cam):
    """[{'id', 'name', 'machine'}] for cam.setups in browser order ([] without CAM)."""
    if cam is None:
        return []
    setups = cam.setups
    rows = []
    for i in range(setups.count):
        setup = setups.item(i)
        rows.append({'id': str(setup.operationId), 'name': setup.name,
                     'machine': library.machine_facts(setup)})
    return rows


def _on_selection(_data):
    """The operations selected in Fusion's browser right now."""
    return {'ok': True, 'operation_ids': [str(op.operationId) for op in library.selected_operations()]}


def _known_urls(urls):
    known = {u for u, _d in (_library_pairs or [])}
    unknown = [u for u in urls if u not in known]
    if unknown:
        raise app_data.PageError(f'Library {app_data.library_label({}, unknown[0])} is not in the '
                                 'library list. Select Refresh, then select the library again.')
    return urls


def _load_libraries(urls, labels):
    """[{'url', 'json', 'tools'}] freshly read, plus notes for any that would not load."""
    loaded, notes = [], []
    for url in urls:
        _lib, lib_json = library.load_library(url)
        if lib_json is None:
            notes.append(f'Library {app_data.library_label(labels, url)} could not be read. '
                         'Select Refresh and try again.')
            continue
        loaded.append({'url': url, 'json': lib_json, 'tools': library.library_tools(lib_json)})
    return loaded, notes


def _scoped_ops(data):
    """(operations in scope, every operation, notes) for a plan request."""
    if library.get_cam() is None:
        raise app_data.PageError('The active document has no Manufacture setups.')
    every = _document_ops()
    scope = data.get('scope') or 'document'
    ids = data.get('operation_ids') or []
    if scope == 'active':
        ids = [str(op.operationId) for op in library.selected_operations()]
        if not ids:
            raise app_data.PageError('No operations are selected in the browser. Select '
                                     'operations in the browser, or use Checked operations.')
    rows, notes = app_data.choose_operations(every, scope, ids, data.get('setups') or [],
                                             data.get('machines') or [])
    if not rows:
        raise app_data.PageError('The preview covers no operations. Check operations or setups '
                                 'in the list.')
    return rows, every, notes


def _plan_pull(data, settings, labels, method, thumbs):
    url = data.get('library') or ''
    if not url:
        raise app_data.PageError('Select the library to update from.')
    _known_urls([url])
    if app_data.split_excluded([url], labels, settings)[1]:
        raise app_data.PageError(f'Library {app_data.library_label(labels, url)} is excluded from '
                                 'matching in Settings > Tool Sync. Select another library.')
    ops, every, notes = _scoped_ops(data)
    loaded, load_notes = _load_libraries([url], labels)
    if not loaded:
        raise app_data.PageError(f'Library {app_data.library_label(labels, url)} could not be '
                                 'read. Select Refresh and try again.')
    suggestion = app_data.scope_suggestion(ops, _library_pairs or [], settings)
    machine = machines.machine_of(url)
    cap = machines.rpm_cap(settings, machine[0]) if machine else None
    # The master chain applies to a machine-folder library that is not itself a master.
    master_list = app_data.master_urls(_library_pairs or [], settings) if machine else []
    master_list = [] if url in master_list else master_list
    masters, master_notes = _load_libraries(master_list, labels) if master_list else ([], [])
    options = app_data.pull_options(settings, url, suggestion, cap, masters)
    rows, state = app_data.pull_plan(ops, every, loaded[0]['tools'], method, thumbs, options)
    notes += load_notes + master_notes + app_data.suggestion_notes(suggestion, [url], labels)
    return {'rows': rows, 'notes': notes, 'suggestion': suggestion}, state


def _plan_replace(data, settings, labels, method, thumbs):
    """Replace Tool: the operations in scope that use the source tool are swapped for a different
    tool. The source is data['source_guid'] (a right-click entry sends the clicked operation's
    tool), else the tool most of the scoped operations use. Candidates come from the chosen
    library (optional) and the other document tools, ranked against the source."""
    ops, _every, notes = _scoped_ops(data)
    source_guid = str(data.get('source_guid') or '')
    if not source_guid:
        counts = {}
        for row in ops:
            guid = (row.get('tool') or {}).get('guid')
            if guid:
                counts[guid] = counts.get(guid, 0) + 1
        source_guid = max(counts, key=lambda g: (counts[g], g)) if counts else ''
    if not source_guid:
        raise app_data.PageError('No operation in the scope has a tool to replace. Select '
                                 'operations that use a tool.')
    targets, skipped = app_data.replace_scope(ops, source_guid)
    if not targets:
        raise app_data.PageError('No operation in the scope uses the selected tool. Select '
                                 'Refresh, then choose the tool to replace.')
    source_json = targets[0]['tool']
    url = data.get('library') or ''
    library_tools = []
    if url:
        _known_urls([url])
        loaded, load_notes = _load_libraries([url], labels)
        notes += load_notes
        if loaded:
            library_tools = loaded[0]['tools']
    cam = _cam_or_refuse()
    other = [(i, t) for i, t in library.read_document_tools(cam)
             if t.get('guid') != source_guid]
    options = {'prefs': app_data.match_prefs(settings), 'ctx': {}, 'library_url': url or None}
    view, state = app_data.replace_plan(source_json, targets, skipped, library_tools, other,
                                        method, thumbs, options)
    return {'rows': [], 'notes': notes, 'replace': view}, state


def _plan_push(data, settings, labels, method, thumbs):
    urls = _known_urls(list(data.get('libraries') or []))
    if not urls:
        raise app_data.PageError('Select at least one library to update.')
    urls, excluded = app_data.split_excluded(urls, labels, settings)
    if not urls:
        raise app_data.PageError('Every selected library is excluded from matching in Settings > '
                                 'Tool Sync. Select another library.')
    ops, _every, notes = _scoped_ops(data)
    notes += app_data.excluded_note(excluded, labels)
    use_values = data.get('push_values', 'operation') == 'operation'
    entries = []
    for row in ops:
        entry = dict(row)
        if use_values and row.get('tool'):
            entry['values'], entry['expressions'] = library.operation_cutting_values(row['op'])
        entries.append(entry)
    loaded, load_notes = _load_libraries(urls, labels)
    if not loaded:
        raise app_data.PageError('None of the selected libraries could be read. Select Refresh '
                                 'and try again.')
    sources = app_data.push_sources(entries, use_values)
    rows, state = app_data.push_plan(sources, loaded, method, settings, labels, thumbs,
                                     library.write_note,
                                     {'prefs': app_data.match_prefs(settings), 'ctx': {}})
    suggestion = app_data.scope_suggestion(ops, _library_pairs or [], settings)
    notes += load_notes + app_data.suggestion_notes(suggestion, urls, labels)
    return {'rows': rows, 'notes': notes, 'suggestion': suggestion}, state


def _plan_audit(data, settings, labels, _method, thumbs):
    urls = _known_urls(list(data.get('libraries') or []))
    if not urls:
        raise app_data.PageError('Select at least one library.')
    loaded, notes = _load_libraries(urls, labels)
    capped = [l for l in loaded if machines.machine_of(l['url']) and
              machines.rpm_cap(settings, machines.machine_of(l['url'])[0])]
    skipped = len(loaded) - len(capped)
    if skipped:
        notes.append(f"{app_data.plural(skipped, 'selected library', 'selected libraries')} "
                     f"{'was' if skipped == 1 else 'were'} not checked: "
                     f"{'it is' if skipped == 1 else 'they are'} not in a machine folder with a "
                     'maximum spindle speed (Settings > Tool Sync).')
    rows, state = app_data.audit_plan(loaded, settings, labels, thumbs, library.write_note)
    return {'rows': rows, 'notes': notes}, state


def _cam_or_refuse():
    cam = library.get_cam()
    if cam is None:
        raise app_data.PageError('The active document has no Manufacture setups.')
    return cam


def _document_tool_list(cam):
    """[(index, tool_json)] for the document tool library, in its order."""
    doc_lib = cam.documentToolLibrary
    return [(i, json.loads(doc_lib.item(i).toJson())) for i in range(doc_lib.count)]


def _plan_clean(_data, _settings_, _labels, _method, thumbs):
    cam = _cam_or_refuse()
    doc_tools = _document_tool_list(cam)
    usage = _engine(library, 'document_tool_usage', 'Clean Unused Tools')(cam)
    rows = _engine(document_tools, 'plan_clean', 'Clean Unused Tools')(doc_tools, usage)
    page, state, notes = app_data.clean_view(rows, doc_tools, thumbs)
    return {'rows': page, 'notes': notes, 'tool_count': len(doc_tools)}, state


def _plan_dedupe(_data, _settings_, _labels, _method, thumbs):
    cam = _cam_or_refuse()
    doc_tools = _document_tool_list(cam)
    usage = _engine(library, 'document_tool_usage', 'Deduplicate Tools')(cam)
    groups = _engine(document_tools, 'find_duplicates', 'Deduplicate Tools')(doc_tools)
    rows = _engine(document_tools, 'plan_dedupe', 'Deduplicate Tools')(
        groups, usage, app_data.numbers_in_use(doc_tools))
    page, state, notes = app_data.dedupe_view(rows, doc_tools, thumbs)
    return {'rows': page, 'notes': notes, 'tool_count': len(doc_tools),
            'numbers_in_use': sorted(app_data.numbers_in_use(doc_tools))}, state


def _plan_tidy(data, settings, labels, method, thumbs):
    """Tidy Tools: Clean Unused Tools and Deduplicate Tools in one preview. Both engines run and
    app_data.tidy_reply combines them into one row list (each row tagged with its section) and one
    state, so one Apply drives both."""
    clean = _plan_clean(data, settings, labels, method, thumbs)
    dedupe = _plan_dedupe(data, settings, labels, method, thumbs)
    return app_data.tidy_reply(clean, dedupe)


def _preset_operation(data):
    """(operation, its operation_rows row, its tool JSON) for the one operation a Save Preset
    request names; refuses anything else."""
    _cam_or_refuse()
    ids = [str(i) for i in data.get('operation_ids') or []]
    if len(ids) != 1:
        raise app_data.PageError(f'{len(ids)} operations are selected. Save Preset works on one '
                                 'operation.')
    op = _operations_by_id().get(ids[0])
    if op is None:
        raise app_data.PageError('The operation is no longer in the document. Select Refresh.')
    row = library.operation_rows([op])[0]
    if not row.get('tool'):
        raise app_data.PageError(f"Operation {row['name']} has no tool.")
    return op, row, row['tool']


def _plan_preset(data, settings, labels, method, thumbs):
    op, row, tool_json = _preset_operation(data)
    preset_name, new_name = app_data.preset_request(data, row)
    requested = 'update' if new_name is None else 'new'
    source = next((p for p in toolrecord.presets(tool_json)
                   if sync.preset_key(p.get('name')) == sync.preset_key(preset_name)), None)
    fields = app_data.preset_fields(data, source if preset_name else None, requested == 'new')
    values, expressions = library.operation_cutting_values(op)
    if new_name == '':
        result = app_data.blank_preset_plan()
    else:
        result = _engine(presets, 'plan_preset_save', 'Save Preset')(
            tool_json, preset_name, values, expressions, new_name=new_name,
            include={f for f, on in fields.items() if on})
    view = app_data.preset_view(result, row, tool_json, thumbs, requested)
    view['fields'] = app_data.preset_fields_view(fields, values, tool_json)
    state = {'mode': 'preset', 'plan': result, 'action': requested, 'op_id': row['ref'],
             'tool': tool_json, 'preset': row.get('preset', ''), 'values': values,
             'name': row['name'], 'library': None, 'fields': fields}
    if view['can_save'] and isinstance(data.get('libraries'), list):
        saved = _engine(presets, 'apply_preset_save', 'Save Preset')(tool_json, result)
        view['library'], state['library'], state['push'] = _plan_preset_libraries(
            [str(u) for u in data['libraries']], dict(row, tool=saved), settings, labels, method)
    return {'rows': [], 'notes': [], 'preset': view}, state


def _plan_preset_libraries(urls, entry_row, settings, labels, method):
    """(page view, held plan, push state) of Save and Update Library: the push plan of the tool as
    the preset save leaves it (its stored presets, as Update Library Tools pushes them), one row
    per selected library. A library that is excluded, unlisted or unreadable is a row saying so."""
    known = {u for u, _d in (_library_pairs or [])}
    refused = {u: 'Not in the library list. Select Refresh, then select the library again.'
               for u in urls if u not in known}
    _kept, excluded = app_data.split_excluded([u for u in urls if u in known], labels, settings)
    refused.update({u: 'Excluded from matching in Settings > Tool Sync.' for u in excluded})
    loaded = _preset_libraries([u for u in urls if u not in refused], labels, entry_row['ref'])
    read = {lib['url'] for lib in loaded}
    refused.update({u: 'The library could not be read. Select Refresh and try again.'
                    for u in urls if u not in refused and u not in read})
    rows, push_state = [], None
    if loaded:
        sources = app_data.push_sources([entry_row], False)
        rows, push_state = app_data.push_plan(sources, loaded, method, settings, labels, None,
                                              library.write_note,
                                              {'prefs': app_data.match_prefs(settings), 'ctx': {}})
    page, matched = app_data.preset_library_view(urls, refused, rows, push_state, labels, method)
    return ({'rows': [{k: r[k] for k in ('library', 'title', 'status', 'text', 'notes')}
                      for r in page]},
            {'urls': urls, 'rows': page, 'matched': matched}, push_state)


def _preset_libraries(urls, labels, op_id):
    """_load_libraries for Save Preset, read once while the operation, the document and the
    library selection stay the same: a re-preview reuses them; Refresh, another selection, Close
    or any write reads them again. The apply re-reads each library before it writes it."""
    key = (str(op_id), library.document_identity(), tuple(sorted(urls)))
    held = _session.get('libraries')
    if held is None or held['key'] != key:
        held = _session['libraries'] = {'key': key, 'loaded': _load_libraries(urls, labels)[0]}
    return held['loaded']


def _plan_history(data, settings, labels, method, thumbs):
    """Show one library's stored backups, newest first, for the Restore view."""
    url = data.get('library')
    if not url:
        raise app_data.PageError('Select a library to show its backup history.')
    entries = library.list_library_backups(url)
    view = app_data.history_view(entries, url, labels)
    return view, {'mode': 'history', 'url': url, 'backups': {e['file']: e for e in entries}}


def _plan_mirror(_data, settings, labels, _method, _thumbs):
    """Sync mirrors: list the configured hub -> cloud pairs with each hub's and cloud's read, so
    the user can run a one-way sync. The config and the reads are server-side; the page sends only
    {'mode': 'mirror'} and shows the rows."""
    pairs, problems = library.mirror_pairs(settings)
    statuses = [library.mirror_status(hub, cloud) for hub, cloud in pairs]
    view = app_data.mirror_view(pairs, statuses, problems, labels)
    state = {'mode': 'mirror', 'pairs': [{'id': f'm{i}', 'hub': hub, 'cloud': cloud}
                                         for i, (hub, cloud) in enumerate(pairs)]}
    return view, state


_PLANNERS = {'pull': _plan_pull, 'push': _plan_push, 'audit': _plan_audit, 'clean': _plan_clean,
             'dedupe': _plan_dedupe, 'tidy': _plan_tidy, 'preset': _plan_preset,
             'replace': _plan_replace, 'history': _plan_history, 'mirror': _plan_mirror}


def _on_plan(data):
    mode = data.get('mode')
    if mode not in _PLANNERS:
        raise app_data.PageError(f'Unknown mode {mode!r}; expected one of {app_data.MODES}.')
    thumbs = app_data.Thumbs(_svg)
    reply, state = _PLANNERS[mode](data, _settings(), dict(_library_pairs or []),
                                   data.get('method') or matching.DEFAULT_METHOD, thumbs)
    _session['plan_id'] += 1
    _session['state'] = state
    _session['document'] = library.document_identity()
    return dict({'ok': True, 'plan_id': _session['plan_id'], 'mode': mode, 'suggestion': None,
                 'svgs': thumbs.svgs}, **reply)


def _apply_clean(data, state, results):
    targets, refused = app_data.clean_writes(data, state)
    results += refused
    if not targets:
        return
    cam = _cam_or_refuse()
    remove = _engine(library, 'remove_document_tools', 'Clean Unused Tools')
    usage = _engine(library, 'document_tool_usage', 'Clean Unused Tools')(cam)
    targets, refused = app_data.clean_recheck(targets, _document_tool_list(cam), usage)
    results += refused
    if not targets:
        return
    before = cam.documentToolLibrary.count
    _begin_write()
    try:
        removed, failed = remove(cam, [t['index'] for t in targets])
    except Exception as e:
        futil.log(f'{CMD_NAME}: remove_document_tools raised\n' + traceback.format_exc())
        removed, failed = _removed_after_raise(cam, targets, e)
    results += app_data.clean_results(targets, removed, failed)
    after = cam.documentToolLibrary.count
    if before - after != len(removed or ()):
        results.append(app_data.result_line('', 'failed', f'The document tool library holds '
                                            f'{after} tools after the removal; '
                                            f'{before - len(removed or ())} were expected.'))


def _removed_after_raise(cam, targets, error):
    """(removed, failed) in remove_document_tools' shape, read back from the document tools
    after the removal raised: a target whose guid is gone was removed."""
    stopped = f'the removal stopped ({type(error).__name__}: {error}).'
    try:
        now = {t.get('guid', '') for _i, t in _document_tool_list(cam)}
    except Exception:
        futil.log(f'{CMD_NAME}: the document tools could not be read after the removal\n'
                  + traceback.format_exc())
        now = None
    removed, failed = [], []
    for t in targets:
        line = {'index': t['index'], 'guid': t['guid'], 'name': t['name']}
        if now is None:
            failed.append(dict(line, why=f'Not known whether this tool was removed: {stopped} The '
                                         'document tools could not be read again. Select Preview '
                                         'again. See the Text Commands window.'))
        elif t['guid'] not in now:
            removed.append(line)
        else:
            failed.append(dict(line, why=f'Not removed: {stopped} See the Text Commands window.'))
    return removed, failed


def _apply_dedupe(data, state, results):
    cam = _cam_or_refuse()
    apply_dedupe = _engine(library, 'apply_dedupe', 'Deduplicate Tools')
    doc_tools = _document_tool_list(cam)
    decisions, refused = app_data.dedupe_decisions(data, state,
                                                   app_data.numbers_in_use(doc_tools))
    results += refused
    decisions, refused = app_data.dedupe_recheck(decisions, state, doc_tools)
    results += refused
    if not decisions:
        return
    rows = [state['rows'][row_id]['row'] for row_id in decisions]
    _begin_write()
    try:
        report = apply_dedupe(cam, rows, decisions)
    except Exception as e:
        futil.log(f'{CMD_NAME}: apply_dedupe raised\n' + traceback.format_exc())
        report = {'errors': [{'row': row_id, 'why': f'Deduplicate Tools stopped '
                              f'({type(e).__name__}: {e}). Select Refresh and check the document '
                              'tools. See the Text Commands window.'}
                             for row_id in decisions]}
    results += app_data.dedupe_results(report, state, list(decisions))


def _apply_tidy(data, state, results):
    """Apply both sections of Tidy Tools: remove the checked unused tools, then resolve the chosen
    duplicate groups. Each engine re-reads and rechecks the document tools before it writes, so a
    tool a section no longer matches is refused in that section, not written blind."""
    _apply_clean(data.get('clean') or {}, state['clean'], results)
    _apply_dedupe(data.get('dedupe') or {}, state['dedupe'], results)


def _apply_preset(data, state, results):
    """Save the preset to the document tool; with 'update_library', then write the matched
    library tools, only after the document write is verified."""
    result = app_data.preset_check(data, state)
    picks, skipped = (app_data.preset_library_writes(data, state) if data.get('update_library')
                      else (None, []))
    apply_save = _engine(presets, 'apply_preset_save', 'Save Preset')
    op, row, tool_json = _preset_operation({'operation_ids': [state['op_id']]})
    target = f"Preset {result.get('name', '')} on {toolrecord.summarize(tool_json)['name']}"
    if not sync.same_value(tool_json, state['tool']) or row.get('preset', '') != state['preset']:
        raise app_data.PageError("The operation's tool or preset changed since the preview. "
                                 'Select Preview again.')
    if not sync.same_value(library.operation_cutting_values(op)[0], state['values']):
        raise app_data.PageError("The operation's cutting values changed since the preview. "
                                 'Select Preview again.')
    try:
        new_json = apply_save(tool_json, result)
    except ValueError as refusal:
        results.append(app_data.result_line('preset', 'failed', app_data.sentence(refusal), None,
                                            target))
        _libraries_not_updated(picks, state, results)
        return
    cam = _cam_or_refuse()
    _begin_write()
    try:
        ok, why, detail = library.write_operation_tool(cam, op, new_json,
                                                       preset_name=result.get('name', ''))
    except Exception as e:
        futil.log(f'{CMD_NAME}: the preset write raised\n' + traceback.format_exc())
        ok, why, detail = False, (f'The preset could not be saved ({type(e).__name__}: {e}). '
                                  'See the Text Commands window.'), {}
    done = 'Preset updated on the document tool.' if result['mode'] == 'update' else \
        'Preset saved to the document tool.'
    results.append(app_data.result_line('preset', 'done' if ok else 'failed',
                                        _message(done if ok else '', why, detail), None, target))
    if picks is None:
        return
    if not ok:
        _libraries_not_updated(picks, state, results)
        return
    results += skipped
    by_url, _documents, refused = app_data.push_writes(picks, state['push'])
    results += refused
    for url, writes in by_url.items():
        results += _write_library(url, writes)


def _libraries_not_updated(picks, state, results):
    """A skipped line for every library of a Save and Update Library whose preset was not saved."""
    for row in (state['library']['rows'] if picks is not None else ()):
        results.append(app_data.result_line('library', 'skipped', 'Not updated: the preset was '
                                            'not saved to the document tool.', None,
                                            row['library']))


def _apply_library_modes(data, state, results):
    mode = state['mode']
    if mode == 'pull':
        writes, refused = app_data.pull_writes(data, state)
        results += refused
        _relink(writes, results)
        return
    if mode == 'push':
        by_url, documents, refused = app_data.push_writes(data, state)
    else:
        (by_url, refused), documents = app_data.audit_writes(data, state), []
    results += refused
    for url, writes in by_url.items():
        results += _write_library(url, writes)
    _update_document_tools(documents, results)


def _apply_replace(data, state, results):
    """Replace Tool: relink the target operations onto the chosen tool and set the chosen preset's
    values (library.replace_operation_tool), refused when an operation's tool changed after the
    preview. One line per operation; a tool that relinked but whose preset would not set is
    reported failed with 'Tool replaced.' so the swap is not claimed as a clean success."""
    writes, refused = app_data.replace_writes(data, state)
    results += refused
    ops_by_id = _operations_by_id() if writes else {}
    for write in writes:
        found = _present(ops_by_id, write, write['ref'], results)
        if not found:
            continue
        ops = [op for _l, op in found]
        cam = _cam_or_refuse()
        _begin_write()
        try:
            ok, why, detail = library.replace_operation_tool(
                cam, ops, write['tool'], write['before'], write['preset'])
        except Exception as e:
            futil.log(f'{CMD_NAME}: replace_operation_tool raised\n' + traceback.format_exc())
            ok, why = False, ''
            detail = {'operations': _moved_after_raise(cam, ops, write['tool'], e)}
        per_op = list((detail or {}).get('operations') or ())
        group_notes = {'notes': (detail or {}).get('notes') or ()}
        for n, (line, _op) in enumerate(found):
            row = per_op[n] if n < len(per_op) else None
            if row is None:
                good, text = False, (app_data.sentence(why)
                                     or 'Fusion reported no result for this operation.')
            elif row['ok']:
                good, text = True, _message('Tool replaced.', row['why'],
                                            group_notes if n == 0 else None)
            else:
                good, text = False, _message('', row['why'], group_notes if n == 0 else None)
            results.append(app_data.result_line(write['row'], 'done' if good else 'failed', text,
                                                write['ref'], line['name']))
        if not ok and why and per_op and all(r['ok'] for r in per_op):
            results.append(app_data.result_line(write['row'], 'failed', app_data.sentence(why),
                                                write['ref'],
                                                toolrecord.summarize(write['before'])['name']))


def _apply_history(data, state, results):
    """Restore the chosen backup of the library the preview listed. The restore writes the backup
    back through library.save_library, which first backs up the content it replaces."""
    lib_file = data.get('file')
    entry = state['backups'].get(lib_file) if lib_file else None
    if entry is None:
        raise app_data.PageError('That backup is no longer in the preview. Select Preview again.')
    url = state['url']
    target = app_data.library_label(dict(_library_pairs or []), url)
    _begin_write()
    try:
        ok, why = library.restore_library(url, lib_file)
    except Exception as e:
        futil.log(f'{CMD_NAME}: restore_library raised\n' + traceback.format_exc())
        ok, why = False, (f'The library could not be restored ({type(e).__name__}: {e}). See the '
                          'Text Commands window.')
    results.append(app_data.result_line('history', 'done' if ok else 'failed',
                                        'Library restored from the backup.' if ok
                                        else app_data.sentence(why), None, target))


def _apply_mirror(_data, state, results):
    """Sync mirrors: copy every configured hub library onto its cloud mirror
    (library.sync_all_mirrors). One result line per previewed pair, matched by its hub and cloud
    url; a pair added to Settings since the preview is reported with no row. A sync that failed
    leaves no 'done' row, so reviewLocked stays false and the preview is retryable."""
    labels = dict(_library_pairs or [])

    def target(hub, cloud):
        return f'{app_data.library_label(labels, hub)} -> {app_data.library_label(labels, cloud)}'

    _begin_write()
    synced = {(r['hub'], r['cloud']): r for r in library.sync_all_mirrors(_settings())}
    seen = set()
    for pair in state['pairs']:
        key = (pair['hub'], pair['cloud'])
        r = synced.get(key)
        if r is None:
            results.append(app_data.result_line(pair['id'], 'skipped', 'This mirror is no longer '
                                                'in Settings > Tool Sync. Select Preview again.',
                                                None, target(*key)))
            continue
        seen.add(key)
        results.append(app_data.result_line(pair['id'], 'done' if r['ok'] else 'failed',
                                            'Cloud mirror updated from the hub.' if r['ok']
                                            else app_data.sentence(r['why']), None, target(*key)))
    for key, r in synced.items():
        if key in seen:
            continue
        done = 'Cloud mirror updated from the hub. ' if r['ok'] else app_data.sentence(r['why']) + ' '
        results.append(app_data.result_line('', 'done' if r['ok'] else 'failed',
                                            done + 'Added to Settings since the preview.', None,
                                            target(*key)))


_APPLIERS = {'pull': _apply_library_modes, 'push': _apply_library_modes,
             'audit': _apply_library_modes, 'clean': _apply_clean, 'dedupe': _apply_dedupe,
             'tidy': _apply_tidy, 'preset': _apply_preset, 'replace': _apply_replace,
             'history': _apply_history, 'mirror': _apply_mirror}


def _on_apply(data):
    state = _session['state']
    if state is None or data.get('plan_id') != _session['plan_id']:
        raise app_data.PageError('This preview is out of date: it was applied or replaced. '
                                 'Select Preview again.')
    if library.document_identity() != _session['document']:
        raise app_data.PageError('The active document changed since the preview. Activate it '
                                 'again, or select Preview again.')
    mode = state['mode']
    results = []                    # each applier appends as it goes, so a raise keeps the record
    try:
        _APPLIERS[mode](data, state, results)
    except app_data.PageError as refusal:
        if not results:
            raise
        results.append(app_data.result_line('', 'failed', str(refusal)))
    except Exception as e:
        futil.log(f'{CMD_NAME} {mode}: apply raised\n' + traceback.format_exc(), force_console=True)
        results.append(app_data.result_line('', 'failed', 'Apply stopped before it finished '
                                            f'({type(e).__name__}: {e}). A row without a result '
                                            'may or may not have been updated. Select Preview to '
                                            'read the tools again. See the Text Commands '
                                            'window.'))
    summary = app_data.summary(results)
    futil.log(f'{CMD_NAME} {mode}: {summary}\n' + '\n'.join(
        f"  {r['status']}: {r['target'] or r['row']} - {r['message']}" for r in results),
        force_console=True)
    reply = {'ok': True, 'results': results, 'summary': summary}
    if mode == 'preset' and not data.get('update_library') and \
            any(r['row'] == 'preset' and r['status'] == 'done' for r in results):
        reply['next'] = {'mode': 'push', 'operation_ids': [state['op_id']]}
    return reply


def _begin_write():
    """Drop the plan: its JSON is stale once anything is written. Each applier calls this right
    before its first write, so a refusal before any write keeps the preview applicable. Libraries
    held for Save Preset are dropped too: the next preview reads them again."""
    _session['state'] = None
    _session['libraries'] = None


def _on_cancel(_data):
    """Close: hide the palette (it stays alive for the next open) and drop the plan."""
    _session['state'] = None
    _session['libraries'] = None
    palette = ui.palettes.itemById(PALETTE_ID)
    if palette is not None:
        palette.isVisible = False
    return {'ok': True}


_HANDLERS = {'init': _on_init, 'plan': _on_plan, 'apply': _on_apply, 'selection': _on_selection,
             'cancel': _on_cancel}


# ---------------------------------------------------------------------------------------------
# Writes (each verified by the library module)
# ---------------------------------------------------------------------------------------------
def _operations_by_id():
    return {str(op.operationId): op for op in library.document_operations()}


def _message(done, why, detail):
    """A result message: the outcome, then the write's note or reason, then its notes."""
    parts = [done, app_data.sentence(why)] + list((detail or {}).get('notes') or ())
    return ' '.join(p for p in parts if p) or 'Fusion reported no result.'


def _present(ops_by_id, write, ref, results):
    """The write's operations still in the document; a failed line for each one that is not."""
    found = []
    for line in write['operations']:
        op = ops_by_id.get(line['id'])
        if op is None:
            results.append(app_data.result_line(write['row'], 'failed', 'The operation is no '
                                                'longer in the document.', ref, line['name']))
        else:
            found.append((line, op))
    return found


def _relink(writes, results):
    """Pull: each row's operations onto ONE document tool built from its JSON (library.replace_tool),
    refused when an operation's tool changed after the preview. One line per operation."""
    ops_by_id = _operations_by_id() if writes else {}
    for write in writes:
        found = _present(ops_by_id, write, write['ref'], results)
        if not found:
            continue
        ops = [op for _l, op in found]
        cam = _cam_or_refuse()
        _begin_write()
        try:
            ok, why, detail = library.replace_tool(cam, ops, write['tool'], write['before'])
        except Exception as e:
            futil.log(f'{CMD_NAME}: replace_tool raised\n' + traceback.format_exc())
            ok, why = False, ''
            detail = {'operations': _moved_after_raise(cam, ops, write['tool'], e)}
        per_op = list((detail or {}).get('operations') or ())      # in the order ops were given
        group_notes = {'notes': (detail or {}).get('notes') or ()}
        for n, (line, _op) in enumerate(found):
            row = per_op[n] if n < len(per_op) else None
            if row is None:
                good, text = False, (app_data.sentence(why)
                                     or 'Fusion reported no result for this operation.')
            elif row['ok']:
                good, text = True, _message('Tool replaced.', row['why'],
                                            group_notes if n == 0 else None)
            else:
                good, text = False, _message('', row['why'], group_notes if n == 0 else None)
            results.append(app_data.result_line(write['row'], 'done' if good else 'failed', text,
                                                write['ref'], line['name']))
        if not ok and why and per_op and all(r['ok'] for r in per_op):
            results.append(app_data.result_line(write['row'], 'failed', app_data.sentence(why),
                                                write['ref'],
                                                toolrecord.summarize(write['before'])['name']))


def _moved_after_raise(cam, ops, tool_json, error):
    """Per-operation rows in relink_group's shape, all failed, after a document write raised:
    an operation operationsByTool lists under a tool that reads as tool_json was moved."""
    stopped = (f'The update stopped ({type(error).__name__}: {error}). See the Text Commands '
               'window.')
    moved = library.operations_on_tool(cam, ops, tool_json)
    rows = []
    for n, op in enumerate(ops):
        if moved is None:
            why = (f'Not known whether this operation was moved: the operations of the new '
                   f'document tool could not be read. {stopped}')
        elif moved[n]:
            why = f'Moved to the new document tool, but not verified. {stopped}'
        else:
            why = f'Not changed. {stopped}'
        rows.append({'operation': library.operation_name(op), 'ok': False, 'why': why,
                     'restored': []})
    return rows


def _update_document_tools(documents, results):
    """Push 'also save to the document tool': ONE write per source tool (library.write_planned_tool),
    refused when an operation's tool changed after the preview. One line per row."""
    ops_by_id = _operations_by_id() if documents else {}
    for doc in documents:
        found = _present(ops_by_id, doc, 'document', results)
        if not found:
            continue
        target = toolrecord.summarize(doc['before'])['name']
        ops = [op for _l, op in found]
        cam = _cam_or_refuse()
        _begin_write()
        try:
            ok, why, detail = library.write_planned_tool(cam, ops, doc['tool'], doc['before'])
        except Exception as e:
            futil.log(f'{CMD_NAME}: write_planned_tool raised\n' + traceback.format_exc())
            ok, detail = False, {}
            why = ' '.join(f"{r['operation']}: {r['why']}"
                           for r in _moved_after_raise(cam, ops, doc['tool'], e))
        results.append(app_data.result_line(
            doc['row'], 'done' if ok else 'failed',
            _message('Document tool preset updated.' if ok else '', why, detail),
            'document', target))


def _write_library(url, writes):
    """Re-read the library, replace the planned tools in the fresh JSON, save, verify."""
    _lib, stored = library.load_library(url)
    if stored is None:
        return [app_data.result_line(w['row'], 'failed', 'The library could not be read before '
                                     'the update. Select Refresh and try again.', w['ref'],
                                     w['target']) for w in writes]
    merged, indices, results = app_data.merge_library_writes(stored, writes)
    if not indices:
        return results
    _begin_write()
    try:
        ok, why = library.save_library(url, merged, indices)
    except Exception as e:
        futil.log(f'{CMD_NAME}: save_library raised\n' + traceback.format_exc())
        ok, why = False, (f'The library could not be written ({type(e).__name__}: {e}). See the '
                          'Text Commands window.')
    for w in writes:
        if w['index'] in indices:
            results.append(app_data.result_line(w['row'], 'done' if ok else 'failed',
                                                'Library tool updated.' if ok else
                                                app_data.sentence(why), w['ref'], w['target']))
    return results


# =============================================================================================
# ENGINE WIRING - the engine functions each view needs:
#   document_tools.plan_clean(doc_tools, usage) -> rows
#   document_tools.find_duplicates(doc_tools) -> groups
#   document_tools.plan_dedupe(groups, usage, number_in_use) -> rows
#   library.apply_dedupe(cam, rows, decisions) -> report dict (app_data.dedupe_results)
#   presets.plan_preset_save(doc_tool_json, op_preset_name, op_values, op_expressions,
#                            new_name=None) -> plan;  presets.apply_preset_save(json, plan)
#   library.document_tool_usage(cam) -> {index: [op names]}
#   library.remove_document_tools(cam, indices) -> ([removed dict], [failed dict]), keyed by guid
# A missing module or name refuses only its own view; the page and the other modes still load.
# =============================================================================================
try:
    from . import document_tools
except Exception:
    document_tools = None
    futil.log(f'{CMD_NAME}: document_tools is not available\n' + traceback.format_exc())
try:
    from . import presets
except Exception:
    presets = None
    futil.log(f'{CMD_NAME}: presets is not available\n' + traceback.format_exc())
_ENGINE_NAMES = ((library, 'library', ('document_tool_usage', 'remove_document_tools',
                                       'apply_dedupe')),
                 (document_tools, 'document_tools', ('plan_clean', 'find_duplicates',
                                                     'plan_dedupe')),
                 (presets, 'presets', ('plan_preset_save', 'apply_preset_save')))


def _engine(module, name, view):
    """The engine function module.name, or a refusal naming the view it is missing for."""
    fn = getattr(module, name, None) if module is not None else None
    if not callable(fn):
        futil.log(f'{CMD_NAME}: {view} needs {name}, which this build does not have')
        raise app_data.PageError(f'{view} is not available in this version of Fusion-Essentials.')
    return fn


def _engine_status():
    """[missing 'module.name'] for the page, so a view can say it is unavailable up front."""
    return [f'{label}.{name}' for module, label, names in _ENGINE_NAMES for name in names
            if not callable(getattr(module, name, None) if module is not None else None)]
