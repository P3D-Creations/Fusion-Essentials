# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync's library backups: a timestamped copy of a tool library's JSON on disk, so a change
can be rolled back days or several writes later. Pure - no adsk; the caller (library) passes the
add-in data directory in, reads the library's JSON, and writes it back through save_library.

LAYOUT
    <base>/tool_sync_backups/<url-hash>/<stamp>.json        the library JSON, as read before a write
    <base>/tool_sync_backups/<url-hash>/<stamp>.meta.json   {file, url, timestamp, tool_count}
    The folder is keyed by a hash of the %-decoded url, so 'hub://H/FE%20Test.hub' and
    'hub://H/FE Test.hub' share one folder and two different libraries never collide. The small
    meta file lets a listing show the time and tool count without opening the library JSON.

RETENTION
    write_backup prunes after each write: it keeps the most recent KEEP_RECENT versions AND every
    version within KEEP_DAYS days, and removes the rest. Both constants are module-level.
"""

import hashlib
import json
import os
import time
from urllib.parse import unquote

#: Keep at least this many of the most recent versions, whatever their age.
KEEP_RECENT = 20
#: Keep every version written within this many days, however many there are.
KEEP_DAYS = 30
#: The folder, under the add-in data directory, all library backups live in.
BACKUP_DIR_NAME = 'tool_sync_backups'
_SECONDS_PER_DAY = 86400.0
_LIB_EXT = '.json'
_META_EXT = '.meta.json'


def _normalize_url(url):
    """A library url reduced to one spelling for keying: %-decoded, no trailing slash."""
    return unquote(str(url or '')).rstrip('/')


def url_key(url):
    """A filesystem-safe folder name for a library url (a hash of its normalized form)."""
    return hashlib.sha1(_normalize_url(url).encode('utf-8')).hexdigest()


def backups_root(base_dir):
    """The folder every library's backups live under."""
    return os.path.join(base_dir, BACKUP_DIR_NAME)


def url_dir(base_dir, url):
    """The folder one library's backups live in."""
    return os.path.join(backups_root(base_dir), url_key(url))


def _meta_name(lib_file):
    """The meta file paired with a library backup file ('a.json' -> 'a.meta.json')."""
    return lib_file[:-len(_LIB_EXT)] + _META_EXT


def _unique_stamp(directory, now):
    """A sortable, collision-free backup stamp for `now` ('20260115-143001-250'), suffixed when a
    file of that name is already in the directory (two writes within the same millisecond)."""
    base = time.strftime('%Y%m%d-%H%M%S', time.localtime(now))
    millis = int(round((now - int(now)) * 1000))
    stamp = f'{base}-{millis:03d}'
    candidate, n = stamp, 1
    while os.path.exists(os.path.join(directory, candidate + _LIB_EXT)):
        candidate, n = f'{stamp}-{n}', n + 1
    return candidate


def write_backup(base_dir, url, library_json, now=None, keep_recent=KEEP_RECENT,
                 keep_days=KEEP_DAYS):
    """Write library_json as a timestamped backup for url, prune, and return the backup's entry.

    entry: {'file', 'url', 'timestamp', 'tool_count'}. The folder is created if absent. The caller
    passes the library's CURRENT content so the backup is the pre-change state.
    """
    now = time.time() if now is None else float(now)
    directory = url_dir(base_dir, url)
    os.makedirs(directory, exist_ok=True)
    tool_count = len((library_json or {}).get('data') or [])
    stamp = _unique_stamp(directory, now)
    lib_file = stamp + _LIB_EXT
    entry = {'file': lib_file, 'url': str(url or ''), 'timestamp': now, 'tool_count': tool_count}
    with open(os.path.join(directory, lib_file), 'w', encoding='utf-8') as handle:
        json.dump(library_json, handle)
    with open(os.path.join(directory, _meta_name(lib_file)), 'w', encoding='utf-8') as handle:
        json.dump(entry, handle)
    _prune(directory, list_backups(base_dir, url), now, keep_recent, keep_days)
    return entry


def list_backups(base_dir, url):
    """Every backup for url as [{'file', 'url', 'timestamp', 'tool_count'}], newest first. An
    unreadable meta file is skipped; a missing folder is []."""
    directory = url_dir(base_dir, url)
    entries = []
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    for name in names:
        if not name.endswith(_META_EXT):
            continue
        try:
            with open(os.path.join(directory, name), encoding='utf-8') as handle:
                entry = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(entry, dict) and entry.get('file'):
            entry.setdefault('timestamp', 0.0)
            entries.append(entry)
    entries.sort(key=lambda e: e.get('timestamp') or 0.0, reverse=True)
    return entries


def read_backup(base_dir, url, lib_file):
    """The library JSON of one backup. Raises ValueError for a name that is not a plain backup
    file (no path traversal), and the open/parse errors otherwise."""
    if os.path.basename(lib_file) != lib_file or not lib_file.endswith(_LIB_EXT) \
            or lib_file.endswith(_META_EXT):
        raise ValueError(f'{lib_file!r} is not a backup file name.')
    with open(os.path.join(url_dir(base_dir, url), lib_file), encoding='utf-8') as handle:
        return json.load(handle)


def _prune(directory, entries, now, keep_recent, keep_days):
    """Remove the backups past retention: keep the keep_recent newest AND everything within
    keep_days days, delete the rest. entries is newest first (list_backups' order)."""
    cutoff = now - keep_days * _SECONDS_PER_DAY
    for position, entry in enumerate(entries):
        if position < keep_recent or (entry.get('timestamp') or 0.0) >= cutoff:
            continue
        for name in (entry['file'], _meta_name(entry['file'])):
            try:
                os.remove(os.path.join(directory, name))
            except OSError:
                pass
