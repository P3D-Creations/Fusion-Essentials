# Tool Sync: independent UI text/style review (2026-10-18, HEAD af1b2b4 + engine merge 009c31b)

Read-only review by a reviewing agent against the user's rules (Fusion vocabulary, concise, no
AI-cliche visuals, stacked setups, Tool-Library-like pickers). Line numbers are from HEAD af1b2b4;
the engine merge (009c31b) changed library.py/document_tools.py/presets.py shapes further - re-check.

## 0. Engine <-> page shape mismatches (functional, fix first; unit tests used fixture shapes)
- Clean results: `library.remove_document_tools` returns `removed` as `{'index','guid','name'}` dicts
  and `failed` as dicts with `'why'`; `app_data.clean_results` (~897-909) tests `t['index'] in removed`
  (never true -> every removed tool reports "Failed - The removal reported no result for this tool")
  and `for index, reason in failed` raises on dicts.
- Clean ignores the engine's unknown-usage state: `plan_clean` rows carry `enabled: False` + `why`
  (document_tools.py ~233); `clean_view` (~855) reads `note`/`reason` and forces `checked=True`.
- Deduplicate: `dedupe_view` expects `tools`, `uses`, `renumber_options`, `relink[].op_name`, int
  `keep`; `plan_dedupe` sends `keep` (member dict), `replace`, `members`, `resolutions`,
  `relink[].operation` -> every group dropped ("names fewer than two document tools"). The apply
  function lives in `library.apply_dedupe`, not `document_tools.apply_dedupe` (tab shows "not
  available"). Engine notes ("N operation(s) of T5 will post as T3") never shown.
- Save Preset: `presets.plan_preset_save` returns `target` as a preset DICT plus `error`/`notes`;
  diff rows have `key`/`label`/`before_text`, no `field`, no `collision`. `preset_view` (~1132-1146)
  reads `str(result['target'])` and `d['field']` -> header "Preset {'name': ...}", blank labels, Save
  never enables for a new preset, engine errors/notes never shown.

## Must-fix (text)
1. toolsync.html ~1052 change table: rows read "Geometry: geometry.DC", "Name: description",
   "Presets: preset Slotting / v_f"; values have no units; `shaft` dumps JSON. Python must send a
   Fusion label per field (DC Diameter, LCF Flute length, LB Length below holder, OAL Overall
   length, RE Corner radius, NOF Number of flutes, description Description, comment Comment,
   product-id Product ID, product-link Product link, number Number, length-offset Length offset,
   diameter-offset Diameter offset); presets read "Slotting: Cutting feedrate" via PRESET_FIELDS with
   units; `shaft` shows "Changed".
2. ~1058 refused list: "Geometry cannot be copied: geometry: the shaft profile ... - clear Geometry or
   match a same-unit tool" - fix wording at the source (sync.py 125-126, 156-157): "The shaft profile
   cannot be converted between inch and mm tools. Clear Geometry, or select a tool in the same
   units." / "The tools use different units, and preset feedrates cannot be converted. Clear
   Presets." Then delete the `fusion_words` shim (app_data.py ~500-513).
3. ~1154-1156 clamp lines: "Spindle speed limited to 24000 rpm. Feedrates scaled to keep feed per
   tooth." and (app_data.py ~104) "Spindle speed 30000 -> 24000 rpm, Cutting feedrate 1200 -> 960
   mm/min"; map expression fields through `preset_field`.
4. Buttons Title Case: "Save Preset" / "Update Preset" (~1393); "Push to libraries" -> "Update
   Library Tools" (~246).
5. Tabs ~169-171 "Pull" / "Push" / "Audit RPM" -> "Update from Library" / "Update Library" / "Limit
   Spindle Speed" (one term per concept; see table).
6. ~1253 preview reads as done: "Removed: T5 x." -> "Removes: T5 x."; ~1251 "Operations relinked to
   T3" -> "Operations moved to T3".
7. ~1081 grammar: `plural(n,'other operation') + ' also ' + (n===1?'uses':'use') + ' this tool.'`
   then "Select Every operation that uses it to update them too."
8. entry.py ~100-101 Settings headings: 'Machine RPM caps (0 = no cap)' -> "Maximum spindle speed
   (rpm, 0 = no limit)"; MATCH_SECTION heading -> "Machine folder match terms" (detail in tooltip).
9. entry.py ~743/707 + app_data ~764: result targets put raw `hub://` urls in result lines - use
   the library display path; ~396 "Could not load {url}." -> "Library {path} could not be read.
   Select Refresh and try again."
10. app_data ~724-726 "also the target of row s3" exposes a row id -> "Another document tool also
    updates this library tool. Clear one of them and try again."
11. app_data ~73-89 tool facts: 'D', 'LOC', 'LBH', 'OAL', 'RE', 'fl', 'PID' -> "Diameter 6 mm,
    Flute length 19 mm, Length below holder 30 mm, Overall length 57 mm, Corner radius 0.5 mm,
    3 flutes, T5, Product ID 123, Vendor, Holder X"; drop trailing zeros (6 significant digits).
12. PRESET_FIELDS (app_data ~1084-1096) and presets.KEY_LABELS (presets.py ~35-42) disagree
    ("Cutting feedrate" vs "Cutting feed", "Maximum stepdown" vs "Stepdown", "ft/min" vs "fpm",
    "(expression)" vs "Typed x") - keep ONE table (app_data's, "ft/min") and import it in presets.
13. machines.py ~60 rpm_row label -> "Maximum spindle speed for the Kern folder, in rpm. 0 = no
    limit."; ~105-107 match_row -> "Setups whose machine vendor, model or description contains one
    of these terms use the Kern folder. Separate terms with commas. Leave blank to match
    automatically."

## Should-fix
- toolsync.html: remove `<h1>Tool Sync</h1>` (~163; repeats the palette title). Delete the two
  permanent help lines in Operations (~195-196) or move the right-click one into the header
  tooltip. Legend "Sync" (~217, ~1093, ~1143) -> "Copy"; tooltip "Default for every tool. Change
  it per tool in the preview." Move the tool-number note (~219) into the checkbox tooltip: "Not
  selected by default: library tools have number 0." ~1048 "groups" -> "fields". Drop the doc-group
  header (~225) and the duplicated "Changes are applied when you select Apply." (~261/264 vs 987).
  ~513 -> "Deduplicate Tools is not available in this version of Fusion-Essentials." (log module
  names). ~497 dialog note only when `source === 'operation_dialog'`. ~986 -> "Select Preview to
  compare again." ~1256 "assembly" -> "The tool is kept separate as number N." ~1258 -> "Select Merge
  into or Renumber to change these tools." ~1223 tooltip -> "Next unused tool number." ~1238 and
  METHOD_NOTES ~814 "stick-out" -> "length below holder". ~1435 show `r.summary + '.'` alone;
  summary words -> "updated / failed / skipped". ~313 -> "Fusion did not respond. See the Text
  Commands window." ~801 marker "Suggested". ~799-800 show only "Max 24000 rpm" when set. Scope
  radios (~540-542): "Checked operations" (tooltip "The operations checked in the list below") vs
  "Browser selection". ~587 tooltip -> "Select or clear every setup." ~816 / matching.py:32 drop
  "Same library copy (guid)" from document matching or label "Library ID". matching.py:34
  "Description (name)" vs sync.py:44 "Name" -> "Description" in both; "Comment & vendor" ->
  "Comment and vendor".
- CSS: ~110 selected library row needs `.trow.on{background:var(--sel)}` (hover -> `--head`); ~145
  `#bar` fixed + 72px padding covers rows when it wraps -> `position:sticky; bottom:0` in flow;
  ~244-245 one default button (Apply when visible, else Preview); ~84/~120 `minmax(min(300px,100%),
  1fr)` / `minmax(min(260px,100%),1fr)`; ~111 caret -> `button` with aria-label "Expand"; search
  inputs need aria-label and placeholder "Search" (~203, ~573); tree roots (app_data ~33) "Hub
  Libraries" / "Cloud" / "Local".
- entry.py: CMD_Description -> "Updates document tools from a Tool Library, updates library tools
  from the document, limits preset spindle speeds per machine, and removes unused or duplicate
  document tools. Every change is previewed before it is applied." Context entries get their own
  tooltips ("Opens Tool Sync to update the selected operations' tool from a Tool Library."). ~286
  map plan/apply/init -> Preview/Apply/Refresh in error text. ~467 -> "2 selected libraries were not
  checked: they are not in a machine folder with a maximum spindle speed (Settings > Tool Sync)."
  ~744 "Written and verified." -> "Library tool updated." ~430 add "Select Refresh and try again."
  ~615 catch presets.py ValueError from apply_save and return a failed result line.
- app_data.py: ~217 "2 selected operations are no longer in the document. Select Refresh."; ~357,
  ~624 pluralise properly, final period; ~595/~609 "are not copied to the library" / "Update the
  library from one operation, or clear Presets."; ~548 "No fields are selected."; ~314/~321
  "Suggested folder: Kern (folder name matches the machine model)" with full-clause reasons in
  machines.py ~149-169.
- Engine text reaching result lines (library.py/presets.py/document_tools.py): sentence case, a
  period, no guid/index/JSON wording, a next step. E.g. library.py ~58 "Not every library is listed:
  the search stopped at {path}. Select Refresh, or move libraries into fewer folders."; ~65 "{path}
  could not be read."; entry.py ~181 "The libraries could not be read. See the Text Commands
  window."; library.py ~332 "The tool could not be replaced in the operation. See the Text Commands
  window."; ~392 "Several document tools have the same ID. Not removed."; presets.py ~139 "The tool
  has 2 presets named X. Rename one in the Tool Library and try again."; document_tools.py ~403
  "2 operations of T5 will post as T3." (and show it); ~204 "LB" -> "Length below holder".

## Nits
Tooltips end with a period consistently; "Replace tool in" (no colon, ~1012); STATUS strings all end
with a period (~1030); ~1325 group head -> "Preset", hide the always-"(none)" Current column for a
new preset; app_data ~48-50 fmt -> "None"/"Yes"/"No"; ~1304 "Document tool (mm)"; Settings heading
"Matching" over the single row "Match tools by" -> fold into the match-terms section or rename the
row "Method"; verify `prefers-color-scheme` vs Fusion's own theme live.

## Terminology (one term per concept)
| Concept | Term |
|---|---|
| library -> document | Update from Library (tab); Update Tool from Library (right-click, route title) |
| document -> library | Update Library (tab); Update Tool in Library (right-click); after Save Preset: Update Library Tools |
| rpm clamp | Limit Spindle Speed (tab); "Maximum spindle speed" (setting); "spindle speed limit" in prose; unit rpm |
| fields that travel | Copy (legend); "fields" in prose |
| tool name field | Description |
| stick-out / LB / LBH | Length below holder |
| list checkbox vs Fusion selection | "checked" for rows; "selected" for browser/tree |
| save preset | Save Preset / Update Preset everywhere |
| units | rpm, mm/min, in/min, m/min, ft/min, deg, mm, in |
| preview / apply | "Preview" (button), "preview" (noun); "Select Preview again." / "Select Apply." |
