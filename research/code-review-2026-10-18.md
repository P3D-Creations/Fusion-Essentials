# Overall code review and bug hunt (2026-10-18, against 009c31b)

Independent read-only review by a reviewing agent (no edits, no Fusion calls). Two sub-reviews
covered setupSheets and addinManager/settings/autoUpdate. Facts referenced ("fact 5" etc.) are the
live-measured DocumentToolLibrary facts kept in the session memory and summarised at the end.

The worst problems are where the page adapter (`app_data.py`) meets the engines. Each side was
written against a different contract, and the tests feed the adapter the shapes it imagines, not
what the engines return. Tool Sync currently does three things wrong:
- Every successful Clean is reported as failed.
- Dedupe is unavailable.
- "Save as new preset" can never be applied.

---

## commands/updateTools/app_data.py and entry.py (the seam to the engines)

**CRITICAL: Clean reports every successful removal as a failure, and crashes when any removal
fails** (`app_data.py:897-909`, `entry.py:569-579`)
- `library.remove_document_tools` returns `removed` as a list of dicts (`{'index','guid','name'}`)
  and `failed` as a list of dicts (`{'index','guid','name','why'[, 'lost']}`).
- `clean_results` expects ints and `(index, why)` tuples:
  - `t['index'] in removed` is always False, so a tool that really was removed reads "failed: The
    removal reported no result".
  - `for index, reason in failed` unpacks a 4-key dict and raises ValueError. The removals have
    already happened, the reply is a bare error, and the plan stays live.
- Fix: read `r['index']` and `f['why']`, or better, key by guid. The `entry.py:757` contract
  comment is wrong too.

**CRITICAL: Deduplicate Tools cannot work, and rewiring it naively would merge into the wrong
tool** (`entry.py:585,773`, `app_data.py:934-1077`)
- `_engine(document_tools, 'apply_dedupe')`: `apply_dedupe` lives in `library.py`, so the view is
  always "not available in this build".
- `dedupe_view` expects rows shaped `{'tools': [...], 'keep': index, 'relink': [{op_name...}],
  'renumber_options'}`. `plan_dedupe` returns `{'key', 'kind', 'keep': member-dict, 'replace',
  'members', 'resolutions'}`. With no `'tools'`, every group is dropped as "fewer than two tools".
- `dedupe_decisions` builds decisions keyed by `'d<n>'` that name the tool by index.
  `resolve_dedupe` looks decisions up by `row['key']` (`'dup-0-0'`) and expects `keep_guid` and
  `guid`/`number`. If the engine name alone were fixed, every identical row would merge into the
  engine's default keeper whatever the user picked, and renumber choices would be ignored.
- `engine_results` iterates the report dict that `library.apply_dedupe` returns, which yields its
  keys ("Unreadable result: merges").
- Fix: write one adapter against the real `plan_dedupe`/`resolve_dedupe` shapes (guid-based), and
  add a test that pipes `find_duplicates -> plan_dedupe -> dedupe_view -> dedupe_decisions ->
  library.apply_dedupe` on the fakes.

**CRITICAL: Save preset "new" is never applicable; "update" shows a dict and unlabelled rows**
(`app_data.py:1119-1190`, `toolsync.html:1348-1354`)
- `plan_preset_save` returns `target` as the preset dict, or None for a new preset. `preset_view`
  does `str(result['target'])`. For a new preset that gives `''`, so `presetReady`
  (`name === v.target`) is never true, and `preset_check` refuses with "name changed". For an
  update, the header reads `Preset {'name': ..., 'guid': ...}`.
- Diff rows carry `key`, `label`, `before_text`, `after_text` and `changed`. `preset_view` reads
  `d['field']`, so every label is blank, units are dropped, and unchanged rows are listed as
  differences.
- `result['error']` (for example "2 presets named X") and `notes` ("overwrites preset X") are
  dropped. The user sees "unknown mode None" instead.
- Fix: adapt to the engine's keys (`target['name']`, `label`, `*_text`, `changed`, `error`,
  `notes`), and use `result['name']` for the new-preset name check.

**MAJOR: Clean shows unknown-usage tools as unused and ticks them** (`app_data.py:855-856`)
- `clean_view` ignores the engine's `status`, `enabled` and `why`, so `'unknown'` rows are shown
  checked. `remove_document_tools` refuses them later, so nothing is lost, but the UI claims they
  are unused, and that refusal currently crashes the reporting.

**MAJOR: an apply that raises midway loses the record of writes already made** (`entry.py:647-665`)
- `_session['state'] = None` runs only after every write succeeds. Any raise returns `{ok: False}`
  with no per-row results, even though libraries or document tools were already written. The plan
  stays live. Examples: the `clean_results` crash above, or `_same_tool` on a non-numeric preset
  `n` inside `_write_library`.
- Fix: clear the state before the first write, and have each applier return partial results from
  a try/finally.

**MAJOR: no stale-plan check on the document writes of Pull and Push** (`app_data.py:519-560`,
`entry.py:688-727`)
- Pull relinks with the plan-time JSON, and Push's "also save to document" writes `src['tool']`.
  Neither re-reads the operation's current tool. If the user edits the tool between Preview and
  Apply, those edits are overwritten silently. Save preset does recheck (`entry.py:609`).
- Fix: compare the current `op.tool` JSON to `row['tool']` / `src['original']` and refuse on a
  mismatch.

**MAJOR: Push's document update runs once per operation, not once per tool** (`entry.py:709-727`)
- Two operations sharing one tool mean two `write_document_tool` runs on the same JSON. With the
  stray copies and the relink path, each run adds more copies. Fix: write once per source guid.

**MAJOR: a blocking hub walk at add-in start** (`entry.py:142`)
- `_walk_libraries()` can make up to 400 network folder reads on the main thread during Fusion
  startup. Fix: defer it to the first palette open.

**MINOR**
- Orphaned palette after reload (`entry.py:240-262`): if `stop()` raises before
  `palette.deleteMe()`, the reloaded add-in finds the old palette and attaches no
  `incomingFromHTML` handler. The page then times out after 5 minutes. Attach the handler whenever
  `_palette_handlers` is empty.
- Large replies sent twice (`entry.py:291-301`): every reply goes out twice, as returnData and as
  `sendInfoToHTML`, and a plan carries an inline SVG for each candidate. Send it once, and send
  SVGs as a hash -> svg map.
- `push_writes` negative ref (`app_data.py:702`): `int('-1')` indexes the last candidate.
- Pull "Tool replaced." (`entry.py:703-705`): drops relink's note ("preset shown as X"). Same for
  "Document tool preset updated."

## commands/updateTools/library.py

**CRITICAL (violates fact 5): every document-tool write leaves two stray brace-guid tools**
(`library.py:832-839, 844`)
- `write_document_tool` tries `lib.update(Tool.createFromJson(...), False)` and then
  `lib.updateTool(...)`. Both are measured to raise "Unknown tool id" and leave a stray.
  `count_before` is re-measured after them (line 844), so the strays never count as new and are
  never removed. This hits every Save preset, every Push "also save to document" and every renumber.
- Fix: drop paths 1 and 2, or snapshot the guids first and remove any new unused brace-guid
  entries. The test fake's `update`/`updateTool` succeed, which pins a path that never succeeds
  live.

**CRITICAL (honesty): write verification is too narrow** (`library.py:232-244`, `_same_tool`)
- It compares only the description, vendor, product-id and holder description; the geometry and
  tool number; each preset's name, `n`, `v_f` and expressions. Unchecked: `v_c`, `f_z`, `f_n`,
  `v_f_plunge`/ramp/leadIn/leadOut; stepdown, stepover, coolant and ramp-angle; the comment,
  product-link and length/diameter offsets; the holder body, type and BMC. So a cloud or local
  `updateToolLibrary` that drops those fields is reported "Written and verified".
  `operation_has_it` / `in_place` (Save preset changing only stepdown) likewise pass trivially.
- Fix: compare the full JSON with `sync.same_value`, minus a live-measured ignore-list of fields
  Fusion re-derives.

**CRITICAL pending a live check: hub replace on a library with a space in its name**
(`library.py:109-114, 156`)
- `hub_location` takes the name from the raw URL, so `FE%20Test.hub` becomes the name
  `'FE%20Test'`. `importToolLibrary` then creates a library under the wrong name or URL.
  `landed != url_text` (a raw string compare) fails, and `_restore_hub` imports the snapshot under
  the same wrong name. The result reads "WAS DELETED AND IS NOT RESTORED" while stray libraries now
  exist. A spelling-only mismatch also triggers a needless delete-and-restore.
- Fix: `unquote` the name, and compare unquoted/normalised URLs. The tests mix both spellings:
  `test_tool_sync_document.py:1095` uses spaces, the core and app_data tests use `%20`.

**MAJOR: Pull creates one document tool per operation and leaves the old tool**
(`library.py:592-652` via `entry.py:700`)
- Each operation gets `op.tool = Tool.createFromJson(json)` separately. `_verify_link` allows +1
  tool per operation, and the original document tool is never removed. Pull across 5 operations
  means 5 copies plus 1 orphan (needs a live check). Because `relink_preserving` restores the old
  cutting values, a pulled Presets group never reaches the operations. "Tool replaced." does not
  say so.
- Fix: relink the first operation, link the rest to that entry by index (as `write_document_tool`
  path 3 does), then remove the unused original.

**MAJOR (live check owed): duplicate guid after a relink** (`library.py:871`)
- If the copy Fusion files from `createFromJson` keeps the JSON's guid (the old tool's guid),
  `_index_of` finds two hits and `old` is None. The old copy is never removed, and every later
  `_index_of` on that guid refuses with "share guid". Affects Save preset and renumber.

**MINOR**
- `_relink_via_tool_json` (`library.py:395-396`): links "the newest entry" by position,
  `item(count-1)`, a positional guess. Find it by guid diff.
- Hub replace not restored on a raise (`library.py:175-199`): a raise between delete and restore
  escapes without restoring the snapshot. Wrap the import and verify in try/except and always
  attempt the restore.
- Hub warning never shown (`library.py:117-123`): `write_note` / `HUB_REPLACE_NOTE` is never
  used, so the destructive hub replace is never shown on push or audit rows.

## commands/updateTools/ (pure modules)

Mostly sound: units follow the facts, ids are compared as str, floats go through `same_value`.

**MINOR**
- `sync.merge_presets` (`sync.py:172`): keys by `casefold()` only, while `presets._find_preset`
  collapses whitespace too.
- `plan._PRESET_VALUE_KEYS` (`plan.py:186-192`): no `tool_feedRetract` -> `v_f_retract`. The
  `tool_stepdown`/`tool_stepover` operation parameter names are unverified.
- `machines.override_terms`: a 1-2 character term ("5") matches any machine containing it. No
  `MIN_CONTAINED` guard on overrides.

## resources/toolsync.html

- Radio names are unique, ids are strings, `plan_id` is numeric, decisions reset on each plan.
- MAJOR (the preset seam): `presetReady` for a new preset can never pass.
- MINOR: after the 300 s timeout a late Apply reply is dropped (`pending` was deleted), so the
  results of a long hub replace are never shown. Keep a late-reply handler that renders results.

## commands/integration.py

- Handler lifetime and the add/remove pairing are fine.
- MINOR: the action strings `'selectAssembly'`/`'getCuttingData'` and opening the palette from
  inside the modal operation dialog are unverified live.

## commands/setupSheets (sub-review)

**MAJOR**
- Surface speed in inch (`markdown_writer.py:307-327`, `pdf_writer.py:328-347`): inch CSS surface
  speed is `ss/12` on a mm/min value, so it shows 25.4x too high. It should be `/304.8`.
- Feed per rev: `tool_feedCuttingRel` is likely cm and is printed raw as mm/rev or in/rev, so it
  shows 10x low in mm. "dual" falls into the inch branch.
- Length below holder (`tool_json.py:282-285`): `(agl - hgl) * to_cm` ignores the holder's own
  unit. An inch tool in a mm holder gets its stickout dropped or wrong. Prefer `LB`.
- Tool drawings keyed by T-number only (`cam_data.py:166-173` with `generate_cmd.py:136-149`):
  the SVG uid is `T{num}`, so T5 on two machines with different tools draws machine A's tool on
  B's card.
- `tool_renderer.save_all_tool_svgs` (1329-1336): no per-tool guard, so one raise loses every
  drawing. `_render_holder_only_svg` divides by `2*r_max`, which can be 0.

**MINOR**
- A decode that raises partway leaves a half-filled ToolInfo (`cam_data.py:627-632`).
- Stickout is LB+shaft on the sheet but LB in the preview, and the OAL clamp runs before the
  overlay.
- `strip_solid_tag` collapses whitespace in every description.
- The centre drill treats `TA` as the included angle while other tools treat it as the half angle.
- `SIG` is read as the full angle, which reverses the old reading; nothing live backs either.

## commands/addinManager, settings, autoUpdate, fusion_icons (sub-review)

**MAJOR**
- Self-guard bypassed through a symlink (`removal.py:107` vs `:119`): the guard compares paths
  without realpath. In a dev setup with a symlink, the user-added row with `scan_link` reaches
  ACTION_TRASH before the self check, so Fusion-Essentials' own link can go to the Trash.
- Reload All self-purge (`reload.py:166`): self is detected by plain path, so Reload All can purge
  its own modules mid-loop.
- Self-reload unverified (`reload.py:216-230`): after `run(False)` nobody checks `isRunning`, so a
  failed restart is silent.
- Windows install fallback (`updater.py:205-214`): a `copytree` over the live tree that fails
  partway leaves mixed files while the user is told "Nothing was changed". Files deleted in the new
  release are never removed.
- Failed rollback is silent (`updater.py:215-219`): if the rollback `os.replace` raises, the
  original error is lost and the install folder may be gone.
- Concurrent update checks (`autoUpdate/entry.py:103-127`): the startup check and a button click
  can stage into the same `.staging` together.
- One command's start/stop failure (`settings/entry.py:62-73`, `commands/__init__.py`): a failing
  `start`/`stop` aborts the commands after it. The next reload then raises "already exists" because
  `addButtonDefinition` has no `itemById` guard.

**MINOR**
- `last_check` is saved before the check runs, so a network failure suppresses checks for 12 hours.
- Worker threads call `futil.log` / `app.log`, which touch adsk off the main thread.
- The state file is written non-atomically from two threads.
- A corrupt `last_check` makes `float()` raise out of `start()`.
- `'1.2.3-rc1'` compares equal to `'1.2.3'`, and a missing version reads as `(0,)`.
- `assets[0]` and the first `.manifest` are silent first-match choices, and the zip has no
  integrity check.
- Handler lists grow on every dialog open.
- `doEvents` re-entrancy in `reload.py:81`.
- `removal._norm` does not collapse `..`.
- `fusion_icons` catches only OSError, so a UnicodeDecodeError escapes; `\bid=` also rewrites
  `data-id=`.

---

## Tests that pass vacuously

- `test_tool_sync_app_data.py`: the tests of these functions use shapes the real engines never
  return:

  | Function | What the test feeds it | What the engine actually returns |
  |---|---|---|
  | `clean_results` | ints and `(index, why)` tuples (line 536) | dicts |
  | `dedupe_view` / `dedupe_decisions` | `'tools'` lists with index keeps (547-609) | `key`/`kind`/member dicts |
  | `engine_results` | a list of row dicts | a report dict |
  | `preset_view` / `preset_check` | `target` as a string, diff rows with `'field'` | `target` as a dict, rows with `key`/`label` |

  No test pipes an engine into its adapter.
- `entry.py` has no tests at all, so the `_engine(document_tools, 'apply_dedupe')` miss is
  invisible.
- `test_tool_sync_document.py`: `_ToolShelf.update` / `updateTool` succeed in place, while live
  they raise and leave strays. The hub tests use unencoded URLs while the other files use `%20`.
- setupSheets: every fixture is invented, and the length-below-holder test uses the same unit for
  tool and holder. The renderer test is smoke-only, and the `cam_data` unit formatting is untested.
- addinManager: `test_folder_containing_self_is_refused` is refused for the wrong reason, because
  `addins='/'` normalises to `''`. The symlink test `return`s on non-macOS instead of skipping.
  `test_addin_reload_scope` re-implements `is_reloadable` and greps the source. The pre-release
  cases in `test_auto_update` don't test pre-release ordering.

## Live checks still owed

1. Hub URL spelling: does `URL.toString()` percent-encode spaces? What does `importToolLibrary`
   return for a name with a space? Does `hub_location` with an encoded name create a mis-named
   library?
2. `op.tool = Tool.createFromJson(json)` where the guid equals an existing document tool: is a new
   entry filed, does it keep the guid, do N operations make N entries?
3. Confirm the stray count after `update(..., False)` / `updateTool` raises, and that the strays
   are removable and unused.
4. Do operations really have `tool_stepdown`, `tool_stepover`, `tool_rampAngle` and
   `tool_coolant`, and what type is `.value` for each?
5. Which tool JSON fields does Fusion re-derive on a library save? Needed for a full-JSON verify.
6. The SandvikIntegration action strings, and opening the palette from inside the modal operation
   dialog.
7. How long the startup hub walk takes.
8. setupSheets: `SIG` and centre-drill `TA` conventions; holder vs tool units, and whether
   agl - hgl equals `LB`; the turning key names; the units of `tool_feedCuttingRel` and
   `tool_surfaceSpeed`; stickout with a shaft.
9. addinManager: does a dev symlink produce duplicate rows, and is the duplicate running; the
   `table.deleteMe` id reuse on rebuild; self-reload with the dialog open; does the AddIns scan pick
   up the `.previous` / `.staging` folders; does Windows' `os.replace` always fail on the running
   add-in's folder?

## Live-measured facts the review relies on (2026-10-18)

1. `op.tool = <document tool>` resets the operation's cutting parameters (preserve by capturing
   expressions, relinking, writing literal expressions back, verifying).
2. `op.tool` is transient: its `presets` raise. Read presets from `dtl.item(i)` by guid.
3. `itemsByName`, `operationsByTool`, `toolsBySetupOrFolder` return SWIG vectors.
4. `dtl.add(Tool.createFromJson(json))` keeps the json's guid; the tool lands at the last index.
5. `dtl.update(tool, False)` / `dtl.updateTool(tool)` with a `createFromJson` object raise
   "Unknown tool id" AND leave a stray brace-guid tool. Only the library's own Tool object can be
   updated.
6. `dtl.remove(index)` removes a USED tool without refusing.
7. `op.toolPreset = <preset>` clones the tool into a brace-guid entry.
8. A raising script does not roll back earlier mutations.
9. Hub `updateToolLibrary` is a no-op; `deleteAsset` + `importToolLibrary` (same name) is the only
   hub write path. Cloud and local accept `updateToolLibrary`.
