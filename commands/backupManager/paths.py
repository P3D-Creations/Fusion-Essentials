# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Where Fusion keeps its configuration on disk, and what belongs in a snapshot.

Pure: every function takes its roots as arguments and returns paths. Nothing here reads Fusion's
API, touches the filesystem beyond existence/globbing, or writes anything - so the whole map of
"what Fusion stores where" is testable without a Fusion session.

TWO ROOTS, ONE PER-USER FOLDER
    Fusion splits its state between %APPDATA%\\Autodesk (preferences, libraries, posts) and
    %LOCALAPPDATA%\\Autodesk (caches, crash recovery, the downloaded cloud documents). Both are
    partitioned by an Autodesk account id - the same value adsk.core.Application.userId returns
    (a 12-character id such as 'A1B2C3D4E5F6'). Stale ids from previous logins linger as sibling
    folders, which is why
    the id is passed in rather than guessed; discover_user_ids() exists only as a fallback.

WHAT A SNAPSHOT CAN AND CANNOT DO
    Every item below is a file Fusion loads at startup and holds in memory for the session. Writing
    one while Fusion runs does NOT change the running session, and Fusion overwrites several of them
    on exit. So restore means "write the files, then restart Fusion" - see RESTART_REQUIRED. This is
    a property of how Fusion works, not a limitation of the implementation, and the UI must say so
    rather than implying a live apply.

ENCODING
    Fusion's Options XML files are UTF-16. They are copied byte-for-byte here (never parsed and
    rewritten), so encoding only matters to code that inspects them - see recovery_index.py, which
    does parse one of them and decodes accordingly.
"""

import os
from collections import namedtuple

# Category a snapshot item belongs to. The user opts in/out per category, so these strings are
# stable identifiers, not labels - the display names live in entry.py.
LAYOUT = 'window_layout'
PREFERENCES = 'preferences'
CAM = 'cam'
ADDINS = 'addins'

CATEGORIES = (LAYOUT, PREFERENCES, CAM, ADDINS)

# How a snapshot item maps to the filesystem.
KIND_FILE = 'file'      # one exact file
KIND_GLOB = 'glob'      # every file in a directory matching a pattern (not recursive)
KIND_TREE = 'tree'      # a whole directory, recursively

#: Categories whose restore only takes effect after Fusion restarts. Currently all of them - Fusion
#: reads each of these files once at startup. Kept as a set rather than a blanket statement so a
#: future item that CAN be applied live is expressible without rewriting the honesty note.
RESTART_REQUIRED = frozenset(CATEGORIES)

SnapshotItem = namedtuple('SnapshotItem', 'key category kind path pattern note')
SnapshotItem.__doc__ = """One thing worth backing up.

key      stable identifier, and the destination sub-path inside an archive
category one of CATEGORIES - what the user opted into
kind     KIND_FILE / KIND_GLOB / KIND_TREE
path     absolute source path (the file, or the directory for glob/tree)
pattern  glob pattern within 'path' for KIND_GLOB, else None
note     one line saying what it holds, shown in the UI
"""


def neutron_options_dir(appdata: str) -> str:
    """Machine-wide Fusion options: window geometry, network, input device, toolbar customization."""
    return os.path.join(appdata, 'Autodesk', 'Neutron Platform', 'Options')


def user_options_dir(appdata: str, user_id: str) -> str:
    """Per-account Fusion options: preferences, preview flags, CAM defaults, palette layout."""
    return os.path.join(neutron_options_dir(appdata), user_id)


def fusion_roaming_dir(appdata: str, user_id: str) -> str:
    """Per-account roaming Fusion data - notably JSLoadedScriptsinfo (the Scripts and Add-Ins list)."""
    return os.path.join(appdata, 'Autodesk', 'Autodesk Fusion 360', user_id)


def fusion_local_dir(localappdata: str, user_id: str) -> str:
    """Per-account LOCAL Fusion data: caches, crash recovery, the downloaded cloud documents."""
    return os.path.join(localappdata, 'Autodesk', 'Autodesk Fusion 360', user_id)


def crash_recovery_dir(localappdata: str, user_id: str) -> str:
    """Fusion's autosave/recovery folder: AutoSavedFileList.xml plus one .backup per recovered doc."""
    return os.path.join(fusion_local_dir(localappdata, user_id), 'CrashRecovery')


def recovery_manifest_path(localappdata: str, user_id: str) -> str:
    """The manifest that binds each .backup file to the document it came from."""
    return os.path.join(crash_recovery_dir(localappdata, user_id), 'AutoSavedFileList.xml')


def cloud_cache_dir(localappdata: str, user_id: str) -> str:
    """The local cache of downloaded cloud designs (W.login\\F), each with a ._xx identity sidecar."""
    return os.path.join(fusion_local_dir(localappdata, user_id), 'W.login', 'F')


def sidecar_path(cached_design_path: str) -> str:
    """The identity sidecar for a cached design: '<design>.f3d' -> '<design>.f3d._xx'.

    The sidecar is what makes a recovery file identifiable - it carries LineageUri, VersionUri,
    parentFolderUrn and the project name. Derived by suffix rather than by scanning, because the
    two files differ only by that suffix.
    """
    return cached_design_path + '._xx'


def discover_user_ids(appdata: str) -> list:
    """Account-id folders present under the Neutron options root, newest-modified first.

    A FALLBACK only. Prefer adsk.core.Application.userId, which names the account actually logged in;
    several ids can exist side by side from previous logins and picking the wrong one silently backs
    up someone else's settings. Returns [] if the root does not exist.
    """
    root = neutron_options_dir(appdata)
    try:
        entries = [
            name for name in os.listdir(root)
            if os.path.isdir(os.path.join(root, name))
        ]
    except OSError:
        return []
    entries.sort(key=lambda name: _mtime(os.path.join(root, name)), reverse=True)
    return entries


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def snapshot_items(appdata: str, localappdata: str, user_id: str) -> list:
    """The full set of things a configuration snapshot can capture, in category order.

    Returns every item whether or not it exists on disk - existence is the caller's business, so
    that a missing file is reported as "not present" rather than silently dropped from the list.
    """
    options = neutron_options_dir(appdata)
    user_options = user_options_dir(appdata, user_id)
    roaming = fusion_roaming_dir(appdata, user_id)
    cam360 = os.path.join(appdata, 'Autodesk', 'CAM360')
    fusion_cam = os.path.join(appdata, 'Autodesk', 'Fusion 360 CAM')

    return [
        # --- window size / position / palette docking -------------------------------------------
        SnapshotItem(
            'NMachineSpecificOptions.xml', LAYOUT, KIND_FILE,
            os.path.join(options, 'NMachineSpecificOptions.xml'), None,
            'Main window rectangle and maximized state, screen layout, dialog positions, '
            'input device and network settings',
        ),
        SnapshotItem(
            'NULastDisplayedLayout.xml', LAYOUT, KIND_FILE,
            os.path.join(user_options, 'NULastDisplayedLayout.xml'), None,
            'Palette and panel docking: each one position, size, dock side and visibility',
        ),

        # --- general preferences ------------------------------------------------------------------
        SnapshotItem(
            'NGlobalOptions.xml', PREFERENCES, KIND_FILE,
            os.path.join(user_options, 'NGlobalOptions.xml'), None,
            'The main preferences file: preview feature flags, graphics, units and value display, '
            'default units, design and mesh options, hotkeys',
        ),
        SnapshotItem(
            'NGlobalOptions.machine.xml', PREFERENCES, KIND_FILE,
            os.path.join(options, 'NGlobalOptions.xml'), None,
            'Machine-wide defaults and ribbon/toolbar customization',
        ),
        SnapshotItem(
            'NUserMachineSpecificOptions.xml', PREFERENCES, KIND_FILE,
            os.path.join(user_options, 'NUserMachineSpecificOptions.xml'), None,
            'Which hub this account was last signed in to',
        ),
        SnapshotItem(
            'CommandPresets', PREFERENCES, KIND_GLOB,
            user_options, 'CommandPresets-*.json',
            'Saved presets for individual command dialogs',
        ),

        # --- CAM / Manufacture --------------------------------------------------------------------
        SnapshotItem(
            'mfgparameters_defaults.xml', CAM, KIND_FILE,
            os.path.join(user_options, 'mfgparameters_defaults.xml'), None,
            'CAM operation parameter defaults, per strategy',
        ),
        SnapshotItem(
            'NPostProperties.xml', CAM, KIND_FILE,
            os.path.join(user_options, 'NPostProperties.xml'), None,
            'Per-post-processor property overrides',
        ),
        SnapshotItem(
            'MachineLibraryOptions.xml', CAM, KIND_FILE,
            os.path.join(user_options, 'MachineLibraryOptions.xml'), None,
            'Machine library state',
        ),
        SnapshotItem(
            'cam_libraries_local', CAM, KIND_GLOB,
            os.path.join(cam360, 'libraries', 'Local'), '*.json',
            'Local CAM tool libraries',
        ),
        SnapshotItem(
            'posts', CAM, KIND_GLOB,
            os.path.join(fusion_cam, 'Posts'), '*.cps',
            'Local post processors',
        ),
        SnapshotItem(
            'postsData.json', CAM, KIND_FILE,
            os.path.join(fusion_cam, 'postsData.json'), None,
            'Post processor registry',
        ),

        # --- scripts and add-ins ------------------------------------------------------------------
        SnapshotItem(
            'JSLoadedScriptsinfo', ADDINS, KIND_FILE,
            os.path.join(roaming, 'JSLoadedScriptsinfo'), None,
            'The Scripts and Add-Ins list: every entry path, its startup state and favorites',
        ),
    ]


#: Characters Windows forbids in a path component; each is replaced by '_' when mirroring cloud
#: names (which may legally contain e.g. ':' or '/') to a local folder tree.
_FORBIDDEN = '<>:"/\\|?*'


def sanitize_component(name: str) -> str:
    """Make one cloud name safe as a single local path component.

    Cloud hub/project/folder/document names can contain characters Windows forbids in a filename.
    Each is replaced with '_' and surrounding whitespace/dots (also illegal as a trailing char) are
    trimmed, so the mirrored tree is always writable. An empty or all-illegal name becomes '_'
    rather than vanishing, which would collapse two folders into one.
    """
    if not name:
        return '_'
    cleaned = ''.join('_' if ch in _FORBIDDEN else ch for ch in name)
    cleaned = cleaned.strip().rstrip('.').strip()
    return cleaned or '_'


def mirror_export_path(export_root, hub_name, folder_chain, document_name, extension='f3d') -> str:
    """Local path for an exported design that mirrors its cloud location.

    Layout: <export_root>/<hub>/<folder chain...>/<document>.<ext>. 'folder_chain' is the list of
    folder names from the project root down to the document's parent (project name first), exactly
    as the Data Panel shows them. Every component is sanitized, so the result is always a legal
    Windows path even when a cloud name is not. The relationships between files are preserved
    because two documents under the same cloud folder land in the same local folder.
    """
    parts = [export_root, sanitize_component(hub_name)]
    parts.extend(sanitize_component(name) for name in folder_chain)
    leaf = sanitize_component(document_name)
    ext = extension.lstrip('.')
    return os.path.join(*parts, f'{leaf}.{ext}')


def items_for_categories(items, categories) -> list:
    """Filter snapshot items down to the categories the user enabled, preserving order."""
    wanted = set(categories)
    return [item for item in items if item.category in wanted]


def expand(item, exists=os.path.exists, listdir=os.listdir, isfile=os.path.isfile, walk=os.walk):
    """Resolve one SnapshotItem to the concrete (source_path, archive_relative_path) pairs it covers.

    Returns [] when the source is absent - a snapshot of a machine that has never opened the CAM
    workspace legitimately has no post processors, and that is not an error. The filesystem calls
    are injectable so the expansion logic can be tested against a synthetic tree.
    """
    import fnmatch

    if not exists(item.path):
        return []

    if item.kind == KIND_FILE:
        return [(item.path, item.key)]

    if item.kind == KIND_GLOB:
        pairs = []
        try:
            names = sorted(listdir(item.path))
        except OSError:
            return []
        for name in names:
            if not fnmatch.fnmatch(name, item.pattern):
                continue
            full = os.path.join(item.path, name)
            if isfile(full):
                pairs.append((full, os.path.join(item.key, name)))
        return pairs

    if item.kind == KIND_TREE:
        pairs = []
        for dirpath, _dirnames, filenames in walk(item.path):
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, item.path)
                pairs.append((full, os.path.join(item.key, rel)))
        return pairs

    raise ValueError(f'unknown snapshot item kind: {item.kind!r} (item {item.key!r})')
