import adsk.core, adsk.fusion, adsk.cam, traceback
import os
import json
from ...lib import fusion360utils as futil
from .. import dialog_size
from ... import config
from ... import shared_state

app = adsk.core.Application.get()
ui: adsk.core.UserInterface = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Auto_Configure_Setup'
CMD_NAME = 'Auto-Configure Setup'
CMD_Description = (
    'Auto-configure a committed CAM Setup from naming conventions: pick the Model '
    'and Stock components, point the WCS (origin + orientation) at a fixture Joint '
    'Origin, and set the machine-simulation Fixture Attachment Joint Origin.'
)
IS_PROMOTED = True

WORKSPACE_ID = 'CAMEnvironment'
PANEL_ID = 'CAMJobPanel'          # the "Setup" panel
COMMAND_BESIDE_ID = 'CreateSetupCmd'

# The Fusion command that creates a new Setup (used by the auto-on-OK trigger).
_CREATE_SETUP_CMD_ID = 'createsetupcmd'

ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

# Local list of event handlers used to maintain a reference so
# they are not released and garbage collected.
local_handlers = []

# ---------------------------------------------------------------------------
# Config persistence
# NOTE: like ncPathRemap, we store OUR config in a SEPARATE json file (not the
# shared FusionEssentialsSettings.json). The global Settings dialog only renders
# 'checkbox'/'dropdown' items; our string-list options would crash it. The master
# enable/disable checkbox still lives in FEATURE_ENABLEMENT (added by
# commands/__init__.py).
# ---------------------------------------------------------------------------
CONFIG_FILE = os.path.join(shared_state.get_settings_directory(), 'AutoConfigSetupSettings.json')

DEFAULT_CONFIG = {
    "auto_on_ok": True,
    "set_model": True,
    "set_stock": True,
    "set_wcs": True,
    "set_fixture_attach": True,
    "part_names": ["part", "default"],
    "stock_name": "Stock",
    "wcs_jo_name": "WCS",
    "attach_jo_name": "fixtureattach",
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
        futil.log('Auto-Configure Setup: failed to save config\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# Pure name-matching helpers (unit-testable without Fusion)
# ---------------------------------------------------------------------------
# Components whose name contains one of these (ci) are never chosen as the Model
# in the fallback path.
_MODEL_EXCLUDE = ('stock', 'fixture', 'cam')


def _ci_equals(a, b):
    return (a or '').strip().lower() == (b or '').strip().lower()


def _parse_names_csv(text):
    """Split a comma-separated string into a list of stripped, non-empty names."""
    return [p.strip() for p in (text or '').split(',') if p.strip()]


def _pick_exact_index(names, targets):
    """Return the index of the first entry in `names` that ci-equals one of the
    `targets`, honoring target priority order (targets are tried outer-first).
    Returns -1 if none match."""
    lowered = [(n or '').strip().lower() for n in names]
    for t in targets:
        tl = (t or '').strip().lower()
        if not tl:
            continue
        for i, n in enumerate(lowered):
            if n == tl:
                return i
    return -1


def _pick_contains_index(names, needle):
    """Return the index of the first entry that ci-contains `needle`, else -1."""
    nl = (needle or '').strip().lower()
    if not nl:
        return -1
    for i, n in enumerate(names):
        if nl in (n or '').strip().lower():
            return i
    return -1


def _fallback_model_index(names, exclude=_MODEL_EXCLUDE):
    """First index whose name does NOT ci-contain any excluded keyword, else -1."""
    for i, n in enumerate(names):
        low = (n or '').strip().lower()
        if any(kw in low for kw in exclude):
            continue
        return i
    return -1


# ---------------------------------------------------------------------------
# CAM / design read helpers
# ---------------------------------------------------------------------------
def _get_cam(document):
    """Return the CAM product for a document, or None if it has no CAM data."""
    try:
        if document is None:
            return None
        return adsk.cam.CAM.cast(document.products.itemByProductType('CAMProductType'))
    except:
        return None


def _get_design(document):
    try:
        if document is None:
            return None
        return adsk.fusion.Design.cast(document.products.itemByProductType('DesignProductType'))
    except:
        return None


def _top_occurrences(design):
    """Return the list of top-level occurrences of the root component, in order."""
    occs = []
    try:
        col = design.rootComponent.occurrences
        for i in range(col.count):
            occs.append(col.item(i))
    except:
        pass
    return occs


def _occ_name(occ):
    try:
        return occ.component.name
    except:
        return ''


# ---------------------------------------------------------------------------
# Resolution: Model / Stock / fixture Joint Origins
# ---------------------------------------------------------------------------
def find_model_occ(design, part_names):
    """Return (occ, detail). Priority: a top-level occurrence whose component name
    ci-equals one of part_names (in priority order); else the first top-level
    'real' component (skipping stock/fixture/cam). (None, reason) if none."""
    occs = _top_occurrences(design)
    if not occs:
        return None, 'no components in the design'
    names = [_occ_name(o) for o in occs]
    idx = _pick_exact_index(names, part_names)
    if idx >= 0:
        return occs[idx], f"matched part name '{names[idx]}'"
    idx = _fallback_model_index(names)
    if idx >= 0:
        return occs[idx], f"fallback to first component '{names[idx]}'"
    return None, 'no suitable model component found'


def find_stock_occ(design, stock_name):
    """Return (occ, detail). A top-level occurrence ci-equal to stock_name, else
    the first that ci-contains it. (None, reason) if none."""
    occs = _top_occurrences(design)
    names = [_occ_name(o) for o in occs]
    idx = _pick_exact_index(names, [stock_name])
    if idx >= 0:
        return occs[idx], f"matched stock name '{names[idx]}'"
    idx = _pick_contains_index(names, stock_name)
    if idx >= 0:
        return occs[idx], f"name contains '{stock_name}': '{names[idx]}'"
    return None, f"no component matching '{stock_name}'"


def resolve_fixture_occ(setup):
    """Return the setup's first fixture Occurrence, or None. READ from the setup
    (do not guess by name)."""
    try:
        fx = setup.fixtures
        if fx is not None and fx.count > 0:
            return fx.item(0)
    except:
        pass
    return None


def find_jo_in_fixture(fixture_occ, jo_name):
    """Search the fixture occurrence's whole sub-assembly (its own component and
    all descendant occurrences) for a JointOrigin whose name ci-equals jo_name.
    Return an assembly-context proxy JointOrigin (via createForAssemblyContext),
    or None. A recursive search is required: real fixtures (e.g. a Lang vise)
    nest the WCS/attach Joint Origins several occurrences deep, so the joint
    origins are NOT on fixture_occ.component itself."""
    if fixture_occ is None:
        return None
    target = (jo_name or '').strip().lower()
    if not target:
        return None

    def _scan_component(comp, owner_occ):
        # owner_occ is None when scanning the fixture occ's own (context) component.
        try:
            jos = comp.jointOrigins
        except:
            return None
        for k in range(jos.count):
            jo = jos.item(k)
            if (jo.name or '').strip().lower() == target:
                if owner_occ is None:
                    return jo
                try:
                    return jo.createForAssemblyContext(owner_occ)
                except:
                    return jo
        return None

    # The fixture occ's own component (rarely holds the JO, but check it).
    hit = _scan_component(fixture_occ.component, fixture_occ)
    if hit is not None:
        return hit

    # Breadth-first over descendant occurrences (already full-context proxies).
    queue = []
    try:
        kids = fixture_occ.childOccurrences
        for i in range(kids.count):
            queue.append(kids.item(i))
    except:
        pass
    while queue:
        occ = queue.pop(0)
        hit = _scan_component(occ.component, occ)
        if hit is not None:
            return hit
        try:
            kids = occ.childOccurrences
            for i in range(kids.count):
                queue.append(kids.item(i))
        except:
            pass
    return None


# ---------------------------------------------------------------------------
# Planning (read-only) + applying (writes)
# ---------------------------------------------------------------------------
def plan_setup(setup, cfg, design):
    """Compute, WITHOUT writing, what auto-config would do for one setup. Returns
    a dict with a sub-plan per action: each is {'status', 'detail'} plus the live
    object to write ('occ' or 'jo'). status in {'set','skip','warn','off'}."""
    plan = {}
    try:
        plan['name'] = setup.name
    except:
        plan['name'] = ''

    fixture_occ = resolve_fixture_occ(setup)
    plan['fixture_name'] = _occ_name(fixture_occ) if fixture_occ else None

    # --- Model ---
    if not cfg.get('set_model', True):
        plan['model'] = {'status': 'off', 'detail': 'disabled', 'occ': None}
    else:
        occ, detail = find_model_occ(design, cfg.get('part_names', []))
        if occ is not None:
            plan['model'] = {'status': 'set', 'detail': detail, 'occ': occ}
        else:
            plan['model'] = {'status': 'warn', 'detail': detail, 'occ': None}

    # --- Stock ---
    if not cfg.get('set_stock', True):
        plan['stock'] = {'status': 'off', 'detail': 'disabled', 'occ': None}
    else:
        occ, detail = find_stock_occ(design, cfg.get('stock_name', 'Stock'))
        if occ is not None:
            plan['stock'] = {'status': 'set', 'detail': detail, 'occ': occ}
        else:
            plan['stock'] = {'status': 'warn', 'detail': detail, 'occ': None}

    # --- WCS ---
    if not cfg.get('set_wcs', True):
        plan['wcs'] = {'status': 'off', 'detail': 'disabled', 'jo': None}
    elif fixture_occ is None:
        plan['wcs'] = {'status': 'warn', 'detail': 'no fixture on setup', 'jo': None}
    else:
        jo_name = cfg.get('wcs_jo_name', 'WCS')
        jo = find_jo_in_fixture(fixture_occ, jo_name)
        if jo is not None:
            plan['wcs'] = {'status': 'set', 'detail': f"Joint Origin '{jo_name}'", 'jo': jo}
        else:
            plan['wcs'] = {'status': 'warn', 'detail': f"no Joint Origin '{jo_name}' in fixture", 'jo': None}

    # --- Fixture attachment ---
    if not cfg.get('set_fixture_attach', True):
        plan['attach'] = {'status': 'off', 'detail': 'disabled', 'jo': None}
    elif fixture_occ is None:
        plan['attach'] = {'status': 'warn', 'detail': 'no fixture on setup', 'jo': None}
    else:
        jo_name = cfg.get('attach_jo_name', 'fixtureattach')
        jo = find_jo_in_fixture(fixture_occ, jo_name)
        if jo is not None:
            plan['attach'] = {'status': 'set', 'detail': f"Joint Origin '{jo_name}'", 'jo': jo}
        else:
            plan['attach'] = {'status': 'warn', 'detail': f"no Joint Origin '{jo_name}' in fixture", 'jo': None}

    return plan


def apply_plan(setup, plan):
    """Execute the writes described by `plan`. Each action is guarded independently
    and never raises. Returns the (possibly mutated) plan for reporting."""
    # --- Model (replace) ---
    m = plan.get('model', {})
    if m.get('status') == 'set' and m.get('occ') is not None:
        try:
            col = adsk.core.ObjectCollection.create()
            col.add(m['occ'])
            setup.models = col
        except:
            m['status'] = 'error'
            m['detail'] = 'write failed: ' + m.get('detail', '')
            futil.log('Auto-Configure Setup: model write failed\n' + traceback.format_exc())

    # --- Stock (solid) ---
    s = plan.get('stock', {})
    if s.get('status') == 'set' and s.get('occ') is not None:
        try:
            setup.stockMode = adsk.cam.SetupStockModes.SolidStock
            setup.stockSolids = adsk.core.ObjectCollection.createWithArray([s['occ']])
        except:
            s['status'] = 'error'
            s['detail'] = 'write failed: ' + s.get('detail', '')
            futil.log('Auto-Configure Setup: stock write failed\n' + traceback.format_exc())

    # --- WCS (coordinateSystem mode + orientation cSys) ---
    w = plan.get('wcs', {})
    if w.get('status') == 'set' and w.get('jo') is not None:
        try:
            setup.parameters.itemByName('wcs_orientation_mode').expression = "'coordinateSystem'"
            setup.parameters.itemByName('wcs_orientation_cSys').value.value = [w['jo']]
        except:
            w['status'] = 'error'
            w['detail'] = 'write failed: ' + w.get('detail', '')
            futil.log('Auto-Configure Setup: WCS write failed\n' + traceback.format_exc())

    # --- Fixture attachment ---
    a = plan.get('attach', {})
    if a.get('status') == 'set' and a.get('jo') is not None:
        try:
            setup.parameters.itemByName('job_fixtureAttachment').value.value = [a['jo']]
        except:
            a['status'] = 'error'
            a['detail'] = 'write failed: ' + a.get('detail', '')
            futil.log('Auto-Configure Setup: fixture-attach write failed\n' + traceback.format_exc())

    return plan


def autoconfig_setup(setup, cfg, design, write=True):
    """Plan and (optionally) apply auto-config for one setup. Never raises."""
    try:
        plan = plan_setup(setup, cfg, design)
    except:
        futil.log('Auto-Configure Setup: plan error\n' + traceback.format_exc())
        return None
    if write:
        try:
            plan = apply_plan(setup, plan)
        except:
            futil.log('Auto-Configure Setup: apply error\n' + traceback.format_exc())
    return plan


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------
_GLYPH = {'set': '*', 'skip': '-', 'warn': '!', 'off': '.', 'error': 'x'}
_ACTION_LABEL = [('model', 'Model'), ('stock', 'Stock'), ('wcs', 'WCS'), ('attach', 'Attach')]


def _plan_lines(plan):
    """Human-readable lines describing one setup plan."""
    lines = []
    fx = plan.get('fixture_name')
    header = f"{plan.get('name', '')}"
    header += f"   [fixture: {fx}]" if fx else "   [fixture: none]"
    lines.append(header)
    for key, label in _ACTION_LABEL:
        sub = plan.get(key, {})
        status = sub.get('status', 'off')
        if status == 'off':
            continue
        glyph = _GLYPH.get(status, '?')
        lines.append(f"    [{glyph}] {label}: {sub.get('detail', '')}")
    return lines


def _count_status(plans, status):
    n = 0
    for p in plans:
        if p is None:
            continue
        for key, _ in _ACTION_LABEL:
            if p.get(key, {}).get('status') == status:
                n += 1
    return n


def _build_message(plans):
    setups = sum(1 for p in plans if p is not None)
    applied = _count_status(plans, 'set')
    warned = _count_status(plans, 'warn')
    errored = _count_status(plans, 'error')
    parts = [f'{setups} setup(s)']
    parts.append(f'{applied} action(s) applied')
    if warned:
        parts.append(f'{warned} skipped')
    if errored:
        parts.append(f'{errored} error(s)')
    return 'Auto-Configure Setup: ' + ', '.join(parts) + '.'


# ---------------------------------------------------------------------------
# Setup selection / scope
# ---------------------------------------------------------------------------
_selected_tokens = set()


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


def _all_setups(cam):
    objs = []
    if cam is None:
        return objs
    try:
        setups = cam.setups
        for i in range(setups.count):
            objs.append(setups.item(i))
    except:
        pass
    return objs


def _active_setup_token(cam):
    """entityToken of the active setup, else the last setup, else None."""
    objs = _all_setups(cam)
    if not objs:
        return None
    for s in objs:
        try:
            if s.isActive:
                return s.entityToken
        except:
            pass
    try:
        return objs[-1].entityToken
    except:
        return None


def _scope_is_all(inputs):
    dd = inputs.itemById('scope')
    try:
        return dd is not None and dd.selectedItem is not None and dd.selectedItem.name == 'All setups'
    except:
        return False


def _target_setups(cam, scope_all):
    """Return the setups to operate on given the scope choice."""
    objs = _all_setups(cam)
    if scope_all:
        return objs
    # Selected setups if any were captured; else the active/last setup.
    if _selected_tokens:
        picked = []
        for s in objs:
            try:
                if s.entityToken in _selected_tokens:
                    picked.append(s)
            except:
                pass
        if picked:
            return picked
    active_tok = _active_setup_token(cam)
    for s in objs:
        try:
            if s.entityToken == active_tok:
                return [s]
        except:
            pass
    return objs[-1:] if objs else []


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

    # Background handlers for the auto-on-OK trigger (global list; cleared by stop()).
    futil.add_handler(ui.commandStarting, on_command_starting)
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
def _refresh_preview(inputs):
    preview = inputs.itemById('preview')
    if preview is None:
        return
    cam = _get_cam(app.activeDocument)
    if cam is None:
        preview.text = 'No Manufacturing (CAM) data in the active document.'
        return
    design = _get_design(app.activeDocument)
    cfg = _read_cfg_from_inputs(inputs)
    scope_all = _scope_is_all(inputs)
    targets = _target_setups(cam, scope_all)
    if not targets:
        preview.text = 'No setups found in the active document.'
        return
    lines = ['Legend:  * will set   ! skipped/warning   . action disabled', '']
    for setup in targets:
        plan = plan_setup(setup, cfg, design)
        lines.extend(_plan_lines(plan))
        lines.append('')
    preview.text = '\n'.join(lines).rstrip()


def _read_cfg_from_inputs(inputs):
    def _bool(idv, default):
        it = inputs.itemById(idv)
        return it.value if it is not None else default

    def _str(idv, default):
        it = inputs.itemById(idv)
        return it.value if it is not None else default

    return {
        'auto_on_ok': _bool('auto_on_ok', True),
        'set_model': _bool('set_model', True),
        'set_stock': _bool('set_stock', True),
        'set_wcs': _bool('set_wcs', True),
        'set_fixture_attach': _bool('set_fixture_attach', True),
        'part_names': _parse_names_csv(_str('part_names', 'part, default')),
        'stock_name': _str('stock_name', 'Stock').strip(),
        'wcs_jo_name': _str('wcs_jo_name', 'WCS').strip(),
        'attach_jo_name': _str('attach_jo_name', 'fixtureattach').strip(),
    }


def command_created(args: adsk.core.CommandCreatedEventArgs):
    global _selected_tokens
    futil.log(f'{CMD_NAME} Command Created Event')
    dialog_size.apply(args.command, 540, 660)
    futil.add_handler(args.command.execute, command_execute, local_handlers=local_handlers)
    futil.add_handler(args.command.inputChanged, command_input_changed, local_handlers=local_handlers)
    futil.add_handler(args.command.destroy, command_destroy, local_handlers=local_handlers)

    # Capture the current setup selection before Fusion clears it for the dialog.
    _selected_tokens = _capture_selected_tokens()

    cfg = load_config()
    inputs = args.command.commandInputs

    # --- Scope dropdown ---
    scope_dd = inputs.addDropDownCommandInput('scope', 'Apply to', adsk.core.DropDownStyles.TextListDropDownStyle)
    any_selected = bool(_selected_tokens)
    scope_dd.listItems.add('Active/Selected setup(s)', True, '')
    scope_dd.listItems.add('All setups', False, '')
    scope_dd.tooltipDescription = (
        'Active/Selected: the setup(s) selected in the browser, or the active setup. '
        'All: every setup in the document.'
    )

    # --- Behavior / action checkboxes ---
    inputs.addBoolValueInput('auto_on_ok', 'Auto-configure new setups on OK', True, '', cfg.get('auto_on_ok', True))
    inputs.addBoolValueInput('set_model', 'Set Model', True, '', cfg.get('set_model', True))
    inputs.addBoolValueInput('set_stock', 'Set Stock', True, '', cfg.get('set_stock', True))
    inputs.addBoolValueInput('set_wcs', 'Set WCS (origin + orientation)', True, '', cfg.get('set_wcs', True))
    inputs.addBoolValueInput('set_fixture_attach', 'Set Fixture Attachment', True, '', cfg.get('set_fixture_attach', True))

    # --- Naming-convention string inputs ---
    inputs.addStringValueInput('part_names', 'Part names (comma-separated)', ', '.join(cfg.get('part_names', [])))
    inputs.addStringValueInput('stock_name', 'Stock component name', cfg.get('stock_name', 'Stock'))
    inputs.addStringValueInput('wcs_jo_name', 'WCS Joint Origin name', cfg.get('wcs_jo_name', 'WCS'))
    inputs.addStringValueInput('attach_jo_name', 'Fixture-attach Joint Origin name', cfg.get('attach_jo_name', 'fixtureattach'))

    # --- Read-only preview ---
    inputs.addTextBoxCommandInput('preview', 'Preview', '', 14, True)
    _refresh_preview(inputs)


def command_input_changed(args: adsk.core.InputChangedEventArgs):
    try:
        _refresh_preview(args.inputs)
    except:
        futil.log('Auto-Configure Setup: inputChanged error\n' + traceback.format_exc())


def command_execute(args: adsk.core.CommandEventArgs):
    inputs = args.command.commandInputs
    cfg = _read_cfg_from_inputs(inputs)
    save_config(cfg)

    cam = _get_cam(app.activeDocument)
    if cam is None:
        ui.statusMessage = 'Auto-Configure Setup: no Manufacturing data in this document.'
        adsk.doEvents()
        return
    design = _get_design(app.activeDocument)
    scope_all = _scope_is_all(inputs)
    targets = _target_setups(cam, scope_all)
    if not targets:
        ui.statusMessage = 'Auto-Configure Setup: no setups to configure.'
        adsk.doEvents()
        return

    plans = [autoconfig_setup(s, cfg, design, write=True) for s in targets]
    ui.statusMessage = _build_message(plans)
    adsk.doEvents()


def command_destroy(args: adsk.core.CommandEventArgs):
    global local_handlers
    local_handlers = []
    futil.log(f'{CMD_NAME} Command Destroy Event')


# ---------------------------------------------------------------------------
# Background handlers (auto-on-OK after a new Setup is created)
# ---------------------------------------------------------------------------
# entityTokens of setups that existed when CreateSetupCmd started; the difference
# after it completes is the newly-created setup(s).
_pre_create_tokens = set()


def _snapshot_setup_tokens(cam):
    tokens = set()
    for s in _all_setups(cam):
        try:
            tokens.add(s.entityToken)
        except:
            pass
    return tokens


def on_command_starting(args: adsk.core.ApplicationCommandEventArgs):
    try:
        cmd_id = (args.commandId or '').lower()
        if cmd_id != _CREATE_SETUP_CMD_ID:
            return
        cfg = load_config()
        if not cfg.get('auto_on_ok', True):
            return
        cam = _get_cam(app.activeDocument)
        if cam is None:
            return
        global _pre_create_tokens
        _pre_create_tokens = _snapshot_setup_tokens(cam)
    except:
        futil.log('Auto-Configure Setup: on_command_starting error\n' + traceback.format_exc())


def on_command_terminated(args: adsk.core.ApplicationCommandEventArgs):
    try:
        cmd_id = (args.commandId or '').lower()
        if cmd_id != _CREATE_SETUP_CMD_ID:
            return
        # Only when the user clicked OK and the create succeeded.
        try:
            if args.terminationReason != adsk.core.CommandTerminationReason.CompletedTerminationReason:
                return
        except:
            return
        cfg = load_config()
        if not cfg.get('auto_on_ok', True):
            return
        cam = _get_cam(app.activeDocument)
        if cam is None:
            return
        design = _get_design(app.activeDocument)
        # New setup(s) = tokens not present before the create command started.
        new_setups = []
        for s in _all_setups(cam):
            try:
                if s.entityToken not in _pre_create_tokens:
                    new_setups.append(s)
            except:
                pass
        if not new_setups:
            return
        plans = [autoconfig_setup(s, cfg, design, write=True) for s in new_setups]
        ui.statusMessage = _build_message(plans)
        adsk.doEvents()
    except:
        futil.log('Auto-Configure Setup: on_command_terminated error\n' + traceback.format_exc())
