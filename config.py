# Application Global Variables
# This module serves as a way to share variables across different
# modules (global variables).

import os

# Flag that indicates to run in Debug mode or not. When running in Debug mode
# more information is written to the Text Command window. Generally, it's useful
# to set this to True while developing an add-in and set it to False when you
# are ready to distribute it.
DEBUG = False
TIMING = False
if os.path.exists('.env'):
    TIMING = True
    DEBUG = True


# Gets the name of the add-in from the name of the folder the py file is in.
# This is used when defining unique internal names for various UI elements 
# that need a unique name. It's also recommended to use a company name as 
# part of the ID to better ensure the ID is unique.
ADDIN_NAME = os.path.basename(os.path.dirname(__file__))
COMPANY_NAME = 'GTF'

# Tabs
design_tab_id = f'{ADDIN_NAME}_design_tab'
design_tab_name = f'{ADDIN_NAME}'

# Panels
tools_panel_id = f'{ADDIN_NAME}_tools_panel'
tools_panel_name = 'Tools'
tools_panel_after = ''

# Manufacture (CAM) workspace mirror of the add-in tab + panel. A small set of workspace-agnostic
# commands (Settings, Backup Manager, Add-in Manager) live here too; the modeling-only commands
# (holder, surface offset, colour holes) stay Design-only.
cam_workspace_id = 'CAMEnvironment'
cam_tab_id = f'{ADDIN_NAME}_cam_tab'
cam_tab_name = f'{ADDIN_NAME}'
cam_panel_id = f'{ADDIN_NAME}_cam_panel'
cam_panel_name = 'Tools'
cam_panel_after = ''