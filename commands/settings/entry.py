import json
import adsk.core, adsk.fusion, adsk.cam, traceback
import os
from ...lib import fusion360utils as futil
from ... import config
from ... import shared_state
from ..genPanels import entry as genPanels
from . import icon_paths
import time
import random
from typing import List
import math

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Settings'
CMD_NAME = 'Fusion Essentials Settings'
CMD_Description = 'Change the settings and default behavior of Fusion Essentials'
IS_PROMOTED = True

WORKSPACE_ID = 'FusionSolidEnvironment'
PANEL_ID = config.tools_panel_id
COMMAND_BESIDE_ID = ''

ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

# This file is <addin_root>/commands/settings/entry.py, so the add-in root is three levels up. Every
# stored img_path is repaired against it, because a settings file written before the add-in folder
# moved still points at the OLD absolute location (see icon_paths).
ADDIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_ICON_FOLDER = os.path.join(ADDIN_ROOT, 'commands', 'resources', 'default', '')

MODULE_PREFIX = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_'

# Local list of event handlers used to maintain a reference so
# they are not released and garbage collected.
local_handlers = []

running_commands = []
current_commands = []

def start(commands: List):
    cmd_def = ui.commandDefinitions.addButtonDefinition(CMD_ID, CMD_NAME, CMD_Description, ICON_FOLDER)
    futil.add_handler(cmd_def.commandCreated, command_created)
    # Settings is workspace-agnostic: place it in the add-in panel in both Design and Manufacture.
    genPanels.add_command_control(cmd_def, is_promoted=IS_PROMOTED, cam=True)
    feature_settings = shared_state.load_settings("FEATURE_ENABLEMENT")
    for command in commands:
        name = command.CMD_ID.replace(" ", "_")
        entry = feature_settings.get(name)
        if isinstance(entry, dict):
            if entry.get("default"):
                try:
                    command.start()
                    running_commands.append(command)
                except:
                    command.stop()

    current_commands = commands
    

def stop():
    for command in running_commands:
        command.stop()

    running_commands.clear()
    current_commands.clear()
    # Remove the Settings control from every add-in panel it was placed in (Design + Manufacture).
    genPanels.remove_command_control(CMD_ID, cam=True)
    command_definition = ui.commandDefinitions.itemById(CMD_ID)
    if command_definition:
        command_definition.deleteMe()

def correct_path_relative(path: str) -> str:
    """Rebase a stored icon folder onto THIS install, falling back to one that exists.

    The last 'commands' segment is the split point, exactly as before - but on the path SEGMENT, so
    a path stored with either separator repairs on either platform, and the result is verified on
    disk. Handing Fusion a resource folder that does not exist is what makes the whole dialog fail
    to open, so an unverifiable path becomes the add-in's own default icon instead.
    """
    return icon_paths.repair_icon_path(path, ADDIN_ROOT, DEFAULT_ICON_FOLDER)

def command_created(args):
    try:
        event_args = adsk.core.CommandCreatedEventArgs.cast(args)
        cmd = event_args.command
        inputs = cmd.commandInputs

        # Load all module settings
        all_module_settings = shared_state.get_all_module_settings()

        # make sure the "FEATURE_ENABLEMENT" settings are the first tab. It is written at import
        # time by commands/__init__.py, but a settings file truncated by a crash can be missing it -
        # that must cost the user that one tab, not the whole dialog.
        feature_enablement = all_module_settings.pop("FEATURE_ENABLEMENT", None)
        if feature_enablement is not None:
            all_module_settings = {"FEATURE_ENABLEMENT": feature_enablement, **all_module_settings}

        # Create a tab for each module. Each tab is built independently: one module whose stored
        # block is malformed (no settings dict, a setting with no label/default) loses ITS tab and is
        # logged, instead of raising out of the handler and leaving the user with a traceback box
        # and no settings at all.
        for module_id, module_data in all_module_settings.items():
            try:
                if not isinstance(module_data, dict) or not isinstance(module_data.get("settings"), dict):
                    futil.log(f'{CMD_NAME}: skipping malformed settings block for {module_id!r}')
                    continue

                tabCmdInput = inputs.addTabCommandInput(module_id, module_data.get("name", module_id), correct_path_relative(module_data.get("img_path", "")))

                for setting_key, setting_metadata in module_data["settings"].items():
                    if not isinstance(setting_metadata, dict):
                        continue
                    setting_type = setting_metadata.get("type")
                    label = setting_metadata.get("label", setting_key)

                    if setting_type == "button" or setting_type == "checkbox":
                        tabCmdInput.children.addBoolValueInput(setting_key, label, setting_type == "checkbox", "", bool(setting_metadata.get("default", False)))

                    elif setting_type == "dropdown":
                        dropdown = tabCmdInput.children.addDropDownCommandInput(setting_key, label, adsk.core.DropDownStyles.TextListDropDownStyle)
                        for option in setting_metadata.get("options", []):
                            dropdown.listItems.add(option, option == setting_metadata.get("default"))

                    elif setting_type == "text":
                        # A free-text value (e.g. the MCP server's bearer token): shown so the user can
                        # copy it into a client config, and editable so they can paste their own.
                        tabCmdInput.children.addStringValueInput(setting_key, label, str(setting_metadata.get("default", "")))

                    # You can add support for more types as needed
            except Exception:
                futil.log(f'{CMD_NAME}: settings tab {module_id!r} failed to build\n' + traceback.format_exc())

        futil.add_handler(args.command.inputChanged, input_changed_handler, local_handlers=local_handlers)

    except:
        ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))

def input_changed_handler(args: adsk.core.InputChangedEventArgs):
    try:
        changed_input = args.input

        # Assuming the id of the input matches the key in your settings
        setting_key = changed_input.id

        # Retrieve the module based on the parent (the tab) of the changed input
        if changed_input.parentCommandInput is None: # sometimes this is none for no good reason, Valve pls fix
            return
        module_name = changed_input.parentCommandInput.id

        # Load the existing settings for the module
        module_settings = shared_state.load_settings(module_name)

        # Depending on the type of input, you can get the value differently
        if isinstance(changed_input, adsk.core.DropDownCommandInput):
            selected_item = changed_input.selectedItem
            if selected_item:
                module_settings[setting_key]["default"] = selected_item.name

        elif isinstance(changed_input, adsk.core.StringValueCommandInput):
            module_settings[setting_key]["default"] = changed_input.value

        elif isinstance(changed_input, adsk.core.BoolValueCommandInput):
            module_settings[setting_key]["default"] = changed_input.value
            # check if it was a feature enablement setting

            # Realtime enable and disable doesn't work but this works fine for now
            # if module_name == "FEATURE_ENABLEMENT":
            #     # if it was, we need to start or stop the command based on the new value
            #     for command in current_commands:
            #         if command.CMD_ID.replace(" ", "_") == setting_key:
            #             if changed_input.value:
            #                 command.start()
            #                 running_commands.append(command)
            #             else:
            #                 command.stop()
            #                 running_commands.remove(command)

        # Save the modified settings back
        shared_state.save_settings(module_name, module_settings)

    except:
        ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))