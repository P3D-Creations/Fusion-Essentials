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

## Second round (same day): independent review of the merges, and a live regression

- A reviewer (read-only) rejected the first Tool Sync merges on two design holes in the new
  document-write path: the replaced tool was retired by guid (fails if Fusion keeps the guid on
  relink, then poisons every later write on that tool) and operation 0's attachment to the new
  entry was never verified. Fixed in 833bb78: retire by index with a usage and content check,
  `_check_attached` after the loop, partial results re-read after a raise, plan kept on a pre-write
  refusal, vendor subset rule limited to descriptor words, master-copy ambiguity reported,
  Renumber hidden for unused near twins, raw parameter names out of messages.
- That merge introduced a live regression: the hub replace listed the folder through a fresh
  `CAMManager.get()` right after a failed read. Measured: Fusion's API error is STICKY - after
  `toolLibraryAtURL` raises "Invalid library locator" (a deleted address never returns None),
  `CAMManager.get()` and fresh `.libraryManager.toolLibraries` chains re-raise it until a call on
  an already-held object succeeds. The engine concluded "unknown", stopped, and left two zDev
  sandbox libraries deleted (both re-created from the Datron library copies). Also measured:
  `Python.Run` reports a script failed, output lost, when that flag is set at the end.
- Fixed in 4de680c: one held `ToolLibraries` object per operation, the raise is ABSENT when the
  held listing confirms it, the delete is polled on the listing for up to 20 s, and an unconfirmed
  delete restores the snapshot instead of stopping. Live after the fix: a replace of the 4-tool
  sandbox library took 18.9 s, verified, flag clear; an injected import failure restored the
  snapshot in 11.5 s with the message "It was restored from the copy read before the write."

## Third round: document-side checks in Vacuum Chuck CAM (UCF / Order 2562)

Run through the real engine functions with `sys_execute_script`, results logged to a file, the
document closed without saving afterwards.

- `_PRESET_VALUE_KEYS` (owed check 4): `tool_feedRetract` exists (mm/min, expression
  `tool_feedPlunge`), `tool_stepdown` and `tool_stepover` exist and read in cm (2 mm = 0.2);
  surface speed reads mm/min. The scaling in `plan.preset_from_operation` is right.
- `relink_group` on the 8 mm tool shared by 5 operations (owed check 1): `op.tool =
  Tool.createFromJson(...)` files a NEW entry under a fresh brace guid - the written guid is never
  kept, so retiring by index was the right call. The first operation moved and kept its cutting
  values (8 parameters restored and verified), then the verify FAILED: Fusion re-derives preset
  `v_c`, `f_n`, `f_z` and `v_f_transition` (follows `v_f`), and the transient `op.tool` JSON lacks
  `expressions.tool_description`. The group stopped with one operation on the new entry and four
  on the old (owed check 3 answered: REDERIVED_FIELDS had to grow). Fixed in 5522a8b (preset
  wildcard in REDERIVED_FIELDS; the test fake now files under a brace guid and re-derives like
  Fusion) and 5d85fa2 (Fusion files an emptied `expressions` dict without the key).
- `sync.apply` 'name' group left the document tool's `expressions.tool_description` as the old
  single-quoted literal; Fusion keeps the stale expression. Top-level expressions also carry
  `tool_productId`, `tool_bodyLength`, `tool_fluteLength`, `tool_shoulderLength`. Fixed in
  5522a8b: a changed field takes the source's expression or drops the stale one.
- Live after the fixes (owed checks 1, 2): relink of the 5-operation tool in 3.6 s, count
  unchanged, old entry removed by index, all five operations on one brace-guid entry, cutting
  values kept (8 parameters each); Push "also save to the document tool" (write_planned_tool) in
  3.5 s with the comment read back. The filed entry lands at the END of the document tool list.
- Renumber to 7 (number, length and diameter offset) in 0.9 s. Deduplicate: an identical clone
  merged, the unused copy removed; a near group with a different preset list stays disabled.
  Clean: `DocumentToolLibrary.add` works for making an unused tool; two unused tools removed; a
  tool with no guid is refused ("its removal cannot be verified"), which is the honest answer.
- Save Preset FAILED its verify after landing: a new preset gets a guid from Fusion when written
  without one; `v_f_retract` is not a preset key (dropped); writing `stepover` turns
  `use-stepover` on. `presets.preset_diff` also listed description / material / use-stepdown /
  use-stepover rows as "Cutting value". Edge: a JSON identical to the operation's tool files no
  new entry (count unchanged), so `_filed_entry` found nothing. Fixed in 2ca5590; live after it:
  Save Preset with a new name, then an update of it after a feed change, both ok (0.3 s / 0.7 s),
  the supplied uuid4 kept by Fusion, count unchanged, cutting values kept, no `v_f_retract`.
- Owner rule (2026-10-18) for stepdown / stepover in a saved preset: stepdown is always written
  (use-stepdown turning on is wanted); stepover is written unless it equals 100% of the tool
  diameter, which is "no stepover" (no key, use-stepover False, one note). Replaces the "only
  when the base preset uses it" rule from 2ca5590; in 518de4c. The full-width case is covered by
  unit tests only: setting an operation's `tool_stepover` expression through the API leaves its
  value unchanged, so it could not be staged live (feeds do update).
- One more transient-JSON fact (42cf1f9): after a relink, `op.tool.toJson()` copies the active
  preset's typed expressions (`tool_feedCutting`, `tool_feedRamp`, `tool_stepdown`) into the
  tool's top-level `expressions`; the document entry never has them there. The first Save Preset
  on a tool whose preset carries typed expressions therefore read back as "different" and left
  the old entry behind. `same_tool` now sets cutting-parameter keys in the top-level expressions
  aside; the geometry and description expressions stay compared.
- Live on a clean document after 42cf1f9: Save Preset new on 2D Contour1 (typed preset
  expressions) 4.7 s ok; the same save again (update, nothing changed) 0.0 s ok through the
  identical-tool short cut; new preset on the 3 mm tool 4.3 s; new preset on the 8 mm tool shared
  by 5 operations 7.7 s; count 4 throughout, old entries removed, no strays.
- Also measured: the transient `op.tool` JSON drops each preset's `expressions` dict too.
- Owner decision: `.bundle` removal moves to the Trash (confirmed 2026-10-18).

## Still owed live

Checks 1-4 of the earlier list (relink group, document writes, REDERIVED_FIELDS, preset
parameter keys) were run in Vacuum Chuck CAM; see the third round. Save Preset is re-run once its
fix lands.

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

## Fourth round (2026-10-19): dialog relabel, one-shot Save Preset, the Bore1 failure

- Operation-dialog buttons relabelled by patching three CAM dylibs per Fusion build (see
  `fusion-operation-dialog-buttons-deep-dive.md`); seen live on 709ef58f.
- Owner-reported failure: Save Preset applied from the page while the operation dialog was open
  moved Bore1 (6 mm, index 2) onto the index-0 tool (8 mm); the result line still said the
  replaced tool was kept. Scripted runs of the same engine path on the reopened document pass
  (new preset 0.0 s, update after a value change 0.3 s with nine values restored). Measured
  alternatives: in-place preset writes through `tool.presets.add()` / parameter expressions /
  `documentToolLibrary.update(tool, False)` (0.03-0.05 s, no relink, no new preset parameter for
  stepdown/stepover), and `add(createFromJson)` keeping the written guid followed by
  `op.tool = item(new_index)` (0.15 s, no restore). The write path is being reworked on those;
  the owner tests it with the dialog open.
- Save and Update Library (one-shot) live on Bore1 against the zDev sandbox: preview 0.4 s
  (changed rows only, compared with Aluminum Full Cut; FE Test Datron matched with one preset
  change, Dev Library "No tool in this library matches"); apply wrote the document tool, then the
  hub copy ("Library tool updated"); the hub 6 mm tool reads Aluminum Boring 35000 / 5000 /
  stepdown 2 / stepover 1.8 beside its untouched presets. Document closed without saving; the
  sandbox library keeps the new preset.
