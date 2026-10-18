# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync: keep the document's tools and the tool libraries in step, both ways, with a review.

THREE JOBS, ONE DIALOG, ONE REVIEW SCREEN
    Pull    library -> document. The selected operations' tools are matched against one library;
            each matched tool is replaced by the library's copy (the groups you tick: length below
            holder, holder, geometry, name, comment/vendor, number, presets) and the operation keeps
            its preset by name.
    Push    document -> library. One operation's tool - with that operation's current cutting values
            written into its preset first - is matched against the libraries you tick; EVERY match
            gets the ticked groups, clamped to the machine's rpm cap, unless you untick it.
    Audit   every library in a machine folder with an rpm cap: presets above the cap are clamped
            (feed scaled with rpm, chip load held).
    The dialog gathers the choices; a palette then shows every row before and after (drawing, facts,
    each changed field) with a tick box per row, and nothing is written until Apply. What is written
    is exactly the rows' planned JSON (plan.py), re-read and verified (library.py).

WHERE THE BUTTONS ARE
    Tool Sync in the Manufacture toolbar (Manage panel and the Fusion-Essentials panel), and on an
    operation's right-click menu: "Pull tool from library" / "Push tool to library". Fusion's own
    operation dialog cannot be extended by an add-in, so the per-operation entry point is the context
    menu rather than a button on the Cutting parameters tab.

MACHINE RPM CAPS
    Settings > Tool Sync lists every machine folder found in the hub (hub://<Hub>/<Machine>/...);
    each has a max RPM (0 = no cap). Caps are read at plan time.
"""

import json
import os
import traceback

import adsk.cam
import adsk.core

from ...lib import fusion360utils as futil
from ... import config
from ... import shared_state
from .. import dialog_size
from ..genPanels import entry as genPanels
from . import library, machines, matching, plan, review_page, sync, toolrecord

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Update_Tools_from_Libraries'
CMD_NAME = 'Tool Sync'
CMD_Description = ('Pull tools from a library into the document, push a document tool and its '
                   'presets back to the libraries, or clamp library presets to machine RPM caps - '
                   'each with a before/after review.')
IS_PROMOTED = True
PULL_CMD_ID = f'{CMD_ID}_pull'
PUSH_CMD_ID = f'{CMD_ID}_push'

WORKSPACE_ID = 'CAMEnvironment'
PANEL_ID = 'CAMManagePanel'
ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')
PALETTE_ID = f'{CMD_ID}_review'

MODES = ('Pull from library (update document tools)', 'Push to libraries (update library tools)',
         'Audit machine RPM caps')
MODE_PULL, MODE_PUSH, MODE_AUDIT = MODES

DEFAULT_SETTINGS = {
    'match_method': {
        'type': 'dropdown', 'label': 'Match tools by',
        'options': [matching.METHOD_LABELS[m] for m in matching.METHODS],
        'default': matching.METHOD_LABELS['product_id'],
    },
}
shared_state.load_settings_init(CMD_ID, CMD_NAME, DEFAULT_SETTINGS, ICON_FOLDER)
SETTINGS_SECTIONS = [('Matching', ['match_method']), ('Machine RPM caps (0 = no cap)', [])]

local_handlers = []
_palette_handlers = []
_pending_mode = None            # a context-menu entry sets this before running the dialog
_review = None                  # the plan the palette is showing: {'mode', 'rows', 'extra'}
_library_cache = None           # [(url, display)] from the last walk this session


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

    for cmd_id, name, mode in ((PULL_CMD_ID, 'Pull tool from library', MODE_PULL),
                               (PUSH_CMD_ID, 'Push tool to library', MODE_PUSH)):
        definition = ui.commandDefinitions.itemById(cmd_id) or \
            ui.commandDefinitions.addButtonDefinition(cmd_id, name, f'{name} (Tool Sync)', ICON_FOLDER)
        futil.add_handler(definition.commandCreated, _context_entry(mode))
    futil.add_handler(ui.markingMenuDisplaying, _marking_menu)
    _refresh_machine_settings()


def stop():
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


def _refresh_machine_settings():
    """Add a max-RPM settings row for every machine folder in the hub (never removes one)."""
    global _library_cache
    try:
        _library_cache, notes = library.list_libraries()
        for note in notes:
            futil.log(f'{CMD_NAME}: {note}')
        rows = {}
        for url, _display in _library_cache:
            machine = machines.machine_of(url)
            if machine:
                rows.setdefault(machines.rpm_key(machine[0]), machines.rpm_row(machine[1]))
        if rows:
            shared_state.load_settings_init(CMD_ID, CMD_NAME, rows, ICON_FOLDER)
        stored = shared_state.load_settings(CMD_ID)
        keys = sorted((k for k in stored if k.startswith(machines.RPM_KEY_PREFIX)),
                      key=lambda k: stored[k].get('label', k))
        SETTINGS_SECTIONS[1] = ('Machine RPM caps (0 = no cap)',
                                [(k, stored[k].get('label', k)) for k in keys])
    except Exception:
        futil.log(f'{CMD_NAME}: machine list not refreshed\n' + traceback.format_exc())


def _context_entry(mode):
    def created(args):
        global _pending_mode
        _pending_mode = mode
        try:
            args.command.isAutoExecute = True
            futil.add_handler(args.command.execute,
                              lambda _a: ui.commandDefinitions.itemById(CMD_ID).execute(),
                              local_handlers=local_handlers)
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


# ---------------------------------------------------------------------------------------------
# The dialog
# ---------------------------------------------------------------------------------------------
def command_created(args: adsk.core.CommandCreatedEventArgs):
    global _pending_mode
    try:
        cmd = args.command
        dialog_size.apply(cmd, 520, 620)
        futil.add_handler(cmd.execute, command_execute, local_handlers=local_handlers)
        futil.add_handler(cmd.inputChanged, command_input_changed, local_handlers=local_handlers)
        futil.add_handler(cmd.preSelect, command_preselect, local_handlers=local_handlers)
        futil.add_handler(cmd.destroy, command_destroy, local_handlers=local_handlers)
        inputs = cmd.commandInputs
        mode = _pending_mode or MODE_PULL
        _pending_mode = None

        mode_input = inputs.addDropDownCommandInput('mode', 'Action', adsk.core.DropDownStyles.TextListDropDownStyle)
        for name in MODES:
            mode_input.listItems.add(name, name == mode)

        selection = inputs.addSelectionInput('operations', 'Operations',
                                             'Setups, folders or operations whose tools take part')
        selection.setSelectionLimits(1, 0)

        method = inputs.addDropDownCommandInput('method', 'Match tools by', adsk.core.DropDownStyles.TextListDropDownStyle)
        wanted = _setting('match_method', matching.METHOD_LABELS['product_id'])
        for key in matching.METHODS:
            method.listItems.add(matching.METHOD_LABELS[key], matching.METHOD_LABELS[key] == wanted)

        libraries = _libraries()
        one = inputs.addDropDownCommandInput('library', 'Library', adsk.core.DropDownStyles.TextListDropDownStyle)
        many = inputs.addDropDownCommandInput('libraries', 'Libraries', adsk.core.DropDownStyles.CheckBoxDropDownStyle)
        for index, (_url, display) in enumerate(libraries):
            one.listItems.add(display, index == 0)
            many.listItems.add(display, False)
        if not libraries:
            inputs.addTextBoxCommandInput('no_libs', '', 'No tool libraries were found.', 1, True)

        groups = inputs.addGroupCommandInput('groups', 'What to copy')
        for key in sync.GROUPS:
            groups.children.addBoolValueInput(f'group_{key}', sync.GROUP_LABELS[key], True, '', True)

        note = inputs.addTextBoxCommandInput('note', '', '', 3, True)
        note.isFullWidth = True
        _apply_mode(inputs, mode)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_created')


def _apply_mode(inputs, mode):
    pull, push, audit = mode == MODE_PULL, mode == MODE_PUSH, mode == MODE_AUDIT
    inputs.itemById('operations').isVisible = not audit
    inputs.itemById('method').isVisible = not audit
    inputs.itemById('library').isVisible = pull
    inputs.itemById('libraries').isVisible = push or audit
    inputs.itemById('groups').isVisible = not audit
    note = inputs.itemById('note')
    if pull:
        note.text = ('Each selected operation\'s tool is matched in the library; the review shows '
                     'what would change before anything is written.')
    elif push:
        note.text = ('The first selected operation\'s cutting values are written into its tool\'s '
                     'preset, then that tool is matched in the ticked libraries. Every match is '
                     'reviewed; rpm caps apply per machine folder.')
    else:
        note.text = ('Every preset above its machine\'s rpm cap (Settings > Tool Sync) is clamped, '
                     'feeds scaled to hold chip load. Tick the libraries to audit.')


def command_input_changed(args: adsk.core.InputChangedEventArgs):
    try:
        if args.input.id == 'mode':
            _apply_mode(args.inputs, args.input.selectedItem.name)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_input_changed')


def command_preselect(args: adsk.core.SelectionEventArgs):
    entity = args.selection.entity
    if entity is not None and entity.classType() not in ('adsk::cam::Setup', 'adsk::cam::Operation',
                                                         'adsk::cam::CAMFolder'):
        args.isSelectable = False


def command_destroy(args):
    global local_handlers
    local_handlers = []


def command_execute(args: adsk.core.CommandEventArgs):
    global _review
    try:
        inputs = args.command.commandInputs
        mode = inputs.itemById('mode').selectedItem.name
        method = next(k for k in matching.METHODS
                      if matching.METHOD_LABELS[k] == inputs.itemById('method').selectedItem.name)
        groups = [k for k in sync.GROUPS if inputs.itemById(f'group_{k}').value]
        libraries = _libraries()
        sel = inputs.itemById('operations')
        entities = [sel.selection(i).entity for i in range(sel.selectionCount)]
        ops = library.operations_in(entities)
        settings = shared_state.load_settings(CMD_ID)

        if mode == MODE_PULL:
            chosen = inputs.itemById('library').selectedItem
            url = libraries[[d for _u, d in libraries].index(chosen.name)][0]
            _lib, lib_json = library.load_library(url)
            if lib_json is None:
                ui.messageBox(f'Could not load {url}', CMD_NAME)
                return
            lib_tools = [(i, t) for i, t in library.library_tools(lib_json)]
            rows = plan.plan_pull(library.operation_rows(ops), lib_tools, method, groups)
            _review = {'mode': mode, 'rows': rows, 'url': url, 'lib_json': lib_json,
                       'lib_tools': dict(lib_tools), 'groups': groups}
            _show_review(_pull_page(rows, lib_tools))
            return

        picked = [item.name for item in _checked(inputs.itemById('libraries'))]
        urls = [u for u, d in libraries if d in picked]
        loaded = []
        for url in urls:
            _lib, lib_json = library.load_library(url)
            if lib_json is not None:
                loaded.append({'url': url, 'json': lib_json,
                               'tools': library.library_tools(lib_json)})
        if not loaded:
            ui.messageBox('Tick at least one library that loads.', CMD_NAME)
            return

        if mode == MODE_PUSH:
            if not ops or ops[0].tool is None:
                ui.messageBox('Select an operation that has a tool.', CMD_NAME)
                return
            op = ops[0]
            doc_json, preset_change = _document_tool_with_operation_preset(op)
            rows = plan.plan_push(doc_json, loaded, method, groups, settings)
            _review = {'mode': mode, 'rows': rows, 'loaded': {l['url']: l for l in loaded},
                       'op': op, 'doc_json': doc_json, 'preset_change': preset_change}
            _show_review(_push_page(op, doc_json, preset_change, rows))
        else:
            rows = plan.plan_rpm_audit(loaded, settings)
            _review = {'mode': mode, 'rows': rows, 'loaded': {l['url']: l for l in loaded}}
            _show_review(_audit_page(rows))
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_execute', True)


def _document_tool_with_operation_preset(op):
    """The operation's tool JSON with the operation's current cutting values in its preset."""
    doc_json = json.loads(op.tool.toJson())
    preset_name = op.toolPreset.name if op.toolPreset else ''
    base = next((p for p in toolrecord.presets(doc_json)
                 if p.get('name', '').casefold() == preset_name.casefold()), None)
    values, expressions = library.operation_cutting_values(op)
    edited = plan.preset_from_operation(base, values, expressions, doc_json.get('unit'))
    if not preset_name:
        edited['name'] = f'{op.name} values'
    merged, changes = sync.merge_presets(toolrecord.presets(doc_json), [edited])
    doc_json.setdefault('start-values', {})['presets'] = merged
    return doc_json, changes


# ---------------------------------------------------------------------------------------------
# Review pages
# ---------------------------------------------------------------------------------------------
def _svg(tool_json):
    """A drawing of the tool, or '' when the renderer cannot draw it (never a raise)."""
    try:
        from ..setupSheets import tool_json as converter
        from ..setupSheets import tool_renderer
        return tool_renderer.render_tool_svg(converter.from_tool_json(tool_json), height_px=150)
    except Exception:
        return ''


def _pull_page(rows, lib_tools):
    page_rows = []
    for index, row in enumerate(rows):
        ops = ', '.join(op['name'] for op in row['operations'])
        tags = [(f'used by {ops}', '')]
        candidates = []
        if row['status'] == 'ambiguous':
            tags.append(('several matches - choose one', 'warn'))
            candidates = [(str(ref), f'{toolrecord.summarize(dict(lib_tools)[ref])["name"]} '
                           f'(T{toolrecord.summarize(dict(lib_tools)[ref])["number"]})')
                          for ref in row['candidates']]
        elif row['status'] == 'none':
            tags.append(('no match in this library', 'bad'))
        elif row['status'] == 'no_tool':
            tags.append(('operation has no tool - skipped', 'bad'))
        if row['presets_missing']:
            tags.append((f"library tool lacks preset(s): {', '.join(row['presets_missing'])}", 'bad'))
        if row['refused']:
            tags.append((row['refused'], 'bad'))
        page_rows.append({
            'id': str(index), 'title': row['summary']['name'] or '(unnamed tool)', 'tags': tags,
            'before': {'summary': row['summary'], 'svg': _svg(row['tool']) if row['tool'] else ''},
            'after': {'summary': toolrecord.summarize(row['after']), 'svg': _svg(row['after'])}
            if row['after'] else None,
            'changes': row['changes'], 'rpm_changes': [], 'candidates': candidates,
            'enabled': row['status'] == 'match' and not row['presets_missing'],
        })
    return review_page.render('Pull from library', 'Document tools that would change',
                              page_rows, 'Apply to document')


def _push_page(op, doc_json, preset_change, rows):
    page_rows = [{
        'id': 'doc', 'title': f'Document tool: {toolrecord.summarize(doc_json)["name"]}',
        'tags': [(f"preset from operation '{op.name}'", '')],
        'before': {'summary': toolrecord.summarize(json.loads(op.tool.toJson())), 'svg': ''},
        'after': {'summary': toolrecord.summarize(doc_json), 'svg': ''} if preset_change else None,
        'changes': preset_change, 'rpm_changes': [], 'candidates': [], 'enabled': bool(preset_change),
    }]
    for index, row in enumerate(rows):
        tags = [(row['url'].split('://', 1)[-1], '')]
        if row['machine']:
            tags.append((f"machine {row['machine']}: cap {row['rpm_cap'] or 'none'}", ''))
        if row['refused']:
            tags.append((row['refused'], 'bad'))
        page_rows.append({
            'id': str(index), 'title': row['summary']['name'] or '(unnamed tool)', 'tags': tags,
            'before': {'summary': row['summary'], 'svg': _svg(row['before'])},
            'after': {'summary': toolrecord.summarize(row['after']), 'svg': _svg(row['after'])}
            if row['after'] else None,
            'changes': row['changes'], 'rpm_changes': row['rpm_changes'], 'candidates': [],
            'enabled': row['after'] is not None,
        })
    return review_page.render('Push to libraries', 'Library tools that would change',
                              page_rows, 'Apply to libraries')


def _audit_page(rows):
    page_rows = [{
        'id': str(index), 'title': row['summary']['name'] or '(unnamed tool)',
        'tags': [(row['url'].split('://', 1)[-1], ''), (f"cap {row['rpm_cap']:.0f} rpm", '')],
        'before': {'summary': row['summary'], 'svg': ''}, 'after': {'summary': row['summary'], 'svg': ''},
        'changes': [], 'rpm_changes': row['rpm_changes'], 'candidates': [], 'enabled': True,
    } for index, row in enumerate(rows)]
    subtitle = f'{len(rows)} tool(s) with presets above their machine cap' if rows else \
        'Nothing to clamp: every preset is within its machine cap.'
    return review_page.render('Machine RPM audit', subtitle, page_rows, 'Clamp these presets')


def _show_review(html_text):
    folder = os.path.join(shared_state.get_settings_directory(), 'toolSync')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, 'review.html')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html_text)
    url = 'file:///' + path.replace('\\', '/')
    palette = ui.palettes.itemById(PALETTE_ID)
    if palette is None:
        palette = ui.palettes.add(PALETTE_ID, 'Tool Sync review', url, True, True, True, 760, 700)
        futil.add_handler(palette.incomingFromHTML, _from_palette, local_handlers=_palette_handlers)
        try:
            palette.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateFloating
        except Exception:
            pass
    else:
        palette.htmlFileURL = url
    palette.isVisible = True


# ---------------------------------------------------------------------------------------------
# Apply (the only writes)
# ---------------------------------------------------------------------------------------------
def _from_palette(args: adsk.core.HTMLEventArgs):
    global _review
    try:
        palette = ui.palettes.itemById(PALETTE_ID)
        if args.action == 'cancel':
            if palette:
                palette.isVisible = False
            _review = None
            return
        if args.action != 'apply' or _review is None:
            return
        decisions = review_page.decisions_from(args.data)
        if _review['mode'] == MODE_PULL:
            report = _apply_pull(decisions)
        elif _review['mode'] == MODE_PUSH:
            report = _apply_push(decisions)
        else:
            report = _apply_library_rows(decisions, _review['rows'], _review['loaded'])
        futil.log(f'{CMD_NAME}: {report}', force_console=True)
        if palette:
            palette.sendInfoToHTML('done', report)
        _review = None
    except Exception:
        futil.handle_error(f'{CMD_NAME}.apply', True)


def _apply_pull(decisions):
    rows, lib_tools, groups = _review['rows'], _review['lib_tools'], _review['groups']
    done, failed, skipped = [], [], []
    for index, row in enumerate(rows):
        enabled, chosen = decisions.get(str(index), (False, None))
        if not enabled:
            skipped.append(row['summary']['name'])
            continue
        if row['status'] == 'ambiguous' and chosen is not None:
            plan.choose(row, int(chosen), lib_tools[int(chosen)], groups)
        if row['after'] is None:
            skipped.append(row['summary']['name'])
            continue
        for op in row['operations']:
            ok, why = library.relink_operation(op['ref'], row['after'], op['preset'])
            (done if ok else failed).append(f"{op['name']}{'' if ok else ' - ' + why}")
    return _report('relinked', done, failed, skipped)


def _apply_push(decisions):
    report_parts = []
    enabled, _ = decisions.get('doc', (False, None))
    if enabled and _review['preset_change']:
        ok, why = library.update_document_tool(_review['op'], _review['doc_json'])
        report_parts.append('document tool preset updated' if ok else f'document tool NOT updated - {why}')
    report_parts.append(_apply_library_rows(decisions, _review['rows'], _review['loaded']))
    return '; '.join(report_parts)


def _apply_library_rows(decisions, rows, loaded):
    """Write the enabled rows' 'after' JSON into their libraries, one save per library."""
    by_url = {}
    skipped = []
    for index, row in enumerate(rows):
        enabled, _ = decisions.get(str(index), (False, None))
        if not enabled or row.get('after') is None:
            skipped.append(f"{row['summary']['name']} ({row['url'].split('/')[-1]})")
            continue
        by_url.setdefault(row['url'], []).append(row)
    done, failed = [], []
    for url, url_rows in by_url.items():
        lib_json = json.loads(json.dumps(loaded[url]['json']))
        indices = []
        for row in url_rows:
            lib_json['data'][row['index']] = row['after']
            indices.append(row['index'])
        ok, why = library.save_library(url, lib_json, indices)
        names = ', '.join(r['summary']['name'] for r in url_rows)
        (done if ok else failed).append(f"{url.split('://', 1)[-1]}: {names}{'' if ok else ' - ' + why}")
    return _report('written', done, failed, skipped)


def _report(verb, done, failed, skipped):
    parts = []
    if done:
        parts.append(f'{verb} {len(done)}: ' + '; '.join(done))
    if failed:
        parts.append(f'FAILED {len(failed)}: ' + '; '.join(failed))
    if skipped:
        parts.append(f'skipped {len(skipped)}')
    return ' | '.join(parts) if parts else 'nothing to do'


# ---------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------
def _libraries():
    global _library_cache
    if _library_cache is None:
        _library_cache, _notes = library.list_libraries()
    return _library_cache


def _setting(key, fallback):
    try:
        return shared_state.load_settings(CMD_ID).get(key, {}).get('default', fallback)
    except Exception:
        return fallback


def _checked(dropdown):
    return [dropdown.listItems.item(i) for i in range(dropdown.listItems.count)
            if dropdown.listItems.item(i).isSelected]
