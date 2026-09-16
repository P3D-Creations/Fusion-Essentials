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
| 2 | A message box on load: *"Fusion-Essentials MCP server could not start: port 27182 is already in use"* | Fusion's own new built-in MCP server took port 27182 first | Working as designed; needs a user decision |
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

## 2. The MCP port conflict - Fusion now ships its own server on 27182

Observed in Text Commands:

```
[FE-MCP] PORT CONFLICT - port 27182 already in use - Fusion-Essentials MCP is NOT running - likely Fusion's built-in MCP server
```

That line is emitted by `status_log.port_conflict` (`commands/mcpServer/server/status_log.py:233`),
driven from `commands/mcpServer/entry.py` (the `START_PORT_IN_USE` branch), which also raises a
message box and opens Preferences (`_warn_port_conflict`). **This is designed behaviour, not a
bug**: `PORT = 27182` (`commands/mcpServer/entry.py:55`) is deliberately Fusion's well-known MCP
port, and the module docstring already states that whichever server binds first wins.

What changed is the environment: this Insider build added *Preferences > General > API > "Fusion MCP
Server (runs locally on this device)"*, also on 27182. Whichever of the two starts first owns the
port. The later `[FE-MCP] UP - http://127.0.0.1:27182/mcp - 140 tool(s) registered` shows
Fusion-Essentials winning the race after the toggle.

This is also part of "an error when the add-in loads": the port-conflict message box appears at
add-in start.

**Recommendation - a user decision, not a code fix.** Pick one:

- **Turn Fusion's built-in MCP server OFF** (Preferences > General > API) and keep Fusion-Essentials
  on 27182. Existing client configs keep working; the 140-tool surface is the Fusion-Essentials one.
- **Keep Fusion's built-in server** and disable the Fusion-Essentials MCP command in Settings, to
  stop the conflict dialog at every start.

Deliberately **not** implemented: an automatic fallback to 27183. It would silently move the
endpoint out from under every MCP client config that names 27182, and it would make "which server am
I talking to?" ambiguous - the opposite of what the honesty contract in `CLAUDE.md` asks for. If a
fallback is wanted later, it should be an explicit port setting in the MCP Server settings tab
(there is already a `text` input type for exactly this kind of field), not an automatic hop.

---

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

**Recommended fix (not implemented here, see "What was deliberately left alone"):** filter shipped
entries out of the reload set and report them as "skipped (shipped)" rather than "FAILED".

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
prevent. The mac equivalent already exists in `shared_state.get_settings_directory()`
(`~/Library/Application Support`); `default_scan_roots` should be fed from a platform-aware helper.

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

## What was deliberately left alone

- The Add-in Manager reload filter and the `APPDATA` scan roots (#3). Both fixes are small, but
  `commands/addinManager/entry.py` carries ~91 lines of **uncommitted work from another session** in
  the working tree; committing that file would sweep unrelated changes into this fix. Do them once
  that work is committed.
- An automatic MCP fallback port (#2) - see the reasoning above.

## What the user must do

1. Reload (or restart) Fusion-Essentials once. On start it rewrites the stale `img_path` values, and
   the Settings dialog opens again. No hand-editing needed.
2. Decide the MCP ownership of port 27182 (Fusion's built-in server vs Fusion-Essentials') to stop
   the port-conflict dialog at every start.
3. Read `Reload All: N FAILED` as "N shipped Fusion add-ins declined", not as a Fusion-Essentials
   failure, until #3 is fixed.
