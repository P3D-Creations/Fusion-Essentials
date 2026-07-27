"""Modification cascade + batching + undo/verify (Fusion-coupled).

Implements the REVISED method cascade and the user-refined degradation ladder
from the master spec. Every geometric direction/sign decision either comes from
tolerance_math (via each target's pre-computed ``offset_mm`` and ``feature_side``)
or from the ONE mapping documented below (``normal_sign``); nothing here
re-derives coating direction.

=============================================================================
THE ONE SIGN MAPPING (radius/dimension frame  ->  OffsetFacesFeature frame)
=============================================================================
tolerance_math returns a per-surface offset in the RADIUS-INCREASE-POSITIVE
frame (positive => the controlled radius/dimension gets bigger). The
OffsetFacesFeature API instead wants a distance ALONG THE FACE NORMAL (positive
=> along the outward normal, which grows the solid). Converting between the two
needs only the definitional fact that a face's material side fixes its normal
orientation:

    inside  feature (hole/pocket): outward normal points TOWARD the axis / into
        the void, i.e. OPPOSITE the radius-increase direction  -> normal_sign = -1
    outside feature (boss/OD/wall): outward normal points radially outward /
        along the radius-increase direction                    -> normal_sign = +1

    offset_faces_distance = per_surface_offset * normal_sign

This is a coordinate mapping, NOT a re-derivation of coating direction (which
lives solely in tolerance_math via ``feature_side``). Sanity checks:
  * inside hole, coating: tolerance_math per_surface_offset = +g  -> distance -g
    (recess the wall by g; the coating fills it back)  => bore ends up correct.
  * outside boss, coating: per_surface_offset = -g            -> distance -g
    (recess the wall by g)                             => OD ends up correct.
  So for a uniform coating EVERY face gets distance -g, which is the physically
  obvious "recess every surface by the outward growth" result. Verification
  (measure_verify) independently re-checks the radius/plane result, so a sign
  mistake on an ambiguous planar face fails loudly instead of shipping bad parts.
=============================================================================
"""

import adsk.core
import adsk.fusion

from . import measure_verify as mv
from . import classify
from . import sotool_log as slog
from . import ui_logic


MM_TO_CM = 0.1

# Status appearance definitions: name -> (r, g, b) 0..255.
#
# "claimed" (v4) is NOT a run outcome: it tints the faces already held by a saved
# tolerance set WHILE the dialog is open, so the user can see what is left to
# select. It is deliberately blue -- nothing in the result palette is -- and it
# always goes through the preview manifest, never through a run record.
#
# "warn" (v7 item 2) IS a run outcome: the face was offset SUCCESSFULLY, but its
# target carried a tolerance-feasibility warning (the coating/band spread does
# not fit). Those warnings used to be text-only, and the user reasonably asked
# whether the yellow faces were them -- they are not (yellow = adjacent-dragged
# review). Magenta is used because nothing else in the palette is near it, so
# "adjusted but warned" cannot be mistaken for green, red or yellow at a glance.
STATUS_COLORS = {
    "green": (0, 176, 80),
    "warn": (200, 40, 200),
    "red": (220, 20, 20),
    "yellow": (235, 210, 0),
    "orange": (255, 140, 0),
    "claimed": (70, 130, 220),
}
_APPEARANCE_PREFIX = "FE_SO_"

# Group-key quantization for identical OffsetFacesFeature distances (cm).
_DIST_QUANT = 1.0e-7


def _meas_str(before_m, after_m):
    """Compact 'kind before -> after' string for the diagnostic log."""
    try:
        kind = (before_m or {}).get("kind", "?")
        if kind in ("cylinder", "cone"):
            return "%s r %.6f -> %.6f cm" % (
                kind, (before_m or {}).get("radius", float('nan')),
                (after_m or {}).get("radius", float('nan')))
        if kind == "plane":
            # v3: record which normal the displacement was measured against so a
            # future sign regression is visible in the log without a rerun.
            return ("plane rev=%s face_normal=%s area %.6f -> %.6f cm2"
                    % ((before_m or {}).get("param_reversed", "?"),
                       "yes" if (before_m or {}).get("face_normal") else "NO",
                       (before_m or {}).get("area", float('nan')),
                       (after_m or {}).get("area", float('nan'))))
        return "%s area %.6f -> %.6f cm2" % (
            kind, (before_m or {}).get("area", float('nan')),
            (after_m or {}).get("area", float('nan')))
    except Exception:
        return "<unmeasurable>"


# --------------------------------------------------------------------------- #
# Appearance helpers (colorHoles pattern, parametrized per status).
# --------------------------------------------------------------------------- #

def mk_status_color(design, status):
    """Return (create/reuse) the document appearance for a status name."""
    name = _APPEARANCE_PREFIX + status
    try:
        existing = design.appearances.itemByName(name)
    except Exception:
        slog.log_exc("mk_status_color lookup %s" % name)
        existing = None
    if existing:
        return existing
    try:
        r, g, b = STATUS_COLORS[status]
        libs = adsk.core.Application.get().materialLibraries
        fusion_mats = libs.itemByName("Fusion Appearance Library")
        base = fusion_mats.appearances.itemByName("Paint - Enamel Glossy (Yellow)")
        new_appearance = design.appearances.addByCopy(base, name)
        color_prop = adsk.core.ColorProperty.cast(
            new_appearance.appearanceProperties.itemByName("Color"))
        color_prop.value = adsk.core.Color.create(r, g, b, 0)
        slog.log("color: created appearance %s" % name)
        return new_appearance
    except Exception:
        slog.log_exc("mk_status_color create %s" % name)
        return None


# --------------------------------------------------------------------------- #
# v3: PREVIEW COLOUR MANIFEST.
#
# The user reversed the v2 "no colouring in preview" decision: failures must be
# visible BEFORE pressing OK. Appearances are NOT timeline features, so Fusion's
# automatic preview rollback does not remove them -- previewing would otherwise
# leave green/red faces behind on a model that was never modified. We therefore
# manage them by hand: every face is snapshotted (token + its prior FACE-LEVEL
# appearance name, or None when it had no override) before a preview colour is
# applied, and restored from that manifest.
#
# RESTORE ORDERING. Restoring is done at the START of the next event, never at
# the end of the current one: at the end of executePreview the preview geometry
# is still live and Fusion is about to roll it back, which can re-create faces
# and invalidate the tokens we would need. By the time the NEXT event fires the
# rollback has completed and the original bodies (and therefore the original
# face tokens) are back, so token re-resolution finds the real faces. Restore
# points: start of every executePreview (including a preview that is a no-op
# because "show preview" is off), start of the real execute (so the run's own
# colouring starts from a clean model), and command destroy (cancel).
# --------------------------------------------------------------------------- #

# [(entity_token, prior_face_appearance_name_or_None), ...]
_PREVIEW_APPEARANCES = []


# v6 fix 3: AppearanceSourceTypes lives in adsk.core, NOT adsk.fusion. v5 read
# ``adsk.fusion.AppearanceSourceTypes`` -- the ATTRIBUTE ACCESS itself raised
# (``getattr(x, 'y', None)`` cannot defend against a bad ``x``), so every
# snapshot hit "EXC _face_appearance_snapshot appearance: AttributeError: module
# 'adsk.fusion' has no attribute 'AppearanceSourceTypes'" and degraded: a face
# whose appearance was INHERITED was recorded as if it carried that appearance as
# its own override, and restoring it stamped the inherited appearance on as a
# real override. The enum is now resolved through a getattr chain (core, then
# fusion) exactly once, with a heuristic fallback, and the path taken is logged
# once per session so a future build change is visible immediately.
_APPEARANCE_SRC = {"resolved": False, "face_src": None, "path": ""}


def _face_appearance_source_enum():
    """The FaceAppearanceSource enum value, or None if this build lacks it."""
    if _APPEARANCE_SRC["resolved"]:
        return _APPEARANCE_SRC["face_src"]
    _APPEARANCE_SRC["resolved"] = True
    for mod_name, module in (("adsk.core", adsk.core), ("adsk.fusion", adsk.fusion)):
        try:
            enum = getattr(module, "AppearanceSourceTypes", None)
        except Exception:
            slog.log_exc("_face_appearance_source_enum %s" % mod_name)
            continue
        if enum is None:
            continue
        face_src = getattr(enum, "FaceAppearanceSource", None)
        if face_src is None:
            continue
        _APPEARANCE_SRC["face_src"] = face_src
        _APPEARANCE_SRC["path"] = "%s.AppearanceSourceTypes" % mod_name
        slog.log("appearance: source-type enum resolved via %s"
                 % _APPEARANCE_SRC["path"])
        return face_src
    _APPEARANCE_SRC["path"] = "heuristic (face.appearance is not None)"
    slog.log("appearance: AppearanceSourceTypes not found in adsk.core or "
             "adsk.fusion -- falling back to the %s path"
             % _APPEARANCE_SRC["path"])
    return None


def _face_appearance_snapshot(face):
    """(token, prior_appearance_name_or_None) for a face about to be recoloured.

    ``None`` for the name means the face had NO face-level override and inherits
    from its body/component -- restoring it means setting appearance = None, NOT
    re-applying the inherited appearance as a new override.
    """
    token = None
    try:
        token = face.entityToken
    except Exception:
        slog.log_exc("_face_appearance_snapshot entityToken")
    name = None
    try:
        src = getattr(face, "appearanceSourceType", None)
        face_src = _face_appearance_source_enum()
        if src is not None and face_src is not None and src != face_src:
            return (token, None)          # inherited -> restore by clearing
        # No enum on this build: face.appearance is the only signal available.
        # It over-reports an inherited appearance as an override, which is the
        # degraded-but-safe behaviour (restore re-applies what was displayed).
        ap = face.appearance
        name = ap.name if ap is not None else None
    except Exception:
        slog.log_exc("_face_appearance_snapshot appearance")
        name = None
    return (token, name)


def preview_capture(face):
    """Record a face's current appearance in the module preview manifest."""
    try:
        token, name = _face_appearance_snapshot(face)
        if token:
            _PREVIEW_APPEARANCES.append((token, name))
    except Exception:
        slog.log_exc("preview_capture")


def preview_manifest_size():
    """How many faces the preview manifest is currently holding."""
    return len(_PREVIEW_APPEARANCES)


def restore_preview_appearances(design):
    """Restore every face recorded by preview_capture; clears the manifest.

    Returns (restored, failed). Safe (and cheap) to call when the manifest is
    empty, which is the common case -- it is invoked at the start of every
    preview/execute/destroy so the model never keeps a preview's colours.
    """
    global _PREVIEW_APPEARANCES
    entries = _PREVIEW_APPEARANCES
    _PREVIEW_APPEARANCES = []
    if not entries:
        return (0, 0)
    restored = 0
    failed = 0
    for token, name in entries:
        face = None
        try:
            face = mv.reresolve_face(design, token, None)
        except Exception:
            slog.log_exc("restore_preview_appearances reresolve")
        if face is None:
            failed += 1
            continue
        try:
            prior = None
            if name:
                try:
                    prior = design.appearances.itemByName(name)
                except Exception:
                    slog.log_exc("restore_preview_appearances itemByName %s" % name)
                    prior = None
            face.appearance = prior
            restored += 1
        except Exception:
            slog.log_exc("restore_preview_appearances set appearance")
            failed += 1
    slog.log("preview: restored %d prior face appearance(s), %d failed"
             % (restored, failed))
    return (restored, failed)


def color_face(design, face, status, cache=None, record=None, preview=False):
    """Apply a status appearance to a face (guarded; never raises).

    ``record`` is an optional dict with lists 'colored_tokens' /
    'appearance_names'; when given, every face this tool recolours is recorded
    there so "Undo Last Run" can reset exactly those faces later.
    ``preview`` snapshots the face's PRIOR appearance into the module preview
    manifest first, so restore_preview_appearances can put it back.
    """
    try:
        if preview:
            preview_capture(face)
        appearance = None
        if cache is not None:
            appearance = cache.get(status)
        if appearance is None:
            appearance = mk_status_color(design, status)
            if cache is not None:
                cache[status] = appearance
        if appearance is not None:
            face.appearance = appearance
            if record is not None:
                try:
                    tok = face.entityToken
                    if tok and tok not in record.setdefault("colored_tokens", []):
                        record["colored_tokens"].append(tok)
                except Exception:
                    slog.log_exc("color_face record token")
                names = record.setdefault("appearance_names", [])
                nm = _APPEARANCE_PREFIX + status
                if nm not in names:
                    names.append(nm)
    except Exception:
        slog.log_exc("color_face status=%s" % status)


# --------------------------------------------------------------------------- #
# Capability check for the (late-2025) OffsetFacesFeature API.
# --------------------------------------------------------------------------- #

def offset_faces_available(component):
    """True if this Fusion build exposes offsetFacesFeatures.createInput."""
    try:
        feats = component.features
        if not hasattr(feats, "offsetFacesFeatures"):
            return False
        off = feats.offsetFacesFeatures
        return hasattr(off, "createInput")
    except Exception:
        slog.log_exc("offset_faces_available probe")
        return False


# --------------------------------------------------------------------------- #
# Target preparation.
# --------------------------------------------------------------------------- #

def prepare_target(target):
    """Fill derived cm-frame values on a target dict (in place) and return it.

    Required input keys: face, offset_mm, feature_side, kind
        ('diametral' | 'linear_single_face'), and optionally feature,
        feature_kind, token.
    Adds: offset_cm, normal_sign, distance_cm (OffsetFaces distance),
        expected_radial_cm, expected_normal_cm.
    """
    offset_mm = float(target.get("offset_mm", 0.0))
    offset_cm = offset_mm * MM_TO_CM
    side = target.get("feature_side", "outside")
    normal_sign = -1.0 if side == "inside" else 1.0
    distance_cm = offset_cm * normal_sign
    target["offset_cm"] = offset_cm
    target["normal_sign"] = normal_sign
    target["distance_cm"] = distance_cm
    # Verification expectations:
    #  * cylinders/cones checked in radius frame (radius-increase-positive).
    #  * planes checked in normal-displacement frame (the actual distance).
    target["expected_radial_cm"] = offset_cm
    target["expected_normal_cm"] = distance_cm
    if "token" not in target or target["token"] is None:
        try:
            target["token"] = target["face"].entityToken
        except Exception:
            slog.log_exc("prepare_target entityToken")
            target["token"] = None
    return target


def _dist_key(target):
    return round(target["distance_cm"] / _DIST_QUANT) * _DIST_QUANT


# --------------------------------------------------------------------------- #
# Undo helpers.
# --------------------------------------------------------------------------- #

def _delete_feature(feature):
    """Best-effort deleteMe() of a created feature (undo). Never raises."""
    if feature is None:
        return
    try:
        feature.deleteMe()
        slog.log("undo: deleted feature")
    except Exception:
        slog.log_exc("_delete_feature")


def _roll_to_before(feature):
    """Roll the timeline to just before ``feature`` (for non-tip edits)."""
    try:
        feature.timelineObject.rollTo(True)
        return True
    except Exception:
        slog.log_exc("_roll_to_before")
        return False


def _roll_to_end(design):
    try:
        design.timeline.moveToEnd()
    except Exception:
        slog.log_exc("_roll_to_end")


# --------------------------------------------------------------------------- #
# Direct feature edit (method 1). Always verified; rolled back on any mismatch.
# --------------------------------------------------------------------------- #

def _hole_param(feature):
    try:
        return feature.holeDiameter
    except Exception:
        return None


def _extrude_distance_param(feature):
    try:
        ext_def = adsk.fusion.DistanceExtentDefinition.cast(feature.extentOne)
        if ext_def:
            return ext_def.distance
    except Exception:
        pass
    return None


def _fillet_radius_param(feature):
    try:
        sets = feature.edgeSets
        if sets and sets.count >= 1:
            es = sets.item(0)
            for attr in ("radius",):
                p = getattr(es, attr, None)
                if p is not None:
                    return p
    except Exception:
        pass
    return None


def _chamfer_distance_param(feature):
    for attr in ("distance", "distanceOne"):
        try:
            p = getattr(feature, attr, None)
            if p is not None:
                return p
        except Exception:
            continue
    return None


def _editable_param(feature, target):
    """Return (param, new_value_cm) for a supported feature, or (None, None).

    new_value = current + delta, computed from the CURRENT parameter value --
    never the delta as an absolute. The delta is frame-correct per feature type:

      * HoleFeature   : the DIAMETER changes by 2 x the radial per-surface offset
                        => delta = 2 * offset_cm.
      * ExtrudeFeature: the extent distance moves along the face NORMAL, so it
                        must use the sign-corrected normal-frame value
                        (distance_cm), NOT the radius-frame offset_cm (A7).

    FilletFeature / ChamferFeature direct edits are DROPPED (A7): the extrude/
    fillet frame mismatch and the chamfer 45-degree sqrt(2) leg factor made these
    edits wrong-by-construction (guarded by verify, but they wasted a cascade and
    RED'd faces unnecessarily). These now go straight to OffsetFacesFeature.
    """
    try:
        ftype = feature.objectType
    except Exception:
        return (None, None)

    offset_cm = float(target.get("offset_cm", 0.0))
    distance_cm = float(target.get("distance_cm", offset_cm))

    param = None
    delta = 0.0
    if ftype == "adsk::fusion::HoleFeature":
        param = _hole_param(feature)
        delta = 2.0 * offset_cm          # diameter changes by 2 x radial offset
    elif ftype == "adsk::fusion::ExtrudeFeature":
        param = _extrude_distance_param(feature)
        delta = distance_cm              # normal-frame distance (A7)
    if param is None:
        return (None, None)
    try:
        current = float(param.value)
    except Exception:
        return (None, None)
    return (param, current + delta)


def _param_kind_for(feature):
    """ui_logic PARAM_* kind for a feature, or "" when it is not direct-editable."""
    try:
        ftype = feature.objectType
    except Exception:
        return ""
    if ftype == "adsk::fusion::HoleFeature":
        return ui_logic.PARAM_HOLE_DIAMETER
    if ftype == "adsk::fusion::ExtrudeFeature":
        return ui_logic.PARAM_EXTRUDE_DISTANCE
    return ""


def _param_by_kind(feature, kind):
    """The ModelParameter a PARAM_* kind names on ``feature``, or None."""
    if kind == ui_logic.PARAM_HOLE_DIAMETER:
        return _hole_param(feature)
    if kind == ui_logic.PARAM_EXTRUDE_DISTANCE:
        return _extrude_distance_param(feature)
    return None


def _record_param_edit(run_info, feature, old_val, old_expr):
    """v5 fix 3: remember a direct edit so undo_last can put the value back.

    Direct edits mutate PRE-EXISTING features, which _group_timeline
    deliberately keeps OUT of the run's timeline group -- so deleting that group
    reverses nothing here. Without this record an undo left every directly
    edited hole/extrude at its offset value (round-4: "Undo is not fully
    restoring dimensions").
    """
    if run_info is None:
        return
    token = ""
    try:
        token = feature.entityToken or ""
    except Exception:
        slog.log_exc("_record_param_edit entityToken")
    rec = ui_logic.make_param_edit(
        token, _param_kind_for(feature), old_val, old_expr,
        getattr(feature, 'objectType', ''))
    if rec is None:
        slog.log("direct_edit: NOT undoable (no token/kind for %s) -- the undo "
                 "will not restore this parameter"
                 % getattr(feature, 'objectType', '?'))
        return
    run_info.setdefault("param_edits", []).append(rec)
    slog.log("direct_edit: recorded undo of %s %s old=%.6f cm expr=%r"
             % (rec["feature_type"], rec["param_kind"], rec["old_value_cm"],
                rec["old_expression"]))


def restore_param_edits(design, edits):
    """Write each recorded direct edit's OLD value back. Returns (ok, failed).

    Runs AFTER the timeline group is deleted (the offset features that sit on
    top of these parameters must be gone first) and BEFORE the backup copy is
    removed, so the backup is still there if a restore fails.
    """
    records = ui_logic.sanitize_param_edits(edits)
    if not records:
        return (0, 0)
    ok = 0
    failed = 0
    for rec in records:
        feature = None
        try:
            ents = design.findEntityByToken(rec["feature_token"])
            if ents:
                feature = ents[0]
        except Exception:
            slog.log_exc("restore_param_edits findEntityByToken")
        if feature is None:
            failed += 1
            slog.log("undo param: feature %s (%s) NOT found -- value left as is"
                     % (rec["feature_token"][:16], rec["feature_type"]))
            continue
        param = _param_by_kind(feature, rec["param_kind"])
        if param is None:
            failed += 1
            slog.log("undo param: %s has no %s parameter any more"
                     % (rec["feature_type"], rec["param_kind"]))
            continue
        rolled = False
        try:
            rolled = _roll_to_before(feature)
            if rec["old_expression"]:
                param.expression = rec["old_expression"]
            else:
                param.value = rec["old_value_cm"]
            if rolled:
                _roll_to_end(design)
            ok += 1
            slog.log("undo param: %s %s restored to %.6f cm (expr=%r)"
                     % (rec["feature_type"], rec["param_kind"],
                        rec["old_value_cm"], rec["old_expression"]))
        except Exception:
            slog.log_exc("restore_param_edits set %s" % rec["param_kind"])
            if rolled:
                _roll_to_end(design)
            failed += 1
    slog.log("undo param: %d restored, %d failed (of %d recorded)"
             % (ok, failed, len(records)))
    return (ok, failed)


def try_direct_edit(design, target, run_info=None):
    """Attempt a direct feature-parameter edit for one target. Verified.

    Returns True and sets target['outcome'] green on success; on any failure
    restores the original value and returns False (so the caller cascades).
    ``run_info`` collects the OLD parameter value of every SUCCESSFUL edit so
    "Undo last run" can put it back (v5 fix 3).
    """
    feature = target.get("feature")
    if feature is None:
        return False
    token = target.get("token")
    # B1: re-resolve the measurement face from its token before measuring -- a
    # prior direct edit / offset may have invalidated the stored proxy.
    face = target["face"]
    if token:
        rf = mv.reresolve_face(design, token, target.get("_before_centroid"))
        if rf is not None:
            face = rf
            target["face"] = rf
    before_m = mv.measure_face(face)
    centroid = None
    try:
        c = face.centroid
        centroid = (c.x, c.y, c.z)
    except Exception:
        pass

    param, new_val = _editable_param(feature, target)
    if param is None:
        slog.log("direct_edit: no editable param for %s (feature_kind=%s)"
                 % (getattr(feature, 'objectType', '?'),
                    target.get("feature_kind", "?")))
        return False
    try:
        old_val = float(param.value)
    except Exception:
        slog.log_exc("try_direct_edit read param value")
        return False
    # v5 fix 3: capture the ORIGINAL expression too -- restoring "hole_d + 0.2"
    # keeps the user's parametric intent, where a raw number would silently
    # break the link.
    try:
        old_expr = param.expression or ""
    except Exception:
        old_expr = ""

    slog.log("direct_edit: %s param %.6f -> %.6f cm (offset_cm=%.6f, "
             "distance_cm=%.6f)"
             % (getattr(feature, 'objectType', '?'), old_val, new_val,
                target.get("offset_cm", 0.0), target.get("distance_cm", 0.0)))

    rolled = False
    try:
        # Roll to just before the feature if it is not the tip (safe for tip too
        # -- rollTo(True) simply positions the marker before it).
        rolled = _roll_to_before(feature)
        param.value = new_val
        if rolled:
            _roll_to_end(design)
    except Exception:
        slog.log_exc("try_direct_edit set param")
        try:
            param.value = old_val
        except Exception:
            slog.log_exc("try_direct_edit restore param after set failure")
        if rolled:
            _roll_to_end(design)
        return False

    # Verify against the re-resolved face.
    after_face = mv.reresolve_face(design, token, centroid) if token else None
    if after_face is None:
        after_face = face
    after_m = mv.measure_face(after_face)
    vres = mv.verify_face(before_m, after_m,
                          target["expected_radial_cm"],
                          target["expected_normal_cm"])
    slog.log("direct_edit verify: ok=%s measured=%s expected_radial_cm=%.6f "
             "expected_normal_cm=%.6f reason=%s"
             % (vres.get("ok"), _meas_str(before_m, after_m),
                target["expected_radial_cm"], target["expected_normal_cm"],
                vres.get("reason", "")))
    if vres["ok"]:
        target["outcome"] = {
            "status": "green", "method": "direct_edit",
            "measured_before": before_m, "measured_after": after_m,
            "expected": target["offset_cm"], "reason": "",
            "verify": vres, "feature": feature,
        }
        target["result_face"] = after_face
        _record_param_edit(run_info, feature, old_val, old_expr)
        return True

    # Undo: restore the original parameter value.
    slog.log("direct_edit: verify FAILED, restoring param to %.6f cm" % old_val)
    try:
        rolled2 = _roll_to_before(feature)
        param.value = old_val
        if rolled2:
            _roll_to_end(design)
    except Exception:
        slog.log_exc("try_direct_edit undo")
    return False


# --------------------------------------------------------------------------- #
# OffsetFacesFeature (method 2) -- batched, with the degradation ladder.
# --------------------------------------------------------------------------- #

def _native_face(face):
    """Map an occurrence-proxy BRepFace to its native-component face (B5).

    Feeding an occurrence proxy into a native component's offsetFacesFeatures is
    version-risky; the native object is the stable input. Defensive: returns the
    face unchanged if there is no nativeObject (already native, or attr absent).
    """
    try:
        nf = getattr(face, "nativeObject", None)
        if nf is not None:
            return nf
    except Exception:
        slog.log_exc("_native_face")
    return face


def _apply_offset_faces(component, faces, distance_cm):
    """Create one OffsetFacesFeature over ``faces`` with ``distance_cm``.

    Returns the created feature or raises. Faces may span bodies/components per
    the API docs. Occurrence proxies are mapped to their native faces (B5).
    """
    # Live-confirmed signature (Fusion 2704): createInput takes a plain python
    # LIST of BRepFace (std::vector<Ptr<BRepFace>>), NOT an ObjectCollection --
    # passing a collection raises TypeError and had every offset cascading RED.
    native_faces = [_native_face(f) for f in faces]
    slog.log("offset_faces: attempting %d face(s) at distance %.6f cm (%.4f mm)"
             % (len(native_faces), distance_cm, distance_cm * 10.0))
    dist = adsk.core.ValueInput.createByReal(distance_cm)
    off = component.features.offsetFacesFeatures
    inp = off.createInput(native_faces, dist)
    feat = off.add(inp)
    slog.log("offset_faces: add() returned %s" % ("a feature" if feat else "None"))
    return feat


def _reresolve_body(design, token):
    """Re-resolve a BRepBody by entityToken after the timeline changed."""
    try:
        ents = design.findEntityByToken(token)
        if ents:
            return ents[0]
    except Exception:
        slog.log_exc("_reresolve_body")
    return None


def _verify_offset_group(design, targets, body_before):
    """Verify a just-applied OffsetFacesFeature group.

    Returns (all_ok, per_target_results) where per_target_results is a list of
    dicts aligned to ``targets`` with keys ok/vres/before/after/result_face.
    A face that cannot be re-resolved counts as NOT ok (conservative).
    """
    # Body-level sanity first. Bodies are re-resolved by token (the pre-apply
    # BRepBody/BRepFace python references may be stale after add()).
    body_ok = True
    body_reasons = []
    for tok in body_before.keys():
        body = _reresolve_body(design, tok)
        if body is None:
            # Cannot re-measure the body -> stay conservative.
            body_ok = False
            body_reasons.append("body %s unresolved after apply" % tok[:8])
            continue
        after = mv.body_snapshot(body)
        # Expected volume delta on this body = Sum(before_area * distance).
        exp_vol = 0.0
        for t in targets:
            if t.get("_body_token") == tok:
                exp_vol += t.get("_before_area", 0.0) * t["distance_cm"]
        bres = mv.verify_body(body_before.get(tok, {}), after, exp_vol)
        slog.log("verify body %s: ok=%s expected_dvol=%.6f cm3 reason=%s"
                 % (tok[:8], bres.get("ok"), exp_vol, bres.get("reason", "")))
        if not bres["ok"]:
            body_ok = False
            body_reasons.append(bres["reason"])

    results = []
    all_ok = True
    for t in targets:
        token = t.get("token")
        before_m = t.get("_before_measure", {})
        centroid = t.get("_before_centroid")
        after_face = mv.reresolve_face(design, token, centroid) if token else None
        if after_face is None:
            slog.log("verify face: UNRESOLVED after offset (token=%s)"
                     % ((token or "?")[:8]))
            results.append({"ok": False, "vres": {"reason": "face unresolved",
                            "catastrophic": False}, "before": before_m,
                            "after": {}, "result_face": None})
            all_ok = False
            continue
        after_m = mv.measure_face(after_face)
        vres = mv.verify_face(before_m, after_m,
                              t["expected_radial_cm"], t["expected_normal_cm"])
        slog.log("verify face %s: %s ok=%s inconclusive=%s expected_radial_cm="
                 "%.6f expected_normal_cm=%.6f reason=%s"
                 % (t.get("feature_kind", "?"), _meas_str(before_m, after_m),
                    vres.get("ok"), vres.get("inconclusive", False),
                    t["expected_radial_cm"], t["expected_normal_cm"],
                    vres.get("reason", "")))
        # C2/B8/B3: cone / torus / spline have no reliable analytic delta; those
        # come back INCONCLUSIVE and are gated on body-volume sanity instead of
        # forced RED. cylinders/planes keep their per-face analytic check.
        analytic_ok = vres["ok"] or vres.get("inconclusive", False)
        ok = analytic_ok and body_ok
        if not ok:
            all_ok = False
            if not vres.get("reason") and not body_ok:
                vres = dict(vres)
                vres["reason"] = "body sanity failed: " + "; ".join(body_reasons)
        results.append({"ok": ok, "vres": vres, "before": before_m,
                        "after": after_m, "result_face": after_face})
    return all_ok, results


def _snapshot_before(targets):
    """Record per-target before-measure/area/centroid and return body snapshots."""
    body_before = {}
    for t in targets:
        face = t["face"]
        m = mv.measure_face(face)
        t["_before_measure"] = m
        t["_before_area"] = m.get("area", 0.0)
        try:
            c = face.centroid
            t["_before_centroid"] = (c.x, c.y, c.z)
        except Exception:
            slog.log_exc("_snapshot_before centroid")
            t["_before_centroid"] = None
        try:
            body = face.body
            btok = body.entityToken
            t["_body_token"] = btok
            if btok not in body_before:
                body_before[btok] = mv.body_snapshot(body)
        except Exception:
            slog.log_exc("_snapshot_before body")
            t["_body_token"] = None
    return body_before


def _split_targets(targets):
    """Split a failing batch into subsets: by feature_kind first, else bisect.

    Returns a list of subsets, each smaller than the input (so recursion
    terminates). Splitting along feature-kind/geometry boundaries first matches
    the spec; if that does not partition (single kind), fall back to a bisection.
    """
    if len(targets) <= 1:
        return [targets]
    by_kind = {}
    for t in targets:
        key = (t.get("feature_kind", "other"), t.get("kind", ""))
        by_kind.setdefault(key, []).append(t)
    if len(by_kind) > 1:
        return list(by_kind.values())
    mid = len(targets) // 2
    return [targets[:mid], targets[mid:]]


def _reresolve_targets(design, targets):
    """B1: re-resolve every target's face from its stored token before use.

    Direct edits (and each prior off.add) run a full recompute that invalidates
    held BRepFace proxies, so the OffsetFacesFeature INPUTS must be re-resolved
    just like the verification faces are. Returns (live, dead): ``dead`` targets
    could not be re-resolved and must be RED'd (never fed a stale proxy).
    """
    live, dead = [], []
    for t in targets:
        tok = t.get("token")
        if not tok:
            # No token to re-resolve by: keep the existing proxy (best effort).
            live.append(t)
            continue
        face = mv.reresolve_face(design, tok, t.get("_before_centroid"))
        if face is None:
            dead.append(t)
        else:
            t["face"] = face
            live.append(t)
    return live, dead


def _resnapshot_bodies(design, body_before):
    """Re-resolve each pre-apply body by token and re-snapshot it (for C1)."""
    out = {}
    for tok in (body_before or {}).keys():
        body = _reresolve_body(design, tok)
        if body is not None:
            out[tok] = mv.body_snapshot(body)
    return out


def process_offset_group(design, component, targets, created_features,
                         progress=None, depth=0, run_info=None):
    """Run the degradation ladder for one same-distance group of targets.

    Ladder: FULL batch -> (on failure/bad verify) undo + CONFIRM the undo -> on
    confirmed restore, split into subsets and recurse -> individual faces ->
    per-face fallback to direct edit -> RED. A failure NEVER halts: every branch
    continues so all remaining targets are processed. Successful features are
    appended to ``created_features``.
    """
    if not targets:
        return

    slog.log("ladder[d%d]: group of %d target(s)" % (depth, len(targets)))

    # B1: re-resolve inputs from tokens; RED anything that cannot be resolved.
    targets, dead = _reresolve_targets(design, targets)
    for t in dead:
        slog.log("ladder[d%d]: RED - face token unresolvable before offset" % depth)
        _mark_red(t, "face could not be re-resolved from token before offset")
        _emit(progress, 1)
    if not targets:
        return

    distance_cm = targets[0]["distance_cm"]
    body_before = _snapshot_before(targets)

    feature = None
    try:
        feature = _apply_offset_faces(component, [t["face"] for t in targets],
                                      distance_cm)
    except Exception:
        slog.log_exc("process_offset_group add failed (depth %d, n=%d)"
                     % (depth, len(targets)))
        feature = None

    if feature is not None:
        all_ok, results = _verify_offset_group(design, targets, body_before)
        slog.log("ladder[d%d]: batch verify all_ok=%s" % (depth, all_ok))
        if all_ok:
            created_features.append(feature)
            for t, r in zip(targets, results):
                t["outcome"] = {
                    "status": "green", "method": "offset_faces",
                    "measured_before": r["before"], "measured_after": r["after"],
                    "expected": t["offset_cm"], "reason": "",
                    "verify": r["vres"], "feature": feature,
                }
                t["result_face"] = r["result_face"]
            _emit(progress, len(targets))
            return
        # Bad result -> UNDO the whole batch.
        slog.log("ladder[d%d]: batch bad -> undoing the OffsetFacesFeature" % depth)
        _delete_feature(feature)
        _roll_to_end(design)
        # C1: CONFIRM the undo actually restored the pre-apply geometry. If the
        # deleteMe() silently failed (feature still applied) or otherwise did not
        # restore volume/face-count/bbox, we must NOT re-apply or recurse -- that
        # would re-snapshot the ALREADY-offset geometry as "before" and double
        # the offset while shipping GREEN. Mark the WHOLE group RED instead.
        after_bodies = _resnapshot_bodies(design, body_before)
        confirmed, reason = mv.restore_confirmed(body_before, after_bodies)
        slog.log("ladder[d%d]: undo confirmed=%s (%s)"
                 % (depth, confirmed, reason))
        if not confirmed:
            for t in targets:
                _mark_red(t, "undo NOT confirmed after failed offset; not "
                          "re-applied to avoid double offset (%s)" % reason)
                _emit(progress, 1)
            return

    # Terminal single face: try the per-face fallback method (direct edit), else RED.
    if len(targets) == 1:
        t = targets[0]
        if try_direct_edit(design, t, run_info=run_info):
            # direct edit sets its own outcome/feature
            feat = t["outcome"].get("feature")
            if feat is not None:
                created_features.append(feat)
            _emit(progress, 1)
            return
        slog.log("ladder[d%d]: RED - all methods failed for this face" % depth)
        _mark_red(t, "all methods failed (offset + direct edit)")
        _emit(progress, 1)
        return

    # Split into subsets and recurse. Never halts on a failed subset.
    subsets = _split_targets(targets)
    slog.log("ladder[d%d]: splitting %d target(s) into %d subset(s) %s"
             % (depth, len(targets), len(subsets), [len(s) for s in subsets]))
    for subset in subsets:
        process_offset_group(design, component, subset, created_features,
                             progress=progress, depth=depth + 1,
                             run_info=run_info)


def _mark_red(target, reason):
    slog.log("RED %s: %s" % (target.get("feature_kind", "face"), reason))
    target["outcome"] = {
        "status": "red", "method": "none",
        "measured_before": target.get("_before_measure", {}),
        "measured_after": {}, "expected": target.get("offset_cm", 0.0),
        "reason": reason, "verify": None, "feature": None,
    }


def _emit(progress, n):
    if progress is None:
        return
    try:
        progress(n)
    except Exception:
        slog.log_exc("_emit progress")
    try:
        adsk.doEvents()
    except Exception:
        slog.log_exc("_emit doEvents")


# --------------------------------------------------------------------------- #
# Top-level orchestration.
# --------------------------------------------------------------------------- #

def _timeline_count(design):
    try:
        return int(design.timeline.count)
    except Exception:
        slog.log_exc("_timeline_count")
        return 0


def apply_targets(design, component, targets, progress=None,
                  prefer_direct_edit=True, cancelled=None,
                  group_name=None, run_info=None):
    """Apply a list of prepared/unprepared targets. Returns the targets list
    with each target's ``outcome`` set.

    Order (per REVISED cascade, impl spec B):
      1. Direct feature edit for targets whose classify link is an editable
         creating feature (deduped per feature; verified; rolled back on fail).
      2. OffsetFacesFeature batches for the remainder, grouped by identical
         signed normal distance, each run through the degradation ladder.
      3. Anything the ladder cannot verify is marked RED (manual fallback -- the
         tool never auto-creates sketches).

    A failure anywhere continues; the run only ends when every target is GREEN
    or RED. ``cancelled`` is an optional zero-arg predicate (progress dialog's
    wasCancelled): when it returns True the remaining groups are abandoned
    cleanly (already-processed targets keep their outcomes for coloring/summary).
    ``created_features`` are grouped into one timeline group at the end -- only
    genuinely NEW features (index >= the pre-run timeline count) are grouped.
    ``group_name`` names that timeline group (v2: "Surface Offset <timestamp>")
    so "Undo Last Run" can find it again; the name actually applied is written
    back into ``run_info['group_name']`` (empty when no group was created).
    """
    for t in targets:
        prepare_target(t)

    timeline_start = _timeline_count(design)
    created_features = []
    remaining = list(targets)
    slog.log("apply_targets: %d target(s), prefer_direct_edit=%s, "
             "timeline_start=%d, group_name=%s"
             % (len(targets), prefer_direct_edit, timeline_start, group_name))

    def _is_cancelled():
        try:
            return bool(cancelled and cancelled())
        except Exception:
            slog.log_exc("apply_targets cancelled predicate")
            return False

    # ---- Step 1: direct edits (deduped per creating feature) ---------------- #
    if prefer_direct_edit:
        remaining = _run_direct_edits(design, remaining, created_features,
                                      progress, cancelled=_is_cancelled,
                                      run_info=run_info)

    # ---- Step 2: OffsetFacesFeature batches --------------------------------- #
    if remaining and not _is_cancelled():
        if not offset_faces_available(component):
            msg = ("OffsetFacesFeature API unavailable on this Fusion build "
                   "(needs the late-2025 offsetFacesFeatures.createInput); "
                   "faces without a direct-edit path were left for manual review.")
            slog.log("apply_targets: " + msg)
            for t in remaining:
                if "outcome" not in t:
                    _mark_red(t, msg)
                    _emit(progress, 1)
        else:
            groups = {}
            for t in remaining:
                groups.setdefault(_dist_key(t), []).append(t)
            slog.log("apply_targets: %d distance group(s): %s"
                     % (len(groups),
                        ["%.6f cm x%d" % (k, len(v)) for k, v in groups.items()]))
            for _key, group in groups.items():
                if _is_cancelled():
                    slog.log("apply_targets: CANCELLED, abandoning remaining groups")
                    break
                process_offset_group(design, component, group, created_features,
                                     progress=progress, run_info=run_info)

    # ---- Group created features into one timeline group for tidiness -------- #
    applied_name = _group_timeline(design, created_features, timeline_start,
                                   group_name=group_name)
    if run_info is not None:
        run_info["group_name"] = applied_name or ""
        run_info["created_feature_count"] = len(created_features)
        # v6 fix 6: record the features THEMSELVES, not just the group they may
        # or may not have formed. Fusion cannot group a single item, so a run
        # that batched every face into one OffsetFacesFeature left group_name=''
        # and its undo deleted nothing.
        run_info["created_feature_tokens"] = _feature_tokens(created_features)
        run_info.setdefault("param_edits", [])
        slog.log("apply_targets: %d direct-edit(s) recorded for undo"
                 % len(run_info["param_edits"]))
    return targets


def _run_direct_edits(design, targets, created_features, progress,
                      cancelled=None, run_info=None):
    """Attempt direct edits, deduped by creating feature. Returns leftovers.

    Faces sharing one editable feature are edited ONCE (avoid double-applying);
    every face of that feature is then verified individually. On failure the
    face falls through to the OffsetFacesFeature step.
    """
    leftovers = []
    by_feature = {}
    no_feature = []
    for t in targets:
        feat = t.get("feature")
        param, _new = (_editable_param(feat, t)
                       if feat is not None else (None, None))
        if feat is None or param is None:
            no_feature.append(t)
            continue
        try:
            key = feat.entityToken
        except Exception:
            slog.log_exc("_run_direct_edits feature entityToken")
            key = id(feat)
        by_feature.setdefault(key, []).append(t)

    for _key, group in by_feature.items():
        if cancelled and cancelled():
            leftovers.extend(group)
            continue
        # Consistency guard: only direct-edit a feature when every target on it
        # shares the same offset (a single param cannot satisfy conflicting
        # offsets). Otherwise defer the whole group to OffsetFacesFeature.
        offsets = set(round(t["offset_cm"], 9) for t in group)
        if len(offsets) != 1:
            leftovers.extend(group)
            continue
        primary = group[0]
        if try_direct_edit(design, primary, run_info=run_info):
            feat = primary["outcome"].get("feature")
            if feat is not None:
                created_features.append(feat)
            _emit(progress, 1)
            # Verify the remaining faces of the same feature individually.
            for t in group[1:]:
                _verify_extra_face_after_direct(design, t, primary)
                _emit(progress, 1)
        else:
            leftovers.extend(group)

    leftovers.extend(no_feature)
    return leftovers


def _verify_extra_face_after_direct(design, target, primary):
    """Verify a secondary face of a feature already directly edited via primary."""
    face = target["face"]
    token = target.get("token")
    before_m = target.get("_before_measure") or mv.measure_face(face)
    centroid = target.get("_before_centroid")
    after_face = mv.reresolve_face(design, token, centroid) if token else None
    if after_face is None:
        after_face = face
    after_m = mv.measure_face(after_face)
    vres = mv.verify_face(before_m, after_m,
                          target["expected_radial_cm"], target["expected_normal_cm"])
    if vres["ok"]:
        target["outcome"] = {
            "status": "green", "method": "direct_edit_shared",
            "measured_before": before_m, "measured_after": after_m,
            "expected": target["offset_cm"], "reason": "",
            "verify": vres, "feature": primary["outcome"].get("feature"),
        }
        target["result_face"] = after_face
    else:
        _mark_red(target, "shared-feature edit did not satisfy this face: "
                  + vres.get("reason", ""))


def _feature_tokens(features):
    """entityTokens of the features a run created (v6 fix 6; never raises)."""
    tokens = []
    for f in (features or []):
        try:
            tok = f.entityToken
        except Exception:
            slog.log_exc("_feature_tokens entityToken")
            continue
        if tok and tok not in tokens:
            tokens.append(tok)
    slog.log("timeline: recorded %d created-feature token(s) for undo"
             % len(tokens))
    return tokens


def _group_timeline(design, created_features, timeline_start=0, group_name=None):
    """Group ONLY the features this run genuinely created (B2/C7).

    A direct edit re-uses a PRE-EXISTING feature (e.g. an existing HoleFeature);
    those must never be pulled into the group, or a min->max span could swallow
    dozens of unrelated user features (or throw). We keep only features whose
    timeline index is at/after the pre-run timeline count -- i.e. created during
    this run -- and group that contiguous new tail.

    v2: the group is NAMED (``group_name``) so "Undo Last Run" can find it again.
    Returns the applied name, or "" when no group was created (fewer than two new
    features -- Fusion cannot group a single item).
    """
    if not created_features:
        slog.log("timeline: no new features to group")
        return ""
    try:
        indices = []
        for f in created_features:
            try:
                idx = f.timelineObject.index
            except Exception:
                slog.log_exc("_group_timeline timelineObject.index")
                continue
            if idx >= timeline_start:      # created THIS run only
                indices.append(idx)
        if len(indices) < 2:
            slog.log("timeline: %d new feature(s) -- too few to group"
                     % len(indices))
            return ""
        lo, hi = min(indices), max(indices)
        if hi <= lo:
            return ""
        group = design.timeline.timelineGroups.add(lo, hi)
        if group is None:
            slog.log("timeline: timelineGroups.add(%d,%d) returned None" % (lo, hi))
            return ""
        name = group_name or ""
        if name:
            try:
                group.name = name
            except Exception:
                slog.log_exc("_group_timeline set group name")
                name = ""
        slog.log("timeline: grouped indices %d..%d as %r" % (lo, hi, name))
        return name
    except Exception:
        slog.log_exc("_group_timeline")
        return ""


# --------------------------------------------------------------------------- #
# Undo Last Run helpers (v2).
# --------------------------------------------------------------------------- #

def delete_timeline_group_by_name(design, name):
    """Delete a named timeline group AND the features inside it.

    ``TimelineGroup.deleteMe(deleteGroupAndItems)`` deletes the group plus its
    items when passed True. Some builds have been reported to ignore the flag, so
    on failure we fall back to expanding the group and deleting each contained
    feature NEWEST-FIRST (deleting oldest-first invalidates later indices).
    Returns (ok, message).
    """
    if not name:
        return (False, "no group name recorded")
    try:
        groups = design.timeline.timelineGroups
    except Exception:
        slog.log_exc("delete_timeline_group_by_name groups")
        return (False, "timeline groups unavailable")

    group = None
    try:
        for i in range(groups.count):
            g = groups.item(i)
            try:
                if g.name == name:
                    group = g
                    break
            except Exception:
                slog.log_exc("delete_timeline_group_by_name read name")
    except Exception:
        slog.log_exc("delete_timeline_group_by_name scan")
    if group is None:
        return (False, "timeline group %r not found" % name)

    try:
        if group.deleteMe(True):
            slog.log("undo: deleted timeline group %r with its items" % name)
            return (True, "")
    except Exception:
        slog.log_exc("delete_timeline_group_by_name deleteMe(True)")

    # Fallback: expand and delete each item's entity newest-first.
    deleted = 0
    try:
        try:
            group.isCollapsed = False
        except Exception:
            slog.log_exc("delete_timeline_group_by_name expand")
        items = [group.item(i) for i in range(group.count)]
        for item in reversed(items):
            try:
                ent = item.entity
                if ent is not None:
                    ent.deleteMe()
                    deleted += 1
            except Exception:
                slog.log_exc("delete_timeline_group_by_name item deleteMe")
        try:
            group.deleteMe(False)
        except Exception:
            slog.log_exc("delete_timeline_group_by_name drop empty group")
    except Exception:
        slog.log_exc("delete_timeline_group_by_name fallback")
    if deleted:
        slog.log("undo: deleted %d feature(s) from group %r" % (deleted, name))
        return (True, "")
    return (False, "could not delete group %r" % name)


def delete_features_by_token(design, tokens):
    """Delete the run's created features by entityToken. Returns (deleted, failed).

    v6 fix 6 -- THE "UNDO RESTORES NOTHING" BUG. ``_group_timeline`` needs TWO
    new features to make a timeline group, so a run that batched every face into
    a single OffsetFacesFeature recorded group_name='' and
    ``delete_timeline_group_by_name`` had nothing to find: undo removed the
    backup copy and the face colours and left the geometry offset.

    Deletion is NEWEST-FIRST (highest timeline index): a later feature can depend
    on an earlier one, and deleting the earlier one first either fails or drags
    the later one with it. Features that no longer exist (already removed by the
    group path, or by a manual undo) are not failures -- they are the goal state.
    """
    tokens = ui_logic.clean_token_list(tokens)
    if not tokens:
        return (0, 0)
    found = []
    missing = 0
    for tok in tokens:
        ents = None
        try:
            ents = design.findEntityByToken(tok)
        except Exception:
            slog.log_exc("delete_features_by_token findEntityByToken")
        if not ents:
            missing += 1
            continue
        for ent in ents:
            idx = -1
            try:
                idx = ent.timelineObject.index
            except Exception:
                slog.log_exc("delete_features_by_token timeline index")
            found.append((idx, ent))
    deleted = 0
    failed = 0
    for idx, ent in sorted(found, key=lambda pair: -pair[0]):
        name = "?"
        try:
            name = ent.name
        except Exception:
            pass
        try:
            if ent.deleteMe():
                deleted += 1
                slog.log("undo: deleted feature %r (timeline index %d)"
                         % (name, idx))
            else:
                failed += 1
                slog.log("undo: feature %r (index %d) refused deleteMe()"
                         % (name, idx))
        except Exception:
            failed += 1
            slog.log_exc("delete_features_by_token deleteMe %r" % (name,))
    slog.log("undo: feature-token pass -- %d deleted, %d failed, %d already gone"
             % (deleted, failed, missing))
    return (deleted, failed)


def clear_face_colors(design, tokens):
    """Reset the tool's per-face appearance overrides. Returns (cleared, failed).

    Faces are re-resolved from the tokens captured at colouring time; setting
    ``face.appearance = None`` removes the override so the face inherits its
    body/component appearance again.
    """
    cleared = 0
    failed = 0
    for tok in (tokens or []):
        face = None
        try:
            face = mv.reresolve_face(design, tok, None)
        except Exception:
            slog.log_exc("clear_face_colors reresolve")
        if face is None:
            failed += 1
            continue
        try:
            face.appearance = None
            cleared += 1
        except Exception:
            slog.log_exc("clear_face_colors set appearance None")
            failed += 1
    slog.log("undo: cleared %d face colour(s), %d could not be reset"
             % (cleared, failed))
    return (cleared, failed)


def appearance_still_in_use(exc):
    """True when a deleteMe() failure is the EXPECTED 'material is in use' one.

    Fusion raises ``RuntimeError: 3 : the material is in use`` when an appearance
    is still assigned to something (a face this run could not reset, a face on
    the backup copy, ...). That is not a bug and must not be logged as a
    traceback -- the appearance is simply left in place and retried next undo.
    """
    try:
        return "in use" in str(exc).lower()
    except Exception:
        return False


def purge_status_appearances(design, names=None):
    """Delete the tool's FE_SO_* document appearances when no longer used.

    Returns ``(purged, remaining)`` where ``remaining`` is the list of names that
    could NOT be deleted because they are still referenced. The caller persists
    ``remaining`` and retries it on the next undo (v3): an appearance still in
    use is an ordinary, expected outcome, so it is logged as a plain note rather
    than an exception traceback.

    CALLER CONTRACT: only call this once every face colour has been reset. A
    purge attempted while faces still carry the appearance can only ever fail.
    """
    purged = 0
    remaining = []
    try:
        wanted = list(names or [])
        if not wanted:
            wanted = [_APPEARANCE_PREFIX + s for s in STATUS_COLORS]
        for nm in wanted:
            try:
                app_obj = design.appearances.itemByName(nm)
            except Exception:
                slog.log_exc("purge_status_appearances lookup %s" % nm)
                remaining.append(nm)
                continue
            if app_obj is None:
                continue          # already gone -- nothing to retry
            try:
                if app_obj.deleteMe():
                    purged += 1
                else:
                    remaining.append(nm)
            except Exception as exc:
                if appearance_still_in_use(exc):
                    slog.log("undo: appearance %s still in use, left in place "
                             "(will retry on the next undo)" % nm)
                else:
                    slog.log_exc("purge_status_appearances deleteMe %s" % nm)
                remaining.append(nm)
    except Exception:
        slog.log_exc("purge_status_appearances")
    slog.log("undo: purged %d tool appearance(s), %d still referenced"
             % (purged, len(remaining)))
    return (purged, remaining)


# --------------------------------------------------------------------------- #
# YELLOW (dragged-along) coloring after a run.
# --------------------------------------------------------------------------- #

def apply_result_colors(design, targets, permissive_tangency=False,
                        color_cache=None, record=None, preview=False):
    """Color faces by outcome and compute+color YELLOW adjacency.

    GREEN/RED come from each target's outcome; YELLOW = faces tangentially
    adjacent to a GREEN face that were not themselves targets. Returns a summary
    dict {green, warn, red, yellow}. ORANGE is applied separately by the caller
    for skipped dense/small faces.

    v7 item 2: a target that succeeded but carries ``tol_warning`` is painted
    MAGENTA ("warn") instead of green and counted separately. It is still a
    successful offset, so it still seeds the YELLOW adjacency pass -- only the
    colour and the count differ. RED and ORANGE outcomes are untouched: a face
    that failed is a failure whether or not it also warned.

    ``preview`` routes every colour through the preview manifest (v3) so the
    colours can be un-done -- appearances survive Fusion's preview rollback.
    """
    if color_cache is None:
        color_cache = {}
    summary = {"green": 0, "warn": 0, "red": 0, "yellow": 0}
    target_tokens = set()
    green_faces = []
    for t in targets:
        tok = t.get("token")
        if tok:
            target_tokens.add(tok)
    for t in targets:
        outcome = t.get("outcome")
        if not outcome:
            continue
        status = outcome["status"]
        # B7: a RED (or otherwise un-resulted) target only holds its ORIGINAL
        # proxy, which may be stale after the cascade's timeline edits -- a stale
        # proxy raises inside color_face and the face ends up UNCOLORED (no red
        # marker). Re-resolve by token so the status color actually lands.
        face = t.get("result_face")
        if face is None:
            tok = t.get("token")
            if tok:
                face = mv.reresolve_face(design, tok, t.get("_before_centroid"))
        if face is None:
            face = t.get("face")
        # v7 item 2: success + a tolerance-feasibility warning -> MAGENTA.
        color_status = ("warn" if (status == "green" and t.get("tol_warning"))
                        else status)
        color_face(design, face, color_status, color_cache, record=record,
                   preview=preview)
        summary[color_status] = summary.get(color_status, 0) + 1
        if status == "green":
            green_faces.append(face)

    # YELLOW adjacency from the GREEN faces.
    try:
        yellow = classify.yellow_faces_for(green_faces, target_tokens,
                                            permissive=permissive_tangency)
        for tok, face in yellow.items():
            color_face(design, face, "yellow", color_cache, record=record,
                       preview=preview)
            summary["yellow"] += 1
    except Exception:
        slog.log_exc("apply_result_colors yellow adjacency")
    slog.log("colors: green=%d magenta-warn=%d red=%d yellow=%d"
             % (summary.get("green", 0), summary.get("warn", 0),
                summary.get("red", 0), summary.get("yellow", 0)))
    return summary
