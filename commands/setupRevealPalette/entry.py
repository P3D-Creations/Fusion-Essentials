import adsk.core, adsk.fusion, traceback
import os
import json
from ...lib import fusion360utils as futil
from ... import config
from ... import shared_state

app = adsk.core.Application.get()
ui: adsk.core.UserInterface = app.userInterface

# CMD_ID doubles as the FEATURE_ENABLEMENT key (added by commands/__init__.py).
# There is no ribbon button for this module -- the palette is shown/hidden
# automatically while the native Setup command is open.
CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Setup_Reveal_Palette'
CMD_NAME = 'Setup Reveal Palette'
CMD_Description = (
    'Dockable palette shown while the Setup command is open. Pick a (possibly '
    'hidden) component to reveal it and all its nested bodies / components / '
    'joint origins so it can be selected for WCS / orientation in the Setup dialog.'
)

# Palette identifiers.
PALETTE_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_setupRevealPalette'
PALETTE_NAME = 'Reveal Component'
_HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', 'palette.html')
# ui.palettes.add() needs a URL, not a raw Windows path: backslashes get
# percent-encoded to %5C -> ERR_INVALID_URL. Build a forward-slash file URL.
PALETTE_HTML = 'file:///' + _HTML_PATH.replace('\\', '/')

# Prefix used by every command this add-in defines. Excluding our own prefix
# keeps sibling modules (Auto-Configure Setup, Auto-Name Setups -- whose ids also
# contain "setup") from triggering the palette.
_ADDIN_PREFIX = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_'.lower()

# ---------------------------------------------------------------------------
# Config (separate JSON, like the other modules). Lets the user tune which
# native commands show the palette without editing code -- previously a broad
# 'setup' substring match also caught the Setup Sheet plugin's window.
# ---------------------------------------------------------------------------
CONFIG_FILE = os.path.join(shared_state.get_settings_directory(), 'SetupRevealPaletteSettings.json')
DEFAULT_CONFIG = {
    # Exact command ids (case-insensitive) that show the palette. 'CreateSetupCmd'
    # is the confirmed new-setup command; the other two are likely edit-setup ids
    # (harmless if they don't exist on this build).
    "trigger_cmd_ids": ["CreateSetupCmd", "EditSetupCmd", "IronSetupCmd"],
    # Command ids containing any of these (ci) NEVER trigger (e.g. Setup Sheet).
    "exclude_substrings": ["sheet"],
    # Optional extra substrings to also match (empty by default to avoid false hits).
    "extra_match_substrings": [],
    # Turn on to log every commandStarting id to the Text Commands palette, so you
    # can discover the exact edit-setup id and add it to trigger_cmd_ids.
    "log_command_ids": False,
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
        futil.log('Setup Reveal Palette: failed to save config\n' + traceback.format_exc())

# Handlers for app/ui-level events live in the futil global list (session-long).
# Command-input local handlers are not used by this module (no dialog).

# ---------------------------------------------------------------------------
# Reveal / restore logic (Fusion-coupled; standalone functions)
# ---------------------------------------------------------------------------
# Module-level history of (object, original_isLightBulbOn) so a reveal can be
# undone by the manual "Restore visibility" button. Accumulates across reveals.
_reveal_history = []


def reveal_occurrence(occ):
    """Turn on the light bulb for `occ`, every ancestor occurrence, and all of
    its nested bodies / child occurrences / joint origins / construction points
    so the occurrence becomes effectively visible (isVisible True) and its
    selectable sub-entities are shown. Returns the number of objects toggled.
    Every toggle is recorded in _reveal_history for restore_visibility()."""
    touched = []

    def on(o):
        try:
            touched.append((o, o.isLightBulbOn))
            o.isLightBulbOn = True
        except:
            pass

    # Ancestors up to the root (an occurrence is only effectively visible when
    # every ancestor in its assembly context is also on).
    a = occ.assemblyContext
    while a:
        on(a)
        a = a.assemblyContext

    def walk(o):
        on(o)
        try:
            for b in o.bRepBodies:
                on(b)
        except:
            pass
        try:
            for j in o.component.jointOrigins:
                on(j)
        except:
            pass
        try:
            for p in o.component.constructionPoints:
                on(p)
        except:
            pass
        try:
            for c in o.childOccurrences:
                walk(c)
        except:
            pass

    walk(occ)
    _reveal_history.extend(touched)
    return len(touched)


def restore_visibility():
    """Restore every object toggled by reveal_occurrence() to its original
    light-bulb state (in reverse order) and clear the history. Returns the
    number of objects restored."""
    n = 0
    for o, v in reversed(_reveal_history):
        try:
            o.isLightBulbOn = v
            n += 1
        except:
            pass
    _reveal_history.clear()
    return n


# ---------------------------------------------------------------------------
# Design helpers / enumeration
# ---------------------------------------------------------------------------
def _get_design(document):
    """Return the Design product for a document, or None. Works regardless of
    the active workspace (e.g. while in the Manufacture/CAM environment)."""
    try:
        if document is None:
            return None
        return adsk.fusion.Design.cast(document.products.itemByProductType('DesignProductType'))
    except:
        return None


def enumerate_components(design):
    """Flat list of every occurrence in the design as
    {'token','name','path','visible'} dicts, for populating the palette list.
    Uses rootComponent.allOccurrences so nested instances are all included."""
    entries = []
    if design is None:
        return entries
    try:
        allo = design.rootComponent.allOccurrences
    except:
        return entries
    for i in range(allo.count):
        try:
            o = allo.item(i)
            entries.append({
                'token': o.entityToken,
                'name': o.name,
                'path': o.fullPathName,
                'visible': o.isVisible,
            })
        except:
            pass
    return entries


# ---------------------------------------------------------------------------
# Palette access / push
# ---------------------------------------------------------------------------
def _get_palette():
    return ui.palettes.itemById(PALETTE_ID)


def _push_components(palette=None):
    """Enumerate the active design and push the component list to the HTML.
    Safe no-op if the palette or design is missing."""
    try:
        palette = palette or _get_palette()
        if palette is None:
            return
        design = _get_design(app.activeDocument)
        data = json.dumps({'components': enumerate_components(design)})
        palette.sendInfoToHTML('setComponents', data)
    except:
        futil.log('Setup Reveal Palette: push components error\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# HTML -> Python
# ---------------------------------------------------------------------------
def palette_incoming(args: adsk.core.HTMLEventArgs):
    """Handle messages sent from the palette HTML via adsk.fusionSendData."""
    try:
        action = args.action
        data = args.data

        if action == 'htmlLoaded':
            # HTML is ready -- push the current component list.
            _push_components()
            args.returnData = 'OK'
            return

        if action == 'refresh':
            _push_components()
            args.returnData = 'OK'
            return

        if action == 'reveal':
            token = data or ''
            design = _get_design(app.activeDocument)
            if design is None:
                args.returnData = 'No design in the active document.'
                return
            occ = None
            try:
                found = design.findEntityByToken(token)
                if found and len(found) > 0:
                    occ = adsk.fusion.Occurrence.cast(found[0])
            except:
                occ = None
            if occ is None:
                args.returnData = 'Could not resolve that component (stale token).'
                _push_components()
                return
            n = reveal_occurrence(occ)
            adsk.doEvents()
            args.returnData = f'Revealed {n} object(s).'
            # Visibility changed -> refresh the list so greyed rows update.
            _push_components()
            return

        if action == 'restore':
            n = restore_visibility()
            adsk.doEvents()
            args.returnData = f'Restored {n} object(s).'
            _push_components()
            return

        # Unknown action -- still return a non-empty string.
        args.returnData = 'OK'
    except:
        futil.log('Setup Reveal Palette: incoming error\n' + traceback.format_exc())
        try:
            args.returnData = 'Error handling request.'
        except:
            pass


# ---------------------------------------------------------------------------
# Setup-command detection (show/hide the palette)
# ---------------------------------------------------------------------------
def _is_setup_cmd(command_id, cfg=None):
    """True when a command should show the palette: a configured exact setup
    create/edit command id. Uses an allowlist (NOT a broad 'setup' substring,
    which also matched the Setup Sheet plugin). Excludes this add-in's own
    commands and any configured exclude substrings."""
    cid = (command_id or '').lower()
    if not cid or cid.startswith(_ADDIN_PREFIX):
        return False
    if cfg is None:
        cfg = load_config()
    for ex in cfg.get('exclude_substrings', []):
        if ex and ex.lower() in cid:
            return False
    if cid in [t.lower() for t in cfg.get('trigger_cmd_ids', [])]:
        return True
    for sub in cfg.get('extra_match_substrings', []):
        if sub and sub.lower() in cid:
            return True
    return False


def on_command_starting(args: adsk.core.ApplicationCommandEventArgs):
    try:
        cfg = load_config()
        if cfg.get('log_command_ids'):
            futil.log('Setup Reveal Palette commandStarting: ' + (args.commandId or ''), force_console=True)
        if not _is_setup_cmd(args.commandId, cfg):
            return
        palette = _get_palette()
        if palette is None:
            return
        # Refresh the list, then show the palette. If the HTML has not loaded
        # yet, making it visible triggers the load -> htmlLoaded handshake,
        # which pushes the list itself.
        _push_components(palette)
        if not palette.isVisible:
            palette.isVisible = True
    except:
        futil.log('Setup Reveal Palette: on_command_starting error\n' + traceback.format_exc())


def on_command_terminated(args: adsk.core.ApplicationCommandEventArgs):
    try:
        if not _is_setup_cmd(args.commandId):
            return
        palette = _get_palette()
        if palette is None:
            return
        # Hide the palette. Deliberately do NOT auto-restore visibility -- the
        # user may want the reveal to persist for the setup they just built;
        # the manual "Restore visibility" button is the way back. (ASSUMPTION.)
        if palette.isVisible:
            palette.isVisible = False
    except:
        futil.log('Setup Reveal Palette: on_command_terminated error\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# Add-in lifecycle
# ---------------------------------------------------------------------------
def start():
    # Ensure the config file exists on first run so its keys are discoverable.
    if not os.path.exists(CONFIG_FILE):
        save_config(load_config())

    # Create the palette (hidden initially) or reuse an existing instance.
    palette = _get_palette()
    if palette is None:
        palette = ui.palettes.add(
            PALETTE_ID,          # id
            PALETTE_NAME,        # displayed name
            PALETTE_HTML,        # html file (absolute path)
            False,               # isVisible (shown on demand by Setup command)
            True,                # showCloseButton
            True,                # isResizable
            360,                 # width (rows wrap below this)
            400,                 # height
        )
        try:
            palette.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateRight
        except:
            pass

    # HTML <-> Python channel.
    futil.add_handler(palette.incomingFromHTML, palette_incoming)

    # Show/hide the palette around the native Setup command (global handlers;
    # cleared by the add-in's own stop()).
    futil.add_handler(ui.commandStarting, on_command_starting)
    futil.add_handler(ui.commandTerminated, on_command_terminated)


def stop():
    try:
        palette = _get_palette()
        if palette is not None:
            palette.deleteMe()
    except:
        futil.log('Setup Reveal Palette: stop error\n' + traceback.format_exc())
    _reveal_history.clear()
