import adsk.core, adsk.fusion, adsk.cam, traceback
import os
import json
import re
import platform
from ...lib import fusion360utils as futil
from .. import dialog_size
from ... import config
from ... import shared_state

app = adsk.core.Application.get()
ui: adsk.core.UserInterface = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_NC_Path_Remap'
CMD_NAME = 'NC Output Paths'
CMD_Description = 'Remap NC program Output Folder paths to the current OS (network share roots).'
IS_PROMOTED = True

WORKSPACE_ID = 'CAMEnvironment'
PANEL_ID = 'CAMJobPanel'
COMMAND_BESIDE_ID = 'IronNcProgram'

ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

# Local list of event handlers used to maintain a reference so
# they are not released and garbage collected.
local_handlers = []

# ---------------------------------------------------------------------------
# Config persistence
# NOTE: We deliberately store OUR config in a SEPARATE json file (not the shared
# FusionEssentialsSettings.json). The global Settings dialog auto-renders every
# module in that shared file and only understands 'checkbox'/'dropdown' types; a
# list-of-pairs would crash it. The master enable/disable checkbox still lives in
# FEATURE_ENABLEMENT (added automatically by commands/__init__.py).
# ---------------------------------------------------------------------------
CONFIG_FILE = os.path.join(shared_state.get_settings_directory(), 'NCPathRemapSettings.json')

DEFAULT_CONFIG = {
    # Placeholder example showing the expected format. Real mappings are added by
    # the user in the dialog or discovered automatically (the "Detect" button /
    # autodetect-on-open) and saved to CONFIG_FILE in the user's settings dir --
    # they are never stored in source. Only the top-level volume/share differs
    # between platforms; the rest of the path is preserved.
    "mappings": [
        {"win": r"\\SERVER\Share", "mac": "/Volumes/Share"},
    ],
    "auto_on_open": True,
    "auto_after_create": True,
    "show_toast": True,
}


def load_config():
    """Read the config file, merging any missing top-level keys from DEFAULT_CONFIG."""
    cfg = {}
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                cfg = json.load(f)
        except:
            cfg = {}
    for key, value in DEFAULT_CONFIG.items():
        if key not in cfg:
            cfg[key] = json.loads(json.dumps(value))  # deep copy of default
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_FILE, 'w') as f:
            json.dump(cfg, f, indent=4)
    except:
        futil.log('NC Path Remap: failed to save config\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# Session override store (per-document, this session only)
# Maps a doc key -> forced system string ('Windows' or 'Darwin'). When present,
# the background auto-correct is suppressed for that document so a deliberately
# forced (opposite-OS) state is not immediately reverted. "Current OS (auto)"
# clears the entry to re-enable auto-correct.
# ---------------------------------------------------------------------------
_session_override = {}


def _doc_key(doc):
    """Return a stable-ish key for a document without touching doc.dataFile
    (which can raise InternalValidationError). Falls back to '' on any failure."""
    try:
        return doc.name
    except:
        return ''


# ---------------------------------------------------------------------------
# Pure remap logic (unit-testable without Fusion)
# ---------------------------------------------------------------------------
# Windows "current-OS form": a UNC path or a drive-letter path.
_WIN_FORM_RE = re.compile(r'^(\\\\|[A-Za-z]:[\\/])')
# Other-OS (Windows) form seen from macOS: UNC or drive letter.
_WIN_FORM_ANY_RE = re.compile(r'^(\\\\|[A-Za-z]:)')


def _strip_root(root):
    """Normalize a configured root by stripping any trailing / and \\ characters."""
    if not root:
        return ''
    return root.rstrip('/\\')


def _match_root(path, root):
    """If `path` starts with `root` at a separator boundary (case-insensitive),
    return the remainder (tail, including its leading separator, or '' if exact).
    Otherwise return None."""
    if not root:
        return None
    lp = path.lower()
    lr = root.lower()
    if lp == lr:
        return ''
    if lp.startswith(lr):
        nxt = path[len(root)]
        if nxt in ('/', '\\'):
            return path[len(root):]
    return None


def _join_root_tail(target_root, tail, target_sep):
    """Join a (stripped) target root with a tail remainder, normalizing all
    separators in the tail to target_sep and preserving a trailing separator."""
    had_trailing = len(tail) > 0 and tail[-1] in ('/', '\\')
    parts = [p for p in tail.replace('\\', '/').split('/') if p != '']
    new_path = target_root
    for p in parts:
        new_path += target_sep + p
    if had_trailing and parts:
        new_path += target_sep
    return new_path


def remap_path(path, mappings, system):
    """Return (new_path, status).
       status in:
         'ok'      path is already in the CURRENT-OS form (matched root, local
                   drive, or unmapped-but-current-form) -> leave silently, no change
         'changed' path is in the OTHER OS's root and we have a mapping -> write new_path
         'warn'    path is in the OTHER OS's form and can't be remapped
                   (won't resolve on this machine) -> leave unchanged, surface in toast

       Only warn for other-OS-form paths. Any current-OS-form path (including a
       local drive path or an unmapped network path already in the current form)
       is 'ok' with no warning. Unknown/relative paths are treated as 'ok'.
    """
    path = path or ''
    if system == 'Windows':
        # A macOS root we can swap to its Windows counterpart?
        for m in mappings:
            win_root = _strip_root(m.get('win', ''))
            mac_root = _strip_root(m.get('mac', ''))
            # A mapping is only usable to remap when BOTH sides are filled.
            # (Autodetected POSIX-only pairs have win='' until the user adds the
            # host; using one would build a broken hostless path like \Kern\...)
            if not win_root or not mac_root:
                continue
            tail = _match_root(path, mac_root)
            if tail is not None:
                new = _join_root_tail(win_root, tail, '\\')
                return (new, 'changed')
        # Already in Windows form (matched win root, UNC, or drive letter) -> ok.
        if _WIN_FORM_RE.match(path):
            return (path, 'ok')
        # A POSIX path that can't be remapped -> won't resolve here.
        if path.startswith('/'):
            return (path, 'warn')
        # Unknown / relative -> don't nag.
        return (path, 'ok')
    else:
        # Darwin / treat any non-Windows OS with the macOS rules.
        for m in mappings:
            win_root = _strip_root(m.get('win', ''))
            mac_root = _strip_root(m.get('mac', ''))
            if not win_root or not mac_root:
                continue
            tail = _match_root(path, win_root)
            if tail is not None:
                new = _join_root_tail(mac_root, tail, '/')
                return (new, 'changed')
        # Already in POSIX form (matched mac root, /Volumes, or local /Users) -> ok.
        if path.startswith('/'):
            return (path, 'ok')
        # A Windows-form path that can't be remapped -> won't resolve here.
        if _WIN_FORM_ANY_RE.match(path):
            return (path, 'warn')
        # Unknown / relative -> don't nag.
        return (path, 'ok')


# ---------------------------------------------------------------------------
# Autodetect: propose root pairs from an NC program output path (pure)
# ---------------------------------------------------------------------------
def detect_root_pair(path):
    """From a single NC output path, return a proposed {'win':..., 'mac':...} root
    pair with the known side filled and the counterpart guessed via the share-name
    heuristic, or None if no confident root can be extracted.
      - Windows UNC  \\\\host\\share\\...   -> win=\\\\host\\share, mac=/Volumes/share
      - POSIX        /Volumes/share/...     -> mac=/Volumes/share, win='' (host unknown)
      - Windows drive X:\\... or other      -> None (ambiguous; don't guess)
    Uses only the first two components after the leading \\\\ for UNC; the first
    component after /Volumes/ for POSIX. Preserves original casing of the share."""
    path = path or ''
    bs = chr(92)  # backslash
    # Windows UNC: starts with exactly two backslashes.
    if path.startswith(bs + bs):
        rest = path[2:]
        parts = [p for p in rest.split(bs) if p != '']
        if len(parts) >= 2:
            host = parts[0]
            share = parts[1]
            win_root = bs + bs + host + bs + share
            mac_root = '/Volumes/' + share
            return {'win': win_root, 'mac': mac_root}
        return None
    # POSIX /Volumes/<share>: share is the first component after /Volumes/.
    if path.startswith('/Volumes/'):
        rest = path[len('/Volumes/'):]
        parts = [p for p in rest.split('/') if p != '']
        if len(parts) >= 1:
            share = parts[0]
            mac_root = '/Volumes/' + share
            return {'win': '', 'mac': mac_root}
        return None
    # Drive-letter paths and anything else -> ambiguous, don't guess.
    return None


def detect_pairs_for_document(cam, existing_mappings):
    """Iterate the document's NC programs, propose a root pair for each output
    folder via detect_root_pair, dedup, and return only pairs whose win or mac
    root is NOT already represented in existing_mappings (case-insensitive root
    compare using _strip_root + lower)."""
    pairs = []
    if cam is None:
        return pairs

    def _known_roots(mappings):
        roots = set()
        for m in mappings:
            w = _strip_root(m.get('win', '')).lower()
            mc = _strip_root(m.get('mac', '')).lower()
            if w:
                roots.add(w)
            if mc:
                roots.add(mc)
        return roots

    known = _known_roots(existing_mappings)
    seen = set()  # roots already proposed in this run (dedup within the doc)
    try:
        nc_programs = cam.ncPrograms
    except:
        return pairs
    for i in range(nc_programs.count):
        try:
            nc = nc_programs.item(i)
            param = nc.parameters.itemByName('nc_program_output_folder')
            if param is None:
                continue
            path = _read_output_folder(param)
        except:
            continue
        pair = detect_root_pair(path)
        if pair is None:
            continue
        w = _strip_root(pair.get('win', '')).lower()
        mc = _strip_root(pair.get('mac', '')).lower()
        # Already represented in saved/existing mappings?
        if (w and w in known) or (mc and mc in known):
            continue
        # Already proposed earlier in this run?
        if (w and w in seen) or (mc and mc in seen):
            continue
        if w:
            seen.add(w)
        if mc:
            seen.add(mc)
        pairs.append(pair)
    return pairs


# ---------------------------------------------------------------------------
# CAM read / write helpers
# ---------------------------------------------------------------------------
def _get_cam(document):
    """Return the CAM product for a document, or None if it has no Manufacturing data."""
    try:
        if document is None:
            return None
        return adsk.cam.CAM.cast(document.products.itemByProductType('CAMProductType'))
    except:
        return None


def _read_output_folder(param):
    return param.value.value


def _write_output_folder(param, path):
    # CRITICAL QUIRK: `param.value.value = path` fails ("Failed to evaluate
    # expression") on UNC paths, and so does a single-quoted expression with
    # literal backslashes -- the CAM expression language treats \ as an escape.
    # The reliable write is a single-quote-wrapped expression with EVERY
    # backslash doubled. POSIX paths (no backslashes) just get single-quoted.
    bs = chr(92)  # backslash
    param.expression = "'" + path.replace(bs, bs + bs) + "'"


def apply_to_document(cam, cfg, system, write=True):
    """Return a list of (nc_name, old, new, status). Writes the new path via
    _write_output_folder only when status == 'changed' and write is True."""
    results = []
    if cam is None:
        return results
    mappings = cfg.get('mappings', [])
    nc_programs = cam.ncPrograms
    for i in range(nc_programs.count):
        nc = nc_programs.item(i)
        try:
            param = nc.parameters.itemByName('nc_program_output_folder')
            if param is None:
                continue
            old = _read_output_folder(param)
        except:
            continue
        new, status = remap_path(old, mappings, system)
        if status == 'changed' and write:
            try:
                _write_output_folder(param, new)
            except:
                futil.log(f'NC Path Remap: failed to write "{new}" for {nc.name}\n' + traceback.format_exc())
                status = 'error'
        results.append((nc.name, old, new, status))
    return results


def _os_label(system):
    """Friendly display name for a platform.system() value ('Darwin' -> 'macOS')."""
    return {'Darwin': 'macOS', 'Windows': 'Windows'}.get(system, system)


def _build_message(results, system, include_ok_summary=False):
    changed = sum(1 for r in results if r[3] == 'changed')
    attention = sum(1 for r in results if r[3] in ('warn', 'error'))
    parts = []
    if changed:
        parts.append(f'remapped {changed} program(s) for {_os_label(system)}.')
    if attention:
        parts.append(f'{attention} path(s) need attention.')
    if not parts and include_ok_summary:
        parts.append('all program paths already correct.')
    if not parts:
        return ''
    return 'NC Output Paths: ' + ' '.join(parts)


# ---------------------------------------------------------------------------
# Add-in lifecycle
# ---------------------------------------------------------------------------
def start():
    # Ensure the config file exists on first run so the defaults are visible/editable.
    if not os.path.exists(CONFIG_FILE):
        save_config(load_config())

    cmd_def = ui.commandDefinitions.addButtonDefinition(CMD_ID, CMD_NAME, CMD_Description, ICON_FOLDER)
    futil.add_handler(cmd_def.commandCreated, command_created)
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    panel = workspace.toolbarPanels.itemById(PANEL_ID)
    control = panel.controls.addCommand(cmd_def, COMMAND_BESIDE_ID, False)
    control.isPromoted = IS_PROMOTED

    # Background handlers (global list; cleared by the add-in's own stop()).
    futil.add_handler(app.documentOpened, on_doc_event)
    futil.add_handler(app.documentActivated, on_doc_event)
    futil.add_handler(ui.commandTerminated, on_command_terminated)


def stop():
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    panel = workspace.toolbarPanels.itemById(PANEL_ID)
    command_control = panel.controls.itemById(CMD_ID)
    command_definition = ui.commandDefinitions.itemById(CMD_ID)

    if command_control:
        command_control.deleteMe()

    if command_definition:
        command_definition.deleteMe()


# ---------------------------------------------------------------------------
# Command dialog
# ---------------------------------------------------------------------------
# Monotonic counter for unique table-cell input ids.
_cell_counter = [0]

_GLYPH = {'ok': '=', 'changed': '*', 'warn': '!', 'error': 'x'}


def _new_cell_id():
    _cell_counter[0] += 1
    return f'cell_{_cell_counter[0]}'


def _add_mapping_row(inputs, table, win_val, mac_val):
    row = table.rowCount
    win_in = inputs.addStringValueInput(_new_cell_id(), '', win_val)
    mac_in = inputs.addStringValueInput(_new_cell_id(), '', mac_val)
    table.addCommandInput(win_in, row, 0)
    table.addCommandInput(mac_in, row, 1)


def _read_mappings_from_table(table):
    mappings = []
    # Row 0 is the (read-only) header; data rows start at 1.
    for r in range(1, table.rowCount):
        win = table.getInputAtPosition(r, 0).value.strip()
        mac = table.getInputAtPosition(r, 1).value.strip()
        if win or mac:
            mappings.append({'win': win, 'mac': mac})
    return mappings


# Dropdown item labels -> forced system (or None for auto).
_TARGET_OS_FORCE = {
    'Force Windows': 'Windows',
    'Force macOS': 'Darwin',
}


def _target_system_from_inputs(inputs):
    """Map the target_os dropdown selection to a system string, defaulting to
    platform.system() for "Current OS (auto)" or when the dropdown is absent."""
    try:
        dd = inputs.itemById('target_os')
        if dd is not None and dd.selectedItem is not None:
            return _TARGET_OS_FORCE.get(dd.selectedItem.name, platform.system())
    except:
        pass
    return platform.system()


def _refresh_preview(inputs):
    table = inputs.itemById('mappings')
    preview = inputs.itemById('preview')
    if table is None or preview is None:
        return
    system = _target_system_from_inputs(inputs)
    cfg = {'mappings': _read_mappings_from_table(table)}
    cam = _get_cam(app.activeDocument)
    if cam is None:
        preview.text = 'No Manufacturing (CAM) data in the active document.'
        return
    results = apply_to_document(cam, cfg, system, write=False)
    if not results:
        preview.text = 'No NC programs found in the active document.'
        return
    lines = [f'Target OS: {_os_label(system)}']
    for name, old, new, status in results:
        glyph = _GLYPH.get(status, '?')
        if status == 'changed':
            note = f'{old}  ->  {new}'
        elif status == 'ok':
            note = 'already correct'
        elif status == 'warn':
            note = f'other-OS path, cannot remap (left unchanged): {old}'
        else:
            note = f'error writing: {old}'
        lines.append(f'[{glyph}] {name}: {note}')
    preview.text = '\n'.join(lines)


def command_created(args: adsk.core.CommandCreatedEventArgs):
    futil.log(f'{CMD_NAME} Command Created Event')
    dialog_size.apply(args.command, 620, 580)
    futil.add_handler(args.command.execute, command_execute, local_handlers=local_handlers)
    futil.add_handler(args.command.inputChanged, command_input_changed, local_handlers=local_handlers)
    futil.add_handler(args.command.destroy, command_destroy, local_handlers=local_handlers)

    _cell_counter[0] = 0
    cfg = load_config()
    inputs = args.command.commandInputs

    # --- Root mapping table (2 columns) ---
    table = inputs.addTableCommandInput('mappings', 'Root Mappings', 2, '1:1')
    table.minimumVisibleRows = 3
    table.maximumVisibleRows = 8
    table.columnSpacing = 1

    # Header row (read-only) to label the two columns.
    hdr_win = inputs.addStringValueInput('hdr_win', '', 'Windows root')
    hdr_win.isReadOnly = True
    hdr_mac = inputs.addStringValueInput('hdr_mac', '', 'macOS root')
    hdr_mac.isReadOnly = True
    table.addCommandInput(hdr_win, 0, 0)
    table.addCommandInput(hdr_mac, 0, 1)

    for m in cfg.get('mappings', []):
        _add_mapping_row(inputs, table, m.get('win', ''), m.get('mac', ''))

    # Autodetect roots used by this document's NC programs and append any that
    # are not already covered by the saved mappings, as normal editable rows.
    # (Persisted only if the user clicks OK.)
    try:
        cam_detect = _get_cam(app.activeDocument)
        saved_mappings = cfg.get('mappings', [])
        for pair in detect_pairs_for_document(cam_detect, saved_mappings):
            _add_mapping_row(inputs, table, pair.get('win', ''), pair.get('mac', ''))
    except:
        futil.log('NC Path Remap: autodetect on open error\n' + traceback.format_exc())

    # Toolbar Add/Delete/Detect buttons for the table.
    add_btn = inputs.addBoolValueInput('add_row', 'Add', False, '', False)
    del_btn = inputs.addBoolValueInput('del_row', 'Delete', False, '', False)
    detect_btn = inputs.addBoolValueInput('detect_row', 'Detect', False, '', False)
    table.addToolbarCommandInput(add_btn)
    table.addToolbarCommandInput(del_btn)
    table.addToolbarCommandInput(detect_btn)

    # --- Target OS override dropdown ---
    target_dd = inputs.addDropDownCommandInput('target_os', 'Apply for', adsk.core.DropDownStyles.TextListDropDownStyle)
    target_items = target_dd.listItems
    target_items.add('Current OS (auto)', True, '')
    target_items.add('Force Windows', False, '')
    target_items.add('Force macOS', False, '')

    # --- Behavior checkboxes ---
    inputs.addBoolValueInput('auto_on_open', 'Auto-correct on document open', True, '', cfg.get('auto_on_open', True))
    inputs.addBoolValueInput('auto_after_create', 'Auto-correct after new NC program', True, '', cfg.get('auto_after_create', True))
    inputs.addBoolValueInput('show_toast', 'Show toast when paths change', True, '', cfg.get('show_toast', True))

    # --- Read-only preview ---
    inputs.addTextBoxCommandInput('preview', 'Preview', '', 8, True)
    _refresh_preview(inputs)


def command_input_changed(args: adsk.core.InputChangedEventArgs):
    try:
        inputs = args.inputs
        changed = args.input
        table = inputs.itemById('mappings')
        if changed.id == 'add_row':
            _add_mapping_row(inputs, table, '', '')
            _refresh_preview(inputs)
        elif changed.id == 'del_row':
            sel = table.selectedRow
            if sel >= 1:  # never delete the header row (row 0)
                table.deleteRow(sel)
                _refresh_preview(inputs)
        elif changed.id == 'detect_row':
            # Re-run detection, deduping against rows CURRENTLY in the table
            # (not just saved config) so repeated clicks add no duplicates.
            cam_detect = _get_cam(app.activeDocument)
            current_mappings = _read_mappings_from_table(table)
            for pair in detect_pairs_for_document(cam_detect, current_mappings):
                _add_mapping_row(inputs, table, pair.get('win', ''), pair.get('mac', ''))
            _refresh_preview(inputs)
        else:
            # Any edit to a mapping cell should refresh the preview.
            _refresh_preview(inputs)
    except:
        futil.log('NC Path Remap: inputChanged error\n' + traceback.format_exc())


def command_execute(args: adsk.core.CommandEventArgs):
    inputs = args.command.commandInputs
    table = inputs.itemById('mappings')
    cfg = {
        'mappings': _read_mappings_from_table(table),
        'auto_on_open': inputs.itemById('auto_on_open').value,
        'auto_after_create': inputs.itemById('auto_after_create').value,
        'show_toast': inputs.itemById('show_toast').value,
    }
    save_config(cfg)

    # Resolve the target OS from the dropdown. "Force ..." picks the named OS;
    # "Current OS (auto)" uses the running platform.
    current = platform.system()
    forced = None
    try:
        dd = inputs.itemById('target_os')
        if dd is not None and dd.selectedItem is not None:
            forced = _TARGET_OS_FORCE.get(dd.selectedItem.name)
    except:
        forced = None
    target = forced if forced else current

    doc = app.activeDocument
    key = _doc_key(doc)
    # A genuine cross-OS force -> remember it so background auto-correct won't
    # revert it this session. "Current OS (auto)" -> clear any override.
    if forced and forced != current:
        _session_override[key] = forced
    else:
        _session_override.pop(key, None)

    cam = _get_cam(doc)
    if cam is None:
        ui.statusMessage = 'NC Output Paths: no Manufacturing data in this document.'
        adsk.doEvents()
        return
    results = apply_to_document(cam, cfg, target, write=True)
    # Explicit command run -> always give a summary in the status bar.
    msg = _build_message(results, target, include_ok_summary=True)
    if forced and forced != current:
        msg = msg + ' (forced)' if msg else msg
    ui.statusMessage = msg
    adsk.doEvents()


def command_destroy(args: adsk.core.CommandEventArgs):
    global local_handlers
    local_handlers = []
    futil.log(f'{CMD_NAME} Command Destroy Event')


# ---------------------------------------------------------------------------
# Background handlers
# ---------------------------------------------------------------------------
# Exact command ids that create / post / edit an NC program (discovered live via
# ui.commandDefinitions on this Fusion build). We trigger on these.
_NC_COMMAND_IDS = {'ironncprogram', 'ironpostprocess', 'ironeditncprogram'}
# Safe keyword fallback for other Fusion versions whose ids differ from the ones
# above. Kept specific on purpose: a bare 'nc' would match unrelated commands
# (sync, distance, reference, ...) and fire the scan after nearly every command.
# These two tokens still cover all three Iron ids (ironNcProgram / ironEditNcProgram
# contain 'ncprogram'; ironPostProcess contains 'postprocess').
_NC_KEYWORDS = ('ncprogram', 'postprocess')


def on_doc_event(args: adsk.core.DocumentEventArgs):
    try:
        cfg = load_config()
        if not cfg.get('auto_on_open', True):
            return
        # A session override on this doc means the user deliberately forced an
        # OS -> do not auto-correct back.
        if _doc_key(args.document) in _session_override:
            return
        cam = _get_cam(args.document)
        if cam is None:
            return
        system = platform.system()
        results = apply_to_document(cam, cfg, system, write=True)
        msg = _build_message(results, system)
        if msg and cfg.get('show_toast', True):
            ui.statusMessage = msg
            adsk.doEvents()
    except:
        futil.log('NC Path Remap: on_doc_event error\n' + traceback.format_exc())


def on_command_terminated(args: adsk.core.ApplicationCommandEventArgs):
    try:
        cfg = load_config()
        if not cfg.get('auto_after_create', True):
            return
        cmd_id = (args.commandId or '').lower()
        if cmd_id not in _NC_COMMAND_IDS and not any(k in cmd_id for k in _NC_KEYWORDS):
            return
        # Respect a deliberate session override for the active document.
        if _doc_key(app.activeDocument) in _session_override:
            return
        cam = _get_cam(app.activeDocument)
        if cam is None:
            return
        system = platform.system()
        results = apply_to_document(cam, cfg, system, write=True)
        msg = _build_message(results, system)
        if msg and cfg.get('show_toast', True):
            ui.statusMessage = msg
            adsk.doEvents()
    except:
        futil.log('NC Path Remap: on_command_terminated error\n' + traceback.format_exc())
