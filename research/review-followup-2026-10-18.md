# Review follow-up: what was fixed, what was measured, what is still owed (2026-10-18)

Companion to `code-review-2026-10-18.md` and `tool-sync-ui-review-2026-10-18.md`. Everything below
is merged on `feat/p3d-integration` (66b8e38) and loaded in Fusion; the unit suite sits at the
macOS baseline (9 failed, 24 errors, all in the known mcpServer/export/sketch/transport files).

## Merged

| Area | Merge | What changed |
|---|---|---|
| Setup Sheets | d82dfe2, 98ace70 | inch surface speed /304.8; feed per rev units; LB preferred over gauge subtraction; drawings keyed by tool identity; per-tool render guard; SIG full angle, TA per side except center drill (included) |
| Add-in Manager, Settings, updater | 26dfe65 | realpath self guard before any Trash action; Reload All never purges itself; self-restart verified; atomic install swap with rollback; one lock for update checks; per-command start/stop isolation; semver pre-release order; zip integrity |
| Tool Sync engine and seam | 969e549, a0cd2bb | Clean/Dedupe/Save Preset adapters on the real engine shapes, keyed by guid; `write_document_tool` drops the update/updateTool paths and removes strays; `relink_group` one entry per tool group; stale-plan refusal; partial Apply results; hub name %-decoding; restore in finally; replies once via returnData; svgs as a map |
| Tool Sync wording | 2547f4a | tabs Update from Library / Update Library / Limit Spindle Speed; Fusion labels and units in change rows; display paths in result lines; Settings headings and tooltips; one preset label table |
| Hybrid matcher | 66b8e38 | evidence scoring (product id, vendor, geometry, name, holder, taper, guid); vendor tolerance (alias, suffix, typo); geometry-only = possible; different vendor = low, never auto-selected; auto-select preference + threshold; exclusions; master library rpm chain; Tool Library style picker |

## Measured live (zDev sandbox and read-only reads)

- Hub URLs keep spaces unencoded: `hub://P3D Creations/zDev/FE Test Datron.hub`.
- Hub replace: deleteAsset ~14 s, importToolLibrary ~3.5 s, re-read shows the new content at once.
- Fusion re-derives preset `f_z` from `v_f`, `n` and the flute count on import: preset values are a
  linked set. The strict verify refused an inconsistent test write and restored the snapshot.
- Limit Spindle Speed end to end on `FE Test Datron.hub` with a 30000 rpm cap on zDev: 4 tools
  updated in 26 s, feed per tooth unchanged, literal "mmpm" expressions rewritten, hub note shown.
- No library walk at add-in start; the first palette open walked 63 libraries in 2.3-3.1 s.
- Settings rows after reload: Automatic method (migrated from Product ID), auto-select on, Best,
  excluded and master library text rows, machine folder rows with the new tooltips.
- Matcher on the real Datron library (31 tools): exact product id -> certain 100 and auto-selected;
  siblings with related ids (Rougher, LONG, medium) -> possible 43-67, not selected.
- Sample-library angles: drills SIG 118 (full), spot drill / counter sink SIG 90, center drill
  TA 60 (included), chamfer mill TA 45 / 60 (per side), tapered mill TA 5 / 10.
- Fusion relaunch: the Auto Save Recovery dialog blocks add-in loading; `JSLoadedScriptsinfo`
  holds the real run-on-startup flag (set true for Fusion-Essentials).

## Still owed live (need a CAM document; Vacuum Chuck CAM when its location is known)

1. `relink_group` / `replace_tool`: pull with three operations sharing one tool; expect one new
   entry, old entry removed when unused, count unchanged, and the new entry's guid recorded.
2. `write_document_tool` via Save Preset and Push "also save to the document tool": no brace-guid
   strays, count unchanged, cutting values preserved.
3. `same_tool` / `REDERIVED_FIELDS` on a document tool write: extend the set if a genuine write is
   reported as "re-read differently".
4. `plan._PRESET_VALUE_KEYS`: `tool_feedRetract`, `tool_stepdown`, `tool_stepover` existence and
   units.
5. Page in Fusion's web view: tabs, change table rows, result lines, picker table, excluded marker,
   sticky bar, dark/light theme against Fusion's theme (screen was locked during this session).
6. Operation dialog buttons: action strings and palette opening from the modal dialog.
7. Setup Sheets: `tool_surfaceSpeed` / `tool_feedCuttingRel` units on a turning operation;
   `assemblyGaugeLength` unit with an inch tool in a mm holder; stickout with a shaft.
8. Add-in Manager: dev symlink duplicate rows; table id reuse; self-restart with the dialog open;
   `.previous` / `.staging` / `.outgoing` in the scan; Windows `os.replace` on the running add-in.
9. Matcher: master copy guid equality after a copy between libraries; Update from Library with
   "Master copy" presets re-limited to the cap.

## Open decisions for the owner

- `.bundle` removal from `ApplicationPlugins` still moves to the Trash (rule named only the AddIns
  folder).
- Matcher migration moved a stored "Product ID" match method to "Automatic" once.
- Sandbox tools in `FE Test Datron.hub` now carry the clamped 30000 rpm presets.
