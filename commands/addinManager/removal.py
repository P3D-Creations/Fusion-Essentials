# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Decide what "Remove" does for one add-in, and move a folder to the Trash / Recycle Bin.

The planner is pure (no adsk) and tested; move_to_trash is the one filesystem action.

WHAT REMOVE MEANS, BY WHERE THE ADD-IN LIVES (see classify.py for the kinds)
    user_added      A folder the user linked from anywhere. Unlinking takes it out of Fusion's list
                    for good - nothing rescans that location - and its files are NEVER touched: the
                    user put them there, and they may be a git checkout or a shared drive.
    default_folder  Inside Fusion's own API/AddIns (or Scripts) folder. Fusion rescans it at every
                    start, so the list entry alone cannot be removed; the add-in's folder is moved
                    to the Trash, which is what stops the rescan finding it.
    bundle          An App Store .bundle under ApplicationPlugins - the same rescan rule, so the
                    whole .bundle folder goes to the Trash.
    internal/sample Shipped with Fusion; refused.
    Fusion-Essentials itself is refused - it cannot remove the code that is running the removal.

TRASH, NOT DELETE
    A removal the user regrets must be recoverable, so nothing is ever deleted outright: macOS moves
    the folder into ~/.Trash, Windows sends it to the Recycle Bin (SHFileOperation with ALLOWUNDO).
    If neither is possible the removal is refused with the reason rather than falling back to a
    permanent delete.

LINKS IN THE ADD-INS FOLDER
    A developer often symlinks a checkout into API/AddIns. Fusion then lists the add-in TWICE: once
    at the link (a default-folder entry) and once at the link's real target (which looks user-added
    by path, but cannot be unlinked - Fusion only unlinks entries it was told about with "+", source
    location Linked). For either entry the right removal is the same: move the LINK to the Trash. The
    checkout the link points at is never touched - it is a custom location.

GUARDRAILS ON THE FOLDER THAT MOVES
    The folder must exist, must sit strictly INSIDE one of Fusion's rescanned roots (never the root
    itself), and must not be, contain, or link to the Fusion-Essentials folder. Paths are compared
    as written and with links resolved (realpath), so a dev symlink to this add-in is refused like
    the folder itself. A path that fails any check is refused and named in the message.
"""

import os
import platform
import posixpath
import shutil
import time
from collections import namedtuple

from . import classify

ACTION_UNLINK = 'unlink'          # take it off Fusion's list; files untouched
ACTION_TRASH = 'trash'            # move its folder to the Trash (Fusion stops finding it)
ACTION_REFUSE = 'refuse'

RemovalPlan = namedtuple('RemovalPlan', 'action target summary')
RemovalPlan.__doc__ = """What Remove will do for one add-in.

action   ACTION_UNLINK / ACTION_TRASH / ACTION_REFUSE
target   the folder that moves to the Trash (ACTION_TRASH only), else ''
summary  one plain sentence for the confirmation prompt, or the refusal reason
"""


def _norm(path):
    """Forward slashes, '.' and '..' collapsed, lowercased, no trailing slash; '' for no path."""
    text = (path or '').replace('\\', '/')
    if not text:
        return ''
    return posixpath.normpath(text).rstrip('/').lower()


def _resolved(path, realpath):
    """'path' with links resolved and normalised; the plain normalised path if resolving fails."""
    try:
        return _norm(realpath(path))
    except (OSError, ValueError):
        return _norm(path)


def _is_or_holds_self(target, self_folder, realpath):
    """Whether 'target' is the Fusion-Essentials folder or an ancestor of it, as written or resolved."""
    if not (target and self_folder):
        return False
    pairs = ((_norm(target), _norm(self_folder)),
             (_resolved(target, realpath), _resolved(self_folder, realpath)))
    return any(t and s and (t == s or s.startswith(t + '/')) for t, s in pairs)


def _strictly_inside(path, root):
    p, r = _norm(path), _norm(root)
    return bool(r) and p.startswith(r + '/') and p != r


def bundle_root(path):
    """The '<name>.bundle' folder that contains 'path', or '' when it is not inside one."""
    parts = (path or '').replace('\\', '/').split('/')
    for i, part in enumerate(parts):
        if part.lower().endswith('.bundle'):
            joined = '/'.join(parts[:i + 1])
            return joined if os.sep == '/' else joined.replace('/', os.sep)
    return ''


def find_scan_link(target, scan_roots, listdir=os.listdir, islink=os.path.islink,
                   realpath=os.path.realpath):
    """The symlink inside Fusion's add-ins/scripts folders that points at 'target', or ''."""
    want = _norm(realpath(target)) if target else ''
    if not want:
        return ''
    for key in ('addins', 'scripts'):
        root = scan_roots.get(key, '')
        try:
            names = listdir(root) if root else []
        except OSError:
            continue
        for entry in names:
            candidate = os.path.join(root, entry)
            if islink(candidate) and _norm(realpath(candidate)) == want:
                return candidate
    return ''


def plan_removal(name, path, kind, scan_roots, self_folder, exists=os.path.isdir, linked=True,
                 islink=os.path.islink, realpath=os.path.realpath, scan_link=None):
    """Decide what Remove does for one add-in. Never raises; refusals carry their reason.

    linked     whether Fusion holds the entry as a "+"-linked add-in (Script.location is Linked);
               only those can be unlinked.
    scan_link  the add-ins-folder symlink pointing at 'path' (find_scan_link), computed by the caller
               only when it is needed; '' when there is none.
    """
    if self_folder and path and (_norm(path) == _norm(self_folder)
                                 or _resolved(path, realpath) == _resolved(self_folder, realpath)):
        return RemovalPlan(ACTION_REFUSE, '',
                           f'{name} is Fusion-Essentials itself, which is running this command. '
                           'Remove it from Fusion\'s own Scripts and Add-Ins dialog instead.')

    if kind == classify.KIND_USER_ADDED:
        if linked:
            return RemovalPlan(ACTION_UNLINK, '',
                               f'Remove {name} from Fusion\'s add-in list. Its files at {path} are '
                               'left exactly where they are.')
        # Listed from a link in the add-ins folder, not by "+": remove that link instead.
        if scan_link:
            summary = (f'{name} is loaded through a link in Fusion\'s add-ins folder. Move that '
                       f'link to the Trash:\n{scan_link}\nThe files it points to ({path}) are not '
                       'touched.')
            roots = [scan_roots.get('addins', ''), scan_roots.get('scripts', '')]
            return _checked_trash(name, scan_link, roots, self_folder, exists, realpath, summary)
        return RemovalPlan(ACTION_REFUSE, '',
                           f'{name}: Fusion found it from its own add-ins folder, but no link to '
                           f'{path} was found there to remove. Nothing was changed.')

    if kind in (classify.KIND_INTERNAL, classify.KIND_SAMPLE):
        return RemovalPlan(ACTION_REFUSE, '', f'{name} ships with Fusion and cannot be removed.')

    if kind == classify.KIND_BUNDLE:
        target = bundle_root(path) or path
        roots = [scan_roots.get('bundles', '')]
    elif kind == classify.KIND_DEFAULT_FOLDER:
        target = path
        roots = [scan_roots.get('addins', ''), scan_roots.get('scripts', '')]
    else:
        return RemovalPlan(ACTION_REFUSE, '', f'{name}: unknown add-in kind {kind!r}.')

    if target and islink(target):
        summary = (f'{name} is a link in Fusion\'s add-ins folder. Move the link to the Trash:\n'
                   f'{target}\nThe files it points to ({_resolved(target, realpath)}) are not '
                   'touched.')
    else:
        summary = (f'Move {name}\'s folder to the Trash so Fusion stops loading it:\n{target}\n'
                   'You can restore it from the Trash.')
    return _checked_trash(name, target, roots, self_folder, exists, realpath, summary)


def _checked_trash(name, target, roots, self_folder, exists, realpath, summary):
    """ACTION_TRASH for 'target' once every guardrail passes, else ACTION_REFUSE with the reason."""
    if _is_or_holds_self(target, self_folder, realpath):
        return RemovalPlan(ACTION_REFUSE, '',
                           f'{name}: {target} is or contains Fusion-Essentials itself, which is '
                           'running this command. Nothing was moved.')
    if not target or not exists(target):
        return RemovalPlan(ACTION_REFUSE, '',
                           f'{name}: its folder ({target or "no path"}) was not found on disk, so there '
                           'is nothing to move to the Trash. Restart Fusion and it should be gone.')
    if not any(_strictly_inside(target, root) for root in roots if root):
        return RemovalPlan(ACTION_REFUSE, '',
                           f'{name}: {target} is not inside Fusion\'s add-ins folder, so it is not '
                           'moved to the Trash.')
    return RemovalPlan(ACTION_TRASH, target, summary)


def move_to_trash(path):
    """Move 'path' to the Trash / Recycle Bin. Returns (ok, message). Never deletes outright."""
    if not os.path.lexists(path):
        return False, f'{path} does not exist'
    system = platform.system()
    if system == 'Windows' and (os.path.islink(path) or _is_junction(path)):
        # A link is not the add-in's files; the Recycle Bin cannot be trusted to move a junction
        # without walking into its target, so the link itself is removed and the target is untouched.
        try:
            os.unlink(path) if os.path.islink(path) else os.rmdir(path)
        except OSError as e:
            return False, f'could not remove the link {path} ({e})'
        return (not os.path.lexists(path)), 'link removed (its target was not touched)'

    try:
        if system == 'Darwin':
            trash = os.path.join(os.path.expanduser('~'), '.Trash')
            if not os.path.isdir(trash):
                return False, f'no Trash folder at {trash}'
            base = os.path.basename(os.path.normpath(path))
            dest = os.path.join(trash, base)
            if os.path.lexists(dest):
                dest = os.path.join(trash, f'{base} {time.strftime("%Y-%m-%d %H.%M.%S")}')
            # shutil.move renames in place (same volume) and moves a symlink as a link - never the
            # folder it points at.
            shutil.move(path, dest)
            return (not os.path.lexists(path)), f'moved to {dest}'
        if system == 'Windows':
            return _windows_recycle(path)
    except Exception as e:
        return False, f'could not move {path} to the Trash ({e})'
    return False, f'no Trash support on {system} - nothing was removed'


def _is_junction(path):
    probe = getattr(os.path, 'isjunction', None)
    try:
        return bool(probe and probe(path))
    except OSError:
        return False


def _windows_recycle(path):
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [('hwnd', wintypes.HWND), ('wFunc', wintypes.UINT),
                    ('pFrom', wintypes.LPCWSTR), ('pTo', wintypes.LPCWSTR),
                    ('fFlags', ctypes.c_uint16), ('fAnyOperationsAborted', wintypes.BOOL),
                    ('hNameMappings', ctypes.c_void_p), ('lpszProgressTitle', wintypes.LPCWSTR)]

    FO_DELETE = 3
    FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.abspath(path) + '\0'      # the API wants a double-NUL-terminated list
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if result != 0 or op.fAnyOperationsAborted:
        return False, f'Recycle Bin refused {path} (code {result})'
    return (not os.path.exists(path)), 'sent to the Recycle Bin'
