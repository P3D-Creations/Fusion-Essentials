import adsk.core, adsk.fusion, adsk.cam, traceback
import os
import re
import json
from ...lib import fusion360utils as futil
from .. import dialog_size
from ... import config
from ... import shared_state

app = adsk.core.Application.get()
ui: adsk.core.UserInterface = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Auto_Name_Setups'
CMD_NAME = 'Auto-Name Setups'
CMD_Description = (
    'Rename CAM setups using the standard naming convention '
    '"[brand] [part] OP#" (Fixture / Softjaws for those chains). '
    'Op numbers continue across "From previous setup" continuations and reset '
    'on a new solid/stock setup or when the part changes.'
)
IS_PROMOTED = True

WORKSPACE_ID = 'CAMEnvironment'
PANEL_ID = 'CAMJobPanel'          # the "Setup" panel
COMMAND_BESIDE_ID = 'CreateSetupCmd'

ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

# Local list of event handlers used to maintain a reference so
# they are not released and garbage collected.
local_handlers = []

# Setups whose entityToken was selected in the UI when the dialog opened.
# Captured at command_created because Fusion may clear ui.activeSelections once
# the command dialog takes over.
_selected_tokens = set()


# ---------------------------------------------------------------------------
# Config (separate JSON file, like ncPathRemap). Holds user-editable ignore
# patterns used to strip clutter suffixes from component/document names.
# ---------------------------------------------------------------------------
CONFIG_FILE = os.path.join(shared_state.get_settings_directory(), 'AutoNameSetupsSettings.json')
DEFAULT_CONFIG = {
    # Regex patterns removed from a component/document name when building the part
    # token. Default strips a trailing "_<letters>..." clutter suffix that follows
    # a digit, e.g. "09A1477_model_r_0" -> "09A1477", while leaving spaced names
    # ("wing cap side load") and codes ("BP001A") untouched.
    "ignore_patterns": [r"(?<=\d)_[A-Za-z].*$"],
}


def load_config():
    cfg = {}
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                cfg = json.load(f)
        except:
            cfg = {}
    for k, v in DEFAULT_CONFIG.items():
        if k not in cfg:
            cfg[k] = json.loads(json.dumps(v))
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_FILE, 'w') as f:
            json.dump(cfg, f, indent=4)
    except:
        futil.log('Auto-Name Setups: failed to save config\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# Pure naming algorithm (unit-testable without Fusion)
# ---------------------------------------------------------------------------
# Component names containing any of these (case-insensitive) are NOT the part.
_PART_EXCLUDE = ('fixture', 'pedestal', 'softjaws', 'stock')
# Trailing occurrence suffixes to strip from a component name: " (1)" and ":1".
_OCC_PAREN_RE = re.compile(r'\s*\(\d+\)$')
_OCC_COLON_RE = re.compile(r':\d+$')
_WS_RE = re.compile(r'\s+')


def _collapse_ws(text):
    """Collapse runs of internal whitespace to a single space and strip ends."""
    return _WS_RE.sub(' ', text).strip()


def _strip_occurrence(name):
    """Strip a trailing occurrence suffix like ' (1)' or ':1' and surrounding ws."""
    name = _OCC_PAREN_RE.sub('', name or '')
    name = _OCC_COLON_RE.sub('', name)
    return name.strip()


def _clean_name(name, ignore_patterns):
    """Strip the occurrence suffix, then apply each user ignore-pattern regex, to
    turn a raw component/document name into the display part token."""
    name = _strip_occurrence(name)
    for pat in (ignore_patterns or []):
        try:
            name = re.sub(pat, '', name)
        except:
            pass  # ignore a malformed user pattern
    return _collapse_ws(name)


_OP_WORD_RE = re.compile(r'^op\d+$', re.IGNORECASE)


def _title_part(name):
    """Display-capitalize a part token: 'op2 roughing fixture' -> 'OP2 Roughing Fixture'.
    Word rules: 'op<N>' -> uppercase; all-lowercase alphabetic words -> capitalized;
    anything else (codes like 'BP001A', acronyms like 'HAAS') preserved as-is."""
    words = []
    for w in (name or '').split():
        if _OP_WORD_RE.match(w):
            words.append(w.upper())
        elif w.isalpha() and w.islower():
            words.append(w.capitalize())
        else:
            words.append(w)
    return ' '.join(words)


def _derive_part(models, ignore_patterns=None):
    """part = first model component name NOT containing any excluded keyword,
    cleaned (occurrence suffix + ignore patterns, preserving codes like 'BP001A').
    Fallback: first model cleaned. '' if no models."""
    for name in models:
        low = (name or '').lower()
        if not any(kw in low for kw in _PART_EXCLUDE):
            return _clean_name(name, ignore_patterns)
    if models:
        return _clean_name(models[0], ignore_patterns)
    return ''


def _has_component(models, keyword):
    """True if any model component name contains keyword (case-insensitive)."""
    return any(keyword in (name or '').lower() for name in models)


def compute_setup_names(setups, doc_name='', ignore_patterns=None):
    """setups: list of dicts in document order, each:
       {'vendor': str, 'models': [component_name_str, ...],
        'stockMode': str, 'continueMachining': bool}
       Returns list of proposed name strings, same order.

    Algorithm (see setup_naming_algorithm.md):
      - brand = vendor.title() ('HAAS' -> 'Haas').
      - part  = first non-fixture/pedestal/softjaws/stock model name, as-is.
      - anchor = stockMode != 'previoussetup'; continuation = 'previoussetup'.
      - A chain = an anchor plus consecutive continuations with the SAME part.
        A new chain starts on an anchor OR when the part changes vs the previous
        setup.
      - chain type (from the chain's first member's models): softjaws if it has a
        'softjaws' component; elif 'fixture' -> fixture; else normal.
      - part tokens are display-capitalized via _title_part ('op2 roughing fixture'
        -> 'OP2 Roughing Fixture'; codes/acronyms preserved as-is).
      - naming per member (0-based i), brand per-member, part per-chain:
          normal:   "{brand} {part} OP{i+1}"
          fixture:  len==1 -> "{brand} {part} Fixture"; else "... Fixture OP{i+1}"
          softjaws: len==1 -> "{brand} {part} Softjaws"; else "... Softjaws OP{i+1}"
        DEDUP: the Fixture/Softjaws type token is OMITTED when the part already
        ENDS with that word (a setup that MACHINES the fixture/softjaws itself,
        where every model matched the keyword and the part fell back to the
        model name) - avoids "... Roughing Fixture Fixture" / "Softjaws Softjaws"
        while chain typing and OP numbering still apply to weird cases.
    """
    n = len(setups)
    doc_part = _clean_name(doc_name, ignore_patterns)
    brands = []
    parts = []
    anchors = []
    models_by_setup = []
    for s in setups:
        models = [m for m in (s.get('models') or [])]
        models_by_setup.append(models)
        brands.append((s.get('vendor') or '').title())
        part = _derive_part(models, ignore_patterns)
        # Fall back to the (cleaned) document name when the model is not a
        # component, so the part token is never blank.
        parts.append(_title_part(part if part else doc_part))
        anchors.append((s.get('stockMode') or '') != 'previoussetup')

    # Segment into chains (lists of setup indices).
    chains = []
    for i in range(n):
        start_new = (i == 0) or anchors[i] or (parts[i] != parts[i - 1])
        if start_new:
            chains.append([i])
        else:
            chains[-1].append(i)

    names = [''] * n
    for chain in chains:
        first = chain[0]
        chain_part = parts[first]
        first_models = models_by_setup[first]
        if _has_component(first_models, 'softjaws'):
            ctype = 'softjaws'
        elif _has_component(first_models, 'fixture'):
            ctype = 'fixture'
        else:
            ctype = 'normal'
        length = len(chain)
        # DEDUP: omit the type token when the part already ends with it (the
        # fixture/softjaws-machining case where the part IS the fixture name).
        part_words = chain_part.lower().split()
        for idx, si in enumerate(chain):
            brand = brands[si]
            if ctype == 'normal':
                suffix = [f'OP{idx + 1}']
            else:
                type_word = 'Fixture' if ctype == 'fixture' else 'Softjaws'
                duplicated = bool(part_words) and part_words[-1] == type_word.lower()
                suffix = [] if duplicated else [type_word]
                if length > 1:
                    suffix.append(f'OP{idx + 1}')
            tokens = [t for t in ([brand, chain_part] + suffix) if t]
            names[si] = _collapse_ws(' '.join(tokens))
    return names


# ---------------------------------------------------------------------------
# CAM read helpers
# ---------------------------------------------------------------------------
def _get_cam(document):
    """Return the CAM product for a document, or None if it has no CAM data."""
    try:
        if document is None:
            return None
        return adsk.cam.CAM.cast(document.products.itemByProductType('CAMProductType'))
    except:
        return None


def _read_setup_dicts(cam):
    """Return (objs, dicts): parallel lists in document order. objs are the live
    adsk.cam.Setup objects; dicts are the pure inputs for compute_setup_names."""
    objs = []
    dicts = []
    if cam is None:
        return objs, dicts
    try:
        setups = cam.setups
    except:
        return objs, dicts
    for i in range(setups.count):
        try:
            setup = setups.item(i)
        except:
            continue
        vendor = ''
        try:
            vendor = setup.machine.vendor or ''
        except:
            vendor = ''
        models = []
        try:
            for occ in setup.models:
                try:
                    models.append(occ.component.name)
                except:
                    pass
        except:
            pass
        stock_mode = ''
        try:
            stock_mode = setup.parameters.itemByName('job_stockMode').value.value
        except:
            stock_mode = ''
        cont = False
        try:
            cont = bool(setup.parameters.itemByName('job_continueMachining').value.value)
        except:
            cont = False
        objs.append(setup)
        dicts.append({
            'vendor': vendor,
            'models': models,
            'stockMode': stock_mode,
            'continueMachining': cont,
        })
    return objs, dicts


def _capture_selected_tokens():
    """Collect entityTokens of any adsk.cam.Setup currently in ui.activeSelections."""
    tokens = set()
    try:
        sels = ui.activeSelections
        for i in range(sels.count):
            try:
                ent = sels.item(i).entity
            except:
                ent = None
            if ent is None:
                continue
            try:
                if ent.classType() == 'adsk::cam::Setup':
                    tokens.add(ent.entityToken)
            except:
                pass
    except:
        pass
    return tokens


def _selected_flags(objs):
    """For each setup obj, True if its entityToken is in the captured selection."""
    flags = []
    for setup in objs:
        sel = False
        if _selected_tokens:
            try:
                sel = setup.entityToken in _selected_tokens
            except:
                sel = False
        flags.append(sel)
    return flags


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------
def _active_doc_name():
    try:
        return app.activeDocument.name or ''
    except:
        return ''


def _read_ignore_patterns(inputs):
    """Read the editable ignore-patterns textbox (one regex per line). Falls back
    to the saved config when the input is absent."""
    it = inputs.itemById('ignore_patterns')
    if it is None:
        return load_config().get('ignore_patterns', [])
    try:
        raw = it.text or ''
    except:
        raw = ''
    return [ln.strip() for ln in raw.split('\n') if ln.strip()]


def _build_preview_text(objs, dicts, scope_selected, flags, doc_name, ignore_patterns):
    """Return (text, rename_count) for the preview textbox."""
    names = compute_setup_names(dicts, doc_name, ignore_patterns)
    counts = {}
    for nm in names:
        if nm:
            counts[nm] = counts.get(nm, 0) + 1

    lines = ['Legend:  * rename   = unchanged   - out of scope']
    rename_count = 0
    for i, setup in enumerate(objs):
        try:
            old = setup.name
        except:
            old = ''
        new = names[i]
        in_scope = (not scope_selected) or flags[i]
        if not in_scope:
            glyph = '-'
        elif not new or new == old:
            glyph = '='
        else:
            glyph = '*'
            rename_count += 1
        sel_mark = '  (selected)' if flags[i] else ''
        lines.append(f'[{glyph}] {old}  ->  {new}{sel_mark}')

    dups = sorted(nm for nm, c in counts.items() if c > 1)
    if dups:
        lines.append('')
        for nm in dups:
            lines.append(f'[!] duplicate proposed name: {nm}')
    return '\n'.join(lines), rename_count


def _scope_is_selected(inputs):
    dd = inputs.itemById('scope')
    try:
        return dd is not None and dd.selectedItem is not None and dd.selectedItem.name == 'Only selected setups'
    except:
        return False


def _refresh_preview(inputs):
    preview = inputs.itemById('preview')
    if preview is None:
        return
    cam = _get_cam(app.activeDocument)
    if cam is None:
        preview.text = 'No Manufacturing (CAM) data in the active document.'
        return
    objs, dicts = _read_setup_dicts(cam)
    if not objs:
        preview.text = 'No setups found in the active document.'
        return
    flags = _selected_flags(objs)
    scope_selected = _scope_is_selected(inputs)
    ignore_patterns = _read_ignore_patterns(inputs)
    doc_name = _active_doc_name()
    text, _ = _build_preview_text(objs, dicts, scope_selected, flags, doc_name, ignore_patterns)
    preview.text = text


# ---------------------------------------------------------------------------
# Add-in lifecycle
# ---------------------------------------------------------------------------
def start():
    # Ensure the config file exists on first run so its keys are discoverable.
    if not os.path.exists(CONFIG_FILE):
        save_config(load_config())

    cmd_def = ui.commandDefinitions.addButtonDefinition(CMD_ID, CMD_NAME, CMD_Description, ICON_FOLDER)
    futil.add_handler(cmd_def.commandCreated, command_created)
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    panel = workspace.toolbarPanels.itemById(PANEL_ID)
    control = panel.controls.addCommand(cmd_def, COMMAND_BESIDE_ID, False)
    control.isPromoted = IS_PROMOTED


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
def command_created(args: adsk.core.CommandCreatedEventArgs):
    global _selected_tokens
    futil.log(f'{CMD_NAME} Command Created Event')
    dialog_size.apply(args.command, 540, 620)
    futil.add_handler(args.command.execute, command_execute, local_handlers=local_handlers)
    futil.add_handler(args.command.inputChanged, command_input_changed, local_handlers=local_handlers)
    futil.add_handler(args.command.destroy, command_destroy, local_handlers=local_handlers)

    # Capture the current setup selection before Fusion clears it for the dialog.
    _selected_tokens = _capture_selected_tokens()

    inputs = args.command.commandInputs
    cam = _get_cam(app.activeDocument)
    objs, _ = _read_setup_dicts(cam)
    flags = _selected_flags(objs)
    any_selected = any(flags)

    # --- Rename scope dropdown ---
    scope_dd = inputs.addDropDownCommandInput('scope', 'Rename scope', adsk.core.DropDownStyles.TextListDropDownStyle)
    scope_dd.listItems.add('All setups', not any_selected, '')
    scope_dd.listItems.add('Only selected setups', any_selected, '')
    scope_dd.tooltipDescription = (
        'Op numbers are always computed from ALL setups in document order. This '
        'only limits which setups actually get renamed when you click OK.'
    )

    # --- Ignore patterns (editable, one regex per line) ---
    cfg = load_config()
    patt_box = inputs.addTextBoxCommandInput(
        'ignore_patterns', 'Ignore patterns (one regex per line)',
        '\n'.join(cfg.get('ignore_patterns', [])), 4, False)
    patt_box.tooltipDescription = (
        'Regex patterns stripped from component/document names when building the '
        'part token (e.g. removing "_model_r_0" clutter after a number). A blank '
        'part falls back to the document name.'
    )

    # --- Read-only preview ---
    inputs.addTextBoxCommandInput('preview', 'Preview (old  ->  new)', '', 12, True)
    _refresh_preview(inputs)


def command_input_changed(args: adsk.core.InputChangedEventArgs):
    try:
        _refresh_preview(args.inputs)
    except:
        futil.log('Auto-Name Setups: inputChanged error\n' + traceback.format_exc())


def command_execute(args: adsk.core.CommandEventArgs):
    inputs = args.command.commandInputs
    scope_selected = _scope_is_selected(inputs)

    cam = _get_cam(app.activeDocument)
    if cam is None:
        ui.statusMessage = 'Auto-Name Setups: no Manufacturing data in this document.'
        adsk.doEvents()
        return

    objs, dicts = _read_setup_dicts(cam)
    if not objs:
        ui.statusMessage = 'Auto-Name Setups: no setups found.'
        adsk.doEvents()
        return

    flags = _selected_flags(objs)
    ignore_patterns = _read_ignore_patterns(inputs)
    save_config({'ignore_patterns': ignore_patterns})
    doc_name = _active_doc_name()
    names = compute_setup_names(dicts, doc_name, ignore_patterns)

    renamed = 0
    for i, setup in enumerate(objs):
        if scope_selected and not flags[i]:
            continue
        new = names[i]
        if not new:
            continue
        try:
            if setup.name != new:
                setup.name = new
                renamed += 1
        except:
            futil.log(f'Auto-Name Setups: failed to rename setup {i}\n' + traceback.format_exc())

    ui.statusMessage = f'Auto-Name Setups: renamed {renamed} setup(s).'
    adsk.doEvents()


def command_destroy(args: adsk.core.CommandEventArgs):
    global local_handlers
    local_handlers = []
    futil.log(f'{CMD_NAME} Command Destroy Event')
