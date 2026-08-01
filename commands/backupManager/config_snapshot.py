# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Take and restore snapshots of Fusion's configuration files.

No adsk, no network - just files, hashes and a manifest. That keeps the risky half of the feature
(overwriting the user's live preferences) testable against a synthetic tree.

WHAT A SNAPSHOT IS
    A directory containing a copy of each captured file, laid out by the SnapshotItem key from
    paths.py, plus a backup_manifest.json recording where each file came from, its size, mtime and
    SHA-256. Files are copied byte-for-byte and never parsed - Fusion's Options XML is UTF-16 and
    round-tripping it through a parser is a good way to corrupt settings nobody was trying to change.

WHY RESTORE MATCHES BY KEY, NOT BY STORED PATH
    The manifest records the absolute source path, but restore deliberately ignores it and recomputes
    the destination from the CURRENT machine's roots and account id. Restoring a snapshot taken under
    a different Windows account or Autodesk id would otherwise write into a stale profile folder that
    Fusion never reads, and report success. The stored path is kept for display and for diagnosing
    exactly that situation.

WHAT RESTORE CANNOT DO
    Fusion loads these files once at startup and holds them in memory, overwriting several on exit.
    Restoring while Fusion runs therefore does NOT change the running session, and Fusion may clobber
    what was just written. Restore reports this rather than implying a live apply; see
    paths.RESTART_REQUIRED. The honest sequence is: restore, close Fusion, reopen.

BEFORE OVERWRITING ANYTHING
    apply_restore copies each file it is about to replace into a rollback folder first. A restore
    that turns out to be the wrong snapshot is then one copy away from being undone, which matters
    because the thing being overwritten is the user's entire preference set.
"""

import hashlib
import json
import os
import shutil
from collections import namedtuple

MANIFEST_NAME = 'backup_manifest.json'

#: Bumped only when the manifest layout changes in a way older readers cannot handle.
MANIFEST_VERSION = 1

CapturedFile = namedtuple('CapturedFile', 'key category rel source size mtime sha256')
SnapshotResult = namedtuple('SnapshotResult', 'root manifest captured missing failed')
SnapshotResult.__doc__ = """Outcome of taking a snapshot.

root      the snapshot directory
manifest  the manifest dict as written
captured  list of CapturedFile actually copied
missing   list of (key, path) that did not exist - normal, not an error
failed    list of (key, path, message) that existed but could not be copied - a real partial failure
"""

RestoreAction = namedtuple('RestoreAction', 'key category source dest exists_now same_content')
RestoreResult = namedtuple('RestoreResult', 'restored skipped failed rollback_root restart_required')


def sha256_of(path, read=None) -> str:
    """SHA-256 of a file, streamed. 'read' is injectable so tests need no real files."""
    if read is not None:
        return hashlib.sha256(read(path)).hexdigest()
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def take_snapshot(items, dest_root, *, user_id, taken_at, fusion_version='', label='',
                  expand=None, copy=shutil.copy2, makedirs=os.makedirs, getsize=os.path.getsize,
                  getmtime=os.path.getmtime, hasher=sha256_of) -> SnapshotResult:
    """Copy every file covered by 'items' into dest_root and write the manifest.

    A source that does not exist is recorded in 'missing' and is not an error - a machine that has
    never opened the CAM workspace has no post processors. A source that exists but cannot be copied
    IS an error and lands in 'failed'; the snapshot is still written, with the failure recorded in
    the manifest, so a partial capture is never mistaken for a complete one.
    """
    from . import paths as _paths
    expand = expand or _paths.expand

    captured, missing, failed = [], [], []
    makedirs(dest_root, exist_ok=True)

    for item in items:
        pairs = expand(item)
        if not pairs:
            missing.append((item.key, item.path))
            continue
        for source, rel in pairs:
            dest = os.path.join(dest_root, rel)
            try:
                makedirs(os.path.dirname(dest), exist_ok=True)
                copy(source, dest)
                captured.append(CapturedFile(
                    key=item.key,
                    category=item.category,
                    rel=rel.replace('\\', '/'),
                    source=source,
                    size=_safe(getsize, source, default=0),
                    mtime=_safe(getmtime, source, default=0.0),
                    sha256=_safe(hasher, source, default=''),
                ))
            except Exception as exc:            # noqa: BLE001 - reported, never swallowed
                failed.append((item.key, source, str(exc)))

    manifest = {
        'manifest_version': MANIFEST_VERSION,
        'taken_at': taken_at,
        'label': label,
        'user_id': user_id,
        'fusion_version': fusion_version,
        'categories': sorted({item.category for item in items}),
        'files': [captured_file._asdict() for captured_file in captured],
        'missing': [{'key': key, 'path': path} for key, path in missing],
        'failed': [{'key': key, 'path': path, 'error': message} for key, path, message in failed],
    }
    with open(os.path.join(dest_root, MANIFEST_NAME), 'w', encoding='utf-8') as handle:
        json.dump(manifest, handle, indent=2)

    return SnapshotResult(dest_root, manifest, captured, missing, failed)


def read_manifest(snapshot_root) -> dict:
    """Load a snapshot's manifest. Raises if it is absent or unreadable - restore must not guess."""
    path = os.path.join(snapshot_root, MANIFEST_NAME)
    with open(path, 'r', encoding='utf-8') as handle:
        manifest = json.load(handle)
    if manifest.get('manifest_version') != MANIFEST_VERSION:
        raise ValueError(
            f'{path}: manifest_version {manifest.get("manifest_version")!r} is not the '
            f'{MANIFEST_VERSION} this add-in writes - refusing to restore from it'
        )
    return manifest


def plan_restore(manifest, snapshot_root, live_items, categories=None,
                 exists=os.path.exists, hasher=sha256_of) -> list:
    """Work out what a restore would write, without writing anything.

    Destinations are recomputed from 'live_items' (this machine's current paths) keyed by item key -
    never from the manifest's stored source path, which may name a different account's profile.
    A manifest entry whose key no longer exists in live_items is dropped and reported by the caller;
    that means the snapshot came from a Fusion version that stored something this one does not.
    """
    by_key = {item.key: item for item in live_items}
    wanted = set(categories) if categories else None

    actions = []
    for entry in manifest.get('files', []):
        category = entry.get('category')
        if wanted is not None and category not in wanted:
            continue
        item = by_key.get(entry.get('key'))
        if item is None:
            continue

        rel = entry.get('rel', '')
        source = os.path.join(snapshot_root, rel.replace('/', os.sep))
        dest = _destination_for(item, entry, rel)

        present = exists(dest)
        same = False
        if present and entry.get('sha256'):
            try:
                same = hasher(dest) == entry['sha256']
            except Exception:               # noqa: BLE001 - unreadable target is simply "not same"
                same = False
        actions.append(RestoreAction(entry.get('key'), category, source, dest, present, same))
    return actions


def _destination_for(item, entry, rel):
    """Live path for one manifest entry: the item's own path for a single file, else inside it.

    A KIND_FILE item's path IS the destination. A KIND_GLOB/KIND_TREE item's path is a directory, and
    the archive-relative path carries the key as its first segment, so the remainder is what goes
    below that directory.
    """
    from . import paths as _paths
    if item.kind == _paths.KIND_FILE:
        return item.path
    parts = rel.split('/')
    tail = parts[1:] if parts and parts[0] == item.key else parts
    return os.path.join(item.path, *tail)


def apply_restore(actions, rollback_root, *, skip_unchanged=True, copy=shutil.copy2,
                  makedirs=os.makedirs, exists=os.path.exists) -> RestoreResult:
    """Perform a planned restore, saving each file it replaces into rollback_root first.

    Each destination that already exists is copied to rollback_root before being overwritten, so a
    wrong restore can be reversed. A file whose content already matches the snapshot is skipped when
    skip_unchanged, which keeps the rollback folder to only what actually changed.
    """
    restored, skipped, failed = [], [], []
    categories = set()

    for action in actions:
        categories.add(action.category)
        if skip_unchanged and action.same_content:
            skipped.append((action, 'already identical to the snapshot'))
            continue
        try:
            if action.exists_now and exists(action.dest):
                rollback_dest = os.path.join(rollback_root, action.key, os.path.basename(action.dest))
                makedirs(os.path.dirname(rollback_dest), exist_ok=True)
                copy(action.dest, rollback_dest)
            makedirs(os.path.dirname(action.dest), exist_ok=True)
            copy(action.source, action.dest)
            restored.append(action)
        except Exception as exc:                # noqa: BLE001 - reported, never swallowed
            failed.append((action, str(exc)))

    from . import paths as _paths
    restart = sorted(categories & _paths.RESTART_REQUIRED)
    return RestoreResult(restored, skipped, failed, rollback_root, restart)


def _safe(func, *args, default=None):
    try:
        return func(*args)
    except Exception:                           # noqa: BLE001 - metadata is best-effort
        return default
