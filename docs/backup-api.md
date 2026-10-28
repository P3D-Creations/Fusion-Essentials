# Tool library backup API

External integration contract for Fusion-Essentials (FE) Tool Sync library backups.

FE snapshots a Fusion tool library's JSON to disk before it replace-writes that library, so a
change can be rolled back days or several writes later. A second add-in, **cnc-tool-bridge**
(hereafter *tool-bridge*), also replace-writes libraries (hub `deleteAsset` + `importToolLibrary`)
and should snapshot **through this system** instead of keeping its own, so both add-ins' writes land
in one version history the owner can browse and restore from FE's UI.

This file is the contract. It describes what exists **today** accurately, and marks everything a
cross-add-in integration still needs as **PLANNED** — not yet built, shape proposed here, subject to
change until built and re-stamped.

> Status, 2026-10-27: the backup store, format, retention and FE's own history/restore UI are built
> and live. The pieces an *external* caller needs — a stable entry point, an origin tag, and a
> presence/version handshake — are PLANNED. Tool-bridge cannot integrate against a frozen surface
> yet. Treat the "today" sections as real and the PLANNED sections as a design to confirm.

---

## 1. Requesting a snapshot before a replace

### What exists today

The snapshot logic lives in a pure module, `commands/updateTools/backups.py`. Pure means no
`adsk` import and no Fusion side effects: the caller reads the library JSON itself and hands it in.
Tool-bridge already reads a library's JSON for its own delete-and-reimport, so it holds the
pre-change content a snapshot needs.

```python
backups.write_backup(base_dir, url, library_json,
                     now=None, keep_recent=20, keep_days=30) -> entry
```

| Param         | Meaning                                                                        |
|---------------|--------------------------------------------------------------------------------|
| `base_dir`    | The FE add-in data directory (see section 2). The caller resolves it today.    |
| `url`         | The library URL string, e.g. `hub://.../Shop.hub` or a cloud/local URL. Keyed by a normalized (`%`-decoded, no trailing slash) hash, so encoded and decoded spellings share one folder. |
| `library_json`| The library's **current** content as a dict — the state to preserve. The caller reads this *before* it writes the library. |
| `now`         | Epoch seconds; defaults to `time.time()`. Pass a fixed value only in tests.     |
| `keep_recent` | Retention floor; see section 4.                                                 |
| `keep_days`   | Retention window; see section 4.                                                |

Returns the backup's entry dict: `{'file', 'url', 'timestamp', 'tool_count'}`.

- **Sync or async:** fully **synchronous**, blocking file IO. No `adsk`, no event loop, safe to call
  from any thread. Two writes within the same millisecond get distinct, suffixed stamps, so a burst
  does not collide.
- **Failure semantics:** `write_backup` lets IO errors (`OSError` and friends) **raise**. FE's own
  caller (`library._backup_before_write`) wraps the call in try/except, logs the failure, and
  proceeds with the user's write anyway — *a backup failure must never lose the user's change.* An
  external caller should do the same: attempt the snapshot, and on exception log and continue rather
  than abort the library write.

Call ordering, as FE does it: read current library JSON, `write_backup(...)`, then perform the
replace-write. The snapshot is the pre-change state.

### PLANNED — the external entry point

Today `backups.write_backup` is an internal package function. There is **no** stable import path a
foreign add-in can rely on and **no** documented way for an external caller to obtain `base_dir`
from FE (it computes the path itself today — see section 2). Before tool-bridge integrates, FE will
expose a **public shim** — a small, frozen module whose signatures do not move with internal
refactors — that:

1. resolves `base_dir` for the caller (so the data-dir layout stays FE's private detail), and
2. wraps `write_backup` / `list_backups` / `read_backup` with the `origin` tag (section 3) and the
   API version (section 5).

Proposed shape (names not final):

```python
# PLANNED
from fusion_essentials_backup_api import snapshot_library, BACKUP_API_VERSION
snapshot_library(url, library_json, origin="tool-bridge")  # resolves base_dir internally
```

Until that shim ships, any integration is against internal functions and will break on refactor.

---

## 2. Where backups are stored, and in what format

### What exists today

```
<base>/tool_sync_backups/<url-hash>/<stamp>.json        the library JSON, as read before a write
<base>/tool_sync_backups/<url-hash>/<stamp>.meta.json   {file, url, timestamp, tool_count}
```

- **`<base>`** is the FE add-in data directory:
  - macOS: `~/Library/Application Support/GTF_<addin-folder-name>`
  - Windows: `%USERPROFILE%\AppData\Roaming\GTF_<addin-folder-name>`
  - Other: `~/.GTF_<addin-folder-name>`

  `GTF` is FE's company constant. `<addin-folder-name>` is the **basename of FE's install folder**,
  not a fixed string — for this repo it is `Fusion-Essentials-P3D`, giving
  `~/Library/Application Support/GTF_Fusion-Essentials-P3D` on macOS. An external caller must not
  hard-code the folder name (see the detection note in section 5).

- **`tool_sync_backups`** is `backups.BACKUP_DIR_NAME`.
- **`<url-hash>`** is `backups.url_key(url)` — SHA-1 of the normalized URL. Two spellings of the same
  URL share a folder; two different libraries never collide.
- **`<stamp>`** is sortable local time to the millisecond, e.g. `20260115-143001-250`, suffixed on a
  same-millisecond collision.

**Formats:**

- The `.json` file is the library JSON **verbatim** — exactly what `adsk.cam.ToolLibrary` round-trips
  (a dict with a top-level `data` list of tools). FE writes it back unchanged on restore.
- The `.meta.json` sidecar is a small dict so a listing shows time and tool count without opening the
  (potentially large) library file:

  ```json
  {"file": "20260115-143001-250.json", "url": "hub://.../Shop.hub",
   "timestamp": 1768501801.25, "tool_count": 42}
  ```

Path helpers are public in the module today: `backups.backups_root(base_dir)`,
`backups.url_dir(base_dir, url)`, `backups.url_key(url)`.

### Format stability

The on-disk layout and the meta field set are **stable** (section 6). The one addition planned is the
`origin` field in meta (section 3); readers must tolerate its absence on older backups.

---

## 3. Origin tag — labelling each snapshot's author

### PLANNED — not built today

There is **no** origin/author field in the system today. Every backup's meta is
`{file, url, timestamp, tool_count}` with no record of which add-in wrote it, and FE's history view
shows no author. For a shared history where FE and tool-bridge both write, this is the key missing
piece.

Proposed, minimal and backward-compatible:

- Add an optional `origin=` parameter to `write_backup` (and the public shim), a short slug string.
  FE passes `"fusion-essentials"`; tool-bridge passes `"tool-bridge"`. Default `"fusion-essentials"`
  so existing FE calls need no change.
- Persist it as an `origin` field in the `.meta.json` entry.
- `list_backups` returns it as part of each entry; entries from older backups without the field read
  as `origin` absent, which callers and the UI treat as `"fusion-essentials"` (the only writer before
  the tag existed).

```python
# PLANNED
write_backup(base_dir, url, library_json, origin="tool-bridge")
# meta becomes: {"file","url","timestamp","tool_count","origin":"tool-bridge"}
```

Slug values are a short, documented set (`"fusion-essentials"`, `"tool-bridge"`); treat an unknown
slug as a literal label, never as a trusted path or code identifier.

---

## 4. Retention

### What exists today

`write_backup` prunes the library's folder after every write. It keeps:

- the **`keep_recent`** newest versions (default `KEEP_RECENT = 20`), whatever their age, **and**
- every version written within **`keep_days`** days (default `KEEP_DAYS = 30`),

and deletes the rest (both the `.json` and its `.meta.json`). The two rules are a union: a version
survives if it is recent-by-count **or** recent-by-age.

Retention is **per library URL** (per `<url-hash>` folder) and **shared across origins** — once the
`origin` tag exists, FE and tool-bridge backups of the same library age out together under one count
and one window. Pruning is by timestamp and count only; it does not favour or protect either origin.
Libraries are small JSON, so the defaults are generous; a caller may pass tighter values but should
not assume its own snapshots are exempt from another writer's pruning.

---

## 5. How versions appear in the FE version tracker

### What exists today

FE's Tool Sync palette has a **Restore** (library history) view:

- `library.list_library_backups(url)` -> every stored backup, newest first, each
  `{file, url, timestamp, tool_count}`.
- `app_data.history_view(...)` renders them as rows showing the **local-time** of the snapshot and
  its **tool count**, for the selected library.
- Restoring writes the chosen backup back through the normal save path, which **first backs up the
  content it replaces** — so a restore is itself a new version and is undoable.

Reads are instant and offline (local files); a restore is a library write and obeys the same
online/offline rules as any Tool Sync write (hub/cloud writes refuse while Fusion is offline).

### PLANNED — once origin exists

The history rows will show the **author** of each snapshot (`"fusion-essentials"` / `"tool-bridge"`),
so the owner can see which add-in made each version. No other tracker change is required; tool-bridge
snapshots appear in the same list the moment they are written, because the store is shared.

---

## 6. Detecting FE and its backup API version

### PLANNED — not built today

There is **no** presence probe and **no** API version constant today. An external caller cannot yet
ask "is FE installed and running, and which backup API does it have?" The following is the proposed
handshake:

1. **Version constant.** FE exposes `BACKUP_API_VERSION` (a string, e.g. `"1.0"`) from the public
   shim. The contract in this file is version `1.0` once that shim ships. Callers check it and
   degrade (skip the shared snapshot, keep their own) on an unexpected major.
2. **Presence.** A caller detects an installed-and-running FE without importing its internals. Two
   candidate mechanisms, to pick one when built:
   - a **sentinel file** FE writes into its data dir at startup (e.g.
     `<base>/backup_api.json` holding `{"version": "1.0", "addin": "<folder>", "base_dir": "<path>"}`),
     which also solves `base_dir` discovery for the caller (section 2), or
   - a known module attribute on FE's loaded package that the caller probes via Fusion's script host.

   The sentinel-file route is preferred: it needs no shared process state and hands the caller the
   resolved `base_dir` and version in one read, so the caller never hard-codes the `GTF_<folder>`
   path or the folder name.
3. **Fallback.** If FE is absent or the version is incompatible, tool-bridge keeps whatever local
   snapshot behaviour it has today. The shared store is an enhancement, never a hard dependency —
   neither add-in should fail a library write because the other is missing.

Until this handshake is built, do not ship a tool-bridge integration that assumes FE is present.

---

## 7. Stable API vs internal

| Surface | Status |
|---|---|
| On-disk layout: `<base>/tool_sync_backups/<url-hash>/<stamp>.json` + `.meta.json` | **Stable** |
| Meta fields `file`, `url`, `timestamp`, `tool_count` | **Stable** |
| `url_key` = SHA-1 of normalized (`%`-decoded, no trailing slash) URL | **Stable** |
| Library JSON stored verbatim (the `adsk.cam.ToolLibrary` round-trip shape) | **Stable** |
| Retention model (keep_recent count **union** keep_days window, pruned per write) | **Stable** (defaults may change) |
| Meta field `origin` | **PLANNED**, additive, back-compatible |
| Public shim module + its function signatures | **PLANNED** — the only surface external callers should bind to |
| `BACKUP_API_VERSION` and the presence handshake / sentinel file | **PLANNED** |
| `backups.py` internal functions (`write_backup`, `list_backups`, `read_backup`, `_prune`, the path helpers) | **Internal.** Real and callable, but names/signatures may move with refactors. Do not bind an external add-in to them; use the shim once it exists. |
| `library.*` wiring (`_backup_before_write`, `list_library_backups`, `restore_library`) | **Internal** — FE's own glue; `base_dir` resolution and the Fusion reads live here, not in the pure module. |

### Safety notes for any reader of the store

- `read_backup` rejects any name that is not a plain backup file in the keyed folder (no path
  traversal); it raises `ValueError` on a bad name and the usual open/parse errors otherwise. An
  external reader must apply the same guard — never `open()` a name taken from untrusted input.
- The store is shared mutable state. A reader must tolerate a concurrent prune or write (a listed
  file may vanish before it is read) and a meta file that is missing or unparseable (skip it, as
  `list_backups` does).
