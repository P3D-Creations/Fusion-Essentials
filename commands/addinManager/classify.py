# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Classify a Scripts-and-Add-Ins entry, and say what removing it actually does.

Pure: takes an entry's path/location plus the machine's scan roots, returns a verdict. No adsk, no
filesystem. This is the source of truth the UI uses to avoid promising a removal it can't deliver.

WHY THIS IS NEEDED
    Fusion's "-" (remove) button, and Script.unlink(), only take an entry OUT OF THE LIST. Whether
    that sticks depends entirely on WHERE the add-in lives:
      - a user-added arbitrary path: nothing rescans it, so unlinking is a clean permanent removal.
      - a default scan folder (API\\AddIns, ApplicationPlugins\\*.bundle): Fusion rescans it at every
        startup and re-adds the entry, so unlinking is futile - real removal means deleting the
        folder on disk (destructive) or just disabling run-on-startup.
      - internal / sample add-ins: shipped with Fusion, rebuilt on update - not removable at all,
        and should be filtered out of a cleanup UI.
    Presenting all of these as one "remove" action is how a user ends up confused when a "removed"
    add-in reappears. So each entry carries an honest purge_meaning.

WHY PATH, NOT JUST location
    Fusion stores a numeric 'location' per entry, but it is unreliable - observed live: an arbitrary
    N:\\ path recorded as location 3 (the default-folder code). So classification looks at the PATH
    against the known scan roots first, and treats location only as a corroborating hint. When the
    two disagree, the path wins, because the path is what determines whether a rescan re-adds it.
"""

import os
import platform
from collections import namedtuple

# What an entry fundamentally is.
KIND_USER_ADDED = 'user_added'          # an arbitrary path the user added with "+"
KIND_DEFAULT_FOLDER = 'default_folder'  # under API\AddIns or API\Scripts - rescanned at startup
KIND_BUNDLE = 'bundle'                  # an ApplicationPlugins\*.bundle - rescanned at startup
KIND_INTERNAL = 'internal'              # shipped inside the Fusion install - not removable
KIND_SAMPLE = 'sample'                  # a bundled sample - not removable

#: Fusion's magic path tokens for shipped entries (used instead of an absolute path).
_INTERNAL_TOKENS = ('_INTERNAL_ADDINS_PATH_',)
_SAMPLE_TOKENS = ('_SAMPLE_CPP_ADDINS_PATH_', '_SAMPLE_PYTHON_ADDINS_PATH_')

Classification = namedtuple('Classification', 'kind purgeable unlink_suffices purge_meaning')
Classification.__doc__ = """What an entry is and what removing it does.

kind             one of the KIND_* constants
purgeable        whether the user should be offered a removal at all
unlink_suffices  True when taking it out of the list is a real, permanent removal (nothing rescans);
                 False when a rescan would re-add it, so removal needs a folder delete instead
purge_meaning    one line the UI shows next to the remove control, so the effect is never a surprise
"""


def user_data_root() -> str:
    """Where this platform keeps Fusion's per-user tree - the root the scan folders hang off.

    %APPDATA% is a Windows-only variable, so reading it directly yields '' on macOS and Linux and
    every scan root degrades to a bare relative path that can never prefix-match an absolute one.
    The consequence is not cosmetic: an add-in in the rescanned AddIns folder then classifies as
    user-added, and the UI promises a removal that startup silently undoes. Mirrors the layout
    shared_state.get_settings_directory() uses.
    """
    system = platform.system()
    if system == 'Windows':
        return os.environ.get('APPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Roaming')
    if system == 'Darwin':
        return os.path.join(os.path.expanduser('~'), 'Library', 'Application Support')
    return os.path.join(os.path.expanduser('~'), '.config')


def default_scan_roots(appdata: str = '', install_dir: str = '') -> dict:
    """The folders Fusion rescans for add-ins/scripts at startup, keyed for classification.

    'appdata' is the per-user data root (%APPDATA% on Windows); an empty value means "ask the
    platform" via user_data_root(), so a caller that only has the Windows environment variable gets
    correct roots on every OS. 'install_dir' is the Fusion webdeploy folder (optional - only used to
    recognise internal/sample entries by absolute path when they are not stored as magic tokens).
    """
    root = appdata or user_data_root()
    fusion_api = os.path.join(root, 'Autodesk', 'Autodesk Fusion 360', 'API')
    return {
        'addins': os.path.join(fusion_api, 'AddIns'),
        'scripts': os.path.join(fusion_api, 'Scripts'),
        'bundles': os.path.join(root, 'Autodesk', 'ApplicationPlugins'),
        'install': install_dir or '',
    }


def _norm(path: str) -> str:
    """Normalise a path for prefix comparison: forward slashes, lowercased, no trailing slash.

    Fusion stores paths with forward slashes even on Windows and mixes case; UNC paths (\\\\host\\..)
    must survive. normcase would flip slashes on Windows, so this normalises by hand.
    """
    if not path:
        return ''
    text = path.replace('\\', '/').rstrip('/')
    return text.lower()


#: Fusion installs itself into a versioned webdeploy tree ('.../Autodesk/webdeploy/<channel>/<hash>/'),
#: so an entry living under one is shipped even when no install_dir was supplied to compare against.
_WEBDEPLOY_SEGMENT = '/autodesk/webdeploy/'


def _in_webdeploy(path_norm: str) -> bool:
    return _WEBDEPLOY_SEGMENT in path_norm


def is_shipped(kind: str) -> bool:
    """Whether a kind is content Fusion ships - never removable, and never ours to stop and start."""
    return kind in (KIND_INTERNAL, KIND_SAMPLE)


def _under(path_norm: str, root: str) -> bool:
    root_norm = _norm(root)
    if not root_norm:
        return False
    return path_norm == root_norm or path_norm.startswith(root_norm + '/')


def classify(path: str, location=None, scan_roots=None) -> Classification:
    """Classify one entry by its path (primary) and location (hint), against the scan roots.

    scan_roots is the dict from default_scan_roots(); when omitted, only the magic tokens and the
    location hint are used (a degraded but still-safe classification that errs toward 'do not promise
    a clean removal').
    """
    scan_roots = scan_roots or {}
    raw = path or ''

    # Magic tokens are unambiguous - shipped content, never removable.
    if any(token in raw for token in _INTERNAL_TOKENS):
        return _verdict(KIND_INTERNAL)
    if any(token in raw for token in _SAMPLE_TOKENS):
        return _verdict(KIND_SAMPLE)

    path_norm = _norm(raw)

    if _under(path_norm, scan_roots.get('install', '')) or _in_webdeploy(path_norm):
        # Anything inside the install tree is shipped; treat as internal (not removable).
        return _verdict(KIND_INTERNAL)
    if _under(path_norm, scan_roots.get('bundles', '')) or path_norm.endswith('.bundle') \
            or '.bundle/' in path_norm:
        return _verdict(KIND_BUNDLE)
    if _under(path_norm, scan_roots.get('addins', '')) or _under(path_norm, scan_roots.get('scripts', '')):
        return _verdict(KIND_DEFAULT_FOLDER)

    # Not under any rescanned root, and not shipped -> a user-added arbitrary path. This is the case
    # where unlinking is a real, permanent, non-destructive removal. The location hint is deliberately
    # NOT allowed to override this: the path is what governs whether a rescan re-adds it.
    return _verdict(KIND_USER_ADDED)


def _verdict(kind) -> Classification:
    if kind == KIND_USER_ADDED:
        return Classification(
            kind, purgeable=True, unlink_suffices=True,
            purge_meaning='Remove from the list. Permanent - nothing re-adds it; the source file '
                          'on disk is left untouched.')
    if kind == KIND_DEFAULT_FOLDER:
        return Classification(
            kind, purgeable=True, unlink_suffices=False,
            purge_meaning='In a default add-ins folder - Fusion re-adds it at startup. Removing the '
                          'list entry will not stick; disable run-on-startup, or delete the folder '
                          'on disk to remove it for good.')
    if kind == KIND_BUNDLE:
        return Classification(
            kind, purgeable=True, unlink_suffices=False,
            purge_meaning='An App Store bundle - Fusion re-adds it at startup. Removing the list '
                          'entry will not stick; disable run-on-startup, or uninstall the bundle.')
    if kind == KIND_INTERNAL:
        return Classification(
            kind, purgeable=False, unlink_suffices=False,
            purge_meaning='Shipped with Fusion - cannot be removed.')
    if kind == KIND_SAMPLE:
        return Classification(
            kind, purgeable=False, unlink_suffices=False,
            purge_meaning='A bundled sample - cannot be removed.')
    raise ValueError(f'unknown add-in kind: {kind!r}')


def is_duplicate_group(entries) -> dict:
    """Group entries by (name, kind) so duplicate list rows can be surfaced.

    'entries' is a list of dicts/objects with .name and .kind (or ['name']/['kind']). Returns
    {(name, kind): [entry, ...]} only for names that appear more than once - the exact mess a
    cleanup UI exists to fix (this machine has Fusion-Essentials twice and fusion-sync-agent thrice).
    """
    groups = {}
    for entry in entries:
        name = _attr(entry, 'name')
        kind = _attr(entry, 'kind')
        groups.setdefault((name, kind), []).append(entry)
    return {key: group for key, group in groups.items() if len(group) > 1}


def _attr(entry, field):
    if isinstance(entry, dict):
        return entry.get(field)
    return getattr(entry, field, None)
