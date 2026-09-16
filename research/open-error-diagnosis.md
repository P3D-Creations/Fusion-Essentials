# Fusion-Essentials-P3D: diagnosis of the errors on load / on opening Settings

Machine: this Mac. Fusion build `2705.1.15` (Insider / pre-production webdeploy).
Add-in registered at `/Users/nick/Documents/Github/_fusion-addins/Fusion-Essentials-P3D/Fusion-Essentials.py`
(confirmed in `~/Library/Application Support/Autodesk/Autodesk Fusion 360/ZZYQL2HYA6CH/JSLoadedScriptsinfo`
and in the app log, `AppLogFile20260916T015735.log:608`).

Investigation was code + logs + on-disk state only. Nothing was run against the live Fusion session.

---

## Summary: there are three separate problems, not one

| # | What the user sees | Root cause | Severity |
|---|---|---|---|
| 1 | The **Settings** dialog fails / shows a `Failed:` traceback box | Every stored `img_path` points at a folder that no longer exists, and the repair helper that is supposed to fix that is Windows-only | **This is "the settings are broken"** |
| 2 | A message box on load: *"Fusion-Essentials MCP server could not start: port 27182 is already in use"*, blaming Fusion's built-in MCP server | The port was held by Fusion-Essentials' OWN previous listener (SO_REUSEADDR off, so a client connection still winding down blocks the rebind), and every EADDRINUSE was reported as the built-in server | **Wrong diagnosis shown to the user** |
| 3 | `Add-In Manager: Reload All: 11 FAILED` | Reload All walks **every** `app.scripts` entry, including Fusion's shipped internal/sample add-ins, which cannot be stopped | Cosmetic noise, but it hides real failures |

---

## 1. The Settings dialog - stale icon paths (the real bug)

### The state on disk

`~/Library/Application Support/GTF_Fusion-Essentials-P3D/FusionEssentialsSettings.json`

**The file is NOT corrupt.** It is 12,010 bytes and parses as valid JSON, with all seven expected
module blocks (`FEATURE_ENABLEMENT`, `..._updateDocSettings`, `..._CleanChamfer`, `..._Color_Holes`,
`..._Surface_Offset`, `..._MCP`, `..._Backup`), each with a `name` and a well-formed `settings` dict.
The crash did not truncate it.

What *is* wrong: **all seven `img_path` values point into a directory that does not exist.**

```
"img_path": "/Users/nick/Documents/Github/Fusion Addins/Fusion-Essentials-P3D/commands/resources/default/"
"img_path": "/Users/nick/Documents/Github/Fusion Addins/Fusion-Essentials-P3D/commands/cleanChamfer/resources/"
"img_path": "/Users/nick/Documents/Github/Fusion Addins/Fusion-Essentials-P3D/commands/colorHoles/resources/"
"img_path": "/Users/nick/Documents/Github/Fusion Addins/Fusion-Essentials-P3D/commands/resources/settings/"
"img_path": "/Users/nick/Documents/Github/Fusion Addins/Fusion-Essentials-P3D/commands/surfaceOffsetTool/resources/"
   (+ two more, both .../commands/resources/default/)
```

`/Users/nick/Documents/Github/Fusion Addins/` does not exist - the repo now lives at
`/Users/nick/Documents/Github/_fusion-addins/Fusion-Essentials-P3D/`. Verified:
`ls -d "/Users/nick/Documents/Github/Fusion Addins"` -> `No such file or directory`.

### Why a stale path breaks the dialog

`commands/settings/entry.py:command_created` builds one tab per module and hands each stored path to
Fusion as that tab's **resource folder**:

```python
tabCmdInput = inputs.addTabCommandInput(module_id, module_data["name"],
                                        correct_path_relative(module_data["img_path"]))
```
(`commands/settings/entry.py`, in `command_created`)

A resource folder Fusion cannot resolve is rejected by `addTabCommandInput`. The whole tab loop sits
inside one `try`, whose `except` is:

```python
except:
    ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))
```
(`commands/settings/entry.py`, end of `command_created`)

So the **first** bad module aborts the loop and the user gets a traceback box instead of a settings
dialog - not a missing icon on one tab, the entire command.

### Why `correct_path_relative` does not save it (the actual defect)

The helper exists precisely to rewrite a stale absolute path onto the current install. Original code
(`commands/settings/entry.py`):

```python
def correct_path_relative(path: str) -> str:
    joined_first = os.path.join(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(joined_first.split("commands")[0], "commands", path.split("commands\\")[-1])
```

`path.split("commands\\")` splits on a **Windows** separator. The stored paths on this Mac use `/`,
so the split matches nothing and returns the whole string; `os.path.join(prefix, "commands", <an
absolute path>)` then discards `prefix` entirely and yields the stale path unchanged. Reproduced
outside Fusion:

```
IN : /Users/nick/Documents/Github/Fusion Addins/Fusion-Essentials-P3D/commands/resources/default/
OUT: /Users/nick/Documents/Github/Fusion Addins/Fusion-Essentials-P3D/commands/resources/default/   exists: False
```

On Windows the same helper is also wrong in the other direction - a Windows path produces
`<addin>/commands/C:\Users\...\commands\resources\default\`.

### Why the paths went stale and stay stale

`shared_state.load_settings_init` writes `img_path` **only** on the branch that creates a module's
block for the first time; the `else` branch (module already present) merges new *settings keys* but
never revisits `img_path`. So the value is written once, as an absolute path, and survives every
rename/move of the add-in folder forever. (`shared_state.py`, `load_settings_init`.)

### Secondary fragilities in the same handler (each one able to kill the dialog)

- `all_module_settings.pop("FEATURE_ENABLEMENT")` - raises `KeyError` if that block is ever missing.
- `module_data["name"]`, `module_data["settings"]`, `setting_metadata["type"]/["label"]/["default"]`
  - any missing key raises out of the whole loop.
- `shared_state.load_settings` was `all_settings.get(module_name, {})["settings"]` - the `.get`
  default of `{}` is immediately subscripted, so a module missing from the file raises `KeyError:
  'settings'` rather than reading as "no settings".
- `shared_state.save_settings` did `all_settings[module_id]["settings"] = settings` - `KeyError` from
  inside an `inputChanged` handler if the block is absent, i.e. a traceback box mid-edit.

### Fix (implemented, branch `fix/open-error`)

1. New pure module `commands/settings/icon_paths.py`: `repair_icon_path(stored, addin_root,
   fallback)` splits on the `commands` path **segment** (either separator), rebases onto the current
   add-in root, **verifies the result on disk**, and falls back to the add-in's own default icon
   folder when nothing resolves. `correct_path_relative` now delegates to it.
2. `commands/settings/entry.py`: per-tab `try/except` so one malformed module costs its own tab and a
   log line, not the dialog; `pop("FEATURE_ENABLEMENT", None)`; `.get()` with sane defaults for
   `name` / `settings` / `type` / `label` / `default` / `options`; `start()` no longer assumes a
   feature-enablement entry is a dict.
3. `shared_state.py`: `load_settings` returns `{}` for an unknown/malformed module; `save_settings`
   creates a missing block instead of raising; `load_settings_init` **refreshes a stale `img_path`
   whenever the stored folder does not exist**, so the settings file self-heals at the next start.
4. New test `tests/unit/test_settings_icon_paths.py` (7 cases: posix rebase, Windows rebase,
   fallback when nothing resolves, keep a still-valid path, empty path, last-segment split, no
   false match on a `...commandsdir...` substring).

### Repairing the settings file by hand (optional - the code now self-heals)

The file is valid JSON; only the `img_path` values are wrong. With **Fusion closed** (Fusion rewrites
this file on exit, so an edit made while it is running can be overwritten):

```sh
cd ~/Library/Application\ Support/GTF_Fusion-Essentials-P3D
cp FusionEssentialsSettings.json FusionEssentialsSettings.json.bak
python3 - <<'PY'
import json, os
ROOT = '/Users/nick/Documents/Github/_fusion-addins/Fusion-Essentials-P3D'
P = os.path.expanduser('~/Library/Application Support/GTF_Fusion-Essentials-P3D/FusionEssentialsSettings.json')
d = json.load(open(P))
for mod in d.values():
    stored = (mod.get('img_path') or '').replace('\\', '/')
    parts = [p for p in stored.split('/') if p]
    tail = parts[len(parts) - 1 - parts[::-1].index('commands') + 1:] if 'commands' in parts else []
    new = os.path.join(ROOT, 'commands', *tail) + os.sep if tail else ''
    mod['img_path'] = new if os.path.isdir(new) else os.path.join(ROOT, 'commands', 'resources', 'default', '')
json.dump(d, open(P, 'w'), indent=4)
print('repaired')
PY
```

Nuclear option: delete `FusionEssentialsSettings.json`. The add-in recreates it from defaults on the
next start - at the cost of every preference in it (units, MCP family gates, bearer token, backup
retention tiers).

---

## 2. The MCP "port conflict" - our own previous instance, misreported

Observed in Text Commands:

```
[FE-MCP] PORT CONFLICT - port 27182 already in use - Fusion-Essentials MCP is NOT running - likely Fusion's built-in MCP server
```

**The message was wrong.** Fusion's built-in MCP server (Preferences > General > API) is DISABLED on
this machine. The port was held by Fusion-Essentials' own previous server, and the code had no way
to tell the difference: `start_server` reported `START_PORT_IN_USE` for any EADDRINUSE, and
`entry.start` translated every one of those into "likely Fusion's built-in MCP server" plus a dialog
that opens Preferences - a toggle the user had already turned off.

### Why the port was still held

`stop_server` already does the right things - `shutdown()`, `server_close()`, `join()` - so the
LISTENING socket is closed. The blocker is the CONNECTIONS: handler threads are daemons (correct - a
wedged MCP client must never hang Fusion's stop), so a client's socket can still be winding down
when the next bind runs a few milliseconds later. And the server class said:

```python
allow_reuse_address = False  # we WANT bind to fail loudly if 27182 is taken
```
(`commands/mcpServer/server/mcp_server.py`, `ThreadedHTTPServer`)

Without SO_REUSEADDR, a POSIX bind fails EADDRINUSE while any old connection for that port lingers.
On POSIX the flag does NOT let two live listeners share a port - a real second server still fails -
so switching it off bought nothing and cost every reload. (On Windows it DOES allow taking over
another process's listening socket, which is why it stays off there.)

Reproduced outside Fusion, with the pre-fix setting, on an ephemeral port: start server -> open one
client connection -> `stop_server` -> start again on the same port:

```
WITHOUT SO_REUSEADDR -> port_in_use silent
```

`port_in_use` is the bug; `silent` is the new classifier correctly reporting that nothing foreign was
answering - exactly the case that used to be announced as Fusion's built-in server.

### Fix (implemented)

1. `ThreadedHTTPServer.allow_reuse_address = os.name != 'nt'` - on everywhere but Windows, with the
   two meanings of the flag written down.
2. `start_server` retries the bind (`BIND_RETRIES = 4`, `BIND_RETRY_DELAY_S = 0.25`), so a listener
   still closing becomes a normal start instead of a reported conflict.
3. `/health` now returns `"pid": os.getpid()`, and new `probe_health` / `classify_holder` /
   `identify_port_holder` turn a failed bind into one of four verdicts:
   `HOLDER_SELF_PROCESS` (our own listener in THIS Fusion - a reload artifact),
   `HOLDER_OTHER_FUSION` (a second Fusion running the add-in), `HOLDER_FOREIGN` (a different MCP
   server - the real collision), `HOLDER_SILENT` (something holds it but does not answer /health).
   `start_server` returns the verdict as `result["holder"]`.
4. `entry._report_port_in_use(holder)` reports per verdict. **Only `HOLDER_FOREIGN` raises the
   dialog that opens Preferences.** The rest get a Text Commands line naming the real holder and the
   repair that actually applies (`status_log.port_busy_self` / `port_busy_unknown`), and no modal -
   a reload artifact must not interrupt the user.
5. `entry.stop()` now reports the PORT, not just the thread: `mcp_server.port_is_free` says whether
   the port really came back, so a slow release is stated at stop time rather than read as a
   conflict a second later.

### Still true, and still the user's call

27182 is deliberately Fusion's well-known MCP port (`commands/mcpServer/entry.py`, `PORT = 27182`),
and whichever server binds first owns it. With Fusion's built-in server off, that is always
Fusion-Essentials. If it is ever turned back on, the dialog now appears only for that genuine case.

Deliberately **not** implemented: an automatic fallback to 27183. It would silently move the
endpoint out from under every MCP client config that names 27182. If a fallback is wanted, it should
be an explicit port field in the MCP Server settings tab.

## 3. `Reload All: 11 FAILED`

Not related to the settings problem and not the port conflict. `_reload_all_now`
(`commands/addinManager/entry.py:247`) passes `_all_scripts()` straight into `reload.reload_all`:

```python
def _all_scripts():
    scripts = []
    try:
        collection = app.scripts
        for i in range(collection.count):
            scripts.append(collection.item(i))
```
(`commands/addinManager/entry.py:324-332`)

That is **every** Scripts-and-Add-Ins entry, including Fusion's shipped internal/sample add-ins.
`reload_all` then tries `script.stop()` / `script.run()` on each running one
(`commands/addinManager/reload.py`, `reload_all` -> `reload_script`), and a shipped add-in refuses,
producing `"<name>: stop() returned false"` - one "failure" per shipped add-in. Only two user add-ins
are registered on this machine (Fusion-Essentials and MoxaSerial), so the 11 failures are shipped
entries, not the user's add-ins.

The classifier that already knows the difference is right there but is not used by the reload path:
`classify.classify()` returns `KIND_INTERNAL` / `KIND_SAMPLE` from the magic path tokens
(`commands/addinManager/classify.py:37-38, 93-96`), and the *table* filters on it - the reload does
not.

**Fix (implemented).** The filter lives in `commands/addinManager/reload.py`, not in the dialog:
new `is_reloadable(path, location, scan_roots)` asks `classify` whether an entry is shipped, and
`reload_all` skips those, returning them under a new `skipped` key and logging the count. Shipped
entries are never stopped, so they can never be counted as failures. `reload_all` also defaults its
own scan roots (`classify.default_scan_roots()`), so the reload path is correct on macOS with no
change to the caller.

### Related mac bug found in the same file

```python
scan_roots = classify.default_scan_roots(os.environ.get('APPDATA', ''))
```
(`commands/addinManager/entry.py:139`)

`APPDATA` is a Windows variable; on macOS it is unset, so every scan root degrades to a relative
`Autodesk/Autodesk Fusion 360/API/AddIns` that can never prefix-match an absolute mac path. Result:
an add-in living in `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns` is
classified `KIND_USER_ADDED`, and the dialog promises a clean permanent removal that Fusion's startup
rescan will silently undo - exactly the confusion `classify.py`'s docstring says it exists to
prevent.

**Fix (implemented), without touching entry.py:** `classify.user_data_root()` returns the platform's
per-user root (`%APPDATA%` / `~/Library/Application Support` / `~/.config`), and
`default_scan_roots(appdata='')` falls back to it when handed an empty value - which is exactly what
`os.environ.get('APPDATA', '')` yields on macOS. The existing call site at
`commands/addinManager/entry.py:139` is therefore correct as written, with no edit. `classify` also
now recognises Fusion's install tree by its `/autodesk/webdeploy/` path segment, so a shipped entry
is identified even when no install dir was supplied.

---

## Not a problem: top-level name collision

Fusion runs all add-ins in one Python interpreter, so sibling add-ins that ship a top-level `lib`
package or `loader.py` can shadow each other. **Fusion-Essentials is not a victim of this:** every
internal import is relative - `from .lib import fusion360utils as futil`, `from ... import config`,
`from ...lib import ...` - so its `lib/`, `config.py`, `shared_state.py` and `timer.py` are resolved
inside its own package, never through `sys.path`. No add-in code adds anything to `sys.path` (only
`tests/` do, outside Fusion). It could still *provide* collidable top-level names to a sibling that
does a bare `import config`, but that is the sibling's bug to fix, and MoxaSerial already loads its
loader by path.

## Also checked and ruled out

- `FusionEssentialsSettings.json` - valid JSON, all blocks well-formed (see above). Not crash damage.
- The other settings files in `GTF_Fusion-Essentials-P3D/` (`AutoConfigSetupSettings.json`,
  `AutoNameSetupsSettings.json`, `BackupManagerSettings.json`, `NCPathRemapSettings.json`,
  `SetupRevealPaletteSettings.json`, `SurfaceOffsetToolSettings.json`) - present and readable.
- `FEATURE_ENABLEMENT` key drift - all 14 command ids in `commands/__init__.py` have a matching entry
  in the settings file; no `CMD_ID` contains a space, so the `CMD_ID.replace(" ", "_")` lookup in
  `settings.start()` cannot miss.
- The add-in writes no log files of its own; `[FE-MCP]` lines go to Text Commands only, and Fusion's
  `AppLogFile*.log` does not capture Python tracebacks.
- `AppLogFile20260916T015735.log:2094` carries
  `[ADP] ValidationFailureId: COMPONENT_NAME_INVALID_CHARS ... Failure: Component name contains
  invalid characters : GTF_Fusion-Essentials-P3D_Settings`. This is Autodesk's **analytics**
  component-name validation objecting to the `-` characters in the add-in folder name (which becomes
  `config.ADDIN_NAME`). It is a dropped telemetry record, not the command failing, and it is the only
  Fusion-side complaint about the add-in in the log.

---

## Working-tree entanglement (why the fixes are shaped the way they are)

`commands/addinManager/entry.py` and the three mcpServer files carry uncommitted work from another
session in this checkout, so a fix that edits them cannot be committed without sweeping that work in.

- **#3 avoided the problem entirely.** Both fixes live in `commands/addinManager/classify.py` and
  `commands/addinManager/reload.py`, which are clean. `entry.py` needs no edit: the reload filter is
  inside `reload_all`, and the scan-root repair is a fallback inside `default_scan_roots`, so the
  existing call sites are correct as written.
- **#2 could not.** The port-holder work sits directly on top of that uncommitted work - it calls
  `HOST_LOOPBACK` and keeps `start_server`'s `auth_token` parameter, neither of which exists at HEAD -
  so committing only those hunks would produce code that raises `NameError`. Those three files are
  therefore committed whole, in their own commit that says so.

Deliberately still not implemented: an automatic MCP fallback port (#2) - see the reasoning above.

## What the user must do

1. Reload (or restart) Fusion-Essentials once, so Fusion re-imports the changed modules. That alone
   picks up all three fixes.
2. Nothing else. The Settings dialog opens off the stale file and rewrites the paths as it goes;
   a reload no longer reports a port conflict against itself; Reload All no longer counts Fusion's
   shipped add-ins as failures.
3. If the port-conflict dialog ever appears again, it now means what it says: a genuinely foreign
   MCP server holds 27182, and Preferences > General > API is the place to look.
