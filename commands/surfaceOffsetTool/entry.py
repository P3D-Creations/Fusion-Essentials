"""Surface Offset command -- UI + orchestration (Fusion-coupled).

Design-workspace command that pre-compensates model surfaces for coatings /
platings and asymmetric tolerances so a machined-then-coated part lands in
tolerance. See surface_offset_master_spec.md.

Pure math lives in coating_data / tolerance_math / iso_fits. Geometry lives in
classify / measure_verify / modify_engine / backup_copy. This file wires the
dialog to those and never re-derives any offset sign.

SETS UI PATTERN (decision)
--------------------------
Fusion's SelectionCommandInput cannot be reliably embedded per-row inside a
TableCommandInput (only one selection input can be "active" for viewport picks
at a time, and selections placed in table cells are not dependable across the
Fusion versions this add-in targets). We therefore use the spec's sanctioned
fallback: a single "current set" editor (one face SelectionCommandInput + the
assignment inputs) plus an Add/Clear pair that snapshots the current selection
into an in-session saved-sets list, shown read-only. Sets live only for the
dialog session; the assignment defaults (mode, coating, thresholds, overall tol,
entry mode, ...) persist to JSON. Face selections are intentionally not
persisted.

v3 SET ASSIGNMENT (decision)
----------------------------
Tolerance and coating are INDEPENDENT controls, not one "Assignment" choice.
A set carries a tolerance type (None / Asymmetric / Symmetric / ISO fit) AND a
coating ("(none)" or a preset); solve_feature already handled band + coating
together, so every combination is legal except "None + (none)", which does
nothing and is refused at Add time. v2 configs are migrated by
ui_logic.migrate_config (assign_type + also_coating -> tol_type + coating_key).

v4 SET EDITING (decision)
-------------------------
Sets used to be WRITE-ONCE: ``_current_assign`` snapshotted the editor when Add
was pressed and nothing could reach the stored dict afterwards, so a nominal
corrected after adding never took effect (round-3 bug: a default 10 mm nominal
ran against a 128 mm bore and planned a -59 mm offset). Fixed with an explicit
BINDING rather than auto-apply: a "Editing" dropdown selects "(new set)" or a
saved set; selecting a saved set loads its stored values into the editor and
enables "Update selected set", which writes them back. Auto-applying every field
edit to the selected set was rejected -- inputChanged fires per keystroke-commit
and per selection change, so a half-typed nominal would silently become the
stored one, and there would be no way to look at a set without editing it.

The stored assignment is additionally re-validated at plan time by
ui_logic.nominal_mismatch_reason: a banded set whose mean is nowhere near the
face it is applied to is refused before any geometry is touched.

v7 NOMINAL AUTO-FILL, MAGENTA WARN, TERSE WARNINGS (decisions)
--------------------------------------------------------------
1. The Nominal field now FILLS ITSELF from the picked surface (first
   cylinder/cone in the selection, measured diameter, always overwriting).
   That was the user's own root cause for the 10-mm-nominal rounds: they
   expected the field to follow the selection, so a stale default never looked
   like something to correct. A planar-only selection changes nothing.
2. A face that was offset successfully but whose target carried a
   tolerance-feasibility warning is painted MAGENTA, not green -- those
   warnings used to be text-only and were mistaken for the YELLOW faces (which
   mean "adjacent, possibly dragged along"). RED/ORANGE outcomes are unchanged.
3. Warnings are single lines, numbers first, tagged with the set that produced
   them, and identical lines collapse to one row with an "x<n>" count.

v0.8.0 PER-FACE NOMINAL SETS (decision)
---------------------------------------
A set states ONE nominal, which cannot describe "every hole on this plate is
+0.03/-0 and Type II anodized" -- those faces share a tolerance and a coating
but not a size. The set editor therefore carries a "Per-face nominal (use model
geometry)" checkbox: with it on, the Nominal field is hidden, its auto-fill is
suppressed, and EACH face's own measured dimension becomes its nominal, with the
set's band and/or coating applied relative to it -- structurally the same thing
the automatic coating pass does, just with the set's special assignment. An ISO
band is then computed at each face's OWN size (tolerance_math.band_from_iso_at),
a plane uses base 0 in the existing linear frame so the band's mean shift is its
offset, and the nominal-mismatch guard is skipped because nominal == measured by
construction. Frame conventions and the warning math are unchanged.
"""

import adsk.core
import adsk.fusion
import os
import json
import traceback

from ...lib import fusion360utils as futil
from .. import dialog_size
from .. import fusion_icons
from ... import config
from ... import shared_state

from . import coating_data
from . import tolerance_math as tm
from . import classify
from . import measure_verify as mv
from . import modify_engine
from . import backup_copy
from . import sotool_log as slog
from . import ui_logic

app = adsk.core.Application.get()
ui = app.userInterface

# v6 fix 5: VERSION INDICATOR. Fusion caches add-in modules aggressively and a
# "Stop / Start" that silently reloaded nothing has already cost two debugging
# rounds (a fix was "not working" because the OLD module was still resident).
# The version is therefore visible in three independent places -- the dialog
# title, the log's environment banner, and the execute summary -- so a stale
# load is obvious from a screenshot or a log line alone.
# BUMP THIS ON EVERY CHANGE.
VERSION = '0.8.0'

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Surface_Offset'
CMD_NAME = 'Surface Offset'
# The command definition's NAME is what Fusion draws as the dialog title, so the
# version rides along with it (the toolbar button shows it too, deliberately).
CMD_TITLE = '%s v%s' % (CMD_NAME, VERSION)
CMD_Description = ('Offset model surfaces to pre-compensate coatings/platings '
                   'and asymmetric tolerances so the finished part is in spec.')
IS_PROMOTED = True

WORKSPACE_ID = 'FusionSolidEnvironment'
PANEL_ID = config.tools_panel_id
COMMAND_BESIDE_ID = ''

# The toolbar button wears Fusion's own Surface > Offset icon, found in the running install (never
# copied into this repo); the bundled icon is the fallback and the Settings tab icon.
BUNDLED_ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')
ICON_FOLDER = BUNDLED_ICON_FOLDER

CONFIG_FILE = os.path.join(shared_state.get_settings_directory(),
                           'SurfaceOffsetToolSettings.json')

# Enablement checkbox (rendered by the shared Settings dialog via commands/__init__).
DEFAULT_SETTINGS = {
    "permissive_default": {
        "type": "checkbox",
        "label": "Permissive Tangency (YELLOW) by Default",
        "default": False,
    },
}

DEFAULT_CONFIG = {
    "mode": "Semi-automatic",
    "coating_key": "type2_anodize",
    "custom_thickness_mm": 0.025,
    "custom_tol_mm": 0.005,
    "custom_fraction": 0.5,
    # v2: Automatic mode carries its OWN global coating + retained custom values,
    # so the set editor's coating dropdown stays purely per-set.
    "auto_coating_key": "type2_anodize",
    "auto_custom_thickness_mm": 0.025,
    "auto_custom_tol_mm": 0.005,
    "auto_custom_fraction": 0.5,
    "cf_behavior": "Adjust like everything else",
    "ignore_dense_small": True,
    "small_len_mm": 1.5,
    "dense_count": 12,
    # v2: default 0 == "the model is exact nominal; grant no extra warning slack".
    "overall_tol_mm": 0.0,
    "show_preview": False,
    "last_run": {},
    # v3: tolerance TYPE and coating are independent per set (was assign_type +
    # also_coating; ui_logic.migrate_config maps old saved configs across).
    "tol_type": "None",
    "entry_mode": "plus/minus",
    "nominal_mm": 10.0,
    # v0.8.0: "this set has no shared nominal -- use each face's own geometry".
    ui_logic.PERFACE_KEY: False,
    "val_a_mm": 0.05,
    "val_b_mm": 0.02,
    "val_sym_mm": 0.05,
    "iso_code": "25 H7",
    "permissive_tangency": False,
    # Appearance names an undo could not delete because they were still in use;
    # retried on the next undo (v3).
    "pending_appearance_purge": [],
}

_MODES = ["Automatic", "Semi-automatic"]
_TOL_TYPES = list(ui_logic.TOL_TYPES)
_ENTRY_MODES = ["plus/minus", "min/max"]
_CF_BEHAVIORS = ["Ignore", "Keep constant size", "Adjust like everything else"]
_NO_COATING = ui_logic.NO_COATING

# Skip gate for negligible offsets (C9b): raised from the build-gate (1e-9 mm) to
# the VERIFICATION epsilon so an offset that builds but measures as ~0 (a false
# GREEN no-op) is skipped instead. mv.DEFAULT_EPS_CM (1 micron) -> mm.
_SKIP_OFFSET_MM = mv.DEFAULT_EPS_CM * 10.0

local_handlers = []

# In-session saved sets (not persisted). Each: {name, faces[], tokens[], assign{}}.
_session_sets = []

# v4 item 4: the Automatic-mode component pick, held OUTSIDE the
# SelectionCommandInput. Fusion keeps a picked component fully highlighted, which
# hides every face colour the tool paints; dropping the viewport highlight is
# only safe if execute can still find the target, so the occurrence (and its
# entityToken, for re-resolution) are stored here first. ``cleared_for`` makes
# the un-highlight happen once per pick rather than on every event.
# v6 fix 4 adds ``body``/``scope``: the pick may now be a BRepBody selected in
# the viewport, which resolves either to its component (single-body) or to a
# body-scoped run (multi-body). See _resolve_auto_entity.
_auto_component_pick = {"token": "", "entity": None, "cleared_for": "",
                        "body": None, "scope": ""}

# Retained CUSTOM thickness/tol/fraction values per field group ('auto'|'set').
# The three fields are always visible (v2 UX item 3); they mirror the selected
# preset read-only, and switching back to a custom preset restores these.
_custom_retain = {}

# The three coating fields per group: (dropdown, thickness, tol, fraction).
_FIELD_GROUPS = {
    "auto": ('auto_coating_key', 'auto_thickness', 'auto_tol', 'auto_fraction'),
    "set": ('coating_key', 'custom_thickness', 'custom_tol', 'custom_fraction'),
}


# --------------------------------------------------------------------------- #
# Config persistence (separate JSON, ncPathRemap pattern).
# --------------------------------------------------------------------------- #

def load_config():
    cfg = {}
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                cfg = json.load(f)
        except Exception:
            slog.log_exc('load_config read %s' % CONFIG_FILE)
            cfg = {}
    # v3: map a v2 saved config (assign_type + also_coating) onto the new
    # independent tol_type / coating_key pair BEFORE the defaults are filled in,
    # so a migrated value is never overwritten by a default.
    try:
        cfg = ui_logic.migrate_config(cfg)
    except Exception:
        slog.log_exc('load_config migrate')
    for k, v in DEFAULT_CONFIG.items():
        if k not in cfg:
            cfg[k] = v
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_FILE, 'w') as f:
            json.dump(cfg, f, indent=4)
    except Exception:
        slog.log_exc('save_config write %s' % CONFIG_FILE)


shared_state.load_settings_init(CMD_ID, CMD_NAME, DEFAULT_SETTINGS, ICON_FOLDER)


# --------------------------------------------------------------------------- #
# Add-in lifecycle.
# --------------------------------------------------------------------------- #

def start():
    if not os.path.exists(CONFIG_FILE):
        save_config(load_config())
    icon = fusion_icons.native_icon_folder('surface/offset', BUNDLED_ICON_FOLDER)
    cmd_def = ui.commandDefinitions.addButtonDefinition(
        CMD_ID, CMD_TITLE, CMD_Description, icon)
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


# --------------------------------------------------------------------------- #
# Small input helpers.
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# v6 fix 1: VALUE-COMMIT ROBUSTNESS.
#
# THE ROUND-5 KILLER. Log 19:21:32-19:21:43: the dialog was built with the saved
# default nominal 10 mm, the user typed 128 into the field, and clicking "Add
# current set" stored nominal=10.0000. No inputChanged EVER fired for 'nominal':
# Fusion had not committed the typed text into ``.value`` by the time the button
# click was delivered, so the set ran a 10 mm nominal against a 128 mm bore and
# the plan-time guard (correctly) refused the face.
#
# Two independent defences, both applied on EVERY assignment read:
#   a. COMMIT CACHE -- each of these inputs caches its own value on its own
#      inputChanged, so a value that WAS committed once cannot be lost to a
#      later stale read.
#   b. EXPRESSION PARSE -- ``.expression`` is the string the field is showing,
#      maintained by the edit control rather than by the commit machinery, so it
#      carries typed-but-uncommitted text. Parsed through the units manager it
#      beats both other sources (ui_logic.resolve_input_value owns the priority).
#
# Programmatic writes (_set_mm/_set_raw) refresh the cache, or loading a saved
# set into the editor would leave the PREVIOUS set's number cached and winning.
# --------------------------------------------------------------------------- #

# Length ValueCommandInputs (cached and reported in mm).
_LENGTH_VALUE_IDS = ('nominal', 'val_a', 'val_b', 'val_sym',
                     'custom_thickness', 'custom_tol',
                     'auto_thickness', 'auto_tol',
                     'overall_tol', 'small_len')
# Unitless ValueCommandInputs (cached and reported as raw reals).
_UNITLESS_VALUE_IDS = ('custom_fraction', 'auto_fraction')

# {input_id: last value seen on that input's OWN inputChanged}, in the reader's
# own domain (mm for lengths, raw for unitless).
_value_commit_cache = {}

# Units-manager calibration for evaluateExpression. The API is documented to
# return DATABASE units (cm for a length), but rather than bet a 10x error on
# documentation we probe it once with a known expression and derive the factor.
# None until probed; 0.0 means "unusable, do not parse expressions".
_expr_mm_scale = {"scale": None}


def _units_manager():
    try:
        design = adsk.fusion.Design.cast(app.activeProduct)
        if design is not None:
            return design.unitsManager
    except Exception:
        slog.log_exc('_units_manager')
    return None


def _expression_scale_to_mm():
    """Factor converting evaluateExpression's result for a length into mm.

    Probed ONCE per session against '10 mm': a database-units result (1.0 cm)
    gives 10.0, a millimetre result gives 1.0. Anything else disables expression
    parsing entirely -- a wrong scale here would be a silent 10x offset error,
    which is far worse than falling back to the commit cache.
    """
    if _expr_mm_scale["scale"] is not None:
        return _expr_mm_scale["scale"]
    scale = 0.0
    um = _units_manager()
    if um is not None:
        try:
            probe = float(um.evaluateExpression('10 mm', 'mm'))
            if abs(probe - 1.0) < 1e-6:
                scale = 10.0            # database units (cm)
            elif abs(probe - 10.0) < 1e-6:
                scale = 1.0             # already mm
            else:
                slog.log('value: evaluateExpression("10 mm") = %r -- unrecognised '
                         'unit convention, expression reads DISABLED' % probe)
        except Exception:
            slog.log_exc('_expression_scale_to_mm probe')
    _expr_mm_scale["scale"] = scale
    if scale:
        slog.log('value: expression parsing enabled (evaluateExpression scale '
                 'to mm = %g)' % scale)
    return scale


def _parse_mm_expression(text):
    """Parse a length field's visible text to mm, or None when unparseable."""
    scale = _expression_scale_to_mm()
    if not scale:
        return None
    um = _units_manager()
    if um is None:
        return None
    return float(um.evaluateExpression(text, 'mm')) * scale


def _parse_raw_expression(text):
    """Parse a UNITLESS field's visible text (buildup fraction), or None."""
    return float(text)


def _input_expression(it):
    try:
        return it.expression
    except Exception:
        return None


def _cache_value_commit(changed):
    """Cache an assignment input's value on its OWN inputChanged (v6 fix 1a)."""
    try:
        cid = changed.id
    except Exception:
        slog.log_exc('_cache_value_commit id')
        return
    try:
        if cid in _LENGTH_VALUE_IDS:
            _value_commit_cache[cid] = float(changed.value) * 10.0
        elif cid in _UNITLESS_VALUE_IDS:
            _value_commit_cache[cid] = float(changed.value)
        else:
            return
    except Exception:
        slog.log_exc('_cache_value_commit read %s' % cid)
        return
    slog.log('value: committed %s = %.4f' % (cid, _value_commit_cache[cid]))


def _read_value(inputs, input_id, unitless=False, default=0.0, log=False):
    """Resolve one ValueCommandInput: expression > commit cache > .value."""
    it = None
    try:
        it = inputs.itemById(input_id)
    except Exception:
        slog.log_exc('_read_value lookup %s' % input_id)
    if it is None:
        return default
    raw = None
    try:
        raw = float(it.value) * (1.0 if unitless else 10.0)
    except Exception:
        slog.log_exc('_read_value value %s' % input_id)
    expr = _input_expression(it)
    cached = _value_commit_cache.get(input_id)
    chosen, source = ui_logic.resolve_input_value(
        raw, expr, cached,
        parse_fn=(_parse_raw_expression if unitless else _parse_mm_expression))
    if source == ui_logic.VALUE_SRC_NONE:
        chosen = default
    if log:
        slog.log(ui_logic.format_value_read(input_id, raw, expr, cached, chosen,
                                            source,
                                            unit=('' if unitless else 'mm')))
    return chosen


def _mm(inputs, input_id, log=False):
    """Read a length ValueCommandInput as mm (expression > cache > .value)."""
    return _read_value(inputs, input_id, unitless=False, default=0.0, log=log)


def _set_mm(inputs, input_id, mm_val):
    """Write mm into a length ValueCommandInput (internal units are cm)."""
    try:
        it = inputs.itemById(input_id)
        if it is not None:
            it.value = float(mm_val) / 10.0
            # v6 fix 1: a programmatic write is a commit too. Without this the
            # cache would still hold the value the PREVIOUS set put there and
            # would out-rank the one just written.
            _value_commit_cache[input_id] = float(mm_val)
    except Exception:
        slog.log_exc('_set_mm write %s' % input_id)


def _set_raw(inputs, input_id, val):
    try:
        it = inputs.itemById(input_id)
        if it is not None:
            it.value = float(val)
            _value_commit_cache[input_id] = float(val)
    except Exception:
        slog.log_exc('_set_raw write %s' % input_id)


def _set_readonly(inputs, input_id, flag):
    """Make an input read-only (v2 UX item 3).

    ``CommandInput.isReadOnly`` is the right property; if a Fusion build does not
    expose it we fall back to ``isEnabled`` so the field is still not editable
    (greyed rather than read-only, but never silently editable-when-it-shouldn't-be).
    """
    it = inputs.itemById(input_id)
    if it is None:
        return
    try:
        it.isReadOnly = bool(flag)
        return
    except Exception:
        slog.log_exc('_set_readonly isReadOnly %s' % input_id)
    try:
        it.isEnabled = not bool(flag)
    except Exception:
        slog.log_exc('_set_readonly isEnabled fallback %s' % input_id)


def _raw(inputs, input_id, default=0.0, log=False):
    """Read a unitless input. The buildup-fraction ValueCommandInputs go through
    the v6 expression/cache resolution; a spinner or checkbox has no expression
    and is read directly."""
    if input_id in _UNITLESS_VALUE_IDS:
        return _read_value(inputs, input_id, unitless=True, default=default,
                           log=log)
    try:
        return float(inputs.itemById(input_id).value)
    except Exception:
        slog.log_exc('_raw read %s' % input_id)
        return default


def _bool(inputs, input_id, default=False):
    try:
        it = inputs.itemById(input_id)
        return bool(it.value) if it is not None else default
    except Exception:
        slog.log_exc('_bool read %s' % input_id)
        return default


def _set_bool(inputs, input_id, flag):
    """Write a checkbox's state (v0.8.0 -- loading a saved set's per-face flag)."""
    try:
        it = inputs.itemById(input_id)
        if it is not None:
            it.value = bool(flag)
    except Exception:
        slog.log_exc('_set_bool write %s' % input_id)


def _dd_value(inputs, input_id, default=""):
    """Selected item NAME of a dropdown, or ``default``.

    A MISSING input is normal, not an error: ``args.inputs`` inside inputChanged
    is the collection the changed input belongs to (a group's children when the
    user touched something inside a group), so a top-level id legitimately
    resolves to None there. v2 dereferenced that None and raised
    ``AttributeError: 'NoneType' object has no attribute 'selectedItem'`` three
    times per event. The caller-side fix is _command_inputs (which hands us the
    full command inputs); this guard makes the miss silent and harmless either
    way, and still logs a genuine failure to READ a dropdown that does exist.
    """
    dd = None
    try:
        dd = inputs.itemById(input_id)
    except Exception:
        slog.log_exc('_dd_value lookup %s' % input_id)
        return default
    if dd is None:
        return default
    try:
        it = getattr(dd, 'selectedItem', None)
        return it.name if it else default
    except Exception:
        slog.log_exc('_dd_value read %s' % input_id)
        return default


def _command_inputs(args, fallback=None):
    """The FULL command inputs for an event, not just the firing collection.

    ``InputChangedEventArgs.inputs`` is the CommandInputs collection that owns
    the changed input -- for an input nested in a GroupCommandInput that is the
    group's children, where every top-level id (mode, overall_tol, ...) resolves
    to None. Reaching through ``firingEvent.sender`` gets the Command itself and
    therefore the complete, recursive input collection.
    """
    try:
        cmd = args.firingEvent.sender
        if cmd is not None:
            inputs = cmd.commandInputs
            if inputs is not None:
                return inputs
    except Exception:
        slog.log_exc('_command_inputs firingEvent.sender')
    return fallback


def _full_inputs(inputs):
    """Climb from ANY CommandInputs collection to the Command's full one (v5).

    Belt-and-braces companion to _command_inputs: that one needs the event args,
    this one works from a collection alone, so every assignment read can be
    routed through the complete collection no matter how it was reached. A
    GroupCommandInput's ``children`` collection still exposes ``.command``, so
    one hop is always enough. Returns ``inputs`` unchanged if the hop fails.
    """
    if inputs is None:
        return inputs
    try:
        cmd = inputs.command
        if cmd is not None:
            full = cmd.commandInputs
            if full is not None:
                return full
    except Exception:
        slog.log_exc('_full_inputs command hop')
    return inputs


def _add_length(inputs, input_id, name, mm_val):
    return inputs.addValueInput(input_id, name, 'mm',
                                adsk.core.ValueInput.createByString('%g mm' % mm_val))


def _coating_items():
    """Return (names, keys) for the coating dropdown in preset order."""
    names, keys = [], []
    for p in coating_data.list_presets():
        names.append(p["name"])
        keys.append(p["key"])
    return names, keys


def _coating_key_for_name(name):
    for p in coating_data.list_presets():
        if p["name"] == name:
            return p["key"]
    return None


# --------------------------------------------------------------------------- #
# Command dialog.
# --------------------------------------------------------------------------- #

def command_created(args: adsk.core.CommandCreatedEventArgs):
    try:
        slog.log('%s command_created' % CMD_TITLE)
        slog.environment_banner(version=VERSION)
        global _session_sets, _custom_retain
        _session_sets = []
        _auto_component_pick.update(token="", entity=None, cleared_for="",
                                    body=None, scope="")
        # v6 fix 1: a new dialog starts with no committed values. A cache left
        # over from the previous dialog would out-rank a freshly built field.
        _value_commit_cache.clear()
        _expr_mm_scale["scale"] = None
        cfg = load_config()
        _custom_retain = {
            "auto": {
                "thickness_mm": cfg.get("auto_custom_thickness_mm", 0.025),
                "tol_mm": cfg.get("auto_custom_tol_mm", 0.005),
                "fraction": cfg.get("auto_custom_fraction", 0.5),
            },
            "set": {
                "thickness_mm": cfg.get("custom_thickness_mm", 0.025),
                "tol_mm": cfg.get("custom_tol_mm", 0.005),
                "fraction": cfg.get("custom_fraction", 0.5),
            },
        }

        dialog_size.apply(args.command, 480, 760)

        futil.add_handler(args.command.execute, command_execute, local_handlers=local_handlers)
        futil.add_handler(args.command.inputChanged, command_input_changed, local_handlers=local_handlers)
        # v2 item 4: live preview (Gridfinity generator's proven pattern -- an
        # opt-in "show preview" bool plus an executePreview handler).
        futil.add_handler(args.command.executePreview, command_preview,
                          local_handlers=local_handlers)
        futil.add_handler(args.command.destroy, command_destroy, local_handlers=local_handlers)

        inputs = args.command.commandInputs

        # ----- Mode ---------------------------------------------------------- #
        mode_dd = inputs.addDropDownCommandInput(
            'mode', 'Mode', adsk.core.DropDownStyles.TextListDropDownStyle)
        for m in _MODES:
            mode_dd.listItems.add(m, m == cfg.get("mode"), '')

        # ----- Automatic group ---------------------------------------------- #
        auto_grp = inputs.addGroupCommandInput('auto_grp', 'Automatic')
        ac = auto_grp.children
        comp_sel = ac.addSelectionInput(
            'auto_component', 'Component / body',
            'Select the component to auto-adjust, or click a body in the '
            'viewport.')
        comp_sel.addSelectionFilter('Occurrences')
        comp_sel.addSelectionFilter('RootComponents')
        # v6 fix 4: a viewport click selects a BODY, not an occurrence, so the
        # only way to fill this input used to be a browser pick. See
        # _resolve_auto_entity for how a body is resolved.
        comp_sel.addSelectionFilter('SolidBodies')
        comp_sel.setSelectionLimits(0, 1)
        try:
            comp_sel.tooltip = 'What the Automatic pass adjusts'
            comp_sel.tooltipDescription = (
                'Pick a component in the browser, or just click a BODY in the '
                'viewport. A body in a single-body component selects that whole '
                'component; a body in a MULTI-body component scopes the run to '
                'that body alone, so its siblings are left untouched. The '
                'resolution is written to the log either way.')
        except Exception:
            slog.log_exc('command_created auto_component tooltip')
        # Captured-target confirmation. The un-highlight clear (v4) EMPTIES the
        # selection input right after a successful pick, so the box shows
        # "0 selected" and a canvas click looks like it did nothing -- the user
        # kept re-clicking. This read-only line is the durable proof of capture.
        ac.addTextBoxCommandInput('auto_captured', 'Target',
                                  '(nothing captured yet)', 1, True)

        # v2 item 2: Automatic mode carries the GLOBAL coating for the whole
        # recognised model. Faces claimed by an explicit set are excluded from
        # this global pool and use their set assignment instead.
        cnames_auto, _ = _coating_items()
        auto_coat_dd = ac.addDropDownCommandInput(
            'auto_coating_key', 'Global coating',
            adsk.core.DropDownStyles.TextListDropDownStyle)
        auto_key = cfg.get("auto_coating_key")
        for nm in cnames_auto:
            auto_coat_dd.listItems.add(nm, _coating_key_for_name(nm) == auto_key, '')
        _add_length(ac, 'auto_thickness', 'Coating thickness',
                    cfg.get("auto_custom_thickness_mm", 0.025))
        _add_length(ac, 'auto_tol', 'Thickness tol (+/-)',
                    cfg.get("auto_custom_tol_mm", 0.005))
        ac.addValueInput('auto_fraction', 'Buildup fraction (0-1)', '',
                         adsk.core.ValueInput.createByReal(
                             float(cfg.get("auto_custom_fraction", 0.5))))

        cf_dd = ac.addDropDownCommandInput(
            'cf_behavior', 'Chamfers/Fillets',
            adsk.core.DropDownStyles.TextListDropDownStyle)
        for b in _CF_BEHAVIORS:
            cf_dd.listItems.add(b, b == cfg.get("cf_behavior"), '')
        ac.addBoolValueInput('ignore_dense_small',
                             'Skip dense/small faces (ORANGE)', True, '',
                             bool(cfg.get("ignore_dense_small", True)))
        _add_length(ac, 'small_len', 'Min face size', cfg.get("small_len_mm", 1.5))
        ac.addIntegerSpinnerCommandInput('dense_count', 'Dense cluster max',
                                        1, 999, 1, int(cfg.get("dense_count", 12)))

        # ----- Tolerance Sets (BOTH modes -- v2 item 2) ---------------------- #
        # Semi-automatic: these sets are the ONLY thing that gets adjusted.
        # Automatic: they are per-face overrides on top of the global coating.
        sets_grp = inputs.addGroupCommandInput(
            'sets_grp', 'Tolerance Sets (face-specific)')
        sc = sets_grp.children
        # v4: the set SELECTOR binds the editor below to a saved set. "(new set)"
        # means the editor describes a brand-new set (the Add button); picking a
        # saved set loads its stored values into the editor so they can be
        # corrected with "Update selected set". See _load_set_into_editor.
        ss_dd = sc.addDropDownCommandInput(
            'set_select', 'Editing',
            adsk.core.DropDownStyles.TextListDropDownStyle)
        ss_dd.listItems.add(ui_logic.NEW_SET_LABEL, True, '')
        try:
            ss_dd.tooltip = 'Which set the fields below describe'
            ss_dd.tooltipDescription = (
                '"%s": the fields below describe a NEW set -- press "Add current '
                'set" to save it. Selecting a saved set loads that set\'s stored '
                'values into the fields so you can correct them; press "Update '
                'selected set" to write them back. Editing the fields alone does '
                'NOT change a saved set.' % ui_logic.NEW_SET_LABEL)
        except Exception:
            slog.log_exc('command_created set_select tooltip')

        set_sel = sc.addSelectionInput('set_faces', 'Faces for this set',
                                       'Select faces to assign one setting to.')
        set_sel.selectionFilters = ['PlanarFaces', 'CylindricalFaces',
                                     'ConicalFaces']
        set_sel.setSelectionLimits(0, 0)

        # v3: TWO INDEPENDENT controls. A set may carry a tolerance, a coating,
        # or both; only "None + (none)" is rejected (it would do nothing).
        tt_dd = sc.addDropDownCommandInput(
            'tol_type', 'Tolerance type',
            adsk.core.DropDownStyles.TextListDropDownStyle)
        cur_tt = cfg.get("tol_type", ui_logic.TOL_NONE)
        for a in _TOL_TYPES:
            tt_dd.listItems.add(a, a == cur_tt, '')
        try:
            tt_dd.tooltip = 'Tolerance for this set'
            tt_dd.tooltipDescription = (
                'None: no band of its own (the overall part tolerance is '
                'assumed). Asymmetric: separate upper/lower limits. Symmetric: '
                'nominal +/- one value. ISO fit: a fit code such as 25 H7. '
                'The Coating below is INDEPENDENT of this and may be combined '
                'with any of them.')
        except Exception:
            slog.log_exc('command_created tol_type tooltip')

        # Coating sub-inputs -- now with an explicit "(none)" so a set can carry
        # a tolerance and NO coating.
        cnames, _ckeys = _coating_items()
        coat_dd = sc.addDropDownCommandInput(
            'coating_key', 'Coating',
            adsk.core.DropDownStyles.TextListDropDownStyle)
        cur_key = cfg.get("coating_key")
        no_coat = not ui_logic.has_coating(cur_key)
        coat_dd.listItems.add(_NO_COATING, no_coat, '')
        for nm in cnames:
            coat_dd.listItems.add(nm, (not no_coat)
                                  and _coating_key_for_name(nm) == cur_key, '')
        # v2 item 3: no "custom" prefix -- the fields show the selected preset's
        # values read-only; a custom preset makes them editable again (retaining
        # the last custom values). v3: they are hidden while the coating is
        # "(none)", where they would describe nothing.
        _add_length(sc, 'custom_thickness', 'Coating thickness',
                    cfg.get("custom_thickness_mm", 0.025))
        _add_length(sc, 'custom_tol', 'Thickness tol (+/-)',
                    cfg.get("custom_tol_mm", 0.005))
        sc.addValueInput('custom_fraction', 'Buildup fraction (0-1)', '',
                         adsk.core.ValueInput.createByReal(
                             float(cfg.get("custom_fraction", 0.5))))

        # v0.8.0: PER-FACE NOMINAL. Sits directly above the Nominal field it
        # replaces, so the field disappearing when it is ticked reads as cause
        # and effect rather than as something going missing.
        pf_in = sc.addBoolValueInput(
            'nominal_mode_perface', 'Per-face nominal (use model geometry)',
            True, '', bool(cfg.get(ui_logic.PERFACE_KEY, False)))
        try:
            pf_in.tooltip = 'This set has no single shared nominal'
            pf_in.tooltipDescription = (
                'Tick this when the faces in this set share a TOLERANCE and a '
                'COATING but not a SIZE -- for example every hole on a plate '
                'being "+0.03/-0, Type II anodized" at its own drawn diameter. '
                'Each face\'s CURRENT MODEL DIMENSION then IS its nominal, and '
                'the set\'s band and coating are applied relative to it, face by '
                'face. The Nominal field below is hidden because nothing would '
                'read it (and it no longer auto-fills from your selection). An '
                'ISO fit is evaluated at EACH face\'s own measured size, so one '
                'H7 set can cover a 12 mm and a 25 mm hole correctly. A PLANAR '
                'face has no measurable size, so it receives the band\'s mean '
                'shift alone. Every face\'s nominal, band and target is written '
                'to the log.')
        except Exception:
            slog.log_exc('command_created nominal_mode_perface tooltip')

        # Asymmetric-tolerance sub-inputs.
        nom_in = _add_length(sc, 'nominal', 'Nominal',
                             cfg.get("nominal_mm", 10.0))
        # v7 item 1: the field fills itself from the picked surface. Say so ON
        # the field -- the whole 10-mm-nominal saga started with a user who
        # (reasonably) expected exactly this and therefore never looked at the
        # stale default sitting there.
        try:
            nom_in.tooltip = 'Nominal size -- AUTO-FILLS from the selected surface'
            nom_in.tooltipDescription = (
                'The drawn nominal the tolerance band is built around. '
                'Selecting a CYLINDER or CONE face above measures that '
                'surface\'s DIAMETER and writes it here, OVERWRITING whatever '
                'was in the field -- picking a new surface means a new nominal '
                'context, and the fill is recorded in the log. A planar-only '
                'selection leaves the value alone (a plane has no diameter to '
                'offer). Type over it afterwards whenever the drawing nominal '
                'differs from the modelled size.')
        except Exception:
            slog.log_exc('command_created nominal tooltip')
        em_dd = sc.addDropDownCommandInput(
            'entry_mode', 'Entry mode',
            adsk.core.DropDownStyles.TextListDropDownStyle)
        for e in _ENTRY_MODES:
            em_dd.listItems.add(e, e == cfg.get("entry_mode"), '')
        va = _add_length(sc, 'val_a', 'Upper / Max', cfg.get("val_a_mm", 0.05))
        vb = _add_length(sc, 'val_b', 'Lower / Min', cfg.get("val_b_mm", 0.02))
        # A4: document the plus/minus lower-sign convention and the escape hatch.
        try:
            va.tooltip = 'Upper limit'
            va.tooltipDescription = ('plus/minus: +offset from nominal. '
                                     'min/max: the MAXIMUM absolute dimension.')
            vb.tooltip = 'Lower limit'
            vb.tooltipDescription = (
                'plus/minus: a POSITIVE value is subtracted (drawing "-y"); '
                'enter a NEGATIVE value to pass it through signed. For a band '
                'entirely ABOVE nominal (both limits positive, e.g. an r6 shaft) '
                'use min/max mode instead. min/max: the MINIMUM absolute dimension.')
        except Exception:
            slog.log_exc('command_created tooltips')

        # Symmetric sub-input (v3): nominal +/- one value -> band [N-v, N+v].
        vs = _add_length(sc, 'val_sym', 'Tolerance (+/-)',
                         cfg.get("val_sym_mm", 0.05))
        try:
            vs.tooltip = 'Symmetric tolerance'
            vs.tooltipDescription = (
                'A single +/- value v about the nominal: the band is '
                '[N-v, N+v]. Combined with a coating the tool warns when the '
                'predicted coated spread cannot fit inside 2v.')
        except Exception:
            slog.log_exc('command_created val_sym tooltip')

        # ISO sub-input.
        sc.addStringValueInput('iso_code', 'ISO fit (e.g. 25 H7)',
                               cfg.get("iso_code", "25 H7"))

        sc.addBoolValueInput('add_set', 'Add current set', False, '', False)
        upd_in = sc.addBoolValueInput('update_set', 'Update selected set',
                                      False, '', False)
        try:
            upd_in.tooltip = 'Write the fields above back to the selected set'
            upd_in.tooltipDescription = (
                'Replaces the set named in "Editing" -- its tolerance, nominal, '
                'limits and coating become what the fields currently show. '
                'Faces are replaced too, but ONLY if you have faces selected '
                'above; an empty selection means "just fix the numbers". '
                'Adding a set leaves that set selected in "Editing", so a wrong '
                'number can be retyped and updated straight away. With "%s" '
                'selected there is nothing to update and the button says so.'
                % ui_logic.NEW_SET_LABEL)
        except Exception:
            slog.log_exc('command_created update_set tooltip')
        sc.addBoolValueInput('clear_sets', 'Clear all sets', False, '', False)
        sc.addTextBoxCommandInput('sets_list', 'Saved sets', 'No sets yet.', 5, True)

        # ----- Overall + readout -------------------------------------------- #
        _add_length(inputs, 'overall_tol', 'Overall part tolerance (+/-)',
                    cfg.get("overall_tol_mm", 0.20))
        perm_in = inputs.addBoolValueInput(
            'permissive_tangency', 'Permissive tangency (YELLOW)', True, '',
            bool(cfg.get("permissive_tangency", False)))
        # v4: describe what the flag ACTUALLY changes. classify.are_faces_tangent
        # samples 11 points along each shared edge and compares both faces'
        # normals there; the flag is the angular tolerance of that comparison
        # (1e-6 rad strict, 1e-2 rad -- about 0.6 degrees -- permissive).
        try:
            perm_in.tooltip = 'Permissive tangency (YELLOW review flags)'
            perm_in.tooltipDescription = (
                'Controls how readily a neighbour of an adjusted face is flagged '
                'YELLOW for review. After a run, every face tangent to an '
                'adjusted face but not itself targeted is coloured YELLOW '
                'because an offset can drag it along. Tangency is tested by '
                'sampling 11 points along the shared edge and comparing both '
                'faces\' normals there. OFF (strict): the normals must be '
                'parallel to within 1e-6 radians at every sample, so only truly '
                'tangent neighbours are flagged. ON (permissive): the tolerance '
                'widens to 1e-2 radians (about 0.6 degrees), so near-tangent '
                'blends and slightly drafted walls are flagged too -- fewer '
                'missed drag-along edits, at the cost of more faces to review. '
                'It never changes which faces are OFFSET, only which are marked '
                'for inspection.')
        except Exception:
            slog.log_exc('command_created permissive tooltip')
        inputs.addTextBoxCommandInput('readout', 'Delta readout', '', 6, True)

        # ----- Preview + undo (v2 items 4/5) -------------------------------- #
        run_grp = inputs.addGroupCommandInput('run_grp', 'Preview / Undo')
        rc = run_grp.children
        rc.addBoolValueInput('show_preview', 'Show live preview (slow)', True,
                             '', bool(cfg.get("show_preview", False)))
        undo_in = rc.addBoolValueInput('undo_last', 'Undo last run (on OK)',
                                       True, '', False)
        try:
            undo_in.tooltip = 'Undo the tool\'s last run'
            undo_in.tooltipDescription = (
                'Tick this and press OK: the last run\'s timeline group and its '
                'features are deleted, the faces this tool coloured are reset, '
                'and the tagged backup copy is removed. Document edits are only '
                'legal inside the command\'s execute event, so the undo runs on '
                'OK rather than on the click itself.')
        except Exception:
            slog.log_exc('command_created undo tooltip')
        last_run = cfg.get("last_run") or {}
        rc.addTextBoxCommandInput(
            'last_run_box', 'Last run',
            (last_run.get("group_name") or 'No recorded run to undo.'), 2, True)

        _sync_all_coating_fields(inputs)
        _apply_visibility(inputs)
        _refresh_readout(inputs)
        slog.log('command_created: dialog built (mode=%s, overall_tol=%.4f mm)'
                 % (cfg.get("mode"), cfg.get("overall_tol_mm", 0.0)))
    except Exception:
        slog.log_exc('command_created')


def _apply_visibility(inputs):
    """Show/hide groups + set sub-inputs based on mode, tolerance type, coating.

    v2 item 2: the Tolerance Sets group is visible in BOTH modes. In Automatic it
    supplies face-specific overrides that replace the global coating on exactly
    those faces; in Semi-automatic it is the only thing that runs.

    v3: the tolerance type governs ONLY the tolerance-entry fields and the
    coating dropdown governs ONLY the thickness fields -- the two controls are
    orthogonal, so no combination hides the other's inputs. The coating dropdown
    itself is always visible.
    """
    try:
        mode = _dd_value(inputs, 'mode', 'Semi-automatic')
        is_auto = (mode == 'Automatic')
        ag = inputs.itemById('auto_grp')
        sg = inputs.itemById('sets_grp')
        if ag:
            ag.isVisible = is_auto
        if sg:
            sg.isVisible = True

        tol_type = _dd_value(inputs, 'tol_type', ui_logic.TOL_NONE)
        is_asym = tol_type == ui_logic.TOL_ASYM
        is_sym = tol_type == ui_logic.TOL_SYM
        is_iso = tol_type == ui_logic.TOL_ISO
        coated = ui_logic.has_coating(
            _dd_value(inputs, 'coating_key', _NO_COATING))

        def vis(input_id, flag):
            it = inputs.itemById(input_id)
            if it:
                it.isVisible = flag

        # Coating side: the three thickness fields only mean something once a
        # coating is actually selected.
        vis('custom_thickness', coated)
        vis('custom_tol', coated)
        vis('custom_fraction', coated)
        # Tolerance side.
        # v0.8.0: per-face mode HIDES the nominal rather than greying it -- the
        # run does not read it, so leaving a stale number on screen next to a
        # band that ignores it is exactly the confusion the whole nominal saga
        # was about. The checkbox itself only appears where a nominal would.
        banded = is_asym or is_sym or is_iso
        perface = _bool(inputs, 'nominal_mode_perface', False)
        vis('nominal_mode_perface', banded)
        vis('nominal', banded and not perface)
        # min/max is ABSOLUTE and cannot describe a per-face set, so the control
        # is not offered there (ui_logic.perface_entry_mode is the enforcement).
        vis('entry_mode', is_asym and not perface)
        vis('val_a', is_asym)
        vis('val_b', is_asym)
        vis('val_sym', is_sym)
        vis('iso_code', is_iso)

        # v5 fix 2 -- THE ROUND-4 BUG. v4 DISABLED this button whenever the
        # selector sat on "(new set)", which is exactly where _add_current_set
        # leaves it. So the natural repair flow -- add a set, see the row still
        # says N=10, retype the Nominal, press "Update selected set" -- hit a
        # greyed button: no event, no log line, no status message, and the set
        # kept its default nominal (round-4 log: three add_set lines, zero
        # update_set lines, N=10.000 against a 128 mm bore).
        #
        # The button is now ALWAYS clickable. _update_selected_set refuses the
        # "(new set)" case itself, with a log line AND a status message, so the
        # click is never silent again.
        upd = inputs.itemById('update_set')
        if upd:
            upd.isEnabled = True
    except Exception:
        slog.log_exc('_apply_visibility')


def _sync_coating_fields(inputs, group):
    """Mirror the selected preset into its thickness/tol/fraction fields (v2 #3).

    Standard preset -> fields show the preset's numbers and are READ-ONLY.
    Custom preset   -> fields become editable again, restored from the retained
                       custom values for that group.
    """
    ids = _FIELD_GROUPS.get(group)
    if not ids:
        return
    dd_id, th_id, tol_id, frac_id = ids
    if inputs.itemById(dd_id) is None:
        return
    name = _dd_value(inputs, dd_id, '')
    if not ui_logic.has_coating(name):
        # v3 "(none)": the thickness fields are hidden and mean nothing. Leave
        # the retained values on screen rather than stamping them over.
        return
    key = _coating_key_for_name(name)
    retained = _custom_retain.get(group, {})
    vals = ui_logic.preset_field_values(
        key, retained.get("thickness_mm"), retained.get("tol_mm"),
        retained.get("fraction"))
    _set_mm(inputs, th_id, vals["thickness_mm"])
    _set_mm(inputs, tol_id, vals["tol_mm"])
    _set_raw(inputs, frac_id, vals["fraction"])
    editable = vals["editable"]
    _set_readonly(inputs, th_id, not editable)
    _set_readonly(inputs, tol_id, not editable)
    _set_readonly(inputs, frac_id, not editable)
    slog.log('fields[%s]: preset=%s t=%.4f mm tol=%.4f mm f=%.3f editable=%s'
             % (group, key, vals["thickness_mm"], vals["tol_mm"],
                vals["fraction"], editable))


def _sync_all_coating_fields(inputs):
    for group in _FIELD_GROUPS:
        _sync_coating_fields(inputs, group)


def _remember_custom(inputs, group):
    """Capture user-typed custom values so a preset round-trip does not lose them."""
    ids = _FIELD_GROUPS.get(group)
    if not ids:
        return
    dd_id, th_id, tol_id, frac_id = ids
    key = _coating_key_for_name(_dd_value(inputs, dd_id, ''))
    if not ui_logic.preset_field_values(key)["editable"]:
        return          # read-only mirror of a standard preset -- not user data
    _custom_retain.setdefault(group, {})
    _custom_retain[group]["thickness_mm"] = _mm(inputs, th_id)
    _custom_retain[group]["tol_mm"] = _mm(inputs, tol_id)
    _custom_retain[group]["fraction"] = _raw(inputs, frac_id, 0.5)


def _current_assign(inputs, log_reads=False):
    """Snapshot the set-editor sub-inputs into a plain dict (v3 shape).

    ``tol_type`` and ``coating_key`` are INDEPENDENT; ``coating_key`` is None
    when the coating dropdown is on "(none)".

    v5 fix 2: the read is forced onto the COMMAND's full input collection. A
    group's children collection resolves the set-editor ids too, so this is not
    the round-4 bug -- but it removes the whole class of "which collection am I
    holding" doubt from the one function that decides what a set stores.

    v6 fix 1: ``log_reads`` writes the value/expression/cache breakdown of every
    field to the log. Add and Update pass it; the readout refresh (which runs on
    every keystroke commit) does not, or the log would be unreadable.
    """
    inputs = _full_inputs(inputs)
    return {
        "tol_type": _dd_value(inputs, 'tol_type', ui_logic.TOL_NONE),
        "coating_key": _coating_key_for_name(_dd_value(inputs, 'coating_key', '')),
        "custom_thickness_mm": _mm(inputs, 'custom_thickness', log=log_reads),
        "custom_tol_mm": _mm(inputs, 'custom_tol', log=log_reads),
        "custom_fraction": _raw(inputs, 'custom_fraction', 0.5, log=log_reads),
        "nominal_mm": _mm(inputs, 'nominal', log=log_reads),
        # v0.8.0: a checkbox has no expression/commit hazard, so it is read
        # straight. Stored per SET so two sets can differ.
        ui_logic.PERFACE_KEY: _bool(inputs, 'nominal_mode_perface', False),
        # v0.8.0: a per-face set is normalised to plus/minus AT STORE TIME --
        # absolute min/max limits cannot describe faces of different sizes (see
        # ui_logic.perface_entry_mode), so a stored set never carries the
        # dangerous pair and the Add/Update log shows what will actually run.
        "entry_mode": ui_logic.perface_entry_mode(
            _bool(inputs, 'nominal_mode_perface', False),
            _dd_value(inputs, 'entry_mode', 'plus/minus'))[0],
        "val_a_mm": _mm(inputs, 'val_a', log=log_reads),
        "val_b_mm": _mm(inputs, 'val_b', log=log_reads),
        "val_sym_mm": _mm(inputs, 'val_sym', log=log_reads),
        "iso_code": inputs.itemById('iso_code').value if inputs.itemById('iso_code') else "",
    }


def command_input_changed(args: adsk.core.InputChangedEventArgs):
    try:
        # args.inputs is only the collection the changed input lives in (a
        # group's children for anything inside a group), where every top-level
        # id resolves to None. Use the Command's full input collection.
        inputs = _command_inputs(args, args.inputs)
        changed = args.input
        cid = changed.id
        # v6 fix 1a: cache EVERY assignment value on its own commit event, before
        # anything else can read a stale one.
        _cache_value_commit(changed)
        if cid in ('mode', 'tol_type', 'coating_key', 'set_select',
                   'nominal_mode_perface'):
            # v0.8.0: the per-face checkbox shows/hides the Nominal field.
            _apply_visibility(inputs)
        if cid == 'coating_key':
            _sync_coating_fields(inputs, 'set')
        elif cid == 'auto_coating_key':
            _sync_coating_fields(inputs, 'auto')
        elif cid in ('custom_thickness', 'custom_tol', 'custom_fraction'):
            _remember_custom(inputs, 'set')
        elif cid in ('auto_thickness', 'auto_tol', 'auto_fraction'):
            _remember_custom(inputs, 'auto')
        elif cid == 'set_select':
            # v4: bind the editor to the chosen saved set (or leave the fields
            # alone for "(new set)"), then re-apply the coating field state.
            idx = _selected_set_index(inputs)
            if idx is not None:
                _load_set_into_editor(inputs, idx)
                _apply_visibility(inputs)
                _sync_coating_fields(inputs, 'set')
            # Box only: rebuilding the selector from its own event is unsafe.
            _refresh_sets_box(inputs, idx)
        elif cid == 'update_set':
            _update_selected_set(inputs)
        elif cid == 'add_set':
            _add_current_set(inputs)
        elif cid == 'clear_sets':
            _session_sets.clear()
            _update_sets_list(inputs)
        elif cid == 'set_faces':
            # v7 item 1: a new face selection re-establishes the nominal context.
            _autofill_nominal_from_selection(inputs)
        elif cid == 'auto_component':
            _capture_auto_component(inputs)
        elif cid == 'undo_last':
            # Document edits are only legal inside execute, so the click merely
            # ARMS the undo; command_execute performs it (see _do_undo_last).
            slog.log('undo_last armed=%s' % _bool(inputs, 'undo_last'))
        _refresh_readout(inputs)
    except Exception:
        slog.log_exc('command_input_changed')


def _capture_selected_faces(inputs):
    """(faces, tokens) currently held by the set-editor's face selection input."""
    sel = _full_inputs(inputs).itemById('set_faces')
    faces, tokens = [], []
    if sel:
        for i in range(sel.selectionCount):
            try:
                ent = sel.selection(i).entity
                faces.append(ent)
                tokens.append(ent.entityToken)
            except Exception:
                slog.log_exc('_capture_selected_faces selection %d' % i)
                continue
    return (faces, tokens)


def _selection_face_dims(inputs):
    """[(kind, diameter_mm_or_None), ...] for the set editor's face selection.

    v7 item 1. Only the MEASUREMENT happens here; ui_logic.nominal_autofill_value
    owns the decision. measure_face reports a cylinder/cone radius in cm, so the
    diameter in mm is ``radius * 2 * 10`` -- the same conversion
    build_target_for_face uses for the face's current dimension, deliberately, so
    the auto-filled nominal and the plan-time measurement can never disagree.
    """
    faces, _tokens = _capture_selected_faces(inputs)
    dims = []
    for face in faces:
        kind, dim = "other", None
        try:
            meas = mv.measure_face(face)
            kind = meas.get("kind", "other")
            if kind in ui_logic.AUTOFILL_KINDS and meas.get("radius") is not None:
                dim = float(meas["radius"]) * 2.0 * 10.0
        except Exception:
            slog.log_exc('_selection_face_dims measure')
        dims.append((kind, dim))
    return dims


def _autofill_nominal_from_selection(inputs):
    """Fill 'Nominal' from the first measurable selected surface (v7 item 1).

    ALWAYS overwrites when the selection offers a diameter: a different surface
    is a different nominal context, and silently keeping the previous number is
    the exact failure this removes. _set_mm also refreshes the commit cache, so
    the written value out-ranks whatever the field's stale ``.value`` holds.
    """
    inputs = _full_inputs(inputs)
    if inputs.itemById('nominal') is None:
        return
    # v0.8.0: suppressed in per-face mode (the field is hidden and unread).
    perface = _bool(inputs, 'nominal_mode_perface', False)
    value, kind = ui_logic.nominal_autofill_value(_selection_face_dims(inputs),
                                                  perface=perface)
    if value is None:
        return
    _set_mm(inputs, 'nominal', value)
    slog.log(ui_logic.format_nominal_autofill(value, kind))


def _add_current_set(inputs):
    inputs = _full_inputs(inputs)
    sel = inputs.itemById('set_faces')
    faces, tokens = _capture_selected_faces(inputs)
    if not faces:
        slog.log('add_set: nothing selected, ignored')
        return
    assign = _current_assign(inputs, log_reads=True)
    if ui_logic.assignment_is_empty(assign.get("tol_type"),
                                    assign.get("coating_key")):
        # v3: the one invalid combination. Refuse it at entry rather than saving
        # a set that silently contributes nothing at run time.
        slog.log('add_set: REJECTED - tolerance None and coating (none)')
        try:
            ui.statusMessage = ('Surface Offset: pick a tolerance type or a '
                                'coating (or both) before adding a set.')
            adsk.doEvents()
        except Exception:
            slog.log_exc('_add_current_set empty status')
        return
    _session_sets.append({
        "name": "Set %d" % (len(_session_sets) + 1),
        "faces": faces,
        "tokens": tokens,
        "assign": assign,
    })
    # Clear the live selection so the next set starts fresh (clearSelection is the
    # only supported way to reset a SelectionCommandInput -- cleanChamfer idiom).
    try:
        sel.clearSelection()
    except Exception:
        slog.log_exc('_add_current_set clearSelection')
    slog.log('add_set: %s with %d face(s) -- %s'
             % (_session_sets[-1]["name"], len(faces),
                _assign_summary(_session_sets[-1]["assign"])))
    slog.log('add_set: STORED %s -- %s'
             % (_session_sets[-1]["name"],
                _assign_detail(_session_sets[-1]["assign"])))
    # v5 fix 2: bind the editor to the set just added instead of snapping back
    # to "(new set)". The fields already show that set's values, so nothing on
    # screen changes -- but "Update selected set" now targets it, which is what
    # a user who spots a wrong number immediately reaches for.
    _update_sets_list(inputs, keep_index=len(_session_sets) - 1)
    try:
        ui.statusMessage = ('Surface Offset: %s added (%s). It is now the set '
                            'that "Update selected set" edits.'
                            % (_session_sets[-1]["name"],
                               _assign_summary(_session_sets[-1]["assign"])))
        adsk.doEvents()
    except Exception:
        slog.log_exc('_add_current_set status message')


def _capture_auto_component(inputs):
    """Store the Automatic component pick, then drop its viewport highlight (v4).

    Fusion leaves the whole picked component highlighted for as long as it sits
    in the SelectionCommandInput, which washes out the GREEN/RED/ORANGE face
    colours the preview paints. We therefore capture the occurrence AND its
    entityToken first (``_resolve_component`` falls back to them), then clear the
    active selection so the model is visible again.

    SAFETY: this runs only when the CHANGED input was 'auto_component' -- i.e.
    the user just picked into it, so the active selection is that component and
    not the set editor's faces -- only in Automatic mode, and only once per pick.
    The set-face count is logged either side so a regression would be visible in
    the log rather than silent.
    """
    sel = inputs.itemById('auto_component')
    if sel is None:
        return
    try:
        count = sel.selectionCount
    except Exception:
        slog.log_exc('_capture_auto_component selectionCount')
        return
    if count < 1:
        # v0.7.1: our own activeSelections.clear() ALSO empties this input and
        # re-fires inputChanged with count 0 -- that must NOT forget the pick we
        # stored microseconds ago (it made viewport body picks need 2 clicks:
        # click 1 was captured then immediately wiped by its own clear echo).
        if _auto_component_pick.pop("_self_clear", None):
            slog.log('auto_component: ignored self-inflicted empty (clear echo)')
            return
        # A genuinely user-emptied input: forget the pick so a stale occurrence
        # is never silently reused.
        _auto_component_pick.update(token="", entity=None, cleared_for="",
                                    body=None, scope="")
        return
    if _dd_value(inputs, 'mode', 'Semi-automatic') != 'Automatic':
        return
    try:
        ent = sel.selection(0).entity
    except Exception:
        slog.log_exc('_capture_auto_component selection(0)')
        return
    token = ""
    try:
        token = ent.entityToken or ""
    except Exception:
        slog.log_exc('_capture_auto_component entityToken')
    _auto_component_pick["entity"] = ent
    _auto_component_pick["token"] = token
    key = token or repr(ent)
    if _auto_component_pick.get("cleared_for") == key:
        return                      # already un-highlighted for this pick
    # v6 fix 4: resolve (and LOG) a body pick as soon as it happens, so the user
    # sees which scope they just chose rather than finding out at run time. Kept
    # below the once-per-pick gate so a repeated event does not re-log it.
    _resolve_auto_entity(ent, tag='auto_component')
    face_sel = inputs.itemById('set_faces')
    before = 0
    try:
        before = face_sel.selectionCount if face_sel else 0
    except Exception:
        slog.log_exc('_capture_auto_component set_faces count')
    try:
        # v0.7.1: flag the clear so the count-0 inputChanged echo it triggers is
        # recognized as ours and does not wipe the freshly stored pick.
        _auto_component_pick["_self_clear"] = True
        ui.activeSelections.clear()
        _auto_component_pick["cleared_for"] = key
    except Exception:
        _auto_component_pick.pop("_self_clear", None)
        slog.log_exc('_capture_auto_component activeSelections.clear')
        return
    after = before
    try:
        after = face_sel.selectionCount if face_sel else 0
    except Exception:
        slog.log_exc('_capture_auto_component set_faces recount')
    ent_type = '?'
    try:
        ent_type = ent.objectType.split('::')[-1]
    except Exception:
        pass
    slog.log('auto_component: captured %s token=%s, viewport highlight cleared '
             '(set_faces %d -> %d)' % (ent_type, 'yes' if token else 'no',
                                       before, after))
    # Durable UI confirmation (the cleared input reads "0 selected" -- without
    # this line a successful canvas pick is indistinguishable from a dead click).
    try:
        name = ''
        try:
            name = ent.name
        except Exception:
            pass
        scope = _auto_component_pick.get('scope', '') or 'component'
        box = inputs.itemById('auto_captured')
        if box is not None:
            box.text = 'CAPTURED: %s (%s, %s)' % (name or '<unnamed>',
                                                  ent_type, scope)
    except Exception:
        slog.log_exc('_capture_auto_component captured-box')


def _coating_name(key):
    if not key:
        return ""
    try:
        preset = coating_data.get_preset(key)
        return preset["name"] if preset else str(key)
    except Exception:
        slog.log_exc('_coating_name lookup %r' % (key,))
        return str(key)


def _assign_summary(assign):
    """One-line description of a v3 assignment (tolerance and/or coating).

    v0.8.0: a per-face set shows "per-face" where the shared nominal would be,
    on the saved-set rows and in every Add/Update log line -- the row must never
    display a number the run will not use.
    """
    parts = []
    tol = assign.get("tol_type", ui_logic.TOL_NONE)
    nlabel = ui_logic.nominal_label(ui_logic.perface_enabled(assign),
                                    assign.get("nominal_mm", 0.0))
    if tol == ui_logic.TOL_ASYM:
        parts.append("asym %s %s %.3f/%.3f"
                     % (nlabel, assign.get("entry_mode", "plus/minus"),
                        assign.get("val_a_mm", 0.0), assign.get("val_b_mm", 0.0)))
    elif tol == ui_logic.TOL_SYM:
        parts.append("sym %s +/-%.3f" % (nlabel,
                                         assign.get("val_sym_mm", 0.0)))
    elif tol == ui_logic.TOL_ISO:
        parts.append("ISO %s @ %s" % (assign.get("iso_code", ""), nlabel))
    key = assign.get("coating_key")
    if ui_logic.has_coating(key):
        parts.append("coating: %s" % _coating_name(key))
    if not parts:
        return "nothing (no tolerance, no coating)"
    return " + ".join(parts)


def _warning_tag(assign):
    """Compact context tag prefixed onto this set's warnings (v7 item 3).

    Turns "which of my sets produced this?" into part of the warning's first
    few characters -- e.g. ``WARN 128+0.03/-0+Type II Anodize: coating spread
    ...`` -- so identical lines from DIFFERENT sets stay distinguishable while
    identical lines from the same set collapse to one row with a count.
    """
    a = assign or {}
    key = a.get("coating_key")
    return ui_logic.warning_tag(
        a.get("tol_type", ui_logic.TOL_NONE), a.get("nominal_mm"),
        a.get("iso_code", ""), a.get("val_a_mm"), a.get("val_b_mm"),
        a.get("val_sym_mm"),
        _coating_name(key) if ui_logic.has_coating(key) else "",
        perface=ui_logic.perface_enabled(a))


def _set_row_text(s, index, selected_index=None):
    """One saved-set row: name, stored assignment, face count (v4 item 1b).

    Every number the set will actually RUN with is on the row, so a stale
    nominal (the round-3 bug) is visible without opening anything.
    """
    marker = '>' if (selected_index is not None and index == selected_index) else ' '
    return ("%s %s: %s | %d face(s)"
            % (marker, s.get("name", "set"), _assign_summary(s.get("assign") or {}),
               len(s.get("faces") or [])))


def _set_labels():
    """Dropdown labels for the set selector: the sentinel plus one per set."""
    return [ui_logic.NEW_SET_LABEL] + [s.get("name", "set") for s in _session_sets]


def _selected_set_index(inputs):
    """Index into ``_session_sets`` of the set bound to the editor, or None."""
    label = _dd_value(inputs, 'set_select', ui_logic.NEW_SET_LABEL)
    return ui_logic.set_index_for_label(_set_labels(), label)


def _select_dd_item(inputs, input_id, name):
    """Select a dropdown entry by NAME (the supported listItems idiom)."""
    dd = inputs.itemById(input_id)
    if dd is None:
        return False
    try:
        for i in range(dd.listItems.count):
            item = dd.listItems.item(i)
            if item.name == name:
                item.isSelected = True
                return True
    except Exception:
        slog.log_exc('_select_dd_item %s=%r' % (input_id, name))
    return False


def _rebuild_set_selector(inputs, keep_index=None):
    """Rebuild the set-selector dropdown from ``_session_sets``.

    ``keep_index`` re-selects that saved set afterwards; None selects the
    "(new set)" sentinel (the state after Add / Clear).
    """
    dd = inputs.itemById('set_select')
    if dd is None:
        return
    labels = _set_labels()
    want = (labels[keep_index + 1]
            if (keep_index is not None and 0 <= keep_index < len(_session_sets))
            else ui_logic.NEW_SET_LABEL)
    try:
        dd.listItems.clear()
        for nm in labels:
            dd.listItems.add(nm, nm == want, '')
    except Exception:
        slog.log_exc('_rebuild_set_selector')


def _load_set_into_editor(inputs, index):
    """Load saved set ``index``'s stored assignment into the editor fields.

    THE round-3 FIX (item 1a). Sets used to be write-once: ``_current_assign``
    snapshotted the editor at Add time and nothing could ever reach the stored
    dict again, so a nominal corrected afterwards was silently ignored and the
    set ran with the DEFAULT 10 mm nominal against a 128 mm bore.

    Faces are deliberately NOT pushed back into the ``set_faces`` selection
    input: re-selecting stale proxies is unreliable, and a partially-restored
    selection would then be written back by Update as a face LOSS. Update
    therefore only touches faces when the user has made a fresh selection.
    """
    if index is None or index < 0 or index >= len(_session_sets):
        return
    inputs = _full_inputs(inputs)
    a = _session_sets[index].get("assign") or {}
    # v5 fix 2 (second half of the round-4 trap): this OVERWRITES whatever the
    # user has just typed. Before v5 the only way to enable "Update selected
    # set" was to come through here, so "type 128, select the set, press
    # Update" silently stored the old value back. The button is always enabled
    # now, but if a user still arrives this way the discarded editor state is at
    # least on the record.
    try:
        before = _current_assign(inputs)
        if _f(before.get("nominal_mm")) != _f(a.get("nominal_mm")):
            slog.log('set_select: editor nominal %.4f mm DISCARDED, loading '
                     '%s stored %.4f mm'
                     % (_f(before.get("nominal_mm")),
                        _session_sets[index].get("name", "set"),
                        _f(a.get("nominal_mm"))))
    except Exception:
        slog.log_exc('_load_set_into_editor pre-read')
    _select_dd_item(inputs, 'tol_type', a.get("tol_type", ui_logic.TOL_NONE))
    key = a.get("coating_key")
    _select_dd_item(inputs, 'coating_key',
                    _coating_name(key) if ui_logic.has_coating(key)
                    else _NO_COATING)
    _set_mm(inputs, 'custom_thickness', a.get("custom_thickness_mm", 0.025))
    _set_mm(inputs, 'custom_tol', a.get("custom_tol_mm", 0.005))
    _set_raw(inputs, 'custom_fraction', a.get("custom_fraction", 0.5))
    # The caller re-syncs the coating fields right after this, which restores a
    # CUSTOM preset's numbers from _custom_retain -- so the set's own custom
    # values have to become the retained ones, or loading a set would silently
    # swap in whatever the previous custom entry was.
    try:
        if ui_logic.preset_field_values(key)["editable"]:
            _custom_retain.setdefault("set", {})
            _custom_retain["set"]["thickness_mm"] = a.get("custom_thickness_mm", 0.025)
            _custom_retain["set"]["tol_mm"] = a.get("custom_tol_mm", 0.005)
            _custom_retain["set"]["fraction"] = a.get("custom_fraction", 0.5)
    except Exception:
        slog.log_exc('_load_set_into_editor retain custom')
    _set_mm(inputs, 'nominal', a.get("nominal_mm", 0.0))
    # v0.8.0: a set written before per-face mode has no key -> False, which is
    # exactly the old behaviour (perface_enabled owns that migration).
    _set_bool(inputs, 'nominal_mode_perface', ui_logic.perface_enabled(a))
    _select_dd_item(inputs, 'entry_mode', a.get("entry_mode", 'plus/minus'))
    _set_mm(inputs, 'val_a', a.get("val_a_mm", 0.0))
    _set_mm(inputs, 'val_b', a.get("val_b_mm", 0.0))
    _set_mm(inputs, 'val_sym', a.get("val_sym_mm", 0.0))
    try:
        it = inputs.itemById('iso_code')
        if it is not None:
            it.value = a.get("iso_code", "") or ""
    except Exception:
        slog.log_exc('_load_set_into_editor iso_code')
    slog.log('set_select: editing %s -- %s'
             % (_session_sets[index].get("name", "set"), _assign_summary(a)))


def _update_selected_set(inputs):
    """Write the editor fields back onto the selected saved set (v4 item 1a).

    v5 fix 2: the button is always clickable now, so this function owns the
    "nothing selected" case -- and it must SAY so, in the log and on the status
    bar. A silent no-op here is what let a set run with its default nominal.
    """
    inputs = _full_inputs(inputs)
    index = _selected_set_index(inputs)
    if index is None:
        slog.log('update_set: REFUSED - the "Editing" selector is on %r, so '
                 'there is no saved set to write to (editor showed %s)'
                 % (ui_logic.NEW_SET_LABEL, _assign_detail(_current_assign(inputs))))
        try:
            ui.statusMessage = ('Surface Offset: nothing updated -- pick a saved '
                                'set in "Editing" first (it is on "%s"), or '
                                'press "Add current set".' % ui_logic.NEW_SET_LABEL)
            adsk.doEvents()
        except Exception:
            slog.log_exc('_update_selected_set status')
        return
    assign = _current_assign(inputs, log_reads=True)
    if ui_logic.assignment_is_empty(assign.get("tol_type"),
                                    assign.get("coating_key")):
        slog.log('update_set: REJECTED - tolerance None and coating (none)')
        try:
            ui.statusMessage = ('Surface Offset: a set needs a tolerance type '
                                'or a coating (or both).')
            adsk.doEvents()
        except Exception:
            slog.log_exc('_update_selected_set empty status')
        return
    faces, tokens = _capture_selected_faces(inputs)
    ok = ui_logic.update_set_assignment(_session_sets, index, assign,
                                        faces, tokens)
    if not ok:
        slog.log('update_set: could not update index %r' % (index,))
        return
    name = _session_sets[index].get("name", "set")
    slog.log('update_set: %s <- %s (%d face(s)%s)'
             % (name, _assign_summary(assign),
                len(_session_sets[index].get("faces") or []),
                ', faces REPLACED' if (faces and tokens) else ''))
    # v5 fix 2: log what actually LANDED in the stored dict (read back from the
    # set, not from the editor), so a silent staleness is impossible to miss.
    slog.log('update_set: STORED %s -- %s'
             % (name, _assign_detail(_session_sets[index].get("assign"))))
    try:
        if faces and tokens:
            inputs.itemById('set_faces').clearSelection()
    except Exception:
        slog.log_exc('_update_selected_set clearSelection')
    # Names are unchanged by an update, so the selector stays as it is.
    _refresh_sets_box(inputs, index)
    try:
        ui.statusMessage = ('Surface Offset: %s updated: %s'
                            % (name, _assign_summary(
                                _session_sets[index].get("assign"))))
        adsk.doEvents()
    except Exception:
        slog.log_exc('_update_selected_set status message')


def _assign_detail(assign):
    """EVERY stored field of an assignment, for the run log (v4 item 1c).

    ``_assign_summary`` is the compact dialog string; this is the forensic one --
    it prints the nominal, the raw limits and the coating parameters even when
    the tolerance type does not use them, so a log alone explains any offset the
    run produced.
    """
    a = assign or {}
    key = a.get("coating_key")
    parts = [
        "tol_type=%s" % a.get("tol_type", ui_logic.TOL_NONE),
        "perface=%s" % ui_logic.perface_enabled(a),
        "nominal=%.4f mm%s" % (_f(a.get("nominal_mm")),
                               " (IGNORED: per-face)"
                               if ui_logic.perface_enabled(a) else ""),
        "entry=%s" % a.get("entry_mode", "plus/minus"),
        "val_a=%.4f val_b=%.4f val_sym=%.4f mm"
        % (_f(a.get("val_a_mm")), _f(a.get("val_b_mm")), _f(a.get("val_sym_mm"))),
        "iso=%r" % (a.get("iso_code", "") or ""),
        "coating=%s" % (_coating_name(key) if ui_logic.has_coating(key)
                        else _NO_COATING),
    ]
    if ui_logic.has_coating(key):
        parts.append("thickness=%.4f mm tol=%.4f mm fraction=%.3f"
                     % (_f(a.get("custom_thickness_mm")),
                        _f(a.get("custom_tol_mm")),
                        _f(a.get("custom_fraction"))))
    return ", ".join(parts)


def _f(value, default=0.0):
    """float() that never raises (log formatting must not break a run)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _refresh_sets_box(inputs, keep_index=None):
    """Redraw the saved-sets text box only (never touches the selector).

    Rebuilding a dropdown's listItems from inside an inputChanged raised BY that
    dropdown is a re-entrancy hazard, so the two halves are separate: anything
    that only changes a set's VALUES refreshes the box, and only Add / Clear --
    which change the set NAMES -- rebuild the selector.
    """
    box = inputs.itemById('sets_list')
    if not box:
        return
    if not _session_sets:
        box.text = 'No sets yet.'
        return
    box.text = '\n'.join(_set_row_text(s, i, keep_index)
                         for i, s in enumerate(_session_sets))


def _update_sets_list(inputs, keep_index=None):
    """Full refresh: the selector's entries, the text box, and enablement."""
    _rebuild_set_selector(inputs, keep_index=keep_index)
    _refresh_sets_box(inputs, keep_index)
    # The selector just moved, so the Update button's enablement is stale.
    _apply_visibility(inputs)


# --------------------------------------------------------------------------- #
# Coating preset resolution + target building.
# --------------------------------------------------------------------------- #

def _resolve_coating(assign, key=None):
    """Return a coating preset dict for an assignment (custom -> make_custom).

    ``key`` overrides assign['coating_key']; callers pass it explicitly so the
    "(none)" case is decided once, by the caller, rather than here.
    """
    if key is None:
        key = assign.get("coating_key")
    try:
        preset = coating_data.get_preset(key) if key else None
    except Exception:
        slog.log_exc('_resolve_coating get_preset %r' % (key,))
        preset = None
    if preset is None:
        return None
    if preset.get("is_custom"):
        try:
            return coating_data.make_custom(
                thickness_um=tm.mm_to_um(assign.get("custom_thickness_mm", 0.025)),
                tol_plus_um=tm.mm_to_um(assign.get("custom_tol_mm", 0.005)),
                tol_minus_um=tm.mm_to_um(assign.get("custom_tol_mm", 0.005)),
                buildup_fraction=float(assign.get("custom_fraction", 0.5)),
                name=preset["name"], key=preset["key"],
                is_zero_thickness=preset.get("is_zero_thickness", False))
        except Exception:
            slog.log_exc('_resolve_coating make_custom')
            return preset
    return preset


def _auto_assign(inputs):
    """The GLOBAL (Automatic-mode) coating assignment built from the auto inputs.

    The global pass is coating-only by definition -- per-face tolerances come
    from explicit sets -- so its tolerance type is always None.
    """
    return {
        "tol_type": ui_logic.TOL_NONE,
        "coating_key": _coating_key_for_name(
            _dd_value(inputs, 'auto_coating_key', '')),
        "custom_thickness_mm": _mm(inputs, 'auto_thickness'),
        "custom_tol_mm": _mm(inputs, 'auto_tol'),
        "custom_fraction": _raw(inputs, 'auto_fraction', 0.5),
    }


def _entry_mode_key(label):
    return "plusminus" if label == "plus/minus" else "minmax"


def build_target_for_face(design, face, assign, feature_index, overall_tol_mm=None):
    """Return (target_dict, result_dict_or_None) for one face + assignment.

    result_dict carries the tolerance_math warning for the summary. Returns
    (None, None) if the face cannot be measured/classified, or
    (None, {"error": msg}) if the tolerance solve raised (A1): the caller must
    surface that as a VISIBLE per-face error and count it, not skip it silently.
    """
    rec = classify.classify_face(face, feature_index)
    kind = rec["kind"]
    side = rec["side"]
    meas = mv.measure_face(face)
    # v0.8.0: PER-FACE NOMINAL. The face's own geometry IS its nominal, so a
    # cylinder/cone keeps its measured diameter (as it always did) and a plane
    # -- which has no measurable controlled dimension -- takes the 0 base of the
    # existing linear frame instead of the set's (meaningless) shared nominal.
    perface = ui_logic.perface_enabled(assign)
    if kind in ("cylinder", "cone"):
        tol_kind = "diametral"
        current_dim_mm = ui_logic.perface_base_dim_mm(
            perface, meas.get("radius", 0.0) * 2.0 * 10.0,
            assign.get("nominal_mm", 0.0), measured=True)
    else:
        tol_kind = "linear_single_face"
        current_dim_mm = ui_logic.perface_base_dim_mm(
            perface, None, assign.get("nominal_mm", 0.0), measured=False)

    tol_mode = None
    tol_a = tol_b = None
    iso_code = None
    nominal = current_dim_mm
    # C5/A5: features with no explicit tolerance assume the OVERALL part band.
    solve_overall = None

    # v3: coating and tolerance are resolved INDEPENDENTLY. The coating is
    # whatever the set's coating dropdown says (None for "(none)") regardless of
    # the tolerance type; solve_feature already handles band + coating together.
    coat_key = assign.get("coating_key")
    coating = (_resolve_coating(assign, key=coat_key)
               if ui_logic.has_coating(coat_key) else None)

    tol_type = assign.get("tol_type", ui_logic.TOL_NONE)
    if tol_type == ui_logic.TOL_ASYM:
        nominal = assign.get("nominal_mm", current_dim_mm)
        # Belt-and-braces for a set stored before the normalisation above (or
        # imported): per-face never runs absolute min/max limits.
        entry_label, overridden = ui_logic.perface_entry_mode(
            perface, assign.get("entry_mode", "plus/minus"))
        if overridden:
            slog.log('perface: entry mode min/max is ABSOLUTE and cannot apply '
                     'per face -- reading the limits as plus/minus offsets')
        tol_mode = _entry_mode_key(entry_label)
        tol_a = assign.get("val_a_mm", 0.0)
        tol_b = assign.get("val_b_mm", 0.0)
    elif tol_type == ui_logic.TOL_SYM:
        # Symmetric (v3): nominal +/- v -> band_from_limits plusminus with
        # a = b = v, i.e. [N-v, N+v], mean N. Full coating compensation applies
        # on top exactly as it does for an asymmetric band.
        nominal = assign.get("nominal_mm", current_dim_mm)
        tol_mode = "plusminus"
        v = abs(float(assign.get("val_sym_mm", 0.0) or 0.0))
        tol_a = v
        tol_b = v
    elif tol_type == ui_logic.TOL_ISO:
        iso_code = assign.get("iso_code", "")
        nominal = assign.get("nominal_mm", current_dim_mm)
    else:
        # No tolerance of its own -> assume the OVERALL part band (coating-only
        # path, and the v2 "Coating preset" behaviour).
        nominal = current_dim_mm
        solve_overall = overall_tol_mm

    if perface:
        # The band is built around THIS face, not around the set's nominal.
        nominal = current_dim_mm

    # C5/A5: the user's overall part tolerance is the assumed machining process
    # band for the warning math (the tool has no per-feature machining input).
    machining_tol_mm = (overall_tol_mm if overall_tol_mm is not None
                        else tm.DEFAULT_MACHINING_TOL_MM)

    # v6 fix 2: a set with its OWN band (asym / sym / ISO) states the machining
    # commitment for that feature, so the feasibility check must weigh the
    # coating spread against the band alone. Adding the whole-part machining
    # assumption on top double-counted it and made a 0.006 mm coating spread
    # "exceed" a 0.030 mm band because the user's 0.1 mm overall tolerance was
    # silently in the sum.
    is_banded = ui_logic.has_tolerance(tol_type)

    try:
        if perface:
            # v0.8.0: same solve, but the ISO grade is looked up at THIS face's
            # own size (a string code's embedded size must not stamp a 25 mm
            # band onto a 12 mm hole). A plane has no size to look up, so it
            # passes None and falls back to the code's embedded size.
            result = tm.solve_perface(
                current_dim_mm, side, kind=tol_kind, tol_mode=tol_mode,
                tol_a=tol_a, tol_b=tol_b, iso_code=iso_code, coating=coating,
                machining_tol_mm=machining_tol_mm, overall_tol_mm=solve_overall,
                iso_size_mm=(current_dim_mm if tol_kind == "diametral"
                             else None))
        else:
            result = tm.solve_feature(
                nominal=nominal, feature_side=side, kind=tol_kind,
                tol_mode=tol_mode, tol_a=tol_a, tol_b=tol_b, iso_code=iso_code,
                coating=coating, modeled_nominal=current_dim_mm,
                machining_tol_mm=machining_tol_mm, overall_tol_mm=solve_overall,
                banded=is_banded)
    except Exception as exc:
        slog.log_exc('build_target_for_face solve (kind=%s side=%s N=%.4f)'
                     % (tol_kind, side, nominal))
        # A1: a bad tolerance entry (e.g. inverted min/max) raises here; report
        # it as a visible per-face error rather than silently dropping the face.
        return (None, {"error": "%s face at N=%.3f mm: %s"
                       % (rec.get("feature_kind", "face"), nominal, exc)})

    # v4 item 2: PLAN-TIME SANITY GUARD (defense in depth).
    # A banded set whose mean sits nowhere near the measured dimension is a stale
    # nominal, not a real correction -- round 3 planned a -58.99 mm offset from a
    # default 10 mm nominal on a 128 mm bore. Verification RED-ed it afterwards;
    # this refuses to ATTEMPT it. Only measured dimensions are judged: a planar
    # single face takes the assignment's own nominal as its current dim, so the
    # comparison there would be vacuous.
    # v0.8.0: SKIPPED in per-face mode -- the nominal IS the measurement there,
    # so the only gap between the band mean and the face is the band's own mean
    # shift, which the guard's 2 mm / 10% threshold would misread as staleness
    # on any generously-toleranced feature.
    mismatch = ui_logic.nominal_mismatch_reason(
        tol_type, result.get("target_final_dim"), current_dim_mm,
        measured=(tol_kind == "diametral"), perface=perface)
    if mismatch:
        slog.log('GUARD: %s face NOT offset -- %s (the planned per-surface '
                 'offset would have been %+0.5f mm)'
                 % (rec.get("feature_kind", "face"), mismatch,
                    result.get("per_surface_offset", 0.0)))
        return (None, {"nominal_mismatch": mismatch,
                       "feature_kind": rec.get("feature_kind", "face"),
                       "planned_offset_mm": result.get("per_surface_offset", 0.0)})

    target = {
        "face": face,
        "token": rec["token"],
        "offset_mm": result["per_surface_offset"],
        "feature_side": side,
        "kind": tol_kind,
        "feature": rec["feature"],
        "feature_kind": rec["feature_kind"],
    }
    slog.log('classify: %s/%s side=%s feature=%s current_dim=%.4f mm -> '
             'per-surface offset %.5f mm'
             % (kind, rec["feature_kind"], side,
                'yes' if rec["feature"] is not None else 'no',
                current_dim_mm, result["per_surface_offset"]))
    if perface:
        # v0.8.0: in per-face mode the set's stored assignment no longer
        # explains any single offset -- the nominal, the band and the target all
        # differ face to face -- so each face states its own on one line.
        band = result.get("band") or {}
        slog.log(ui_logic.format_perface_plan(
            rec.get("feature_kind", "face"), current_dim_mm,
            band.get("dmin"), band.get("dmax"),
            result.get("machined_target_dim")))
    return (target, result)


# --------------------------------------------------------------------------- #
# Readout.
# --------------------------------------------------------------------------- #

def _refresh_readout(inputs):
    box = inputs.itemById('readout')
    if not box:
        return
    try:
        overall = _mm(inputs, 'overall_tol')
        if overall <= 0.0:
            lines = ["Overall part tol: 0 (model assumed exact nominal)"]
        else:
            lines = ["Overall part tol: +/-%.3f mm" % overall]
        mode = _dd_value(inputs, 'mode', 'Semi-automatic')
        if mode == 'Automatic':
            g = _coating_growth_mm(_auto_assign(inputs))
            lines.append("Global coating growth g=%.4f mm/surface, "
                         "diametral 2g=%.4f mm" % (g, 2 * g))
            if _session_sets:
                lines.append("%d face-specific set(s) OVERRIDE the global coating "
                             "on their faces:" % len(_session_sets))
        elif not _session_sets:
            lines.append("Semi-automatic adjusts ONLY the faces in saved sets. "
                         "Add a set, or switch to Automatic.")
        total_dia = 0.0
        total_ps = 0.0
        for s in _session_sets:
            ps, d = _set_deltas(s["assign"])
            total_dia += abs(d)
            total_ps += abs(ps)
            lines.append("%s (%d face): per-surface ~ %.4f mm, "
                         "diametral ~ %.4f mm  [%s]"
                         % (s["name"], len(s["faces"]), ps, d,
                            _assign_summary(s["assign"])))
        if _session_sets:
            lines.append("Total across sets: per-surface %.4f mm, "
                         "diametral %.4f mm" % (total_ps, total_dia))
        box.text = '\n'.join(lines)
    except Exception:
        slog.log_exc('_refresh_readout')


def _coating_growth_mm(assign):
    preset = _resolve_coating(assign)
    if preset is None:
        return 0.0
    try:
        return tm.coating_growth_mm(preset)[0]
    except Exception:
        slog.log_exc('_coating_growth_mm')
        return 0.0


def _set_deltas(assign):
    """Representative (per_surface_mm, diametral_mm) for a set, readout only.

    Uses a representative side; actual per-face signs are resolved geometrically
    at execute time. Coating contributes the machining compensation (g
    per-surface, 2g diametral); a tolerance band contributes (mean - nominal)
    diametral with per-surface = half (the radial half of a cylindrical-feature
    diametral change). v3: the two are INDEPENDENT and simply add, so a set with
    both shows the combined delta. Spec: the dialog must show BOTH per-surface
    and diametral deltas.
    """
    try:
        tol = assign.get("tol_type", ui_logic.TOL_NONE)
        nominal = assign.get("nominal_mm", 0.0)
        band = None
        if ui_logic.perface_enabled(assign):
            # v0.8.0: there is no shared nominal to report against, but the
            # band's MEAN SHIFT is nominal-independent for asym/sym, so the
            # readout is exact for those and states the ISO grade's mean
            # deviation at the code's own size for ISO (the per-face run uses
            # each face's size instead -- the log carries the real per-face
            # numbers).
            nominal = ui_logic.PERFACE_PLANE_BASE_MM
            v = abs(float(assign.get("val_sym_mm", 0.0) or 0.0))
            band = tm.perface_band(
                nominal,
                tol_mode=(_entry_mode_key(ui_logic.perface_entry_mode(
                              True, assign.get("entry_mode", "plus/minus"))[0])
                          if tol == ui_logic.TOL_ASYM
                          else ("plusminus" if tol == ui_logic.TOL_SYM else None)),
                tol_a=(assign.get("val_a_mm", 0.0)
                       if tol == ui_logic.TOL_ASYM else v),
                tol_b=(assign.get("val_b_mm", 0.0)
                       if tol == ui_logic.TOL_ASYM else v),
                iso_code=(assign.get("iso_code", "")
                          if tol == ui_logic.TOL_ISO else None))
        elif tol == ui_logic.TOL_ASYM:
            band = tm.band_from_limits(
                nominal, _entry_mode_key(assign.get("entry_mode", "plus/minus")),
                assign.get("val_a_mm", 0.0), assign.get("val_b_mm", 0.0))
        elif tol == ui_logic.TOL_SYM:
            v = abs(float(assign.get("val_sym_mm", 0.0) or 0.0))
            band = tm.band_from_limits(nominal, "plusminus", v, v)
        elif tol == ui_logic.TOL_ISO:
            band = tm.band_from_iso(nominal, assign.get("iso_code", ""))
        dia = (band["dmean"] - nominal) if band else 0.0
        g = (_coating_growth_mm(assign)
             if ui_logic.has_coating(assign.get("coating_key")) else 0.0)
        return (dia / 2.0 + g, dia + 2.0 * g)
    except Exception:
        slog.log_exc('_set_deltas')
        return (0.0, 0.0)


# --------------------------------------------------------------------------- #
# Edit-in-place detection.
# --------------------------------------------------------------------------- #

def _detect_edit_in_place(design):
    """Return (blocked, message). The API cannot modify a linked component in
    place (research report topic 9), so detect it and refuse rather than corrupt
    state.

    activeEditObject is "the container new geometry lands in". If that container
    is a component reached through a linked/referenced occurrence, in-place edits
    will not persist, so we block. A normal activated sub-component (not linked)
    is safe and allowed.
    """
    try:
        aeo = design.activeEditObject
        root = design.rootComponent
        if aeo is None or aeo == root:
            return (False, "")
        # Only a Component activeEditObject is of interest here.
        if getattr(aeo, 'objectType', None) != root.objectType:
            return (False, "")
        try:
            occs = root.allOccurrencesByComponent(aeo)
            for i in range(occs.count):
                if getattr(occs.item(i), 'isReferencedComponent', False):
                    return (True, "the active edit target is a linked/referenced "
                                  "component; the API cannot edit linked geometry "
                                  "in place. Open the source document to modify it.")
        except Exception:
            slog.log_exc('_detect_edit_in_place occurrence sweep')
        return (False, "")
    except Exception:
        slog.log_exc('_detect_edit_in_place')
        return (False, "")


def _active_occurrence_is_linked(occ):
    try:
        return bool(getattr(occ, 'isReferencedComponent', False))
    except Exception:
        slog.log_exc('_active_occurrence_is_linked')
        return False


# --------------------------------------------------------------------------- #
# Execute.
# --------------------------------------------------------------------------- #

def command_execute(args: adsk.core.CommandEventArgs):
    try:
        slog.start_run('execute')
        inputs = args.command.commandInputs
        design = adsk.fusion.Design.cast(app.activeProduct)
        if design is None:
            slog.log('execute: no active Design -- aborting')
            ui.statusMessage = 'Surface Offset: no active Design.'
            adsk.doEvents()
            return

        # v3: a preview may have left status colours on the model (appearances
        # are not features and survive Fusion's preview rollback). Put the prior
        # appearances back BEFORE the real run so its own colouring starts from
        # a clean model.
        modify_engine.restore_preview_appearances(design)

        _persist(inputs)

        # v2 item 5: the Undo button is armed in the dialog and performed HERE
        # (document edits are only legal inside execute).
        if _bool(inputs, 'undo_last'):
            _do_undo_last(design)
            slog.end_run('execute (undo)')
            return

        _run_pipeline(inputs, design, preview=False)
        slog.end_run('execute')
    except Exception:
        slog.log_exc('command_execute')
        try:
            ui.messageBox('Surface Offset failed:\n' + traceback.format_exc()
                          + '\n\nFull log: ' + slog.log_path())
        except Exception:
            slog.log_exc('command_execute error dialog')


# --------------------------------------------------------------------------- #
# Live preview (v2 item 4).
#
# PATTERN CHOSEN (and why). The Gridfinity generator (commandCreateBin /
# commandCreateBaseplate) registers ``executePreview`` exactly like ``execute``,
# gates the work behind an opt-in "Show preview (slow)" BoolValueCommandInput,
# and calls the SAME generator function the execute handler calls. We follow that
# pattern with three deliberate adaptations, all forced by what this tool does:
#
#   1. COLOURING IN PREVIEW, MANUALLY MANAGED (v3 -- reverses the v2 decision).
#      The user needs failures visible BEFORE pressing OK. Appearance overrides
#      are NOT timeline features, so Fusion's preview rollback does not remove
#      them; modify_engine keeps a module-level manifest of each touched face's
#      PRIOR appearance and restores it at the start of the next event (next
#      preview recompute, the real execute, or destroy/cancel). See the PREVIEW
#      COLOUR MANIFEST block in modify_engine for the ordering rationale.
#   2. NO BACKUP COPY IN PREVIEW. addNewComponentCopy would spam hidden copies.
#   3. NO DIRECT FEATURE EDITS IN PREVIEW (prefer_direct_edit=False). A direct
#      edit mutates a PRE-EXISTING feature's parameter; only NEW features created
#      during the preview transaction are unambiguously discarded, so preview
#      shows the geometry via OffsetFacesFeature only. The visible result is the
#      same offset; on OK the full cascade (direct edits included) runs.
#
# ``args.isValidResult`` is deliberately left False so Fusion always discards the
# preview and re-runs the REAL pipeline on OK (with backup, colouring, timeline
# group and manifest). Returning True would ship a preview-quality result.
# --------------------------------------------------------------------------- #

def command_preview(args: adsk.core.CommandEventArgs):
    try:
        inputs = args.command.commandInputs
        design = adsk.fusion.Design.cast(app.activeProduct)
        if design is None:
            return
        # v3: restore the PREVIOUS preview's colours first -- unconditionally,
        # including when this recompute is a no-op because "show preview" was
        # just switched off. Fusion has already rolled back the previous
        # preview's geometry by now, so the original faces (and their tokens)
        # are back and re-resolution works.
        modify_engine.restore_preview_appearances(design)
        if not _bool(inputs, 'show_preview'):
            # v4 item 3: with no preview to draw, the only thing to paint is the
            # claimed tint -- and this handler is the right place for it. Fusion
            # fires executePreview after every input change, so a tint applied
            # from inputChanged would be wiped by the restore above microseconds
            # later. Applying it here means "restore, then re-apply" is one
            # ordered cycle with a single owner.
            _apply_claimed_tint(design)
            return
        slog.log('preview: recomputing')
        _run_pipeline(inputs, design, preview=True)
        args.isValidResult = False
    except Exception:
        slog.log_exc('command_preview')
        try:
            args.executeFailed = True
            args.executeFailedMessage = ('Surface Offset preview failed; see '
                                         + slog.log_path())
        except Exception:
            slog.log_exc('command_preview failure message')


def _run_colored_tokens(*face_groups):
    """entityTokens of every face a preview run has already coloured."""
    toks = set()
    for group in face_groups:
        for item in (group or []):
            face = item.get("face") if isinstance(item, dict) else item
            tok = (item.get("token") if isinstance(item, dict) else None)
            if not tok:
                try:
                    tok = face.entityToken
                except Exception:
                    tok = None
            if tok:
                toks.add(tok)
    return toks


def _apply_claimed_tint(design, color_cache=None, exclude_tokens=None):
    """Tint every face held by a saved set while the dialog is open (v4 item 3).

    LIFECYCLE (deliberately identical to the preview colours, and sharing their
    manifest): applied at the END of executePreview, removed by
    ``restore_preview_appearances`` at the START of the next executePreview, the
    real execute, and command destroy. Because Fusion raises executePreview after
    every input change, the tint tracks add / update / clear with no extra
    plumbing. Faces already carrying a preview RESULT colour are excluded so a
    GREEN/RED outcome is never overpainted by the tint.
    """
    if not _session_sets:
        return 0
    exclude = set(exclude_tokens or ())
    if color_cache is None:
        color_cache = {}
    painted = 0
    for s in _session_sets:
        try:
            faces, _unresolved = _resolve_set_faces(design, s)
        except Exception:
            slog.log_exc('_apply_claimed_tint resolve %s' % s.get("name", "set"))
            continue
        for face in faces:
            tok = None
            try:
                tok = face.entityToken
            except Exception:
                pass
            if tok and tok in exclude:
                continue
            modify_engine.color_face(design, face, 'claimed', color_cache,
                                     record=None, preview=True)
            painted += 1
    if painted:
        slog.log('claimed: tinted %d set face(s) (%d excluded as already '
                 'coloured by this run)' % (painted, len(exclude)))
    return painted


def _run_pipeline(inputs, design, preview=False):
    """Shared execute/preview pipeline. ``preview`` skips the persistent parts."""
    tag = 'preview' if preview else 'execute'

    # Edit-in-place / linked-component guard (research report topic 9).
    blocked, eip_msg = _detect_edit_in_place(design)
    if blocked:
        slog.log('%s: BLOCKED - %s' % (tag, eip_msg))
        ui.statusMessage = 'Surface Offset: ' + eip_msg
        adsk.doEvents()
        return

    mode = _dd_value(inputs, 'mode', 'Semi-automatic')
    permissive = _bool(inputs, 'permissive_tangency')
    warnings = []
    slog.log('%s: mode=%s sets=%d overall_tol=%.4f mm permissive=%s'
             % (tag, mode, len(_session_sets), _mm(inputs, 'overall_tol'),
                permissive))

    # Resolve the target component + backup.
    component, target_occ, body_scope = _resolve_component(inputs, mode)
    if component is None:
        slog.log('%s: no target component resolved' % tag)
        ui.statusMessage = ('Surface Offset: select a component or a body '
                            '(Automatic) or add at least one set '
                            '(Semi-automatic).')
        adsk.doEvents()
        return
    slog.environment_banner(component, version=VERSION)

    # Edit-in-place / linked-component guard.
    if target_occ is not None and _active_occurrence_is_linked(target_occ):
        slog.log('%s: BLOCKED - linked/referenced component' % tag)
        ui.statusMessage = ('Surface Offset: the selected component is a '
                            'linked/referenced component. The API cannot '
                            'edit linked geometry in place; open the source '
                            'document to modify it. Aborting.')
        adsk.doEvents()
        return

    backup = None
    if not preview:
        # C3: ensure_backup returns the (new or pre-existing) backup, or None if
        # a backup could NOT be created and none already exists. Do not proceed
        # silently without a backup -- warn and require an explicit confirm.
        backup = backup_copy.ensure_backup(component, target_occ)
        if backup is None:
            slog.log('execute: NO BACKUP available -- asking the user')
            ui.statusMessage = ('Surface Offset: WARNING - no backup copy could '
                                'be created for this component.')
            adsk.doEvents()
            proceed = False
            try:
                res = ui.messageBox(
                    'Surface Offset could not create a backup copy of the '
                    'component, and no existing tagged backup was found.\n\n'
                    'Modifications are hard to reverse without a backup. '
                    'Proceed anyway?',
                    'Surface Offset - No Backup',
                    adsk.core.MessageBoxButtonTypes.YesNoButtonType,
                    adsk.core.MessageBoxIconTypes.WarningIconType)
                proceed = (res == adsk.core.DialogResults.DialogYes)
            except Exception:
                slog.log_exc('execute no-backup prompt')
                proceed = False
            if not proceed:
                slog.log('execute: aborted by user (no backup)')
                ui.statusMessage = 'Surface Offset: aborted (no backup).'
                adsk.doEvents()
                return
            warnings.append("WARN proceeded with NO backup copy")

    feature_index = classify.build_feature_face_index(component)
    slog.log('%s: feature/face index has %d face(s)' % (tag, len(feature_index)))

    # Build targets + collect ORANGE (skipped) faces.
    targets, orange_faces, build_warnings, error_faces, kept_constant, \
        guard_faces = _build_all_targets(design, inputs, mode, component,
                                         feature_index, body_scope=body_scope)
    warnings.extend(build_warnings)
    slog.log('%s: %d target(s), %d orange, %d error, %d kept-constant, '
             '%d guard-refused'
             % (tag, len(targets), len(orange_faces), len(error_faces),
                len(kept_constant), len(guard_faces)))
    _log_plan(targets, preview)

    if not targets and not orange_faces and not error_faces and not guard_faces:
        slog.log('%s: nothing to adjust' % tag)
        if preview:
            # Nothing to draw, but the sets still exist -- keep them tinted.
            _apply_claimed_tint(design)
        ui.statusMessage = 'Surface Offset: nothing to adjust.'
        adsk.doEvents()
        return

    # Progress (real runs only -- a modal progress dialog inside a preview would
    # fight the dialog the user is still typing in).
    total = len(targets)
    progress_dialog = None
    if not preview:
        try:
            progress_dialog = ui.createProgressDialog()
            progress_dialog.cancelButtonText = 'Cancel'
            progress_dialog.isBackgroundTranslucent = False
            progress_dialog.show('Surface Offset',
                                 'Adjusting %v of %m surfaces...', 0,
                                 max(total, 1), 1)
        except Exception:
            slog.log_exc('execute progress dialog')
            progress_dialog = None

    state = {"done": 0}

    def progress(n):
        state["done"] += n
        try:
            if progress_dialog is not None:
                progress_dialog.progressValue = min(state["done"], max(total, 1))
        except Exception:
            slog.log_exc('execute progress update')

    def cancelled():
        # C6/B6: the progress dialog's Cancel button is now honored.
        try:
            return progress_dialog is not None and progress_dialog.wasCancelled
        except Exception:
            slog.log_exc('execute cancel probe')
            return False

    run_info = {}
    group_name = ui_logic.run_group_name(run_index=slog.run_id())
    modify_engine.apply_targets(design, component, targets, progress=progress,
                                cancelled=cancelled,
                                prefer_direct_edit=not preview,
                                group_name=(None if preview else group_name),
                                run_info=run_info)

    was_cancelled = cancelled()
    if progress_dialog is not None:
        try:
            progress_dialog.hide()
        except Exception:
            slog.log_exc('execute progress hide')
    if was_cancelled:
        warnings.append("WARN run CANCELLED: remaining surfaces not processed "
                        "(already-adjusted ones kept)")

    if preview:
        # v3: colour the preview so RED/YELLOW/ORANGE outcomes are visible
        # before the user commits. Every colour goes through the preview
        # manifest (preview=True) and is undone at the start of the next event.
        color_cache = {}
        summary = modify_engine.apply_result_colors(
            design, targets, permissive_tangency=permissive,
            color_cache=color_cache, record=None, preview=True)
        for f in orange_faces:
            modify_engine.color_face(design, f, 'orange', color_cache,
                                     record=None, preview=True)
        for f in guard_faces:
            modify_engine.color_face(design, f, 'red', color_cache,
                                     record=None, preview=True)
        # v4 item 3: the claimed tint is the LAST colour applied so a set face
        # that this run did not touch still reads as "already claimed"; result
        # colours win on the faces the run actually covered.
        _apply_claimed_tint(design, color_cache,
                            exclude_tokens=_run_colored_tokens(
                                targets, orange_faces, guard_faces))
        greens = summary.get("green", 0)
        warns = summary.get("warn", 0)
        slog.log('preview: %d/%d surface(s) previewed OK (%d magenta-warn; '
                 'geometry rolled back by Fusion; %d colour(s) held for restore)'
                 % (greens + warns, total, warns,
                    modify_engine.preview_manifest_size()))
        # v7 item 2: the preview legend must match the run's, or a magenta face
        # in the viewport has nothing explaining it.
        ui.statusMessage = ('Surface Offset preview (%d surface(s)): %s'
                            % (total, ui_logic.format_status_summary(summary)))
        return

    # Coloring + summary (real runs only -- appearances are not features and
    # would survive a preview rollback).
    record = {"colored_tokens": [], "appearance_names": []}
    color_cache = {}
    summary = modify_engine.apply_result_colors(
        design, targets, permissive_tangency=permissive,
        color_cache=color_cache, record=record)
    for f in orange_faces:
        modify_engine.color_face(design, f, 'orange', color_cache, record=record)
    for f in guard_faces:
        # v4 item 2: refused at plan time, but coloured exactly like a failed
        # offset -- from the user's side it IS a failure to adjust that face.
        modify_engine.color_face(design, f, 'red', color_cache, record=record)
        summary["red"] = summary.get("red", 0) + 1
    summary["orange"] = len(orange_faces)
    summary["error"] = len(error_faces)
    summary["kept_constant"] = len(kept_constant)
    summary["guard"] = len(guard_faces)
    if kept_constant:
        warnings.append("INFO %d chamfer/fillet face(s) kept constant"
                        % len(kept_constant))
    if error_faces:
        warnings.append("ERR %d face(s) not adjusted: bad tolerance entry"
                        % len(error_faces))

    # Tolerance-exceed + method warnings.
    for t in targets:
        oc = t.get("outcome") or {}
        if oc.get("status") == "red":
            warnings.append("RED %s: %s" % (t.get("feature_kind", "face"),
                                            oc.get("reason", "")))

    _save_run_manifest(run_info.get("group_name") or "",
                       backup_copy.entity_token(backup) if backup else "",
                       record, run_info.get("param_edits"),
                       run_info.get("created_feature_tokens"))
    _report(summary, warnings)


def _save_run_manifest(group_name, backup_token, record, param_edits=None,
                       created_feature_tokens=None):
    """Persist what this run created/changed so "Undo Last Run" can reverse it.

    v5 fix 3: ``param_edits`` carries the OLD value of every direct feature edit.
    Those edits mutate PRE-EXISTING features which are deliberately not in the
    run's timeline group, so without this record an undo could not restore them.

    v6 fix 6: ``created_feature_tokens`` names the features the run created,
    independent of whether they could be grouped. Fusion refuses to group a
    single item, so a run that batched every face into ONE OffsetFacesFeature
    recorded group_name='' and its undo deleted no geometry at all.
    """
    try:
        manifest = ui_logic.make_run_manifest(
            group_name, backup_token,
            record.get("colored_tokens"), record.get("appearance_names"),
            param_edits=param_edits,
            created_feature_tokens=created_feature_tokens)
        cfg = load_config()
        cfg["last_run"] = manifest
        save_config(cfg)
        slog.log('manifest: group=%r backup=%s colored=%d param_edits=%d '
                 'created_features=%d'
                 % (manifest["group_name"], 'yes' if backup_token else 'no',
                    len(manifest["colored_tokens"]),
                    len(manifest["param_edits"]),
                    len(manifest["created_feature_tokens"])))
    except Exception:
        slog.log_exc('_save_run_manifest')


def _do_undo_last(design):
    """Reverse the tool's last run: colors, timeline group, backup copy.

    ORDER MATTERS: face colours are cleared FIRST, while the offset features (and
    therefore the recorded face tokens) still exist. Deleting the timeline group
    first would change the topology and leave every colour token unresolvable.
    """
    cfg = load_config()
    manifest = cfg.get("last_run") or {}
    pending = list(cfg.get("pending_appearance_purge") or [])
    slog.log('undo: manifest=%r pending_purge=%d' % (manifest, len(pending)))
    if not ui_logic.manifest_is_usable(manifest):
        # Nothing to undo, but a previous undo may have left appearances behind
        # because they were still in use -- retry those now.
        if pending:
            _purged, remaining = modify_engine.purge_status_appearances(
                design, pending)
            cfg["pending_appearance_purge"] = remaining
            save_config(cfg)
        ui.statusMessage = 'Surface Offset: no recorded run to undo.'
        adsk.doEvents()
        return

    notes = []
    cleared, failed = modify_engine.clear_face_colors(
        design, manifest.get("colored_tokens"))
    notes.append("%d face colour(s) reset" % cleared)
    if failed:
        notes.append("%d face colour(s) could not be reset" % failed)

    # v6 fix 6: THE GEOMETRY. Two paths, in this order:
    #   1. the named timeline GROUP, which also removes anything that was in it;
    #   2. the recorded created-feature TOKENS, which is the only path that
    #      works for a run whose features Fusion refused to group (fewer than
    #      two new features -- the common case now that faces are batched into a
    #      single OffsetFacesFeature). Round-5 evidence: "timeline: 1 new
    #      feature(s) -- too few to group" then group_name='' in the manifest,
    #      and an undo that removed the backup and the colours but left every
    #      offset applied.
    # The token pass runs whenever the group pass did not succeed, and treats an
    # already-deleted feature as success (the group may have taken it).
    group_name = manifest.get("group_name")
    feature_tokens = ui_logic.manifest_feature_tokens(manifest)
    ok_group = False
    msg_group = ""
    if group_name:
        ok_group, msg_group = modify_engine.delete_timeline_group_by_name(
            design, group_name)
        notes.append("timeline group deleted" if ok_group else msg_group)
    if not ok_group and feature_tokens:
        deleted, failed_feats = modify_engine.delete_features_by_token(
            design, feature_tokens)
        if deleted:
            notes.append("%d created feature(s) deleted" % deleted)
        if failed_feats:
            notes.append("%d created feature(s) could NOT be deleted"
                         % failed_feats)
        # No group to delete, but the features are gone: that IS a full undo.
        ok_group = (failed_feats == 0)
    elif not ok_group and not group_name:
        notes.append("no timeline group and no feature tokens recorded")
        ok_group = True     # nothing geometric to reverse; do not alarm the user

    # v5 fix 3: direct edits changed PRE-EXISTING features (a hole diameter, an
    # extrude distance). Those features are never in the run's timeline group, so
    # deleting the group above reverses nothing here -- the recorded old values
    # have to be written back explicitly. AFTER the group (the offset features
    # stacked on top of these parameters must be gone first) and BEFORE the
    # backup is deleted (it is the last resort if a restore fails).
    p_ok, p_failed = modify_engine.restore_param_edits(
        design, manifest.get("param_edits"))
    if p_ok or p_failed:
        notes.append("%d feature parameter(s) restored" % p_ok)
    if p_failed:
        notes.append("%d feature parameter(s) could NOT be restored" % p_failed)

    ok_backup, msg_backup = backup_copy.delete_backup(
        design, manifest.get("backup_token"))
    notes.append("backup copy deleted" if ok_backup else msg_backup)

    # v3: purge the tool's FE_SO_* appearances ONLY once every face colour was
    # actually reset. Attempting it while a face still carries the appearance
    # can only raise "the material is in use" -- an expected outcome, not a bug.
    # Whatever is still referenced is remembered and retried on the next undo.
    purge_names = list(manifest.get("appearance_names") or [])
    for nm in pending:
        if nm not in purge_names:
            purge_names.append(nm)
    if failed:
        cfg["pending_appearance_purge"] = purge_names
        notes.append("appearance purge deferred (%d face colour(s) unreset)"
                     % failed)
        slog.log('undo: purge deferred, %d colour(s) could not be reset' % failed)
    elif purge_names:
        _purged, remaining = modify_engine.purge_status_appearances(
            design, purge_names)
        cfg["pending_appearance_purge"] = remaining
        if remaining:
            notes.append("%d appearance(s) still in use, will retry on the "
                         "next undo" % len(remaining))
    else:
        cfg["pending_appearance_purge"] = []

    cfg["last_run"] = {}
    save_config(cfg)

    msg = 'Surface Offset undo: ' + '; '.join(notes)
    slog.log(msg)
    ui.statusMessage = msg
    adsk.doEvents()
    if not (ok_group and ok_backup) or p_failed:
        try:
            ui.messageBox(msg + '\n\nFull log: ' + slog.log_path(),
                          'Surface Offset - Undo Last Run')
        except Exception:
            slog.log_exc('_do_undo_last report')


def _log_plan(targets, preview):
    """Record the per-face planned offsets (grouped) for the run/preview.

    Deliberately NOT written into the dialog's readout textbox: writing a command
    input from inside executePreview can re-enter inputChanged -> executePreview.
    The dialog's own readout already shows the planned deltas per set / global
    coating (computed without touching geometry); this goes to the log and the
    status bar instead.
    """
    try:
        head = 'PREVIEW plan' if preview else 'Run plan'
        by_kind = {}
        for t in targets:
            key = (t.get("feature_kind", "face"),
                   round(float(t.get("offset_mm", 0.0)), 5))
            by_kind[key] = by_kind.get(key, 0) + 1
        slog.log('%s: %d surface(s) in %d offset group(s)'
                 % (head, len(targets), len(by_kind)))
        for (kind, off), n in sorted(by_kind.items(), key=lambda kv: -kv[1]):
            slog.log('  plan: %d x %s -> %+0.5f mm per surface' % (n, kind, off))
    except Exception:
        slog.log_exc('_log_plan')


def _body_identity_tokens(body):
    """Every entityToken that can name ``body`` (proxy and native) -- v6 fix 4."""
    toks = []
    for obj in (body, getattr(body, 'nativeObject', None)):
        if obj is None:
            continue
        try:
            tok = obj.entityToken
        except Exception:
            continue
        if tok and tok not in toks:
            toks.append(tok)
    return toks


def _resolve_auto_entity(ent, tag='resolve'):
    """Resolve an Automatic-mode pick to (component, occurrence, body_scope).

    v6 fix 4. The selection input now accepts SolidBodies so the model can be
    picked straight from the viewport, and a body has to become one of two very
    different things:

      * a body in a SINGLE-body component IS that component -- resolve to the
        component (and the body's occurrence, if it has one) and let the run
        proceed exactly as a browser pick would;
      * a body in a MULTI-body component must NOT drag its siblings in, so the
        component is still the feature/edit container but the auto face pool is
        SCOPED to that body.

    ``body_scope`` is None for a component pick and the BRepBody otherwise. The
    decision is logged either way -- picking one body of a multi-body part and
    silently getting all of them would be the worst possible surprise.
    """
    if ent is None:
        return (None, None, None)
    body = None
    try:
        body = adsk.fusion.BRepBody.cast(ent)
    except Exception:
        slog.log_exc('_resolve_auto_entity BRepBody.cast')
    if body is not None:
        comp = None
        occ = None
        try:
            comp = body.parentComponent
        except Exception:
            slog.log_exc('_resolve_auto_entity parentComponent')
        try:
            occ = body.assemblyContext
        except Exception:
            slog.log_exc('_resolve_auto_entity assemblyContext')
        count = 0
        try:
            count = comp.bRepBodies.count if comp is not None else 0
        except Exception:
            slog.log_exc('_resolve_auto_entity bRepBodies.count')
        scope = ui_logic.body_pick_scope(count)
        name = '?'
        comp_name = '?'
        try:
            name = body.name
        except Exception:
            pass
        try:
            comp_name = comp.name if comp is not None else '?'
        except Exception:
            pass
        if scope == ui_logic.BODY_PICK_COMPONENT:
            slog.log('%s: body %r picked -- component %r holds %d body(ies), '
                     'resolving to the WHOLE COMPONENT'
                     % (tag, name, comp_name, count))
            _auto_component_pick["body"] = None
            _auto_component_pick["scope"] = ui_logic.BODY_PICK_COMPONENT
            return (comp, occ, None)
        slog.log('%s: body %r picked -- component %r holds %d body(ies), '
                 'scoping the run to THAT BODY only'
                 % (tag, name, comp_name, count))
        _auto_component_pick["body"] = body
        _auto_component_pick["scope"] = ui_logic.BODY_PICK_BODY
        return (comp, occ, body)

    _auto_component_pick["body"] = None
    _auto_component_pick["scope"] = ui_logic.BODY_PICK_COMPONENT
    try:
        if hasattr(ent, 'component'):
            return (ent.component, ent, None)        # Occurrence
    except Exception:
        slog.log_exc('_resolve_auto_entity occurrence')
    try:
        design = adsk.fusion.Design.cast(app.activeProduct)
        if design is not None and ent.objectType == design.rootComponent.objectType:
            return (ent, None, None)                 # a Component (root)
    except Exception:
        slog.log_exc('_resolve_auto_entity root component')
    return (None, None, None)


def _resolve_component(inputs, mode):
    """Return (component, occurrence_or_None, body_scope_or_None) for the run."""
    design = adsk.fusion.Design.cast(app.activeProduct)
    if mode == 'Automatic':
        ent = None
        sel = inputs.itemById('auto_component')
        if sel and sel.selectionCount >= 1:
            ent = sel.selection(0).entity
        else:
            # v4 item 4: the viewport highlight was dropped after the pick, which
            # on some builds also empties the input. The stored occurrence (or
            # its token) is the authoritative record of what the user chose.
            ent = _auto_component_pick.get("entity")
            token = _auto_component_pick.get("token")
            if token:
                try:
                    ents = design.findEntityByToken(token)
                    if ents:
                        ent = ents[0]
                except Exception:
                    slog.log_exc('_resolve_component findEntityByToken')
            if ent is not None:
                slog.log('_resolve_component: using the stored component pick '
                         '(selection input is empty)')
        if ent is not None:
            return _resolve_auto_entity(ent, tag='_resolve_component')
        return (None, None, None)
    # Semi-automatic: derive from the faces in the saved sets.
    for s in _session_sets:
        for f in s["faces"]:
            try:
                return (f.body.parentComponent, None, None)
            except Exception:
                slog.log_exc('_resolve_component from set face')
                continue
    # Fallback to the active component if sets exist but bodies unreachable.
    if _session_sets:
        try:
            return (design.activeComponent, None, None)
        except Exception:
            slog.log_exc('_resolve_component activeComponent fallback')
            return (None, None, None)
    return (None, None, None)


def _resolve_set_faces(design, s):
    """B4: re-resolve a saved set's faces from their stored entityTokens.

    Faces stored at selection time go STALE after ensure_backup's
    addNewComponentCopy recompute; iterating the proxies then reads defaults and
    silently drops the face (un-compensated surface ships). Re-resolving from the
    tokens at execute time avoids that. Returns (faces, unresolved_count).
    """
    faces = []
    unresolved = 0
    tokens = s.get("tokens") or []
    stored = s.get("faces") or []
    if tokens:
        for i, tok in enumerate(tokens):
            face = mv.reresolve_face(design, tok, None) if tok else None
            if face is None and i < len(stored):
                face = stored[i]          # last-resort fallback to the proxy
            if face is None:
                unresolved += 1
            else:
                faces.append(face)
    else:
        faces = list(stored)              # older set with no captured tokens
    return (faces, unresolved)


def _face_identity_tokens(face):
    """Every entityToken that can legitimately name ``face`` (v5 fix 1).

    A face reached through an occurrence PROXY and the same face reached
    natively inside its component carry DIFFERENT entityTokens. Whichever one a
    comparison happens to hold, matching on the whole identity set makes the
    answer the same.
    """
    toks = []
    for obj in (face, getattr(face, 'nativeObject', None)):
        if obj is None:
            continue
        try:
            tok = obj.entityToken
        except Exception:
            continue
        if tok and tok not in toks:
            toks.append(tok)
    return toks


def _claimed_face_tokens(design):
    """Current entityTokens of every face held by a saved set (v5 fix 1).

    ROUND-4 BUG. Sets store the token captured when the user picked the face.
    Between that pick and the run the model changes -- an earlier run's offset
    features RECREATE faces, and ensure_backup's addNewComponentCopy forces a
    recompute -- so the stored token no longer names anything, and the auto pass
    compared live tokens against dead ones: 'auto: 73 recognised face(s), 0
    excluded as set-claimed' while Set 1 held one of those 73. The bore was then
    coated by the global pass AND processed by the set (double-processed, and it
    showed RED).

    Fix: re-resolve every stored token to the CURRENT face first, then claim
    that face's whole identity set (native and proxy) plus the stored token
    itself (harmless if dead, correct if the model never moved).
    """
    tokens = set()
    for s in _session_sets:
        name = s.get("name", "set")
        stored = s.get("tokens") or []
        for tok in stored:
            if tok:
                tokens.add(tok)
        try:
            faces, unresolved = _resolve_set_faces(design, s)
        except Exception:
            slog.log_exc('_claimed_face_tokens resolve %s' % name)
            continue
        live = 0
        for face in faces:
            ids = _face_identity_tokens(face)
            if ids:
                live += 1
            tokens.update(ids)
        slog.log('set_faces[%s]: %d stored token(s) -> %d live face(s) '
                 '(%d unresolved), %d claim token(s) total'
                 % (name, len(stored), live, unresolved, len(tokens)))
    return tokens


def _face_in_body_scope(face, scope_ids):
    """True when ``face`` belongs to the body-scope identified by ``scope_ids``.

    Both sides are matched on the whole identity set (native + proxy tokens) for
    the same reason _face_identity_tokens exists: which token an object reports
    depends on whether it was reached through an occurrence. An unreadable body
    is treated as OUT of scope -- narrowing wrongly leaves a face un-adjusted
    (visible, recoverable), widening wrongly edits geometry the user excluded.
    """
    try:
        body = face.body
    except Exception:
        slog.log_exc('_face_in_body_scope face.body')
        return False
    if body is None:
        return False
    return bool(set(_body_identity_tokens(body)) & scope_ids)


def _build_all_targets(design, inputs, mode, component, feature_index,
                       body_scope=None):
    """Return (targets, orange, warnings, error_faces, kept_constant, guard_faces).

    v2 item 2 -- MODE SEMANTICS:
      AUTOMATIC      global coating + overall tolerance over every auto-recognised
                     face, EXCEPT faces claimed by an explicit set (those are
                     removed from the global pool and use their set assignment).
                     The set loop below then runs for BOTH modes.
      SEMI-AUTOMATIC set faces ONLY -- the global pass is skipped entirely.

    v6 fix 4: ``body_scope`` is a BRepBody when the user picked one body of a
    MULTI-body component in the viewport. The global pass is then restricted to
    that body's faces. Explicit sets are unaffected -- the user selected those
    faces by hand and meant them.
    """
    targets = []
    orange = []
    warnings = []
    error_faces = []
    kept_constant = []
    guard_faces = []            # v4: refused by the nominal-mismatch guard (RED)
    ignore_dense = bool(inputs.itemById('ignore_dense_small').value) \
        if inputs.itemById('ignore_dense_small') else True
    small_len_mm = _mm(inputs, 'small_len')
    small_area_cm2 = (small_len_mm / 10.0) ** 2
    dense_count = int(_raw(inputs, 'dense_count', 12))
    overall_tol_mm = _mm(inputs, 'overall_tol')

    def _emit_target(face, assign):
        """Solve one face; route to targets / errors / skip. Returns nothing."""
        target, result = build_target_for_face(
            design, face, assign, feature_index, overall_tol_mm=overall_tol_mm)
        tag = _warning_tag(assign)
        if target is None:
            if result and result.get("nominal_mismatch"):
                # v4 item 2: refused before any geometry was touched. RED so the
                # face is as visible as a verification failure would have been.
                warnings.append(ui_logic.tagged_warning(
                    tag, "RED %s not adjusted: %s (offset %+0.3f mm refused)"
                    % (result.get("feature_kind", "face"),
                       result["nominal_mismatch"],
                       result.get("planned_offset_mm", 0.0))))
                guard_faces.append(face)
            elif result and result.get("error"):
                warnings.append(ui_logic.tagged_warning(
                    tag, "ERR bad tolerance entry: %s" % result["error"]))
                error_faces.append(face)
            return
        if abs(target["offset_mm"]) < _SKIP_OFFSET_MM:
            # C9b: below the verification epsilon it would build but measure as
            # ~0 (a false GREEN no-op) -- skip it honestly.
            slog.log('skip: %s offset %.6f mm below the %.6f mm epsilon'
                     % (target.get("feature_kind", "face"), target["offset_mm"],
                        _SKIP_OFFSET_MM))
            return
        # v2: with overall tolerance 0 (the new default) the "band exceeded"
        # warning fires on every coated face against a zero-width band, which is
        # noise rather than information -- suppress it there.
        suppressed = ui_logic.band_warning_suppressed(assign.get("tol_type"),
                                                      overall_tol_mm)
        if result and result.get("warning"):
            if not suppressed:
                warnings.append(ui_logic.tagged_warning(tag, result["warning"]))
                # v7 item 2: the face WILL be offset, but it carries a
                # tolerance-feasibility warning -- paint it MAGENTA rather than
                # green so the warning has somewhere visible to live. Set only
                # for a warning the user actually sees; a suppressed one is noise
                # and must not colour anything.
                target["tol_warning"] = True
        elif result and result.get("note"):
            # v6 fix 2: fits, but with under half the band to spare. INFO, not a
            # warning -- the run is fine and nothing needs changing (and so it
            # does NOT turn the face magenta).
            if not suppressed:
                warnings.append(ui_logic.tagged_warning(tag, result["note"]))
        targets.append(target)

    # Faces claimed by an explicit set NEVER also take the global coating.
    # v5 fix 1: compare CURRENT identities on both sides, not the tokens the
    # sets captured at pick time (which go stale the moment the model changes).
    set_tokens = _claimed_face_tokens(design)

    if ui_logic.global_applies(mode):
        cf_behavior = _dd_value(inputs, 'cf_behavior', 'Adjust like everything else')
        include_cf = (cf_behavior == 'Adjust like everything else')
        keep_constant = (cf_behavior == 'Keep constant size')   # C8
        assign = _auto_assign(inputs)
        slog.log('auto: global assignment %s' % _assign_summary(assign))
        recs = classify.auto_recognise(component, small_area_cm2, dense_count,
                                       include_chamfer_fillet=include_cf)
        # v6 fix 4: restrict the global pool to the picked body, if any.
        scope_ids = set(_body_identity_tokens(body_scope)) if body_scope else None
        out_of_scope = 0
        claimed = 0
        for rec in recs:
            face = rec["face"]
            if rec["kind"] not in ("cylinder", "cone", "plane"):
                continue
            if scope_ids is not None and not _face_in_body_scope(face, scope_ids):
                out_of_scope += 1
                continue
            face_ids = _face_identity_tokens(face)
            rec_tok = rec.get("token")
            if rec_tok and rec_tok not in face_ids:
                face_ids.append(rec_tok)
            if ui_logic.plan_face_scope_multi(
                    mode, face_ids, set_tokens) == ui_logic.SCOPE_SET:
                claimed += 1        # handled by the set loop below
                continue
            if rec.get("skip_reason") == "chamfer_fillet_ignored":
                # C8: "Keep constant size" is NOT the same as "Ignore" -- it is a
                # deliberate no-adjust that must be REPORTED (documented choice:
                # implemented as skip-adjustment-but-note).
                if keep_constant:
                    kept_constant.append(face)
                continue
            # C4: dense/small ORANGE-skip applies in AUTOMATIC mode only.
            if ignore_dense and (rec["small"] or rec["dense"]):
                orange.append(face)
                continue
            _emit_target(face, assign)
        slog.log('auto: %d recognised face(s), %d excluded as set-claimed '
                 '(%d claim token(s) from %d set(s))'
                 % (len(recs), claimed, len(set_tokens), len(_session_sets)))
        if scope_ids is not None:
            slog.log('auto: body scope active -- %d face(s) skipped as '
                     'belonging to a sibling body' % out_of_scope)
        if _session_sets and not claimed:
            warnings.append(
                "WARN 0 auto faces matched a saved set: global coating and "
                "set(s) may BOTH have applied (see log set_faces lines)")

    # Explicit sets run in BOTH modes (in Automatic they OVERRIDE the global
    # coating on their faces). Explicit selections are HONORED even when
    # dense/small (C4): the user picked them on purpose.
    for s in _session_sets:
        assign = s["assign"]
        # v4 item 1c: log the set's FULL stored assignment before it targets
        # anything. Round 3 only became diagnosable after the fact because the
        # log showed the resulting offset but never the nominal that produced it.
        slog.log('set: %s -- %d stored face(s) -- %s'
                 % (s.get("name", "set"),
                    len(s.get("tokens") or s.get("faces") or []),
                    _assign_detail(assign)))
        # v3: tolerance None + coating (none) contributes nothing. Sets built in
        # this session are rejected at Add time, but a set can still reach here
        # empty (older session data / a future import path), so guard it.
        if ui_logic.assignment_is_empty(assign.get("tol_type"),
                                        assign.get("coating_key")):
            warnings.append("WARN %s skipped: no tolerance and no coating"
                            % s.get("name", "set"))
            continue
        faces, unresolved = _resolve_set_faces(design, s)
        if unresolved:
            warnings.append("WARN %s: %d face(s) unresolved, skipped"
                            % (s.get("name", "set"), unresolved))
        for face in faces:
            rec = classify.classify_face(face, feature_index, small_area_cm2,
                                         dense_count)
            if rec["small"] or rec["dense"]:
                # Emitted per face on purpose: compress_warnings collapses the
                # repeats to one row with an "x<n>" count in the summary.
                warnings.append("INFO %s: adjusting an explicitly-selected "
                                "dense/small face" % s.get("name", "set"))
            _emit_target(face, assign)
    return (targets, orange, warnings, error_faces, kept_constant, guard_faces)


def _report(summary, warnings):
    # v6 fix 5: the version leads the summary so a stale add-in load is visible
    # in the status bar / summary box without opening the log.
    # v7 item 2: the counts are now a COLOUR LEGEND ("green=70 magenta-warn=2
    # red=0 yellow=1"), so the number next to a colour is the number of faces
    # wearing it -- previously the summary said "70 ok" while two of those faces
    # were painted a colour the summary never mentioned.
    msg = "%s done: %s" % (CMD_TITLE, ui_logic.format_status_summary(summary))
    ui.statusMessage = msg
    adsk.doEvents()

    # v7 item 3: identical warnings are collapsed to one row with an "x<n>"
    # count instead of one paragraph per face.
    uniq = ui_logic.compress_warnings(warnings)
    # A SINGLE non-blocking summary box only if there are reds, errors, magenta
    # warns or warnings.
    if (summary.get("red") or summary.get("error") or summary.get("warn")
            or uniq):
        detail = [msg, ui_logic.STATUS_LEGEND, ""]
        if uniq:
            detail.append("Warnings:")
            detail.extend("  - " + w for w in uniq[:30])
            if len(uniq) > 30:
                detail.append("  ... and %d more (see the log)" % (len(uniq) - 30))
        detail.append("")
        detail.append("Full diagnostic log: " + slog.log_path())
        try:
            ui.messageBox('\n'.join(detail), 'Surface Offset')
        except Exception:
            slog.log_exc('_report messageBox')


def _persist(inputs):
    # Retained CUSTOM values must not be overwritten by the read-only mirror of a
    # standard preset (v2 item 3), so they come from _custom_retain, which is only
    # updated while the fields are actually editable.
    prev = load_config()
    retain_set = _custom_retain.get("set", {})
    retain_auto = _custom_retain.get("auto", {})
    cfg = {
        "mode": _dd_value(inputs, 'mode', 'Semi-automatic'),
        # v3: "(none)" is a first-class choice and must round-trip.
        "coating_key": (_coating_key_for_name(
            _dd_value(inputs, 'coating_key', '')) or _NO_COATING),
        "custom_thickness_mm": retain_set.get(
            "thickness_mm", prev.get("custom_thickness_mm", 0.025)),
        "custom_tol_mm": retain_set.get(
            "tol_mm", prev.get("custom_tol_mm", 0.005)),
        "custom_fraction": retain_set.get(
            "fraction", prev.get("custom_fraction", 0.5)),
        "auto_coating_key": _coating_key_for_name(
            _dd_value(inputs, 'auto_coating_key', '')),
        "auto_custom_thickness_mm": retain_auto.get(
            "thickness_mm", prev.get("auto_custom_thickness_mm", 0.025)),
        "auto_custom_tol_mm": retain_auto.get(
            "tol_mm", prev.get("auto_custom_tol_mm", 0.005)),
        "auto_custom_fraction": retain_auto.get(
            "fraction", prev.get("auto_custom_fraction", 0.5)),
        "cf_behavior": _dd_value(inputs, 'cf_behavior', 'Adjust like everything else'),
        "ignore_dense_small": _bool(inputs, 'ignore_dense_small', True),
        "small_len_mm": _mm(inputs, 'small_len'),
        "dense_count": int(_raw(inputs, 'dense_count', 12)),
        "overall_tol_mm": _mm(inputs, 'overall_tol'),
        "tol_type": _dd_value(inputs, 'tol_type', ui_logic.TOL_NONE),
        "entry_mode": _dd_value(inputs, 'entry_mode', 'plus/minus'),
        "nominal_mm": _mm(inputs, 'nominal'),
        ui_logic.PERFACE_KEY: _bool(inputs, 'nominal_mode_perface', False),
        "val_a_mm": _mm(inputs, 'val_a'),           # C9a: persist asym limits
        "val_b_mm": _mm(inputs, 'val_b'),
        "val_sym_mm": _mm(inputs, 'val_sym'),       # v3: persist symmetric value
        "iso_code": inputs.itemById('iso_code').value if inputs.itemById('iso_code') else "25 H7",
        "permissive_tangency": _bool(inputs, 'permissive_tangency', False),
        "show_preview": _bool(inputs, 'show_preview', False),
        # The run manifest survives a settings save (it is written by the run).
        "last_run": prev.get("last_run", {}),
        "pending_appearance_purge": prev.get("pending_appearance_purge", []),
    }
    save_config(cfg)


def command_destroy(args: adsk.core.CommandEventArgs):
    global local_handlers, _session_sets
    # v3: a cancelled dialog must not leave a preview's status colours behind.
    # Appearances are not features, so nothing rolls them back for us.
    try:
        design = adsk.fusion.Design.cast(app.activeProduct)
        if design is not None:
            modify_engine.restore_preview_appearances(design)
    except Exception:
        slog.log_exc('command_destroy restore preview appearances')
    local_handlers = []
    _session_sets = []
    _auto_component_pick.update(token="", entity=None, cleared_for="",
                                body=None, scope="")
    _value_commit_cache.clear()
    slog.log('%s command_destroy' % CMD_TITLE)
