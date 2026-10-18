# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Setup Sheets command: capture CAM setups and export a setup sheet (clipboard, Obsidian, PDF).

Migrated from the standalone P3D "SetupSheets" add-in. This module is the Fusion-side wiring; the
pipeline it drives (cam_data, viewport, tool_renderer, markdown_writer, pdf_writer, clipboard,
formatters, sheet_data) came across unchanged apart from its imports.

WHERE THE BUTTONS LIVE
    In the Fusion-Essentials tab of the Manufacture workspace, in a "Setup Sheets" panel of its own,
    beside the add-in's other CAM tools. (The standalone add-in put them in a shared P3DTools tab; a
    panel left there by an earlier version is removed at start, and the tab with it once empty.)
    The command ids are still the standalone add-in's P3D_SetupSheets_* ids, so the standalone add-in
    must be turned off before this one runs - two add-ins cannot own the same command definition id.

WHAT DID CHANGE
    - Settings moved from the standalone add-in's config/defaults.json + config/user_settings.json
      to one Fusion-Essentials side-file (settings_store.py). Key names and types are identical.
    - The standalone add-in's loader.py (a UNC-path workaround) is gone; the modules are an ordinary
      package now and use ordinary relative imports.
    - start()/stop() replace run()/stop(context), so the shared Settings dialog can enable and
      disable this feature like every other command.

DEFENSIVE BY DESIGN
    start() must never take the whole add-in down with it: a missing CAM workspace (a licence
    without Manufacture) is reported and skipped, not raised.
"""

import os
import traceback

import adsk.core

from ...lib import fusion360utils as futil
from ... import config
from . import generate_cmd
from . import settings_cmd

app = adsk.core.Application.get()
ui = app.userInterface

#: The module's feature-enablement key in the shared Settings dialog. Namespaced like every other
#: command's; it is a settings key, not a Fusion command id (those are preserved below).
CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_setupSheets'
CMD_NAME = 'Setup Sheets'
CMD_Description = (
    'Capture CAM setup images, tool lists and operation data, and publish them as a setup sheet - '
    'to the clipboard, to an Obsidian vault as markdown, and optionally as a PDF.'
)
IS_PROMOTED = True

# Preserved verbatim from the standalone add-in so the user's existing toolbar layout still matches.
GENERATE_CMD_ID = 'P3D_SetupSheets_Generate'
GENERATE_CMD_NAME = 'Generate Setup Sheet'
GENERATE_CMD_Description = 'Capture and export a setup sheet for the selected setups.'
SETTINGS_CMD_ID = 'P3D_SetupSheets_Settings'
SETTINGS_CMD_NAME = 'Setup Sheet Settings'
SETTINGS_CMD_Description = 'Configure output paths, toggles, and preferences.'

WORKSPACE_ID = 'CAMEnvironment'
# The Fusion-Essentials tab in Manufacture (created by genPanels before any command starts).
TAB_ID = config.cam_tab_id
PANEL_ID = f'{config.ADDIN_NAME}_setupSheets_panel'
PANEL_NAME = 'Setup Sheets'

# Where the standalone add-in (and the first migrated version) put the buttons.
LEGACY_TAB_ID = 'P3DToolsTab'
LEGACY_PANEL_ID = 'P3D_SetupSheetsPanel'

_RESOURCES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources')
GENERATE_ICON_FOLDER = os.path.join(_RESOURCES, 'generate')
SETTINGS_ICON_FOLDER = os.path.join(_RESOURCES, 'settings')

#: Command-created handlers, held so Fusion does not garbage-collect them mid-session.
local_handlers = []


def start():
    """Create the two command definitions and place them in the Fusion-Essentials Setup Sheets panel."""
    try:
        panel = _ensure_panel()
        if panel is None:
            return

        generate_def = _ensure_definition(
            GENERATE_CMD_ID, GENERATE_CMD_NAME, GENERATE_CMD_Description, GENERATE_ICON_FOLDER)
        generate_cmd.register_generate_command(generate_def, local_handlers)
        _place(panel, generate_def)

        settings_def = _ensure_definition(
            SETTINGS_CMD_ID, SETTINGS_CMD_NAME, SETTINGS_CMD_Description, SETTINGS_ICON_FOLDER)
        settings_cmd.register_settings_command(settings_def, local_handlers)
        _place(panel, settings_def)
    except Exception:
        futil.handle_error(f'{CMD_NAME}.start')


def stop():
    """Remove the panel's controls and the panel. The tab belongs to genPanels, which removes it."""
    try:
        workspace = ui.workspaces.itemById(WORKSPACE_ID)
        if workspace is not None:
            tab = workspace.toolbarTabs.itemById(TAB_ID)
            panel = tab.toolbarPanels.itemById(PANEL_ID) if tab is not None else None
            if panel is not None:
                for i in range(panel.controls.count - 1, -1, -1):
                    panel.controls.item(i).deleteMe()
                panel.deleteMe()

        for cmd_id in (GENERATE_CMD_ID, SETTINGS_CMD_ID):
            definition = ui.commandDefinitions.itemById(cmd_id)
            if definition:
                definition.deleteMe()
    except Exception:
        futil.handle_error(f'{CMD_NAME}.stop')
    finally:
        local_handlers.clear()


# ---------------------------------------------------------------------------
# UI helpers
# ---------------------------------------------------------------------------
def _ensure_panel():
    """The Setup Sheets panel in the Fusion-Essentials Manufacture tab, creating it if absent.

    Returns None when the Manufacture workspace (or the add-in's tab in it) does not exist - a
    Fusion licence without CAM; the feature is then unavailable, reported once rather than raised.
    """
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    if workspace is None:
        futil.log(f'{CMD_NAME}: the Manufacture workspace is not available - buttons not created',
                  force_console=True)
        return None
    _remove_legacy_panel(workspace)
    tab = workspace.toolbarTabs.itemById(TAB_ID)
    if tab is None:
        futil.log(f'{CMD_NAME}: the Fusion-Essentials Manufacture tab is missing - buttons not created',
                  force_console=True)
        return None
    return tab.toolbarPanels.itemById(PANEL_ID) or tab.toolbarPanels.add(
        PANEL_ID, PANEL_NAME, '', False)


def _remove_legacy_panel(workspace):
    """Drop a Setup Sheets panel an earlier version left in the shared P3DTools tab.

    The tab is shared with the user's other P3D add-ins, so it goes only once it holds nothing.
    """
    try:
        tab = workspace.toolbarTabs.itemById(LEGACY_TAB_ID)
        if tab is None:
            return
        panel = tab.toolbarPanels.itemById(LEGACY_PANEL_ID)
        if panel is not None:
            for i in range(panel.controls.count - 1, -1, -1):
                panel.controls.item(i).deleteMe()
            panel.deleteMe()
        if tab.toolbarPanels.count == 0:
            tab.deleteMe()
    except Exception:
        futil.log(f'{CMD_NAME}: could not tidy the old P3DTools panel')


def _ensure_definition(cmd_id, name, description, icon_folder):
    """Reuse an existing definition if one survived a reload, else create it.

    The icon folder is passed only when it really exists - Fusion refuses a definition whose
    resource folder is missing, and a button with no icon is better than no button.
    """
    existing = ui.commandDefinitions.itemById(cmd_id)
    if existing is not None:
        return existing
    resources = icon_folder if os.path.isdir(icon_folder) else ''
    return ui.commandDefinitions.addButtonDefinition(cmd_id, name, description, resources)


def _place(panel, cmd_def):
    """Add the command to the panel unless a reload already left it there."""
    if panel.controls.itemById(cmd_def.id) is None:
        control = panel.controls.addCommand(cmd_def)
        control.isPromoted = IS_PROMOTED
