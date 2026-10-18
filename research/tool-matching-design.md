# Tool Sync: hybrid, explainable tool matcher - design spec

Status: design only. Replaces the single-method `matching.find` with a scored matcher; `plan.py` keeps its row/candidate shapes and gains `tier`, `score`, `reasons` on each candidate.

## 0. What the 83 sample tools show (counts, not content)

- product-id blank: 22/83 (27%). vendor blank: 16/83. description blank: 3. Duplicate non-blank descriptions: 1 pair; duplicate non-blank product ids: 3 pairs (so even product id is not unique within a set).
- Vendor spelling varies: "HARVEY TOOL" / "Harvey Tool", "Maritool" / "MariTool". Vendor must be normalised, never compared raw.
- Units: 65 inch, 18 mm. Inch values carry float noise (0.18749999999999997, 0.49999999999999994, 0.07874016000000002) - tolerances are mandatory, and an inch/mm pair differs by rounding (0.0787 in vs 2 mm).
- Tool number 0 on 38/82; real numbers are small ints repeated (1-5 dominate) - number is nearly worthless as identity.
- tip-diameter is 0 on 34/82 (the library/doc asymmetry already measured) - excluded from identity.
- Identical (type, DC, NOF, RE) geometry occurs in 4 groups - geometry alone is never enough for "certain".
- Presets: 66/82 carry exactly one preset, almost always "Default preset" - preset names are useless as identity; at most a tiny tie-break.
- Holder description is populated on 61/83, and shops use house names ("UMC-ER11-3.0 v2") - strong for the shop's own tools, but the holder is an assembly property, not cutter identity.
- Names are messy: leading spaces, trailing spaces, inch fractions ("3/16", ".0787 (2mm)"), coating suffixes (ZrN, TIALN), and mm sizes embedded in text.

## 1. Principles

1. Evidence only adds or subtracts when both sides have the field. A blank is "no evidence": contributes 0 and is recorded as `missing`. It is never a mismatch.
2. Hard contradictions are vetoes, not negative points: different tool type family, or DC differing beyond tolerance (after unit conversion), caps the tier at `no`. Cutting-identity geometry can't be "outvoted" by a name.
3. Tiers are decided by score AND by required evidence, so a high score made only of weak signals cannot reach `certain`.
4. Deterministic: pure functions, no randomness, ties broken by (score desc, library url, tool index).
5. Auto-select only `certain`, only when unambiguous (section 5). Everything else is a user choice. Never silently pick `possible`.

## 2. Normalisation (shared helpers)

- text(s): casefold, collapse whitespace, strip punctuation to spaces, drop "in", quote marks.
- vendor(s): text(s) with spaces/hyphens removed, then an alias table in settings (`harveytool`, `maritool`, `mcmastercarr`...). Compare equal after normalisation, else `difflib` ratio >= 0.9 counts as equal (typo tolerance), else different.
- product_id(s): casefold, remove whitespace, `-`, `_`, `.`, `/`. Treat as MISSING when empty, or when it is a generic placeholder (shorter than 3 chars, all zeros, equal to the description, or in a configurable junk list such as "n/a", "none", "unknown").
- length_mm(tool, key): value * 25.4 for inch tools.
- name_tokens(s): lowercase tokens split on non-alphanumerics; numbers extracted separately and converted to a canonical mm size set (fractions "3/16", decimals ".1875", "2mm", `1/2"` all map to mm values); stop words dropped (end, mill, carbide, flute, "for", "the"); coating words (zrn, tialn, altin, ticn, uncoated, tin) kept in a separate `coating` set; flute count patterns ("3 flute", "3fl", "3F") extracted to a separate integer.

## 3. Signals, weights and rules

Score = sum of signal points, clamped 0..100. Positive evidence only when both sides have the field.

| # | Signal | Points | Rule and rationale |
|---|---|---|---|
| S1 | product id | +40 equal; 0 missing; -25 both present and different (unless one contains the other after normalisation, e.g. "340012" vs "340012X": 0, reason "ids related") | The vendor's own key; the strongest single signal, but 27% blank and duplicated in places, so not alone sufficient for certain unless backed by S3. |
| S2 | vendor | +8 equal; 0 missing; -10 both present and different | Weak alone (shared by thousands of tools). The negative guards a product id collision across vendors (the same id string from two vendors). |
| S3 | cutting geometry (identity fields) | +30 all compared fields within tolerance; veto on DC/type mismatch; -15 other identity field mismatched beyond tolerance (still capped, see tiers) | Identity fields: DC, NOF, RE, LCF, OAL, SFDM, TA, SIG, NT, TP, plus type. Tolerances: lengths 0.002 mm *or* 0.0005 in-equivalent whichever larger after conversion (i.e. 0.0127 mm when either tool is inch, to absorb 0.0787 vs 2 mm style rounding on DC only, tighter 0.002 mm for same-unit pairs); angles 0.01 deg; counts exact. A field is compared only when both present. Not identity: LB (stick-out), tip-diameter/shoulder-diameter/shoulder-length, assemblyGaugeLength, holder, number. |
| S4 | tool type / flute / corner radius match | folded into S3 for veto; additionally +4 if type and NOF both present and equal | Type is a veto (ball vs flat is a different tool). Family aliases ("bull nose end mill" vs "radius mill" with RE>0) are treated as equal via a small table, never fuzzy. |
| S5 | description / name | up to +20: 20 equal after text(); else 20 * sim where sim = max(token Jaccard on non-numeric tokens, difflib ratio, 1.0 if one name's tokens are a subset of the other's - the "17mm LOC" rename case). 0 if either blank. Never negative. | Shops rename; a name difference is informational ("name differs: ...") not a penalty. Numeric size tokens that DISAGREE with the other tool's DC (e.g. name says 3/8, library tool DC is 1/2) give -10: names are free text, but a size contradiction is real evidence. Coating tokens both present and different: -5 and a reason (see 4.1). |
| S6 | holder | +5 if holder description (text) or holder product-id equal; 0 otherwise or missing; no penalty | Assembly, not cutter. Differences expected between document and library (section 4.7). Positive only; useful as tie-break, and the decisive evidence for the holder-only case. |
| S7 | tool number | +3 if equal and non-zero AND both tools are from the same machine scope (section 6); 0 if either is 0/None; never negative | Library numbers are often 0; documents repeat numbers across setups. Number is a tie-break only. |
| S8 | preset names | +2 if the two tools share at least one non-default preset name (ignore "default preset", case-insensitive); else 0 | Cheap tie-break (e.g. "Alu_Adaptive_Rough" both sides); never negative. |
| S9 | unit | 0 points; only used to pick the tolerance. Inch/mm mismatch is not a penalty. | Section 4.5. |
| S10 | comment / post-process fields | 0; ignored for matching | Editable by the shop. |
| S11 | guid | library<->library only: equal guid = certain, skip scoring. Never used for document<->library. | Fusion re-ids copies. |

Max reachable: 40+8+30+4+20+5+3+2 = 112, clamped 100.

## 4. Tiers

Compute `score`, `vetoed`, and the evidence flags: `id_equal` (S1 equal), `geo_equal` (S3 fully within tolerance, with at least DC and type compared plus at least 3 identity fields compared), `strong_name` (S5 sim >= 0.9).

| Tier | Rule |
|---|---|
| certain | not vetoed AND ((id_equal AND geo_equal) OR (id_equal AND vendor not contradicting AND geometry not compared-able AND score >= 70) OR (guid equal, library<->library)). Score >= 70 is also required. |
| likely | not vetoed AND score >= 55 AND (id_equal OR geo_equal) AND no contradicting S1. E.g. geometry + name strong with no product id; or product id equal with a minor geometry field off. |
| possible | not vetoed AND score >= 35 AND (id_equal OR geo_equal OR strong_name). Shown dimmed; the user must explicitly tick. |
| no | everything else; not displayed (counted in a "N weaker candidates hidden" disclosure). |

Rationale: two independent pillars (product id and geometry) must agree for `certain`. One pillar plus supporting text is `likely`. A single pillar is `possible`. Names and numbers alone never lift a pair above `no`, because they are the least reliable and the easiest to coincide.

Reasons per candidate: ordered list of short strings, each with a polarity glyph-free label: `+ product id equal (X)`, `+ geometry equal (DC, NOF, RE, LCF)`, `~ name differs: "A" vs "B" (shared: 8mm, 4-in-1)`, `~ stick-out differs (LB 22 vs 17 mm)` , `. vendor missing on document tool`, `- different product id (A vs B)`, `- coating differs (ZrN vs TiAlN)`, `~ holder differs`. Every point contributor and every veto yields a reason; "." entries list missing data so the user sees why confidence is capped. Reasons are data (code + args) so the UI renders them and tests assert them.

## 5. Hard cases and recommended behaviour

5.1 Identical geometry, different vendors/coatings. Geometry-only pairs top out at 30+4 (+ weak extras) = `possible` at best. If product ids both present and differ, -25 pushes to `no`. A coating mismatch, when both coatings are stated, subtracts and is surfaced as a reason. Why: a ZrN and a TiAlN cutter of one size are different purchasing decisions; the user must choose.

5.2 Same product id in several libraries (push to all). Each library tool is scored independently. Push: every `certain`/`likely` candidate in a different library is pre-ticked ONLY if certain; likely ones are listed unticked with a one-click "tick all likely". Because the same tool in _Standards and the vendor library are both `certain`, both are ticked. Libraries of different machines: the machine narrowing in section 7 applies first.

5.3 Duplicate tool numbers across machines/setups. Number is +3 only within one machine scope and never a key. Document-side, tool identity for planning is (guid) as today, and duplicate numbers are not merged. A number conflict (same number, different tools within one machine) is a warning shown on the row, not a matching input.

5.4 Renamed tools ("Datron 8mm 4-in-1" vs "... 17mm LOC"). Subset rule gives high sim; with product id + geometry equal this is `certain` and the reason shows `~ name differs`. With no product id: geometry + subset-name = 30+4+~18+... = 52-60: `likely` only if >=55, so a close rename still gets reviewed; correct for a destructive change.

5.5 Inch vs mm copies. Convert to mm before comparing; use the wider rounding tolerance on DC only when units differ; other length fields require 0.02 mm when units differ. Reason: `+ geometry equal (inch/mm conversion within 0.013 mm)`. A mm copy of an inch tool is at most `likely` unless product id agrees (then `certain`): different unit usually means a different catalogue item.

5.6 No product id and no vendor. Score cannot exceed 30+4+20+5+3+2 = 64 -> `likely` max, requires geometry equal AND strong name or holder. Never `certain`. This is intentional: with 27% blank ids, the user confirms rather than the program guessing.

5.7 Same cutter, different holder/stick-out. LB and holder are not identity. Rule: they do not stop a match (reason `~ holder differs`, `~ stick-out differs`), and the existing group-based sync decides whether Holder/LBH travel. Exception for push: if the ticked groups include Holder or LB, show them in the diff as today. Why: a sync's purpose is carrying exactly those differences.

5.8 Document tool whose only unique feature is its holder. Geometry equal and several library tools identical in geometry: scores tie. If one library tool's holder text/id equals the document's, S6 breaks the tie by +5 and the reason is shown; but the resolution rule (section 6) requires a margin of at least 8 points over the runner-up for auto-selection, so +5 never auto-selects: the user confirms.

## 6. Conflict safety and auto-selection

Per document tool (pull):
- Auto-select candidate C only if tier(C) == certain AND no other candidate within `MARGIN = 8` points of C's score in the SAME library AND C is the only `certain` in that library. Otherwise nothing is selected; row status `ambiguous`, candidates sorted (score desc), top one highlighted but not ticked.
- Several `certain` in different libraries on pull: the user chose one library already; this only arises for multi-library pulls - then ambiguity as above, per library.
- Row also carries `best_tier` for the review banner ("12 certain, 3 need review, 2 not found").

Cross-tool collision (two document tools -> same library tool): after per-tool selection, build the reverse map library tool -> document tools. If a library tool is the auto-pick of 2+ document tools, BOTH picks are revoked, both rows are marked `conflict: shares library tool X with "Y"`, and the user must choose. Exception: document tools that are the same tool (same guid used by several operations) are one row already.

Push (one document tool -> many library tools): for each library, the candidates inside that library are checked as above. If a library holds 2+ candidates at tier >= likely, none are pre-ticked in that library and the row says `2 candidates in <library>`. Across libraries, certain unambiguous ones are pre-ticked. Nothing is written unless ticked; any tier below certain is ticked only by the user.

What the user sees: tier badge, score, the reason list, a side-by-side summary (diameter, flutes, RE, LCF, vendor, product id, holder, number), and the field changes the sync would make. Plus, for a library that contains a certain-tier tool but also an unticked `possible`, a note "n other weaker candidates".

Additional safety: before writing, the existing preview/verify path is unchanged; a pair whose geometry identity fields would change (DC, NOF, RE, type) refuses the Geometry group unless ticked with an explicit warning - a sanity net if the matcher is wrong.

## 7. Machine narrowing

Inputs: `setup.machine.vendor`, `.model`, `.description`. Library machine folder = `machines.machine_of(url)` display name (e.g. "Datron", "Kern", "UMC500", "KIA Lathe").
- Build machine tokens = text(vendor) + text(model) + text(description) words, minus generic words (machine, cnc, mill, lathe is kept as a type hint).
- Score each folder: 1.0 if folder text equals any of vendor, model, "vendor model"; 0.9 if folder tokens subset of machine tokens or the reverse (e.g. folder "UMC500" vs model "UMC-500"; after removing punctuation "umc500" == "umc500"); else difflib ratio on the best of the three strings, accepted at >= 0.75; "KIA Lathe" requires the lathe hint to agree with the machine type (turning machine) to avoid matching a mill named KIA.
- Resolve: highest scoring folder with score >= 0.75 and a margin >= 0.1 over the second becomes the DEFAULT scope; otherwise no default and the user picks. Display "Machine: Datron M8Cube -> folder Datron (matched on vendor)" with a dropdown override (any folder, or "All machines"). The override is remembered per setup name in app_data.
- Effects: (a) machine folder narrows which libraries are searched by default (the vendor library at the hub root is always included as "shared", unless the user turns it off); (b) S7 number evidence only counts inside the machine scope; (c) RPM clamp keeps using the library's folder as today.
- Document tools that appear in setups of several machines: scope each operation by its own setup's machine.

## 8. Complexity and implementation

100 x 2000 = 200k pairs. Precompute per tool once (index by normalised product id -> list, by (type, round(DC_mm,2)) -> list; token sets; name numbers). Candidate generation: union of same product-id bucket, geometry bucket (DC within 0.05 mm and same type family, scanned via sorted DC bisect), and name-token bucket (inverted index on non-stopword tokens with >=2 shared tokens). Score only candidates (typically < 50 each). Expensive difflib only after cheap filters. Pure stdlib (`difflib`, `re`, `bisect`, `fractions`), no randomness; sort ties as in principle 4. Public API:

    score_pair(doc_json, lib_json, ctx) -> {'score', 'tier', 'vetoed', 'reasons':[{'code','sign','args'}]}
    rank(doc_json, library_tools, ctx) -> [candidate...]   # sorted, tier != 'no'
    resolve(rows) -> rows with 'chosen' set only per section 6, 'conflicts' marked

Keep the old `METHODS` as manual "Match by" filters (an advanced override) feeding the same scorer: a method restricts the candidate set, the tiers still apply.

## 9. Test cases (pytest; inputs are minimal fragments, `d` = document tool, `l` = library tool; geometry in the tool's unit)

Helper: `mk(type, dc, nof=2, re=0, lcf=None, unit='millimeters', **top)`.

1. Equal id + equal geometry, different name. d: pid "X6564100", Fraisa, ball DC 1, NOF 2, desc "1mm MicroX Ball Mill 17mm LOC"; l: same ids/geometry, desc "1mm MicroX Ball Mill". Expect certain; reasons include id equal, geometry equal, `name differs`.
2. Blank product id on document, geometry+name equal, vendor equal. Expect likely (score 30+4+20+8 = 62); reasons include `product id missing`; NOT certain.
3. Same product id string, different vendor, different DC (8 vs 6). Expect no (veto on DC).
4. Same product id string, same geometry, vendors "Harvey Tool" vs "HARVEY TOOL". Expect certain (vendor normalised equal).
5. Same product id, same geometry, vendor "Maritool" vs "Harvey Tool". Expect likely at best (id +40, geo +30+4, vendor -10 = 64): never certain? Rule: certain needs vendor not contradicting -> expect likely; reason `different vendor`.
6. Identical geometry, no ids, different names ("Alu endmill ZrN" vs "Steel endmill TiAlN"). Expect possible or no; never likely; coating-differs reason present.
7. Inch vs mm: d inch DC 0.0787 (name ".0787 (2mm)"), l mm DC 2.0, same pid. Expect certain; reason mentions conversion.
8. Float noise: d DC 0.18749999999999997 in, l DC 0.1875 in, same pid. Expect certain, geometry equal.
9. Different tool type, all else equal (ball vs flat). Expect no (veto).
10. Corner radius differs (RE 0 vs 0.5), same pid and DC. Expect not certain (geo mismatch -15 -> id 40+...); likely or possible; reason `corner radius differs`.
11. tip-diameter 0 on document, DC on library, otherwise equal + same pid. Expect certain (tip-diameter ignored).
12. LB differs (stick-out 22 vs 17), same pid, same geometry. Expect certain, reason `stick-out differs`; LB never reduces score.
13. Tool number: d number 5, l number 0, same pid+geometry. Score unchanged vs number 0/0; number contributes 0. And d 5 vs l 5 in different machine scope: contributes 0; same scope: +3.
14. Duplicate numbers across machines: two document tools both number 3 (Datron setup, Kern setup), different geometry, one library tool number 3 matching neither. Expect no for both (number alone <35).
15. Holder-only tiebreak: two library tools identical in geometry/pid-blank, holders "ER11-3.0" and "ER16-5.0"; d holder "ER11-3.0". Expect both `likely`/`possible`, first scored +5, margin 5 < 8, so `chosen` is None (nothing auto-selected).
16. Same cutter in _Standards and vendor library (push): two library entries, same pid and geometry, different libraries. Expect both certain; plan_push pre-ticks both.
17. Two library tools in ONE library, both certain for one document tool (duplicate product id within library). Expect chosen None, status ambiguous, both shown, none pre-ticked.
18. Two document tools collapsing to one library tool: d1 and d2 (different guids) both certain to library tool L (e.g. d1 has pid, d2 blank-pid but identical geometry and equal name). Expect after `resolve`: both rows `conflict`, neither auto-chosen.
19. Blank everything (no pid, no vendor, no desc) with equal geometry. Expect possible (34 -> below 35?) - define: score 34 -> no; assert tier in ('no','possible') and never likely; document in test that geometry alone never auto-selects.
20. Name size contradiction: d desc "3/8 ball end mill", l desc "1/2 ball end mill", l DC 12.7, d DC 9.525, no pid. Expect no (DC veto).
21. Guid library<->library equal. Expect certain with reason `same library copy (guid)`; document<->library with equal guid field must not occur (guid ignored for doc scope).
22. Machine narrowing: setup machine vendor "Datron", model "M8Cube"; folders ["Datron","Kern","UMC500","KIA Lathe"]. Expect default "Datron" (vendor match), margin ok; model "UMC-500" with folders as above expects "UMC500"; vendor "Kia" model "Lathe-X" on a mill (machine type milling) must not select "KIA Lathe"; ambiguous machine ("Haas") with no folder at >=0.75 yields None and shows the picker.
23. Determinism: shuffle candidate input order 20 times; ranked output identical.
24. Performance guard: 100 doc tools x 2000 synthetic library tools complete rank() in < 2 s on CI (loose bound) and identical results run to run.
25. Blank-is-not-mismatch: doc vendor blank vs lib "Fraisa", same pid+geometry: certain; reason `vendor missing`, no negative points.

(Cases 5, 19 pin the open threshold decisions; if the thresholds change, the tests are the single place to revisit.)

## 10. Open knobs (put in one `MATCH_CONFIG` dict, tested)

Weights, tier thresholds (70/55/35), MARGIN 8, tolerances, junk product-id list, vendor aliases. Defaults above are a starting point; calibrate by running the matcher over the user's real libraries and reviewing the tier distribution (target: no false `certain` over the full corpus; false `likely` acceptable because the user reviews them).

## 11. Decisions and additions from review (2026-10-18)

Decisions taken by the owner on the open thresholds:
- Geometry-only pairs rank `possible` (shown dimmed, never auto-selected). The `possible` threshold
  drops to 30 so that case 19 lands there instead of being hidden.
- A different vendor name is suspicious even when everything else agrees: such a pair ranks LOW
  (`possible` at best) and is never selected by default. Vendor comparison must be tolerant first:
  normalise case, punctuation and spacing; strip corporate suffixes ("tool", "tools", "inc", "llc",
  "co"); split compound vendors on "/" and ","; a difflib ratio >= 0.85 on the normalised strings
  counts as equal. So "Harvey" = "Harvey Tool", "Kyocera" = "Kyocera/SGS", "Maritool" = "MariTool",
  and minor typos ("Fraisa" vs "Friasa") still match with at least medium confidence (`likely`
  when id + geometry agree). Only a genuinely different vendor after all that is a contradiction.
- Preferences (Settings > Tool Sync): `Auto-select matches` (on/off; default on) and `Auto-select
  threshold` (tier: certain | likely; default certain). With auto-select off, nothing is ever
  pre-chosen; the ranking and reasons still show.

### 11.1 Holder as a signal, and spindle taper recognition
The holder helps in two ways and is scored accordingly:
- Provenance: an unchanged holder description/guid equal on both sides is +5 (as before) and is
  listed as a reason ("holder equal: HSK-E25 TRIBOS 8mm").
- Spindle taper: a holder name usually carries the machine interface - HSK40E, HSK-E40, HSK 40 E,
  HSK63A, HSK25E, CAT40, CT40, CAT-40, BT30, BT-30, VDI40, VDI 40, Capto C4, C4, SK40, ER11 /
  ER16 / ER20 (collet, not a taper, but still a holder family). `taper_of(text)` normalises these to
  one token (family + size + form: `hsk-a63`, `hsk-e40`, `cat40`, `bt30`, `vdi40`, `capto-c4`,
  `sk40`) using tolerant patterns (optional hyphens/spaces, letter before or after the size, CT ==
  CAT). The taper is then:
  - a machine hint: each machine folder learns its taper(s) from the holders of the tools in its
    libraries (majority vote, cached per walk) and from an optional per-folder setting ("Spindle
    taper(s)"). `suggest_machines` adds +0.1 when the document tool's taper agrees with the folder
    and lists a mismatch as a reason; a library whose tools all carry a different taper is listed
    after the matching ones (never hidden).
  - a tie-break between library copies of one cutter: same taper +3, different taper -3, and the
    reason names both tapers. It never vetoes: pushing presets usually goes to every copy anyway.

### 11.2 Excluding folders and libraries
Settings > Tool Sync gains `Excluded from matching`: a list of library or folder urls (picked in
the page's tree with an "Exclude" action, stored as url prefixes). Excluded libraries are not
loaded for matching or suggestion, are greyed in the picker with "excluded", and can be included
again from the same place. Push never writes to an excluded library. Typical use: archived or
scratch libraries, vendor sample libraries, "_Claude Tools".

### 11.3 Master library and the RPM chain (proposal)
Problem: a preset is clamped to a machine's rpm cap when the tool is copied into that machine's
library or selected on that machine. Pushing the preset back must not propagate the clamped speed
to a faster machine's copy, but it also must not exceed the original ideal speed.

Proposal - one MASTER library per shop (a folder or library the user designates in Settings, e.g.
`hub://P3D Creations/All Tools`), holding every tool at its IDEAL (unclamped) presets, no machine
specific holder or number. Machine libraries hold DISTRIBUTED copies: the same cutter with the
machine's holder, a tool number and presets clamped to that machine's cap.

Linkage that survives Fusion's copying (document copies get new guids): each preset records its
provenance in the preset's `description` field, which Fusion stores in the JSON but does not use:
`fe:master=<master tool guid>/<master preset guid>;n_ideal=<rpm>;clamp=<cap or 0>`. The tool's
product id + vendor + geometry remain the human-readable fallback when the marker is absent
(untagged tools from before this scheme).

Workflows:
- `Distribute to machine libraries` (from a master tool, or many): for each chosen machine folder,
  copy the tool, apply the folder's default holder (per-folder setting, or keep the master's),
  assign the next free tool number in that folder's libraries (optional), clamp presets to the cap
  with the usual chip-load-preserving scale, write the provenance marker, and save into the folder's
  chosen target library (per-folder setting, e.g. `_Standards`). Existing copies (matched by marker,
  else by the matcher at `certain`) are updated, not duplicated.
- `Push` from a document: the document tool's preset is pushed to the matched copies as now, with a
  new step first: if the pushed rpm equals the machine's cap and the marker holds a higher
  `n_ideal`, the master receives the preset UN-clamped: rpm = min(n_ideal, the master's current
  ideal), feeds scaled back by the same ratio (chip load unchanged). Then the master's new values
  are redistributed to every machine copy with each machine's clamp. If the user raised the rpm
  above the recorded ideal (a deliberate new ideal), the push asks: "Raise the ideal speed to N?"
  (default no), because exceeding the original theoretical speed is the mistake to avoid.
- `Audit` grows a second check: a machine copy whose presets differ from master-clamped values is
  listed ("drifted from master"), with the option to re-distribute.
- Every step shows the review page first and writes only on Apply, as elsewhere.

What the user does once: pick the master library/folder in Settings, set each machine folder's cap,
taper and default holder (optional), and tag existing tools by running Distribute (the matcher
pairs master and copies; `certain` pairs are tagged automatically, others reviewed).

### 11.4 Library picker styling
Wherever a tool or library is chosen, the page mimics Fusion's own Tool Library dialog: the same
tree model (hub / cloud / local roots, folders, libraries with counts), its icons' look, its row
density, selection highlight and search box placement, and its tool row layout (type icon, number,
description, diameter, vendor, product id). The look is documented in
`research/fusion-tool-library-webapp.md`; it is reproduced in our own markup, never copied.
