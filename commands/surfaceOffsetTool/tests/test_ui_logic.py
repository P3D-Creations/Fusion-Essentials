"""Offline unit tests for the PURE v2 dialog/scoping logic in ui_logic (no adsk).

Covers the three things the v2 rework can get silently wrong:
  * mode scoping   -- which faces a mode actually touches, and the rule that a
                      face claimed by an explicit set never ALSO takes the
                      global coating (that would double-compensate it).
  * preset fields  -- what the always-visible thickness/tol/fraction fields show
                      for a given coating preset, and when they are editable.
  * run manifest   -- the record "Undo Last Run" depends on.
"""

import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ui_logic as ul      # noqa: E402
import coating_data        # noqa: E402


_PASS = 0
_FAIL = 0
_FAILURES = []


def ok(cond, msg):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
    else:
        _FAIL += 1
        _FAILURES.append(msg)


def close(a, b, eps=1e-9):
    return abs(a - b) <= eps


def run():
    # --- Mode scoping ---------------------------------------------------- #
    sets = [{"tokens": ["tokA", "tokB"]}, {"tokens": ["tokB", "tokC"]}]
    toks = ul.set_tokens_from_sets(sets)

    ok(toks == ["tokA", "tokB", "tokC"], "set tokens deduped, order preserved")
    ok(ul.set_tokens_from_sets([]) == [], "no sets -> no claimed tokens")
    ok(ul.set_tokens_from_sets([{"tokens": None}]) == [],
       "set with no tokens is tolerated")

    # Automatic: unclaimed face -> global; claimed face -> its set (NOT both).
    ok(ul.plan_face_scope(ul.MODE_AUTOMATIC, "tokZ", toks) == ul.SCOPE_GLOBAL,
       "automatic + unclaimed face -> global coating")
    ok(ul.plan_face_scope(ul.MODE_AUTOMATIC, "tokA", toks) == ul.SCOPE_SET,
       "automatic + set-claimed face -> set assignment (excluded from global)")

    # Semi-automatic: ONLY set faces; nothing global leaks in.
    ok(ul.plan_face_scope(ul.MODE_SEMI, "tokA", toks) == ul.SCOPE_SET,
       "semi-automatic + set face -> set assignment")
    ok(ul.plan_face_scope(ul.MODE_SEMI, "tokZ", toks) == ul.SCOPE_NONE,
       "semi-automatic + unclaimed face -> NOT touched (no global leak)")
    ok(ul.plan_face_scope(ul.MODE_SEMI, "tokZ", []) == ul.SCOPE_NONE,
       "semi-automatic with no sets touches nothing")

    # A face with no token can never be claimed by a set.
    ok(ul.plan_face_scope(ul.MODE_AUTOMATIC, None, toks) == ul.SCOPE_GLOBAL,
       "tokenless face falls to the global pool in automatic")
    ok(ul.plan_face_scope(ul.MODE_SEMI, None, toks) == ul.SCOPE_NONE,
       "tokenless face is untouched in semi-automatic")

    ok(ul.global_applies(ul.MODE_AUTOMATIC), "automatic has a global pass")
    ok(not ul.global_applies(ul.MODE_SEMI), "semi-automatic has NO global pass")

    # --- v5 fix 1: multi-identity exclusion -------------------------------- #
    # Round 4: the auto pass held the NATIVE token of a face while the set held
    # the PROXY token it was picked through (and a token captured before an
    # earlier run recreated the face). Nothing matched, so 0 of 73 faces were
    # excluded and the bore was coated twice.
    claimed = ["proxy_bore", "native_bore", "stale_bore"]
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC, ["native_bore"], claimed)
       == ul.SCOPE_SET,
       "auto face is claimed when its NATIVE token matches a set identity")
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC,
                                ["native_bore", "proxy_bore"], claimed)
       == ul.SCOPE_SET,
       "any single identity overlap is enough to claim the face")
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC, ["other_face"], claimed)
       == ul.SCOPE_GLOBAL,
       "an unclaimed face still takes the global coating")
    ok(ul.plan_face_scope_multi(ul.MODE_SEMI, ["other_face"], claimed)
       == ul.SCOPE_NONE,
       "semi-automatic never touches an unclaimed face (multi-identity)")
    ok(ul.plan_face_scope_multi(ul.MODE_SEMI, ["stale_bore"], claimed)
       == ul.SCOPE_SET,
       "a set's stale stored token still claims its face")
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC, [], claimed)
       == ul.SCOPE_GLOBAL,
       "a face with no resolvable identity cannot be claimed")
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC, [None, ""], claimed)
       == ul.SCOPE_GLOBAL,
       "empty identities never match")
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC, ["native_bore"], [])
       == ul.SCOPE_GLOBAL,
       "no sets -> nothing is claimed")
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC, ["x"], [None, "", "x"])
       == ul.SCOPE_SET,
       "empty entries in the claim set are ignored, real ones still match")
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC, None, None)
       == ul.SCOPE_GLOBAL,
       "both sides missing is tolerated")
    # The single-token form must keep behaving exactly as before.
    ok(ul.plan_face_scope_multi(ul.MODE_AUTOMATIC, ["tokA"], toks)
       == ul.plan_face_scope(ul.MODE_AUTOMATIC, "tokA", toks),
       "multi form agrees with the single-token form when there is one identity")

    # --- Preset -> field values ------------------------------------------ #
    t3 = coating_data.get_preset("type3_anodize")     # 50 um, +/-10, f=0.50
    v = ul.preset_field_values("type3_anodize")
    ok(close(v["thickness_mm"], 0.050), "standard preset thickness in mm")
    ok(close(v["tol_mm"], 0.010), "standard preset tolerance in mm")
    ok(close(v["fraction"], t3["buildup_fraction"]), "standard preset fraction")
    ok(v["editable"] is False, "standard preset fields are READ-ONLY")

    # A standard preset ignores retained custom values (it mirrors the preset).
    v = ul.preset_field_values("type2_anodize", 9.0, 9.0, 0.9)
    ok(close(v["thickness_mm"], 0.0076) and not v["editable"],
       "standard preset ignores retained custom values")

    # Custom preset: editable, and the retained user values win over the template.
    v = ul.preset_field_values("custom_anodize")
    ok(v["editable"] is True, "custom preset fields are editable")
    ok(close(v["thickness_mm"], 0.025), "custom template default thickness (25 um)")
    v = ul.preset_field_values("custom_anodize", 0.111, 0.022, 0.77)
    ok(close(v["thickness_mm"], 0.111) and close(v["tol_mm"], 0.022)
       and close(v["fraction"], 0.77) and v["editable"],
       "custom preset restores the retained user values")

    # Unknown / empty key -> editable fallback, never a crash.
    v = ul.preset_field_values("no_such_preset")
    ok(v["editable"] is True, "unknown preset key -> editable fallback")
    v = ul.preset_field_values("", 0.5, 0.05, 0.25)
    ok(close(v["thickness_mm"], 0.5) and v["editable"],
       "empty key uses the retained custom values")
    v = ul.preset_field_values("custom_plating", "junk", None, None)
    ok(close(v["thickness_mm"], 0.0127),
       "unparseable retained value falls back to the template")

    # --- Zero-overall-tolerance warning suppression (v2 default = 0) ------ #
    ok(ul.band_warning_suppressed("Coating preset", 0.0),
       "coating + zero overall tol -> band warning suppressed (noise)")
    ok(not ul.band_warning_suppressed("Coating preset", 0.20),
       "coating + real overall tol -> band warning kept")
    ok(not ul.band_warning_suppressed("Asymmetric tolerance", 0.0),
       "explicit asym tolerance always keeps its band warning")
    ok(not ul.band_warning_suppressed("ISO fit", 0.0),
       "explicit ISO fit always keeps its band warning")
    ok(ul.band_warning_suppressed("Coating preset", None),
       "missing overall tol treated as zero")

    # --- v3: independent coating x tolerance ------------------------------ #
    ok(ul.band_warning_suppressed(ul.TOL_NONE, 0.0),
       "tol_type None + zero overall tol -> band warning suppressed")
    ok(not ul.band_warning_suppressed(ul.TOL_NONE, 0.20),
       "tol_type None + real overall tol -> band warning kept")
    ok(not ul.band_warning_suppressed(ul.TOL_SYM, 0.0),
       "SYMMETRIC tolerance always keeps its band warning (coating feasibility)")
    ok(not ul.band_warning_suppressed(ul.TOL_ASYM, 0.0),
       "asymmetric tolerance always keeps its band warning")
    ok(not ul.band_warning_suppressed(ul.TOL_ISO, 0.0),
       "ISO tolerance always keeps its band warning")

    ok(ul.has_coating("type2_anodize"), "a preset key is a real coating")
    ok(not ul.has_coating(ul.NO_COATING), "(none) is not a coating")
    ok(not ul.has_coating(None), "missing coating key is not a coating")
    ok(not ul.has_coating(""), "empty coating key is not a coating")

    ok(ul.has_tolerance(ul.TOL_ASYM) and ul.has_tolerance(ul.TOL_SYM)
       and ul.has_tolerance(ul.TOL_ISO), "asym/sym/ISO all carry a band")
    ok(not ul.has_tolerance(ul.TOL_NONE), "tolerance type None carries no band")

    # Every combination is valid EXCEPT None + (none).
    ok(ul.assignment_is_empty(ul.TOL_NONE, ul.NO_COATING),
       "tolerance None + coating (none) contributes nothing")
    ok(ul.assignment_is_empty(ul.TOL_NONE, None),
       "tolerance None + missing coating contributes nothing")
    ok(not ul.assignment_is_empty(ul.TOL_NONE, "type3_anodize"),
       "coating-only set is valid")
    ok(not ul.assignment_is_empty(ul.TOL_SYM, ul.NO_COATING),
       "symmetric-tolerance-only set is valid")
    ok(not ul.assignment_is_empty(ul.TOL_SYM, "type3_anodize"),
       "symmetric tolerance + coating is valid")
    ok(not ul.assignment_is_empty(ul.TOL_ISO, "electroless_nickel"),
       "ISO fit + coating is valid")

    ok(ul.coating_key_for_name(ul.NO_COATING) is None,
       "(none) resolves to no coating key")
    ok(ul.coating_key_for_name("no such coating") is None,
       "unknown coating name resolves to None")
    _t3name = coating_data.get_preset("type3_anodize")["name"]
    ok(ul.coating_key_for_name(_t3name) == "type3_anodize",
       "coating display name resolves back to its key")

    # --- v3: config migration (v2 assign_type + also_coating) ------------- #
    # v2 coating-only set: no tolerance of its own, keeps its coating.
    c = ul.migrate_config({"assign_type": "Coating preset",
                           "coating_key": "type2_anodize",
                           "also_coating": ul.NO_COATING})
    ok(c["tol_type"] == ul.TOL_NONE and c["coating_key"] == "type2_anodize",
       "v2 'Coating preset' -> tolerance None + its coating kept")
    ok("assign_type" not in c and "also_coating" not in c,
       "v2 keys are removed by the migration")

    # v2 asymmetric set with an "also coated with": that coating becomes THE
    # coating (the v2 coating_key was hidden/unused on this path).
    c = ul.migrate_config({"assign_type": "Asymmetric tolerance",
                           "coating_key": "type2_anodize",
                           "also_coating": _t3name})
    ok(c["tol_type"] == ul.TOL_ASYM and c["coating_key"] == "type3_anodize",
       "v2 asym + also-coating -> Asymmetric + that coating")

    # v2 ISO set with no also-coating -> ISO fit + (none).
    c = ul.migrate_config({"assign_type": "ISO fit",
                           "coating_key": "type2_anodize",
                           "also_coating": ul.NO_COATING})
    ok(c["tol_type"] == ul.TOL_ISO and c["coating_key"] == ul.NO_COATING,
       "v2 ISO fit with no also-coating -> ISO fit + (none)")

    # A v3 config is left alone (idempotent), and re-migrating changes nothing.
    v3 = {"tol_type": ul.TOL_SYM, "coating_key": "type3_anodize",
          "val_sym_mm": 0.012}
    c = ul.migrate_config(dict(v3))
    ok(c["tol_type"] == ul.TOL_SYM and c["coating_key"] == "type3_anodize"
       and close(c["val_sym_mm"], 0.012), "a v3 config migrates to itself")
    ok(ul.migrate_config(ul.migrate_config(dict(v3))) == c,
       "migration is idempotent")

    # Defaults are filled for anything missing, and junk never raises.
    c = ul.migrate_config({})
    ok(c["tol_type"] == ul.TOL_NONE and c["coating_key"] == ul.NO_COATING
       and "val_sym_mm" in c, "empty config gets v3 defaults")
    c = ul.migrate_config({"tol_type": "bogus"})
    ok(c["tol_type"] == ul.TOL_NONE, "unrecognised tol_type falls back to None")
    ok(ul.migrate_config(None) is None, "non-dict config is passed through")

    # --- v4: plan-time nominal-mismatch guard ----------------------------- #
    # THE round-3 regression: a set whose nominal was still the default 10 mm was
    # applied to a 128 mm bore. The band mean (~10.02) is 118 mm from the
    # measurement, so the guard must refuse it before any offset is attempted.
    reason = ul.nominal_mismatch_reason(ul.TOL_ASYM, 10.0246, 128.0)
    ok(reason is not None, "round-3 case: 10 mm nominal on a 128 mm bore is refused")
    ok("nominal mismatch" in (reason or ""), "guard reason names the problem")
    ok("128.000" in (reason or "") and "10.025" in (reason or ""),
       "guard reason quotes both the band mean and the measurement")
    ok("check the set's nominal" in (reason or ""),
       "guard reason tells the user where to look")

    # A legitimate correction on the same bore passes.
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 128.03, 128.0) is None,
       "a real 0.03 mm correction on a 128 mm bore is allowed")
    ok(ul.nominal_mismatch_reason(ul.TOL_ISO, 25.021, 25.0) is None,
       "an ISO fit band near the measured size is allowed")
    ok(ul.nominal_mismatch_reason(ul.TOL_SYM, 25.0, 24.0) is None,
       "a 1 mm gap is inside the 2 mm absolute floor")

    # Threshold shape: max(2 mm, 10%).
    ok(close(ul.nominal_mismatch_limit_mm(5.0), 2.0),
       "small features use the 2 mm absolute floor")
    ok(close(ul.nominal_mismatch_limit_mm(128.0), 12.8),
       "large features use the 10% proportional limit")
    ok(close(ul.nominal_mismatch_limit_mm(20.0), 2.0),
       "the floor and the fraction cross over at 20 mm")
    # On a 5 mm feature the floor (2.0 mm) beats the fraction (0.5 mm).
    ok(ul.nominal_mismatch_reason(ul.TOL_SYM, 7.6, 5.0) is not None,
       "just past the 2 mm floor is refused")
    ok(ul.nominal_mismatch_reason(ul.TOL_SYM, 6.9, 5.0) is None,
       "just inside the 2 mm floor is allowed")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 118.0, 128.0) is None,
       "10 mm on a 128 mm bore is inside the 12.8 mm proportional limit")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 114.0, 128.0) is not None,
       "14 mm on a 128 mm bore exceeds the 12.8 mm proportional limit")

    # Only BANDED sets are judged, and only against real measurements.
    ok(ul.nominal_mismatch_reason(ul.TOL_NONE, 10.0, 128.0) is None,
       "a coating-only set has no nominal to get wrong")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 10.0, 128.0, measured=False) is None,
       "an unmeasured (planar) current dimension is never flagged")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 10.0, 0.0) is None,
       "a zero measurement yields no opinion rather than a false positive")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, None, 128.0) is None,
       "an unsolvable band mean yields no opinion")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, "x", 128.0) is None,
       "a non-numeric band mean yields no opinion")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 10.0, 128.0,
                                  abs_mm=500.0, fraction=0.0) is None,
       "a caller-supplied threshold overrides the default")

    # --- v4: saved-set editing -------------------------------------------- #
    labels = [ul.NEW_SET_LABEL, "Set 1", "Set 2"]
    ok(ul.set_index_for_label(labels, ul.NEW_SET_LABEL) is None,
       "the sentinel maps to 'no saved set selected'")
    ok(ul.set_index_for_label(labels, "Set 1") == 0, "first saved set -> index 0")
    ok(ul.set_index_for_label(labels, "Set 2") == 1, "second saved set -> index 1")
    ok(ul.set_index_for_label(labels, "Set 9") is None, "unknown label -> None")
    ok(ul.set_index_for_label([], "Set 1") is None, "empty label list -> None")
    ok(ul.set_index_for_label(labels, "") is None, "empty label -> None")

    saved = [{"name": "Set 1", "faces": ["fA"], "tokens": ["tA"],
              "assign": {"tol_type": ul.TOL_ASYM, "nominal_mm": 10.0}},
             {"name": "Set 2", "faces": ["fB"], "tokens": ["tB"],
              "assign": {"tol_type": ul.TOL_NONE, "nominal_mm": 0.0}}]
    new_assign = {"tol_type": ul.TOL_ASYM, "nominal_mm": 128.0}
    ok(ul.update_set_assignment(saved, 0, new_assign),
       "an edited assignment reaches the stored set (the round-3 fix)")
    ok(saved[0]["assign"]["nominal_mm"] == 128.0, "the stored nominal is updated")
    ok(saved[0]["faces"] == ["fA"] and saved[0]["tokens"] == ["tA"],
       "an empty face selection never drops the set's faces")
    ok(saved[1]["assign"]["nominal_mm"] == 0.0, "other sets are untouched")

    new_assign["nominal_mm"] = 64.0
    ok(saved[0]["assign"]["nominal_mm"] == 128.0,
       "the stored assignment is a COPY, not a live reference to the editor")

    ok(ul.update_set_assignment(saved, 1, {"tol_type": ul.TOL_SYM},
                                ["fC", "fD"], ["tC", "tD"]),
       "faces are replaced when a fresh selection is supplied")
    ok(saved[1]["tokens"] == ["tC", "tD"], "replacement tokens stored")

    ok(not ul.update_set_assignment(saved, None, new_assign),
       "no selected set -> nothing written")
    ok(not ul.update_set_assignment(saved, 5, new_assign),
       "out-of-range index -> nothing written")
    ok(not ul.update_set_assignment(saved, -1, new_assign),
       "negative index -> nothing written")
    ok(not ul.update_set_assignment([], 0, new_assign),
       "no sets at all -> nothing written")
    ok(not ul.update_set_assignment(saved, 0, "not a dict"),
       "a non-dict assignment is refused")
    ok(not ul.update_set_assignment(saved, "x", new_assign),
       "a non-numeric index is refused")

    # --- Run manifest ----------------------------------------------------- #
    when = datetime.datetime(2026, 7, 26, 13, 45, 5)
    ok(ul.run_group_name(when=when) == "Surface Offset 2026-07-26 13:45:05",
       "timeline group name format")
    ok(ul.run_group_name(when=when, run_index=3).endswith("#3"),
       "run index appended when supplied")

    m = ul.make_run_manifest("Surface Offset X", "occtok", ["f1", "f2"],
                             ["FE_SO_green"], when=when)
    ok(m["group_name"] == "Surface Offset X" and m["backup_token"] == "occtok",
       "manifest carries group name + backup token")
    ok(m["colored_tokens"] == ["f1", "f2"]
       and m["appearance_names"] == ["FE_SO_green"],
       "manifest carries coloured face tokens + appearance names")
    ok(m["timestamp"] == "2026-07-26 13:45:05", "manifest timestamp")

    ok(ul.manifest_is_usable(m), "populated manifest is usable")
    ok(not ul.manifest_is_usable({}), "empty manifest is not usable")
    ok(not ul.manifest_is_usable(None), "missing manifest is not usable")
    ok(ul.manifest_is_usable({"colored_tokens": ["f1"]}),
       "colours alone are enough to undo")
    ok(not ul.manifest_is_usable({"group_name": "", "backup_token": "",
                                  "colored_tokens": []}),
       "manifest with nothing to act on is not usable")

    # A manifest built with no data at all must still serialise cleanly.
    empty = ul.make_run_manifest("", None, None, None, when=when)
    ok(empty["colored_tokens"] == [] and empty["group_name"] == "",
       "empty manifest is well-formed")
    ok(empty["param_edits"] == [], "empty manifest has no param edits")

    # --- v5 fix 3: direct-edit param records ------------------------------ #
    # Direct edits change PRE-EXISTING features, which are never in the run's
    # timeline group -- deleting the group cannot restore them, so the old value
    # has to travel in the manifest ("Undo is not fully restoring dimensions").
    e1 = ul.make_param_edit("ftok1", ul.PARAM_HOLE_DIAMETER, 1.224,
                            "12.24 mm", "adsk::fusion::HoleFeature")
    ok(e1 is not None, "a hole-diameter edit record is built")
    ok(e1["feature_token"] == "ftok1" and e1["param_kind"] == "holeDiameter",
       "edit record carries the feature token and the param kind")
    ok(close(e1["old_value_cm"], 1.224), "edit record keeps the OLD value in cm")
    ok(e1["old_expression"] == "12.24 mm",
       "edit record keeps the OLD expression so a parametric link survives")

    ok(ul.make_param_edit("", ul.PARAM_HOLE_DIAMETER, 1.0) is None,
       "an edit with no feature token is unusable (nothing to re-resolve)")
    ok(ul.make_param_edit("ftok1", "sketchDim", 1.0) is None,
       "an unknown param kind is refused")
    ok(ul.make_param_edit("ftok1", ul.PARAM_EXTRUDE_DISTANCE, "abc") is None,
       "a non-numeric old value is refused")
    ok(ul.make_param_edit("ftok1", ul.PARAM_EXTRUDE_DISTANCE, 0.0) is not None,
       "a zero old value is legitimate")
    ok(ul.make_param_edit("f", ul.PARAM_EXTRUDE_DISTANCE, 2.0)["old_expression"]
       == "", "a missing expression degrades to the numeric fallback")

    e2 = ul.make_param_edit("ftok2", ul.PARAM_EXTRUDE_DISTANCE, 0.5, "5 mm")
    clean = ul.sanitize_param_edits([e1, None, {"junk": 1}, e2,
                                     dict(e1, old_value_cm=9.9)])
    ok(len(clean) == 2, "sanitize drops malformed records")
    ok(close(clean[0]["old_value_cm"], 1.224),
       "a feature edited twice restores to its value before the FIRST edit")
    ok(ul.sanitize_param_edits(None) == [], "no edits sanitizes to []")

    m2 = ul.make_run_manifest("Surface Offset Y", "occtok", ["f1"],
                              ["FE_SO_green"], when=when, param_edits=[e1, e2])
    ok(len(m2["param_edits"]) == 2, "manifest carries the direct-edit records")
    ok(m2["param_edits"][0]["feature_token"] == "ftok1",
       "manifest edit records survive the round trip")
    ok(ul.manifest_is_usable({"param_edits": [e1]}),
       "param edits alone are enough to undo (no group, no colours)")
    ok(not ul.manifest_is_usable({"group_name": "", "backup_token": "",
                                  "colored_tokens": [], "param_edits": []}),
       "an all-empty v5 manifest is still not usable")

    # --- v5 fix 4: backup copy naming ------------------------------------- #
    ok(ul.backup_component_name("E6 BONDING RING") == "E6 BONDING RING (No Offset)",
       "backup copy is named '<source> (No Offset)'")
    ok(ul.backup_component_name("E6 BONDING RING", 1)
       == "E6 BONDING RING (No Offset) 2",
       "a name collision falls back to a counted form")
    ok(ul.backup_component_name("  Bracket  ") == "Bracket (No Offset)",
       "surrounding whitespace is trimmed")
    ok(ul.backup_component_name("") == "Component (No Offset)",
       "a nameless source still gets a sensible backup name")
    ok(ul.backup_component_name(None) == "Component (No Offset)",
       "a missing source name is tolerated")
    ok(ul.backup_component_name("X", -1) == "X (No Offset)",
       "a negative attempt is the plain form")

    # --- v6 fix 1: value read priority (expression > cache > .value) ------- #
    #
    # THE ROUND-5 CASE. The dialog was built with nominal 10 mm, the user typed
    # 128, and no inputChanged fired before "Add current set" read the input:
    # .value was still 10, .expression already said "128 mm".
    def mm_parse(text):
        text = str(text).strip()
        if text.endswith("mm"):
            text = text[:-2].strip()
        return float(text)          # raises on unparseable text, as intended

    v, src = ul.resolve_input_value(10.0, "128 mm", None, mm_parse)
    ok(close(v, 128.0) and src == ul.VALUE_SRC_EXPRESSION,
       "round-5: the visible expression 128 beats a stale .value of 10")

    v, src = ul.resolve_input_value(10.0, "", 128.0, mm_parse)
    ok(close(v, 128.0) and src == ul.VALUE_SRC_CACHE,
       "no expression -> the commit cache beats a stale .value")

    v, src = ul.resolve_input_value(10.0, None, None, mm_parse)
    ok(close(v, 10.0) and src == ul.VALUE_SRC_VALUE,
       "no expression and no cache -> .value is used")

    v, src = ul.resolve_input_value(10.0, "128 mm", 42.0, mm_parse)
    ok(close(v, 128.0) and src == ul.VALUE_SRC_EXPRESSION,
       "the expression out-ranks BOTH the cache and .value")

    v, src = ul.resolve_input_value(10.0, "12,", 42.0, mm_parse)
    ok(close(v, 42.0) and src == ul.VALUE_SRC_CACHE,
       "a half-typed expression must NOT beat a good cached value")

    v, src = ul.resolve_input_value(10.0, "12,", None, mm_parse)
    ok(close(v, 10.0) and src == ul.VALUE_SRC_VALUE,
       "an unparseable expression with no cache falls all the way back")

    v, src = ul.resolve_input_value(10.0, "128 mm", None, None)
    ok(close(v, 10.0) and src == ul.VALUE_SRC_VALUE,
       "no parse function (units manager unusable) -> expressions are ignored")

    v, src = ul.resolve_input_value(10.0, "   ", 7.0, mm_parse)
    ok(close(v, 7.0) and src == ul.VALUE_SRC_CACHE,
       "a whitespace-only expression is not a value")

    v, src = ul.resolve_input_value(None, None, None, mm_parse)
    ok(close(v, 0.0) and src == ul.VALUE_SRC_NONE,
       "every source missing yields 0.0 and says so rather than raising")

    v, src = ul.resolve_input_value(0.0, "0 mm", None, mm_parse)
    ok(close(v, 0.0) and src == ul.VALUE_SRC_EXPRESSION,
       "a legitimate ZERO from the expression is not mistaken for 'missing'")

    v, src = ul.resolve_input_value(10.0, "128 mm", None,
                                    lambda t: (_ for _ in ()).throw(RuntimeError()))
    ok(close(v, 10.0) and src == ul.VALUE_SRC_VALUE,
       "a parse function that RAISES is contained, not propagated")

    v, src = ul.resolve_input_value(10.0, "nan", 5.0, mm_parse)
    ok(close(v, 5.0) and src == ul.VALUE_SRC_CACHE,
       "a NaN parse result is rejected in favour of the cache")

    line = ul.format_value_read('nominal', 10.0, '128 mm', None, 128.0,
                                ul.VALUE_SRC_EXPRESSION)
    ok("nominal read:" in line and "value=10.0000" in line
       and "'128 mm'" in line and "cache=none" in line
       and "using 128.0000 mm" in line and "expression" in line,
       "the read log line carries value, expression, cache, winner and source")
    ok("cache=42.0000" in ul.format_value_read('val_a', 1.0, '', 42.0, 42.0,
                                               ul.VALUE_SRC_CACHE),
       "a populated cache is printed numerically")

    # --- v6 fix 4: viewport body pick scope -------------------------------- #
    ok(ul.body_pick_scope(1) == ul.BODY_PICK_COMPONENT,
       "a body in a SINGLE-body component resolves to the whole component")
    ok(ul.body_pick_scope(0) == ul.BODY_PICK_COMPONENT,
       "an empty component cannot need narrowing")
    ok(ul.body_pick_scope(2) == ul.BODY_PICK_BODY,
       "a body in a MULTI-body component scopes the run to that body")
    ok(ul.body_pick_scope(37) == ul.BODY_PICK_BODY,
       "many sibling bodies still scope to the picked one")
    ok(ul.body_pick_scope(None) == ul.BODY_PICK_BODY,
       "an unreadable body count takes the CONSERVATIVE narrow scope")
    ok(ul.body_pick_scope("x") == ul.BODY_PICK_BODY,
       "a nonsense body count also narrows rather than widens")

    # --- v6 fix 6: created-feature tokens in the manifest ------------------ #
    #
    # A run that batched every face into ONE OffsetFacesFeature could not be
    # grouped ("too few to group"), so group_name was '' and undo deleted no
    # geometry at all.
    ok(ul.clean_token_list(["a", "", None, "b", "a"]) == ["a", "b"],
       "token lists are de-duplicated and emptied of blanks, order kept")
    ok(ul.clean_token_list(None) == [], "a missing token list is []")

    m3 = ul.make_run_manifest("", "occtok", ["f1"], ["FE_SO_green"], when=when,
                              created_feature_tokens=["feat1", "feat1", ""])
    ok(m3["created_feature_tokens"] == ["feat1"],
       "the manifest stores the created-feature tokens, de-duplicated")
    ok(m3["group_name"] == "",
       "an ungroupable run legitimately records NO group name")
    ok(ul.manifest_is_usable({"created_feature_tokens": ["feat1"]}),
       "feature tokens ALONE make a manifest undoable (the single-feature run)")
    ok(not ul.manifest_is_usable({"group_name": "", "backup_token": "",
                                  "colored_tokens": [], "param_edits": [],
                                  "created_feature_tokens": []}),
       "an all-empty v6 manifest is still not usable")
    ok(ul.manifest_feature_tokens(m3) == ["feat1"],
       "manifest_feature_tokens reads the list back")
    ok(ul.manifest_feature_tokens({"group_name": "old v5 run"}) == [],
       "a pre-v6 manifest with no such key yields [] rather than raising")
    ok(ul.manifest_feature_tokens(None) == [],
       "a non-dict manifest yields [] rather than raising")
    ok(ul.make_run_manifest("g", when=when)["created_feature_tokens"] == [],
       "omitting the tokens keeps the key present and empty (JSON stability)")

    # --- v7 item 1: nominal auto-fill from the face selection -------------- #
    #
    # The user's own root cause for the 10-mm-nominal rounds: they expected the
    # Nominal field to follow the surface they picked. The DECISION lives here;
    # the Fusion side only measures.
    val, kind = ul.nominal_autofill_value([("cylinder", 128.0)])
    ok(val == 128.0 and kind == "cylinder",
       "a selected cylinder auto-fills its measured diameter as the nominal")
    val, kind = ul.nominal_autofill_value([("plane", None), ("cone", 12.5),
                                           ("cylinder", 40.0)])
    ok(val == 12.5 and kind == "cone",
       "the FIRST measurable banded-relevant face wins (planes are skipped)")
    ok(ul.nominal_autofill_value([("plane", None), ("plane", None)])
       == (None, None),
       "a planar-only selection auto-fills NOTHING (leave the nominal alone)")
    ok(ul.nominal_autofill_value([]) == (None, None),
       "an empty selection auto-fills nothing")
    ok(ul.nominal_autofill_value(None) == (None, None),
       "a missing selection is tolerated rather than raising")
    ok(ul.nominal_autofill_value([("cylinder", 0.0), ("cylinder", 30.0)])
       == (30.0, "cylinder"),
       "a zero/degenerate diameter is skipped, not written over a good value")
    ok(ul.nominal_autofill_value([("cylinder", -5.0)]) == (None, None),
       "a negative diameter is never auto-filled")
    ok(ul.nominal_autofill_value([("cylinder", None), ("cylinder", "junk")])
       == (None, None),
       "unmeasurable cylinders yield no fill rather than a bogus one")
    ok(ul.nominal_autofill_value([("torus", 20.0)]) == (None, None),
       "a torus is not a banded-relevant kind and does not auto-fill")
    ok(ul.nominal_autofill_value([("cylinder", 128.0), ("cylinder", 40.0)])
       == (128.0, "cylinder"),
       "with two cylinders the FIRST one wins (stable, explainable)")
    ok(ul.format_nominal_autofill(128.0, "cylinder")
       == "nominal auto-filled 128.000 mm from selected cylinder",
       "the auto-fill log line names the value and the surface kind")
    ok("surface" in ul.format_nominal_autofill(1.0, ""),
       "a missing kind still produces a readable log line")

    # --- v7 item 3: warning compression + dedupe ---------------------------- #
    ok(ul.compress_warnings(["a", "a", "b", "a"]) == ["a x3", "b"],
       "identical warnings collapse to one row with an x<n> count, order kept")
    ok(ul.compress_warnings(["only once"]) == ["only once"],
       "a warning seen once carries NO count suffix")
    ok(ul.compress_warnings([]) == [] and ul.compress_warnings(None) == [],
       "no warnings -> no rows")
    ok(ul.compress_warnings(["a", None, "", "  ", "a"]) == ["a x2"],
       "blank/None warnings are dropped and whitespace is normalised away")
    ok(ul.compress_warnings(["a", "a", "b", "c"], limit=2) == ["a x2", "b"],
       "the limit truncates AFTER the collapse, never mid-count")
    ok(ul.compress_warnings(["a"] * 500) == ["a x500"],
       "500 copies of one warning are ONE row (the whole point of v7 item 3)")

    tag = ul.warning_tag(ul.TOL_ISO, 25.0, "25 H7", coating_name="Type II")
    ok(tag == "25 H7+Type II",
       "an ISO set's tag is its fit code plus the coating, got %r" % tag)
    ok(ul.warning_tag(ul.TOL_SYM, 128.0, val_sym_mm=0.03) == "128+/-0.03",
       "a symmetric set's tag is N+/-v with trailing zeros trimmed")
    ok(ul.warning_tag(ul.TOL_ASYM, 128.0, val_a_mm=0.03, val_b_mm=0.0)
       == "128+0.03/-0",
       "an asymmetric set's tag is N+a/-b")
    ok(ul.warning_tag(ul.TOL_NONE, coating_name="Type II") == "Type II",
       "a coating-only set is tagged by its coating alone")
    ok(ul.warning_tag(ul.TOL_NONE, coating_name=ul.NO_COATING) == "",
       "the (none) coating sentinel never becomes a tag")
    ok(ul.warning_tag(ul.TOL_NONE) == "",
       "an assignment with nothing distinguishing yields an empty tag")
    ok(ul.warning_tag(ul.TOL_SYM, None, val_sym_mm=None) == "?+/-?",
       "unreadable numbers degrade to '?' rather than raising")

    ok(ul.tagged_warning("128H7", "WARN coating spread 0.006 > band 0.030 mm")
       == "WARN 128H7: coating spread 0.006 > band 0.030 mm",
       "the tag goes AFTER the severity word so the severity still leads")
    ok(ul.tagged_warning("S1", "INFO x") == "INFO S1: x",
       "INFO lines are tagged the same way")
    ok(ul.tagged_warning("S1", "RED x") == "RED S1: x"
       and ul.tagged_warning("S1", "ERR x") == "ERR S1: x",
       "RED and ERR lines are tagged the same way")
    ok(ul.tagged_warning("", "WARN x") == "WARN x",
       "an empty tag leaves the line untouched")
    ok(ul.tagged_warning("S1", "no prefix here") == "S1: no prefix here",
       "an untagged/unprefixed line still gets its context")
    ok(ul.tagged_warning("S1", "") == "" and ul.tagged_warning("S1", None) == "",
       "an empty warning stays empty rather than becoming a bare tag")
    # Tagging keeps two sets' identical warnings DISTINCT while one set's
    # repeats still collapse -- the reason the tag is applied before the dedupe.
    tagged = [ul.tagged_warning("A", "WARN x"), ul.tagged_warning("A", "WARN x"),
              ul.tagged_warning("B", "WARN x")]
    ok(ul.compress_warnings(tagged) == ["WARN A: x x2", "WARN B: x"],
       "tagging before dedupe keeps different sets apart, same set collapsed")

    # --- v7 item 2: magenta 'warn' in the summary legend -------------------- #
    line = ul.format_status_summary({"green": 70, "warn": 2, "red": 0,
                                     "yellow": 1})
    ok(line == "green=70 magenta-warn=2 red=0 yellow=1",
       "the summary is a colour legend with the magenta count, got %r" % line)
    ok(ul.format_status_summary({}) == "green=0 magenta-warn=0 red=0 yellow=0",
       "the four outcome colours are ALWAYS shown, zeros included")
    ok(ul.format_status_summary(None) == "green=0 magenta-warn=0 red=0 yellow=0",
       "a missing summary does not raise")
    ok(ul.format_status_summary({"green": 1, "orange": 3, "guard": 2,
                                 "kept_constant": 4, "error": 5})
       == "green=1 magenta-warn=0 red=0 yellow=0 orange=3 refused=2 "
          "kept-constant=4 bad-entry=5",
       "the non-colour counts are appended only when non-zero")
    ok("orange" not in ul.format_status_summary({"green": 1, "orange": 0}),
       "a zero non-colour count is omitted rather than padding the line")
    ok(ul.format_status_summary({"green": "x", "warn": None})
       == "green=0 magenta-warn=0 red=0 yellow=0",
       "junk counts degrade to 0 rather than raising")
    ok("MAGENTA" in ul.STATUS_LEGEND and "yellow" in ul.STATUS_LEGEND,
       "the legend text explains magenta AND distinguishes it from yellow")

    # --- v0.8.0: PER-FACE NOMINAL MODE -------------------------------------- #
    # The flag itself + the migration rule: a set or config written before
    # v0.8.0 has no key at all and must read as "off".
    ok(ul.perface_enabled({ul.PERFACE_KEY: True}),
       "an explicit per-face flag is honoured")
    ok(not ul.perface_enabled({ul.PERFACE_KEY: False}),
       "an explicit False is off")
    ok(not ul.perface_enabled({"tol_type": ul.TOL_ASYM, "nominal_mm": 12.0}),
       "MIGRATION: a pre-v0.8.0 set with no key defaults to OFF")
    ok(not ul.perface_enabled({}) and not ul.perface_enabled(None),
       "an empty or missing assignment is not per-face")
    ok(ul.perface_enabled({ul.PERFACE_KEY: 1}),
       "a truthy JSON value round-trips as True")
    ok(ul.PERFACE_KEY == "nominal_perface",
       "the persisted key name is stable, got %r" % ul.PERFACE_KEY)

    cfg_old = {"tol_type": ul.TOL_ASYM, "nominal_mm": 12.0}
    ul.migrate_config(cfg_old)
    ok(cfg_old.get(ul.PERFACE_KEY) is False,
       "migrate_config adds the per-face key as False for an old config")
    cfg_new = ul.migrate_config({ul.PERFACE_KEY: 1})
    ok(cfg_new[ul.PERFACE_KEY] is True,
       "migrate_config normalises a stored per-face flag to a bool")

    # Which nominal ONE face runs with. Cylinder/cone = measured; plane = the
    # assignment's nominal normally, the 0 linear base in per-face mode.
    ok(close(ul.perface_base_dim_mm(False, 12.24, 10.0, measured=True), 12.24),
       "normal mode, cylinder: the measured diameter is the current dim")
    ok(close(ul.perface_base_dim_mm(False, None, 10.0, measured=False), 10.0),
       "normal mode, plane: the assignment's nominal is the current dim")
    ok(close(ul.perface_base_dim_mm(True, 12.24, 10.0, measured=True), 12.24),
       "per-face, cylinder: the face's own measurement IS its nominal")
    ok(close(ul.perface_base_dim_mm(True, None, 10.0, measured=False),
             ul.PERFACE_PLANE_BASE_MM),
       "per-face, plane: base 0 so the band's mean shift is the whole offset")
    ok(ul.PERFACE_PLANE_BASE_MM == 0.0,
       "the planar per-face base is 0 in the existing linear frame")
    ok(close(ul.perface_base_dim_mm(True, None, 10.0, measured=True), 0.0),
       "an unmeasurable 'measured' face degrades to 0 rather than raising")

    # The saved-set row: "per-face" replaces the N=... a shared nominal shows.
    ok(ul.nominal_label(False, 12.24) == "N=12.240",
       "a normal set's row states its nominal, got %r"
       % ul.nominal_label(False, 12.24))
    ok(ul.nominal_label(True, 12.24) == ul.PERFACE_LABEL == "per-face",
       "a per-face set's row says 'per-face' instead of a number")
    ok(ul.nominal_label(False, None) == "N=?",
       "an unreadable nominal degrades rather than raising")

    # The per-face log line -- one per face, because the set's stored
    # assignment can no longer explain any single offset.
    ok(ul.format_perface_plan("hole", 12.24, 12.24, 12.27, 12.2646)
       == "perface: hole d=12.240 -> band [12.240,12.270] target 12.2646",
       "the per-face log line names the face's nominal, band and target, got %r"
       % ul.format_perface_plan("hole", 12.24, 12.24, 12.27, 12.2646))
    ok(ul.format_perface_plan(None, None, None, None, None)
       == "perface: face d=? -> band [?,?] target ?",
       "missing per-face numbers degrade to '?' rather than raising")

    # THE GUARD IS SKIPPED. This exact call WOULD be refused in normal mode (a
    # 12 mm band mean against a 128 mm face), which is precisely why per-face
    # mode has to opt out: there the mean is the face's own size plus a band
    # shift, so the comparison is meaningless.
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 12.0, 128.0) is not None,
       "a stale nominal is still refused in NORMAL mode")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 12.0, 128.0,
                                  perface=True) is None,
       "the nominal-mismatch guard is SKIPPED in per-face mode")
    ok(ul.nominal_mismatch_reason(ul.TOL_ISO, 200.0, 12.24,
                                  perface=True) is None,
       "per-face skips the guard for ISO sets too")
    ok(ul.nominal_mismatch_reason(ul.TOL_ASYM, 128.015, 128.0,
                                  perface=True) is None,
       "an in-range per-face target is (still) not flagged")

    # AUTO-FILL SUPPRESSION: the Nominal field is hidden and unread, so filling
    # it from the first picked cylinder would only mislead.
    dims = [("cylinder", 12.24), ("plane", None)]
    ok(ul.nominal_autofill_value(dims) == (12.24, "cylinder"),
       "normal mode still auto-fills from the first measurable surface")
    ok(ul.nominal_autofill_value(dims, perface=True) == (None, None),
       "per-face mode suppresses the nominal auto-fill entirely")

    # ABSOLUTE min/max limits cannot describe faces of different sizes, and the
    # guard that used to catch the resulting wild offset is skipped in per-face
    # mode -- so per-face always reads the limits as offsets.
    ok(ul.perface_entry_mode(True, "min/max") == (ul.PERFACE_ENTRY_MODE, True),
       "per-face forces plus/minus and REPORTS the override, got %r"
       % (ul.perface_entry_mode(True, "min/max"),))
    ok(ul.perface_entry_mode(True, "plus/minus") == ("plus/minus", False),
       "per-face + plus/minus is untouched and not reported as an override")
    ok(ul.perface_entry_mode(False, "min/max") == ("min/max", False),
       "a NORMAL set keeps min/max -- it has the shared nominal that needs it")
    ok(ul.perface_entry_mode(True, "") == (ul.PERFACE_ENTRY_MODE, False),
       "a missing entry mode defaults to plus/minus without claiming an override")

    # WARNING TAGS: a per-face set has no one nominal to print.
    ok(ul.warning_tag(ul.TOL_ASYM, 12.24, val_a_mm=0.03, val_b_mm=0.0,
                      perface=True) == "per-face+0.03/-0",
       "an asym per-face warning is tagged 'per-face', got %r"
       % ul.warning_tag(ul.TOL_ASYM, 12.24, val_a_mm=0.03, val_b_mm=0.0,
                        perface=True))
    ok(ul.warning_tag(ul.TOL_SYM, 12.24, val_sym_mm=0.02, perface=True)
       == "per-face+/-0.02",
       "a symmetric per-face warning is tagged 'per-face'")
    ok(ul.warning_tag(ul.TOL_ISO, 12.24, iso_code="25 H7", perface=True)
       == "25 H7@per-face",
       "an ISO per-face warning states the grade AND that the size is per-face")
    ok(ul.warning_tag(ul.TOL_ASYM, 12.24, val_a_mm=0.03, val_b_mm=0.0)
       == "12.24+0.03/-0",
       "a normal set's tag is unchanged")
    ok(ul.warning_tag(ul.TOL_NONE, coating_name="Type II", perface=True)
       == "Type II",
       "a coating-only per-face set is still tagged by its coating alone")

    print("test_ui_logic: %d passed, %d failed" % (_PASS, _FAIL))
    for f in _FAILURES:
        print("   FAIL: " + f)
    return _FAIL == 0


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
