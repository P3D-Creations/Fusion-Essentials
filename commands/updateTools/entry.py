# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync: keep the document's tools and the tool libraries in step, both ways, with a review.

ONE PAGE DOES THE WHOLE JOB
    resources/toolsync.html runs in a Fusion palette: choose the job (Pull / Push / Audit), the
    operations (whole document with Setup and Machine filters, the operations ticked in the page,
    or Fusion's current selection), the libraries (a folder tree), the match method and the groups;
    preview every tool before/after; apply; see each row's outcome; go again without closing.
    Pull    library -> document: each operation's tool is replaced by the chosen library tool,
            with the ticked groups, in the selected operations or every operation using it.
    Push    document -> libraries: each document tool (optionally carrying its operations' current
            cutting values in its presets) is copied into every matching library tool you tick,
            clamped to the machine folder's rpm cap.
    Audit   presets above their machine folder's rpm cap are clamped (feeds scaled, chip load held).
    What is written is exactly the plan's JSON for the final ticks (plan.resolve_*); every library
    write is re-read and compared (library.save_library), every relink read back.

MESSAGES (page <-> Python; all JSON, every request carries 'rid', every reply echoes it)
    page -> Python   adsk.fusionSendData(action, json): 'init', 'plan', 'apply', 'selection',
                     'cancel'. The reply is returned as returnData AND sent as
                     sendInfoToHTML('reply', json); the page keeps the first one per rid.
    Python -> page   sendInfoToHTML('preselect', json) when a right-click entry opens the page
                     while it is already loaded. Shapes are documented in app_data and the page.
    Every adsk call runs inside the incomingFromHTML handler, on Fusion's main thread.

WHERE THE ENTRY POINTS ARE
    Tool Sync in the Manufacture toolbar (Manage panel and the Fusion-Essentials panel); an
    operation's right-click menu: "Pull tool from library" / "Push tool to library" open the page
    with those operations preselected; and, when Fusion still offers the hidden SandvikIntegration
    API (integration.py, Settings > Operation dialog), two of Fusion's own Sandvik-worded buttons
    inside the operation dialog, which open the page in Pull / Push mode for that operation.

MACHINE FOLDERS
    Settings > Tool Sync lists every machine folder found in the hub (hub://<Hub>/<Machine>/...);
    each has a max RPM (0 = no cap), read at plan time, and optional match terms. The page
    suggests (pre-ticks) the folder whose name matches the setups' machine (machines.suggest_machines
    on library.machine_facts); 'init' carries the per-machine suggestions, 'plan' notes picked
    libraries that sit outside them.
"""

import json
import os
import traceback

import adsk.cam
import adsk.core

from ...lib import fusion360utils as futil
from ... import config
from ... import shared_state
from . import app_data, integration, library, machines, matching, sync

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Update_Tools_from_Libraries'
CMD_NAME = 'Tool Sync'
CMD_Description = ('Pull tools from a library into the document, push document tools and their '
                   'presets back to the libraries, or clamp library presets to machine RPM caps - '
                   'each with a before/after review.')
IS_PROMOTED = True
PULL_CMD_ID = f'{CMD_ID}_pull'
PUSH_CMD_ID = f'{CMD_ID}_push'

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
        'type': 'dropdown', 'label': 'Match tools by',
        'options': [matching.METHOD_LABELS[m] for m in matching.METHODS],
        'default': matching.METHOD_LABELS[matching.DEFAULT_METHOD],
    },
    'dialog_buttons': {
        'type': 'checkbox', 'label': 'Add buttons to the operation dialog', 'default': True,
    },
}
shared_state.load_settings_init(CMD_ID, CMD_NAME, DEFAULT_SETTINGS, ICON_FOLDER)
# The machine sections stay at indices 1 and 2: _walk_libraries fills them in place.
RPM_SECTION = 'Machine RPM caps (0 = no cap)'
MATCH_SECTION = 'Matches setups whose machine contains (comma-separated; blank = automatic)'
SETTINGS_SECTIONS = [
    ('Matching', ['match_method']),
    (RPM_SECTION, []),
    (MATCH_SECTION, []),
    ('Operation dialog',[('dialog_buttons', 'Add buttons to the operation dialog',
                           "Fusion labels them with its own Sandvik wording: the tool-assembly "
                           "button pulls the tool from a library, the cutting-data button pushes "
                           "it. Takes effect the next time an operation dialog opens.")]),
]

local_handlers = []
_palette_handlers = []
_library_pairs = None           # [(url, display)] from the last walk this session
_library_notes = []
_pending_preselect = None       # what a right-click entry asked for, until the page reads it
_session = {'plan_id': 0, 'state': None, 'document': ''}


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

    for cmd_id, name, mode in ((PULL_CMD_ID, 'Pull tool from library', 'pull'),
                               (PUSH_CMD_ID, 'Push tool to library', 'push')):
        definition = ui.commandDefinitions.itemById(cmd_id) or \
            ui.commandDefinitions.addButtonDefinition(cmd_id, name, f'{name} (Tool Sync)', ICON_FOLDER)
        futil.add_handler(definition.commandCreated, _context_entry(mode))
    futil.add_handler(ui.markingMenuDisplaying, _marking_menu)
    integration.start(_open_palette, _dialog_buttons_enabled,
                      lambda text: futil.log(text, force_console=True))
    _walk_libraries()


def _dialog_buttons_enabled():
    value = (_settings().get('dialog_buttons') or {}).get('default', True)
    return value is not False


def stop():
    integration.stop()
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    for panel_id in (PANEL_ID, config.cam_panel_id):
        panel = workspace.toolbarPanels.itemById(panel_id) if workspace else None
        control = panel.controls.itemById(CMD_ID) if panel else None
        if control:
            control.deleteMe()
    for cmd_id in (CMD_ID, PULL_CMD_ID, PUSH_CMD_ID):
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
        _library_pairs, _library_notes = [], ['the library walk failed - see the Text Commands log']
        futil.log(f'{CMD_NAME}: library walk failed\n' + traceback.format_exc())
    try:
        rows = {}
        for machine_id, name in app_data.machine_folders(_library_pairs) if walked else ():
            rows.setdefault(machines.rpm_key(machine_id), machines.rpm_row(name))
            rows.setdefault(machines.match_key(machine_id), machines.match_row(name))
        if rows:
            shared_state.load_settings_init(CMD_ID, CMD_NAME, rows, ICON_FOLDER)
        stored = shared_state.load_settings(CMD_ID)
        SETTINGS_SECTIONS[1] = (RPM_SECTION, machines.section_items(stored, machines.RPM_KEY_PREFIX))
        SETTINGS_SECTIONS[2] = (MATCH_SECTION,
                                machines.section_items(stored, machines.MATCH_KEY_PREFIX))
    except Exception:
        futil.log(f'{CMD_NAME}: machine list not refreshed\n' + traceback.format_exc())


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
            _open_palette({'mode': mode, 'scope': 'selected', 'operation_ids': ids})
        except Exception:
            futil.handle_error(f'{CMD_NAME}.context')
    return created


def _marking_menu(args):
    """Offer Pull/Push on the right-click menu when every selected entity is an operation."""
    try:
        entities = [args.selectedEntities.item(i) for i in range(args.selectedEntities.count)] \
            if args.selectedEntities else []
        if not entities or any(e.classType() != 'adsk::cam::Operation' for e in entities):
            return
        menu = args.linearMarkingMenu.controls
        menu.addSeparator(f'{CMD_ID}_sep')
        for cmd_id in (PULL_CMD_ID, PUSH_CMD_ID):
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
            palette.setMinimumSize(420, 360)
        except Exception:
            pass
        return      # the page asks for 'init' when it loads and receives the preselection there
    palette.isVisible = True
    if preselect is not None:
        try:
            palette.sendInfoToHTML('preselect', json.dumps(preselect))
        except Exception:
            futil.log(f'{CMD_NAME}: preselection not sent\n' + traceback.format_exc())


# ---------------------------------------------------------------------------------------------
# Page messages
# ---------------------------------------------------------------------------------------------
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
                {'ok': False, 'error': f'unknown page action {action!r}'}
        else:
            reply = handler(data if isinstance(data, dict) else {})
    except app_data.PageError as refusal:
        reply = {'ok': False, 'error': str(refusal)}
    except Exception as e:
        futil.log(f'{CMD_NAME}: {action} failed\n' + traceback.format_exc(), force_console=True)
        reply = {'ok': False, 'error': f'Tool Sync hit an internal error during {action}: '
                                       f'{type(e).__name__}: {e} (details in the Text Commands log)'}
    reply['rid'] = rid
    reply['action'] = action
    text = json.dumps(reply)
    try:
        args.returnData = text
    except Exception:
        pass
    palette = ui.palettes.itemById(PALETTE_ID)
    if palette is not None and action != 'cancel':
        try:
            palette.sendInfoToHTML('reply', text)
        except Exception:
            futil.log(f'{CMD_NAME}: reply not sent\n' + traceback.format_exc())


def _settings():
    try:
        return shared_state.load_settings(CMD_ID)
    except Exception:
        return {}


def _default_method(settings):
    label = (settings.get('match_method') or {}).get('default')
    return next((k for k in matching.METHODS if matching.METHOD_LABELS[k] == label),
                matching.DEFAULT_METHOD)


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
    if data.get('refresh_libraries') or _library_pairs is None:
        _walk_libraries()
    settings = _settings()
    has_cam = library.get_cam() is not None
    op_rows = _document_ops() if has_cam else []
    preselect, _pending_preselect = _pending_preselect, None
    selected = (preselect or {}).get('operation_ids') or []
    return {
        'ok': True,
        'document': {'name': library.document_name(), 'has_cam': has_cam},
        'facts': app_data.document_facts(op_rows, selected),
        'suggestions': app_data.machine_suggestions(op_rows, _library_pairs or [], settings),
        'libraries': {'tree': app_data.library_tree(_library_pairs or [], settings),
                      'count': len(_library_pairs or []), 'notes': list(_library_notes)},
        'settings': {
            'method': _default_method(settings),
            'methods': [{'key': k, 'label': matching.METHOD_LABELS[k]} for k in matching.METHODS],
            'groups': [{'key': g, 'label': sync.GROUP_LABELS[g]} for g in sync.GROUPS],
            'default_groups': sync.DEFAULT_GROUPS,
        },
        'preselect': preselect,
    }


def _on_selection(_data):
    """The operations selected in Fusion's browser right now."""
    return {'ok': True, 'operation_ids': [str(op.operationId) for op in library.selected_operations()]}


def _known_urls(urls):
    known = {u for u, _d in (_library_pairs or [])}
    unknown = [u for u in urls if u not in known]
    if unknown:
        raise app_data.PageError(f'library {unknown[0]!r} is not in the library list - refresh the '
                                 'libraries and pick again')
    return urls


def _load_libraries(urls):
    """[{'url', 'json', 'tools'}] freshly read, plus notes for any that would not load."""
    loaded, notes = [], []
    for url in urls:
        _lib, lib_json = library.load_library(url)
        if lib_json is None:
            notes.append(f'could not load {url}')
            continue
        loaded.append({'url': url, 'json': lib_json, 'tools': library.library_tools(lib_json)})
    return loaded, notes


def _scoped_ops(data):
    """(operations in scope, every operation, notes) for a plan request."""
    if library.get_cam() is None:
        raise app_data.PageError('The active document has no Manufacture data (no CAM setups).')
    every = _document_ops()
    scope = data.get('scope') or 'document'
    ids = data.get('operation_ids') or []
    if scope == 'active':
        ids = [str(op.operationId) for op in library.selected_operations()]
        if not ids:
            raise app_data.PageError("Nothing is selected in Fusion's browser - select the "
                                     "operation(s) there, or use 'Operations ticked below'.")
    rows, notes = app_data.choose_operations(every, scope, ids, data.get('setups') or [],
                                             data.get('machines') or [])
    if not rows:
        raise app_data.PageError('No operations are in scope - tick some operations, or widen the '
                                 'Setup / Machine filters.')
    return rows, every, notes


def _on_plan(data):
    mode = data.get('mode')
    if mode not in app_data.MODES:
        raise app_data.PageError(f'unknown mode {mode!r}; expected one of {app_data.MODES}')
    settings = _settings()
    labels = dict(_library_pairs or [])
    method = data.get('method') or matching.DEFAULT_METHOD
    notes, suggestion = [], None
    if mode == 'pull':
        url = data.get('library') or ''
        if not url:
            raise app_data.PageError('Pick the library to pull from.')
        _known_urls([url])
        ops, every, notes = _scoped_ops(data)
        loaded, load_notes = _load_libraries([url])
        if not loaded:
            raise app_data.PageError(f'The library {labels.get(url, url)!r} could not be loaded.')
        rows, state = app_data.pull_plan(ops, every, loaded[0]['tools'], method, _svg)
        notes += load_notes
        suggestion = app_data.scope_suggestion(ops, _library_pairs or [], settings)
        notes += app_data.suggestion_notes(suggestion, [url], labels)
    elif mode == 'push':
        urls = _known_urls(list(data.get('libraries') or []))
        if not urls:
            raise app_data.PageError('Tick at least one library to push to.')
        ops, _every, notes = _scoped_ops(data)
        use_values = data.get('push_values', 'operation') == 'operation'
        entries = []
        for row in ops:
            entry = dict(row)
            if use_values and row.get('tool'):
                entry['values'], entry['expressions'] = library.operation_cutting_values(row['op'])
            entries.append(entry)
        loaded, load_notes = _load_libraries(urls)
        if not loaded:
            raise app_data.PageError('None of the ticked libraries could be loaded.')
        sources = app_data.push_sources(entries, use_values)
        rows, state = app_data.push_plan(sources, loaded, method, settings, labels, _svg)
        notes += load_notes
        suggestion = app_data.scope_suggestion(ops, _library_pairs or [], settings)
        notes += app_data.suggestion_notes(suggestion, urls, labels)
    else:
        urls = _known_urls(list(data.get('libraries') or []))
        if not urls:
            raise app_data.PageError('Tick at least one library to audit.')
        loaded, notes = _load_libraries(urls)
        capped = [l for l in loaded if machines.machine_of(l['url']) and
                  machines.rpm_cap(settings, machines.machine_of(l['url'])[0])]
        if len(capped) < len(loaded):
            notes.append(f'{len(loaded) - len(capped)} ticked library(ies) sit in no machine folder '
                         'with an rpm cap (Settings > Tool Sync) and were not audited')
        rows, state = app_data.audit_plan(loaded, settings, labels, _svg)
    _session['plan_id'] += 1
    _session['state'] = state
    _session['document'] = library.document_identity()
    return {'ok': True, 'plan_id': _session['plan_id'], 'mode': mode, 'rows': rows, 'notes': notes,
            'suggestion': suggestion}


def _on_apply(data):
    state = _session['state']
    if state is None or data.get('plan_id') != _session['plan_id']:
        raise app_data.PageError('This preview is out of date (already applied, or replaced) - '
                                 'preview again.')
    if library.document_identity() != _session['document']:
        raise app_data.PageError('The active document changed since the preview - switch back or '
                                 'preview again.')
    mode = state['mode']
    if mode == 'pull':
        writes, results = app_data.pull_writes(data, state)
        results += _relink(writes)
    elif mode == 'push':
        by_url, documents, results = app_data.push_writes(data, state)
        for url, writes in by_url.items():
            results += _write_library(url, writes)
        results += _update_document_tools(documents)
    else:
        by_url, results = app_data.audit_writes(data, state)
        for url, writes in by_url.items():
            results += _write_library(url, writes)
    _session['state'] = None        # the plan's JSON is stale once anything was written
    summary = app_data.summary(results)
    futil.log(f'{CMD_NAME} {mode}: {summary}\n' + '\n'.join(
        f"  {r['status']}: {r['target'] or r['row']} - {r['message']}" for r in results),
        force_console=True)
    return {'ok': True, 'results': results, 'summary': summary}


def _on_cancel(_data):
    """Close: hide the palette (it stays alive for the next open) and drop the plan."""
    _session['state'] = None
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


def _relink(writes):
    results = []
    ops = _operations_by_id() if writes else {}
    for write in writes:
        for line in write['operations']:
            op = ops.get(line['id'])
            if op is None:
                results.append(app_data.result_line(write['row'], 'failed', 'operation is no longer in '
                                                'the document', write['ref'], line['name']))
                continue
            try:
                ok, why = library.relink_operation(op, write['tool'], line['preset'])
            except Exception as e:
                ok, why = False, f'{type(e).__name__}: {e}'
            results.append(app_data.result_line(write['row'], 'done' if ok else 'failed',
                                            'tool replaced' if ok else why, write['ref'],
                                            line['name']))
    return results


def _update_document_tools(documents):
    results = []
    ops = _operations_by_id() if documents else {}
    for doc in documents:
        for line in doc['operations']:
            op = ops.get(line['id'])
            if op is None:
                results.append(app_data.result_line(doc['row'], 'failed', 'operation is no longer in '
                                                'the document', 'document', line['name']))
                continue
            try:
                ok, why = library.update_document_tool(op, doc['tool'])
            except Exception as e:
                ok, why = False, f'{type(e).__name__}: {e}'
            results.append(app_data.result_line(doc['row'], 'done' if ok else 'failed',
                                            "document tool's preset updated" if ok else why,
                                            'document', line['name']))
    return results


def _write_library(url, writes):
    """Re-read the library, replace the planned tools in the fresh JSON, save, verify."""
    _lib, stored = library.load_library(url)
    if stored is None:
        return [app_data.result_line(w['row'], 'failed', 'the library could not be re-read before '
                                 'writing', w['ref'], f"{w['name']} in {url}") for w in writes]
    merged, indices, results = app_data.merge_library_writes(stored, writes)
    if not indices:
        return results
    ok, why = library.save_library(url, merged, indices)
    for w in writes:
        if w['index'] in indices:
            results.append(app_data.result_line(w['row'], 'done' if ok else 'failed',
                                            'written and verified' if ok else why, w['ref'],
                                            f"{w['name']} in {url}"))
    return results
