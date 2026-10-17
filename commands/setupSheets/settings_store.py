# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Setup Sheets' own JSON config side-file.

Pure file I/O over a JSON dict - no adsk - so it is testable outside Fusion.

WHY A SIDE-FILE (the ncPathRemap / backupManager precedent)
    The add-in's shared Settings dialog auto-renders every key of every module and understands only
    'checkbox' and 'dropdown'. Setup Sheets is mostly filesystem PATHS and pixel counts, neither of
    which that dialog can render, so all of it lives here and is edited through this module's own
    Setup Sheet Settings command.

WHAT CHANGED IN THE MIGRATION, AND WHAT DID NOT
    The standalone add-in kept two files inside its own folder - config/defaults.json shipped with
    the code, and config/user_settings.json layered over it. The KEY NAMES AND VALUE TYPES ARE
    UNCHANGED here, so a user coming from the standalone add-in can copy their old
    user_settings.json straight over SetupSheetsSettings.json. What moved is the location: the
    settings now sit beside every other Fusion-Essentials setting, where a reinstall does not wipe
    them, and the shipped defaults are DEFAULT_CONFIG below rather than a second JSON file.

MISSING KEYS ARE FILLED FROM DEFAULTS, NEVER GUESSED WRONG
    load_settings() merges DEFAULT_CONFIG under whatever the file holds, so a file written by an
    older version gains new keys without losing the user's values.
"""

import json
import os
import traceback

from ...lib import fusion360utils as futil
from ... import shared_state

CONFIG_FILE = os.path.join(shared_state.get_settings_directory(), 'SetupSheetsSettings.json')

#: The shipped defaults - the standalone add-in's config/defaults.json, key for key.
DEFAULT_CONFIG = {
    'obsidian_vault_path': '',
    'obsidian_note_folder': 'Setup Sheets',
    'obsidian_image_folder': 'Setup Sheets/images',
    'pdf_enabled': False,
    'pdf_output_path': '',
    'combine_tool_lists': True,
    'image_width': 1920,
    'image_height': 1080,
    'show_in_process_stock': False,
    'auto_clipboard': True,
    'debug_logging': False,
    'tool_units': 'document',
    'stock_units': 'document',
}


def load_settings(config_file=None) -> dict:
    """Load the side-file, filling any missing key from defaults. Never raises - returns defaults.

    Reading settings must not be able to break setup-sheet generation, so an unreadable or corrupt
    file logs and falls back rather than propagating.
    """
    path = config_file or CONFIG_FILE
    stored = {}
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                stored = json.load(handle)
        except Exception:
            futil.log('Setup Sheets: could not read config; using defaults\n'
                      + traceback.format_exc())
            stored = {}
    settings = dict(DEFAULT_CONFIG)
    if isinstance(stored, dict):
        settings.update({k: v for k, v in stored.items() if v is not None})
    return settings


def save_settings(settings: dict, config_file=None) -> bool:
    """Write the side-file. Returns whether it was written; a failure is logged, not raised."""
    path = config_file or CONFIG_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(settings, handle, indent=4)
        return True
    except Exception:
        futil.log('Setup Sheets: failed to save config\n' + traceback.format_exc())
        return False
