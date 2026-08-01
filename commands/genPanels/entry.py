import adsk.core, adsk.fusion
from ... import config

app = adsk.core.Application.get()
ui = app.userInterface

WORKSPACE_ID = 'FusionSolidEnvironment'

# The add-in's own tab + panel, per workspace it appears in. The Design workspace carries the full
# tool set; the Manufacture (CAM) workspace carries only the workspace-agnostic commands, which opt
# in by passing cam=True to add_command_control. Each entry: (workspace_id, tab_id, tab_name,
# panel_id, panel_name, panel_after).
_ADDIN_PANELS = [
    (WORKSPACE_ID, config.design_tab_id, config.design_tab_name,
     config.tools_panel_id, config.tools_panel_name, config.tools_panel_after),
    (config.cam_workspace_id, config.cam_tab_id, config.cam_tab_name,
     config.cam_panel_id, config.cam_panel_name, config.cam_panel_after),
]


def start():
    for workspace_id, tab_id, tab_name, panel_id, panel_name, panel_after in _ADDIN_PANELS:
        workspace = ui.workspaces.itemById(workspace_id)
        if workspace is None:
            continue                    # a workspace this Fusion build/licence does not have
        tab = workspace.toolbarTabs.itemById(tab_id) or workspace.toolbarTabs.add(tab_id, tab_name)
        if tab.toolbarPanels.itemById(panel_id) is None:
            tab.toolbarPanels.add(panel_id, panel_name, panel_after, False)


def stop():
    for workspace_id, tab_id, _tab_name, panel_id, _panel_name, _after in _ADDIN_PANELS:
        workspace = ui.workspaces.itemById(workspace_id)
        if workspace is None:
            continue
        panel = workspace.toolbarPanels.itemById(panel_id)
        if panel:
            panel.deleteMe()
        tab = workspace.toolbarTabs.itemById(tab_id)
        if tab:
            tab.deleteMe()


# The add-in's own (workspace_id, panel_id) pairs, so a command can place itself into them without
# re-deriving the ids. Design first, then CAM.
def addin_panels(cam: bool = True):
    """Yield (workspace_id, panel_id) for the add-in panels a command should live in.

    cam=False restricts to the Design panel (the modeling-only commands); cam=True also includes the
    Manufacture panel (the workspace-agnostic commands: Settings, Backup Manager, Add-in Manager).
    """
    pairs = [(WORKSPACE_ID, config.tools_panel_id)]
    if cam:
        pairs.append((config.cam_workspace_id, config.cam_panel_id))
    return pairs


def add_command_control(cmd_def, is_promoted: bool = False, cam: bool = True, beside: str = ''):
    """Add a control for cmd_def to each add-in panel (Design, and CAM when cam=True).

    Defensive: a workspace or panel that does not exist is skipped rather than raised, so a command
    still lands in Design even if the CAM panel is somehow absent.
    """
    for workspace_id, panel_id in addin_panels(cam=cam):
        workspace = ui.workspaces.itemById(workspace_id)
        if workspace is None:
            continue
        panel = workspace.toolbarPanels.itemById(panel_id)
        if panel is None:
            continue
        if panel.controls.itemById(cmd_def.id):
            continue                    # already placed (a reload re-running start)
        control = panel.controls.addCommand(cmd_def, beside, False)
        control.isPromoted = is_promoted


def remove_command_control(cmd_id: str, cam: bool = True):
    """Remove a command's control from each add-in panel it was placed in."""
    for workspace_id, panel_id in addin_panels(cam=cam):
        workspace = ui.workspaces.itemById(workspace_id)
        if workspace is None:
            continue
        panel = workspace.toolbarPanels.itemById(panel_id)
        if panel is None:
            continue
        control = panel.controls.itemById(cmd_id)
        if control:
            control.deleteMe()
