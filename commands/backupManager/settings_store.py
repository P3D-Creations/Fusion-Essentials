# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The Backup Manager's own JSON config side-file: the things the shared Settings dialog can't hold.

Pure file I/O over a JSON dict - no adsk - so it is testable outside Fusion.

WHY A SIDE-FILE (the ncPathRemap precedent)
    The add-in's shared Settings dialog auto-renders every key of every module and understands only
    'checkbox' and 'dropdown'. A filesystem PATH is neither, and putting one in the shared file
    crashes that dialog. So the recurring-behaviour toggles (intervals, keep-count, on/off) live in
    the shared settings where the user expects them, and the free-form values - the backup folder,
    the export folder - live here, edited through this module's own command dialog instead.

WHAT LIVES HERE
    backup_location        directory that receives configuration snapshots and archived autosaves
    export_location        directory that receives on-close .f3d exports (defaults to backup_location)
    Everything else (intervals, keep-count, feature on/off, categories) is shared-settings data and
    is NOT duplicated here.

MISSING KEYS ARE FILLED FROM DEFAULTS, NEVER GUESSED WRONG
    load() deep-merges DEFAULT_CONFIG so a file written by an older version gains new keys without
    losing the user's values - the same shape shared_state.merge_settings gives the shared file.
"""

import json
import os
import traceback

from ...lib import fusion360utils as futil
from ... import shared_state

CONFIG_FILE = os.path.join(shared_state.get_settings_directory(), 'BackupManagerSettings.json')


def default_backup_location() -> str:
    """A sensible first-run backup folder: a 'Backups' folder beside the add-in's settings file.

    Chosen because that directory already exists and is writable (shared_state created it), so the
    feature works out of the box; the user is expected to point it at a real backup drive.
    """
    return os.path.join(shared_state.get_settings_directory(), 'Backups')


def default_config() -> dict:
    location = default_backup_location()
    return {
        'backup_location': location,
        # Empty means "use backup_location"; kept separate so a user can split exports onto a
        # different (e.g. larger) drive without moving their config snapshots.
        'export_location': '',
    }


def load(config_file=None) -> dict:
    """Load the side-file, filling any missing key from defaults. Never raises - returns defaults."""
    path = config_file or CONFIG_FILE
    config = {}
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                config = json.load(handle)
        except Exception:
            futil.log('Backup Manager: could not read config; using defaults\n'
                      + traceback.format_exc())
            config = {}
    merged = default_config()
    if isinstance(config, dict):
        merged.update({k: v for k, v in config.items() if v is not None})
    return merged


def save(config: dict, config_file=None) -> bool:
    """Write the side-file. Returns whether it was written; a failure is logged, not raised."""
    path = config_file or CONFIG_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(config, handle, indent=2)
        return True
    except Exception:
        futil.log('Backup Manager: failed to save config\n' + traceback.format_exc())
        return False


def export_location(config: dict) -> str:
    """The effective export folder: export_location if set, else backup_location."""
    explicit = (config.get('export_location') or '').strip()
    return explicit or config.get('backup_location') or default_backup_location()
