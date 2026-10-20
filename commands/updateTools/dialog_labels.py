# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Relabel the operation-dialog buttons Tool Sync claims, by patching Fusion's CAM dylibs (macOS).

WHY A BINARY PATCH
    The buttons an add-in switches on through adsk.cam.SandvikIntegration are drawn with text
    compiled into Fusion's CAM libraries ("Select Assembly...", "Get Cutting Data", "Powered by
    CoroPlus"). No API, resource or translation file changes the English text, so the literals
    are overwritten in place, space-padded to their original length (Fusion keeps each label's
    compiled length, so NUL padding would be drawn as boxes), and each dylib is re-signed
    ad hoc (Fusion runs with library validation disabled). Every Fusion update installs a new
    build folder, so the patch has to be applied again; `status` tells which state a build is in.

    Each literal is also the key Fusion's locale registry looks the text up by, so a non-English
    UI language keeps showing its own translation for the two keys that have one.

The pure parts (replacement table, byte rewrite, state detection) take bytes and paths and are
unit-tested; `apply` and `restore` touch the install and shell out to codesign.
"""

import os
import re
import shutil
import subprocess

#: Original literal -> replacement, both ASCII/UTF-8 bytes; the replacement never exceeds the
#: original length (the strings are packed back to back in the dylib's string table).
REPLACEMENTS = (
    (b'Select Assembly...', b'Update Tool'),
    (b'Get Cutting Data', b'Save Preset'),
    (b'Powered by CoroPlus%1', b''),             # the caption row stays, drawn blank
    (b'Powered by CoroPlus\xc2\xae', b''),
    (b'Opens the Sandvik dialog for selecting assembly.', b'Opens Update Tool from Library.'),
    (b'Opens the Sandvik dialog for retrieving cutting data.',
     b'Opens Save Preset for this operation.'),
)
#: The CAM libraries that carry those literals, relative to the app's Contents folder.
LIBRARIES = ('libIronCore10.dylib', 'NaNeuCAMUI10.dylib', 'NaNeuCAM10.dylib')
LIBRARY_FOLDER = os.path.join('Libraries', 'Applications', 'CAM360')
BACKUP_SUFFIX = '.fe-original'
#: The two button labels and the blanked caption (a whole string of 21 spaces): a library that
#: holds any of them, and no original, is patched.
MARKERS = (b'Update Tool', b'Save Preset', b' ' * len(b'Powered by CoroPlus%1'))

ORIGINAL, PATCHED, MIXED, MISSING = 'original', 'patched', 'mixed', 'missing'


def _padded(original, replacement):
    if len(replacement) > len(original):
        raise ValueError(f'{replacement!r} is longer than {original!r}')
    return replacement + b' ' * (len(original) - len(replacement))


def _terminated(data, index, length):
    """True when data[index:index+length] is a whole C string: NUL before and after."""
    before = index == 0 or data[index - 1] == 0
    end = index + length
    return before and (end == len(data) or data[end] == 0)


def patch_bytes(data, replacements=REPLACEMENTS):
    """(patched bytes, count of literals rewritten): every whole-string occurrence, same length."""
    out = bytearray(data)
    count = 0
    for original, replacement in replacements:
        filler = _padded(original, replacement)
        start = 0
        while True:
            index = out.find(original, start)
            if index < 0:
                break
            if _terminated(out, index, len(original)):
                out[index:index + len(original)] = filler
                count += 1
            start = index + 1
    return bytes(out), count


def library_state(data, replacements=REPLACEMENTS, markers=MARKERS):
    """'original', 'patched', 'mixed' or 'missing' for one library's bytes."""
    originals = [o for o, _ in replacements if o in data]
    replaced = [m for m in markers if re.search(b'\x00' + re.escape(m) + b' *\x00', data)]
    if originals and not replaced:
        return ORIGINAL
    if replaced and not originals:
        return PATCHED
    if originals and replaced:
        return MIXED
    return MISSING


def library_paths(contents_root):
    """The three CAM library paths under an app's Contents folder, in LIBRARIES order."""
    folder = os.path.join(contents_root, LIBRARY_FOLDER)
    return [os.path.join(folder, name) for name in LIBRARIES]


def contents_root_from(path):
    """The '.../Autodesk Fusion.app/Contents' folder that holds `path`, or None."""
    here = os.path.abspath(path)
    while True:
        if os.path.basename(here) == 'Contents' and os.path.basename(os.path.dirname(here)).endswith('.app'):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def build_id(contents_root):
    """The webdeploy build hash folder name above the app, or the app folder's name."""
    app = os.path.dirname(contents_root)
    return os.path.basename(os.path.dirname(app)) or os.path.basename(app)


def status(contents_root):
    """{'state': one overall state, 'libraries': {name: state}}; 'mixed' when they disagree."""
    states = {}
    for path in library_paths(contents_root):
        name = os.path.basename(path)
        if not os.path.isfile(path):
            states[name] = MISSING
            continue
        with open(path, 'rb') as handle:
            states[name] = library_state(handle.read())
    values = set(states.values())
    overall = values.pop() if len(values) == 1 else MIXED
    return {'state': overall, 'libraries': states}


def should_prompt(platform, enabled, state, build, declined_build):
    """True when Tool Sync should offer to relabel this build at start: macOS, the setting on,
    every library still original, and the build not one the user declined."""
    return (platform == 'darwin' and enabled is True and state == ORIGINAL
            and bool(build) and build != declined_build)


def _codesign(path):
    result = subprocess.run(['codesign', '-f', '-s', '-', '--timestamp=none', path],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f'codesign failed on {os.path.basename(path)}: '
                           f'{(result.stderr or result.stdout).strip()}')
    check = subprocess.run(['codesign', '-v', path], capture_output=True, text=True)
    if check.returncode != 0:
        raise RuntimeError(f'codesign -v failed on {os.path.basename(path)}: '
                           f'{(check.stderr or check.stdout).strip()}')


def apply(contents_root, codesign=_codesign):
    """Rewrite the literals in every CAM library, keeping each original beside it; a report dict."""
    report = {'libraries': {}, 'root': contents_root}
    for path in library_paths(contents_root):
        name = os.path.basename(path)
        with open(path, 'rb') as handle:
            data = handle.read()
        state = library_state(data)
        if state == PATCHED:
            report['libraries'][name] = {'state': state, 'rewritten': 0}
            continue
        patched, count = patch_bytes(data)
        if count == 0:
            raise RuntimeError(f'{name}: none of the expected literals found; this Fusion build '
                               'is not one the patch knows.')
        backup = path + BACKUP_SUFFIX
        if not os.path.exists(backup):
            shutil.copy2(path, backup)
        # A new file beside the old, then a rename: a running Fusion keeps its mapped copy.
        staging = path + '.fe-staging'
        with open(staging, 'wb') as handle:
            handle.write(patched)
        shutil.copymode(path, staging)
        try:
            codesign(staging)
        except Exception:
            os.remove(staging)
            raise
        os.replace(staging, path)
        with open(path, 'rb') as handle:
            after = library_state(handle.read())
        if after != PATCHED:
            raise RuntimeError(f'{name}: reads as {after} after the write.')
        report['libraries'][name] = {'state': after, 'rewritten': count}
    report['state'] = status(contents_root)['state']
    return report


def restore(contents_root):
    """Put every kept original back; a report dict. Libraries without a backup are left alone."""
    report = {'libraries': {}, 'root': contents_root}
    for path in library_paths(contents_root):
        name = os.path.basename(path)
        backup = path + BACKUP_SUFFIX
        if not os.path.isfile(backup):
            report['libraries'][name] = {'restored': False, 'reason': 'no original kept'}
            continue
        os.replace(backup, path)
        with open(path, 'rb') as handle:
            state = library_state(handle.read())
        report['libraries'][name] = {'restored': state == ORIGINAL, 'state': state}
    report['state'] = status(contents_root)['state']
    return report
