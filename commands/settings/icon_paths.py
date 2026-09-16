# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Rebuild a stored icon-folder path against the add-in's CURRENT location.

WHY THIS EXISTS
    Every module's settings block carries an ``img_path`` - the resource folder whose 16/32/64px
    PNGs become that module's tab icon in the Settings dialog. ``shared_state.load_settings_init``
    writes it ONCE, as an ABSOLUTE path, the first time a module is seen, and never rewrites it. So
    the moment the add-in folder moves (renamed, re-cloned, moved between machines, installed under
    a different user), every stored ``img_path`` points at a folder that no longer exists, and the
    Settings dialog asks Fusion for tab icons from nowhere.

    So the split happens on the ``commands`` path SEGMENT, not on a literal ``'commands\\\\'`` - a
    Windows-separator split matches nothing on macOS/Linux and hands the stale absolute path
    straight back. The rebuilt path is then verified on disk rather than trusted: one that does not
    resolve falls back to a folder that does, because a resource folder Fusion cannot find is what
    makes the dialog fail to open at all.

PURE
    No ``adsk``, no side effects beyond the injected ``exists`` probe - so it is testable outside
    Fusion (tests/unit/test_settings_icon_paths.py).
"""

import os

#: The path segment every packaged resource folder lives under, and the split point: the add-in's
#: own tree is <addin_root>/commands/..., so everything after the LAST 'commands' segment is the
#: part that stays stable across a move.
_MARKER = 'commands'


def tail_after_commands(stored: str) -> list:
    """The path segments that follow the LAST 'commands' segment of 'stored' ([] if there is none).

    Accepts either separator, so a path stored on Windows repairs on macOS and vice versa - the
    whole point of doing this on segments rather than on a literal 'commands\\\\'.
    """
    if not stored:
        return []
    parts = [part for part in stored.replace('\\', '/').split('/') if part]
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] == _MARKER:
            return parts[index + 1:]
    return []


def repair_icon_path(stored: str, addin_root: str, fallback: str = '', exists=os.path.isdir) -> str:
    """Return a resource folder that EXISTS: the stored one rebased onto this install, or 'fallback'.

    Order: the stored path rebased under ``<addin_root>/commands/`` (the move-repair), then the
    stored path as-is (already correct, or a user-supplied folder outside the add-in), then
    'fallback'. Every candidate is probed with 'exists' - never returns an unverified path unless
    the fallback itself is unverifiable, which is the caller's floor, not ours.
    """
    tail = tail_after_commands(stored)
    if tail and addin_root:
        rebased = os.path.join(addin_root, _MARKER, *tail)
        if exists(rebased):
            return rebased + os.sep

    if stored and exists(stored):
        return stored

    return fallback
