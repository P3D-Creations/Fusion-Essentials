"""Before/after measurement and verification (Fusion-coupled).

This module is the SAFETY NET for the radius-vs-offset gotcha called out in the
master spec: "a 130 mm hole never becomes 0.1 mm". Every modification is
re-measured and compared to the expected delta; a catastrophic mismatch MUST
fail so modify_engine undoes it and cascades.

UNITS
-----
Fusion's internal database unit is CENTIMETRES. Everything measured here is in
cm. tolerance_math works in mm; modify_engine converts expected offsets to cm
(mm/10) before calling verify_face, so all comparisons here are cm-vs-cm.

FRAMES
------
* Cylinders/cones: verified in the RADIUS frame. Expected radius delta ==
  per_surface_offset (radius-increase-positive, tolerance_math's convention).
  This is frame-independent -- a radius is a radius regardless of normal sign,
  which makes it the most trustworthy check and the one that catches the
  catastrophic gotcha.
* Planes: verified in the NORMAL-DISPLACEMENT frame. Expected displacement along
  the (outward) normal == the OffsetFacesFeature distance modify_engine passed
  (per_surface_offset * normal_sign). A wrong-direction plane result (the plane
  sign ambiguity documented in classify) therefore FAILS verification and is
  recovered by the cascade.

  v3 BUG FIX -- GEOMETRY NORMAL vs FACE NORMAL. ``Plane.cast(face.geometry).normal``
  is the underlying SURFACE geometry normal. When ``face.isParamReversed`` is True
  the BRep FACE's outward normal is the OPPOSITE of it. OffsetFacesFeature moves a
  face along the FACE normal, so measuring the displacement against the geometry
  normal inverted the sign on every reversed-param plane: a CORRECT offset then
  measured as "+x vs expected -x", a mismatch of exactly 2x the offset, which the
  ladder read as a failure, undid, and eventually RED'd (24 false REDs in live test
  round 2). The true face normal is now captured AT SNAPSHOT TIME via
  ``face.evaluator.getNormalAtPoint(face.pointOnFace)`` (the same technique
  classify.is_cylinder_inward uses) and stored as ``face_normal``; all
  sign-sensitive plane math uses it and NEVER geometry.normal.
  Cylinders/cones are radius-based and therefore sign-independent -- untouched.
"""

# adsk / the logger are guarded so the PURE helpers in this module (verify_body,
# verify_face, restore_confirmed, _bbox_max_corner_jump, _plane_normal_
# displacement) can be imported and unit-tested offline, per the spec's
# "import adsk lazily/guarded so tests can import package files" convention.
try:
    import adsk.core
    import adsk.fusion
    from adsk.core import Cylinder, Cone, Plane, Torus
except Exception:  # pragma: no cover - offline test path
    adsk = None
    Cylinder = Cone = Plane = Torus = None

try:
    from . import sotool_log as slog
except ImportError:  # pragma: no cover - offline flat-import fallback
    import sotool_log as slog


# Default "match" epsilon (cm). 1 micron. Offsets below this are noise.
DEFAULT_EPS_CM = 1.0e-4
# A mismatch larger than this (cm) is flagged CATASTROPHIC (gross radius/offset
# confusion, self-intersection collapse, etc.). 0.5 mm -- far below any real
# feature size, far above any legitimate coating/tolerance offset.
CATASTROPHIC_CM = 0.05
# Body volume-delta sanity factor: |measured - expected| must stay within
# VOLUME_FACTOR * |expected| + VOLUME_ABS_CM3 or the body is flagged 'artifact'.
VOLUME_FACTOR = 3.0
VOLUME_ABS_CM3 = 0.05
# Bounding-box gross-jump threshold (cm). A bbox corner moving more than this is
# an unexpected artifact (feature blew up / collapsed).
BBOX_JUMP_CM = 0.5


# --------------------------------------------------------------------------- #
# Per-face measurement.
# --------------------------------------------------------------------------- #

def face_normal_at_point(face):
    """The TRUE BRep face normal as an (x, y, z) tuple, or None.

    Uses ``face.evaluator.getNormalAtPoint(face.pointOnFace)`` -- the technique
    classify.is_cylinder_inward relies on. Unlike ``surface.normal`` this already
    accounts for ``face.isParamReversed``, so it is the ONLY normal that may be
    used for sign-sensitive math (see the FRAMES note at the top of this module).
    """
    try:
        _res, normal = face.evaluator.getNormalAtPoint(face.pointOnFace)
        if normal is None:
            return None
        return (normal.x, normal.y, normal.z)
    except Exception:
        slog.log_exc("measure_verify.face_normal_at_point")
        return None


def measure_face(face):
    """Return a measurement dict for a face (never raises).

    Keys always present: kind, area, ok. Kind-specific: radius, origin, axis
    (cylinder/cone), half_angle (cone), normal, plane_pt, face_normal (plane),
    major_radius/minor_radius (torus).

    ``normal`` is the raw geometry normal (informational only); ``face_normal``
    is the evaluator normal and is what the plane displacement check uses.
    """
    m = {"kind": "other", "area": 0.0, "ok": False}
    try:
        m["area"] = float(face.area)
    except Exception:
        pass
    try:
        geom = face.geometry
    except Exception:
        return m
    # Property access, NOT getData(): live testing (Fusion 2704 pre-production)
    # showed Plane has no getData attribute; origin/axis/radius/normal properties
    # exist on all analytic geometry classes and are the stable surface.
    try:
        c = Cylinder.cast(geom)
        if c:
            origin, axis = c.origin, c.axis
            m.update(kind="cylinder", radius=float(c.radius),
                     origin=(origin.x, origin.y, origin.z),
                     axis=(axis.x, axis.y, axis.z), ok=True)
            return m
        cone = Cone.cast(geom)
        if cone:
            origin, axis = cone.origin, cone.axis
            m.update(kind="cone", radius=float(cone.radius),
                     half_angle=float(cone.halfAngle),
                     origin=(origin.x, origin.y, origin.z),
                     axis=(axis.x, axis.y, axis.z), ok=True)
            return m
        p = Plane.cast(geom)
        if p:
            origin, normal = p.origin, p.normal
            m.update(kind="plane",
                     plane_pt=(origin.x, origin.y, origin.z),
                     normal=(normal.x, normal.y, normal.z), ok=True)
            # v3: the sign-safe normal. Captured HERE (snapshot time) so the
            # before-measurement carries it into verification.
            fn = face_normal_at_point(face)
            if fn is not None:
                m["face_normal"] = fn
            try:
                m["param_reversed"] = bool(face.isParamReversed)
            except Exception:
                pass    # informational only; face_normal is the load-bearing key
            return m
        t = Torus.cast(geom)
        if t:
            m.update(kind="torus", ok=True)
            try:
                m["major_radius"] = float(t.majorRadius)
                m["minor_radius"] = float(t.minorRadius)
            except Exception:
                pass  # coarse cross-check only, never the pass/fail gate
            return m
    except Exception:
        slog.log_exc("measure_verify.measure_face")
    return m


def face_snapshot(face):
    """Snapshot for a face keyed for later re-resolution.

    Captures the entityToken (for findEntityByToken re-resolution after the
    timeline changes) plus the geometry measurement and centroid (for
    disambiguating a token that split into several faces).
    """
    snap = {"token": None, "centroid": None}
    try:
        snap["token"] = face.entityToken
    except Exception:
        pass
    try:
        c = face.centroid
        snap["centroid"] = (c.x, c.y, c.z)
    except Exception:
        pass
    snap["measure"] = measure_face(face)
    return snap


# --------------------------------------------------------------------------- #
# Body-level snapshot + sanity.
# --------------------------------------------------------------------------- #

def body_snapshot(body):
    """Snapshot a body: volume (cm^3), face count, bounding box corners (cm)."""
    snap = {"volume": None, "face_count": None, "bbox": None}
    try:
        snap["volume"] = float(body.volume)
    except Exception:
        pass
    try:
        snap["face_count"] = int(body.faces.count)
    except Exception:
        pass
    try:
        bb = body.boundingBox
        snap["bbox"] = ((bb.minPoint.x, bb.minPoint.y, bb.minPoint.z),
                        (bb.maxPoint.x, bb.maxPoint.y, bb.maxPoint.z))
    except Exception:
        pass
    return snap


def _bbox_max_corner_jump(before_bbox, after_bbox):
    if not before_bbox or not after_bbox:
        return 0.0
    jump = 0.0
    for bcorner, acorner in zip(before_bbox, after_bbox):
        for b, a in zip(bcorner, acorner):
            jump = max(jump, abs(a - b))
    return jump


def verify_body(before, after, expected_volume_delta_cm3):
    """Body-level sanity check. Returns {ok, artifact, reason, ...}.

    Flags an 'artifact' when the face count changed, the bounding box jumped
    grossly, or the volume delta is wildly off the expected Sum(area*offset).
    A changed face count or gross bbox jump is treated as a hard artifact
    regardless of the volume figure.
    """
    res = {"ok": True, "artifact": False, "reason": "",
           "volume_delta": None, "bbox_jump": None,
           "face_count_delta": None}
    try:
        if before.get("face_count") is not None and after.get("face_count") is not None:
            res["face_count_delta"] = after["face_count"] - before["face_count"]
        if before.get("volume") is not None and after.get("volume") is not None:
            res["volume_delta"] = after["volume"] - before["volume"]
        res["bbox_jump"] = _bbox_max_corner_jump(before.get("bbox"),
                                                 after.get("bbox"))

        reasons = []
        # Face-count change is the strongest artifact signal.
        if res["face_count_delta"] not in (None, 0):
            reasons.append("face count changed by %d" % res["face_count_delta"])
        # Gross bbox jump.
        if res["bbox_jump"] is not None and res["bbox_jump"] > BBOX_JUMP_CM:
            reasons.append("bbox jumped %.4f cm" % res["bbox_jump"])
        # Volume delta vs expected.
        if res["volume_delta"] is not None and expected_volume_delta_cm3 is not None:
            tol = VOLUME_FACTOR * abs(expected_volume_delta_cm3) + VOLUME_ABS_CM3
            if abs(res["volume_delta"] - expected_volume_delta_cm3) > tol:
                reasons.append(
                    "volume delta %.5f cm^3 vs expected %.5f (tol %.5f)"
                    % (res["volume_delta"], expected_volume_delta_cm3, tol))

        if reasons:
            res["ok"] = False
            res["artifact"] = True
            res["reason"] = "; ".join(reasons)
    except Exception:
        slog.log_exc("measure_verify.verify_body")
        # Do not let a measurement failure mask a real problem: treat as artifact
        # so the caller stays conservative.
        res["ok"] = False
        res["artifact"] = True
        res["reason"] = "verify_body exception"
    return res


# --------------------------------------------------------------------------- #
# Per-face verification -- the catastrophic guard.
# --------------------------------------------------------------------------- #

def _plane_normal_displacement(before_m, after_m):
    """Signed displacement of a plane along its (before) FACE normal, in cm.

    Projects the vector between the two plane reference points onto the before
    face normal. Robust to the API returning a different reference point for the
    same plane (the projection cancels any in-plane component).

    v3: the projection axis is ``face_normal`` (the evaluator normal captured at
    snapshot time), NOT ``normal`` (the geometry normal). On a face with
    isParamReversed=True the two point opposite ways and the geometry normal
    inverts the measured sign -- the root cause of the round-2 false REDs.
    ``normal`` remains the fallback for snapshots taken before this fix / for
    faces whose evaluator could not be queried.
    """
    try:
        bp = before_m.get("plane_pt")
        ap = after_m.get("plane_pt")
        n = before_m.get("face_normal") or before_m.get("normal")
        if not (bp and ap and n):
            return None
        d = (ap[0] - bp[0], ap[1] - bp[1], ap[2] - bp[2])
        nl = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5
        if nl < 1e-12:
            return None
        return (d[0] * n[0] + d[1] * n[1] + d[2] * n[2]) / nl
    except Exception:
        return None


def verify_face(before_m, after_m, expected_radial_offset_cm,
                expected_normal_offset_cm, eps_cm=DEFAULT_EPS_CM):
    """Verify one modified face. Returns a dict.

    Parameters
    ----------
    before_m, after_m : measure_face dicts (before / after).
    expected_radial_offset_cm : expected RADIUS delta (radius-increase-positive)
        for cylinders/cones -- i.e. tolerance_math's per_surface_offset in cm.
    expected_normal_offset_cm : expected NORMAL displacement (the actual signed
        OffsetFacesFeature distance) for planes.
    eps_cm : match tolerance.

    Returns {ok, measured, expected, mismatch, catastrophic, reason, kind}.
    ``ok`` is False on any mismatch; ``catastrophic`` is True when the mismatch
    exceeds CATASTROPHIC_CM (the radius-vs-offset blowup).
    """
    out = {"ok": False, "measured": None, "expected": None, "mismatch": None,
           "catastrophic": False, "reason": "", "kind": None,
           "inconclusive": False}
    try:
        bkind = before_m.get("kind")
        akind = after_m.get("kind")
        out["kind"] = bkind

        # A geometry-kind flip (cylinder became plane, etc.) is always a failure
        # and almost always catastrophic (feature collapsed / wrong result).
        if bkind != akind or not after_m.get("ok", False):
            out["reason"] = "geometry kind changed %s -> %s" % (bkind, akind)
            out["catastrophic"] = True
            return out

        if bkind == "cylinder":
            measured = after_m.get("radius", 0.0) - before_m.get("radius", 0.0)
            expected = expected_radial_offset_cm
        elif bkind == "cone":
            # B3: the raw Cone.getData radius is at the origin reference and a
            # normal offset changes it by a half-angle factor (and the reference
            # can move), so a cylinder-style radius-delta check FALSELY fails
            # correct cone offsets. Report INCONCLUSIVE and let the caller gate
            # cones on body-volume sanity (+ measureMinimumDistance cross-check).
            out["reason"] = "cone: analytic radius-delta unreliable; body sanity"
            out["measured"] = None
            out["expected"] = expected_radial_offset_cm
            out["mismatch"] = None
            out["inconclusive"] = True
            return out
        elif bkind == "plane":
            measured = _plane_normal_displacement(before_m, after_m)
            expected = expected_normal_offset_cm
            if measured is None:
                out["reason"] = "could not measure plane displacement"
                return out
        else:
            # Torus / spline / other: no reliable analytic delta (research gap).
            # Report INCONCLUSIVE -- the caller relies on body-level sanity.
            out["reason"] = "no analytic verification for kind %s" % bkind
            out["measured"] = 0.0
            out["expected"] = expected_normal_offset_cm
            out["mismatch"] = None
            out["inconclusive"] = True
            return out

        out["measured"] = measured
        out["expected"] = expected
        mismatch = abs(measured - (expected or 0.0))
        out["mismatch"] = mismatch
        out["ok"] = mismatch <= eps_cm
        if mismatch > CATASTROPHIC_CM:
            out["catastrophic"] = True
            out["reason"] = ("CATASTROPHIC: measured %.6f cm vs expected %.6f cm "
                             "(mismatch %.6f)" % (measured, expected or 0.0, mismatch))
        elif not out["ok"]:
            out["reason"] = ("measured %.6f cm vs expected %.6f cm (mismatch "
                             "%.6f > eps %.6f)"
                             % (measured, expected or 0.0, mismatch, eps_cm))
    except Exception:
        slog.log_exc("measure_verify.verify_face")
        out["reason"] = "verify_face exception"
        out["catastrophic"] = True
    return out


# --------------------------------------------------------------------------- #
# C1: confirm an undo actually restored the pre-apply geometry.
# --------------------------------------------------------------------------- #

# Tolerances for judging "did deleteMe() put the body back the way it was".
RESTORE_VOL_FACTOR = 1.0e-3          # relative volume tolerance
RESTORE_VOL_ABS_CM3 = 0.05           # absolute volume floor (cm^3)
RESTORE_BBOX_CM = BBOX_JUMP_CM       # gross bbox-corner tolerance (cm)


def restore_confirmed(before_bodies, after_bodies):
    """Confirm every body returned to its pre-apply snapshot after an undo.

    PURE function (dict-in, tuple-out) so the decision logic is unit-testable
    offline. ``before_bodies`` / ``after_bodies`` are {token -> body_snapshot}
    (see body_snapshot). Restoration is confirmed iff, for every body present
    before, the face count matches, the volume is within tolerance, and no bbox
    corner moved more than RESTORE_BBOX_CM. A body that cannot be re-measured
    after the undo counts as NOT restored (conservative).

    Returns (confirmed: bool, reason: str). ``reason`` is empty when confirmed.
    """
    reasons = []
    for tok, before in (before_bodies or {}).items():
        after = (after_bodies or {}).get(tok)
        short = str(tok)[:8]
        if after is None:
            reasons.append("body %s not re-measurable after undo" % short)
            continue
        bfc, afc = before.get("face_count"), after.get("face_count")
        if bfc is not None and afc is not None and bfc != afc:
            reasons.append("body %s face count %s->%s not restored"
                           % (short, bfc, afc))
        bv, av = before.get("volume"), after.get("volume")
        if bv is not None and av is not None:
            tol = RESTORE_VOL_FACTOR * abs(bv) + RESTORE_VOL_ABS_CM3
            if abs(av - bv) > tol:
                reasons.append("body %s volume %.5f->%.5f not restored"
                               % (short, bv, av))
        jump = _bbox_max_corner_jump(before.get("bbox"), after.get("bbox"))
        if jump is not None and jump > RESTORE_BBOX_CM:
            reasons.append("body %s bbox jumped %.4f cm after undo"
                           % (short, jump))
    return (len(reasons) == 0, "; ".join(reasons))


def reresolve_face(design, token, before_centroid=None):
    """Re-resolve a face by entityToken after the timeline changed.

    findEntityByToken may return >1 entity if the face split; disambiguate by
    the nearest centroid to ``before_centroid`` when available (research report
    topic 3 caveat). Returns a BRepFace or None.
    """
    try:
        ents = design.findEntityByToken(token)
    except Exception:
        slog.log_exc("measure_verify.reresolve_face findEntityByToken")
        return None
    if not ents:
        slog.log("reresolve_face: token resolved to NOTHING (%s)"
                 % ((token or "?")[:16]))
        return None
    if len(ents) == 1 or before_centroid is None:
        return ents[0]
    best = None
    best_d = None
    for e in ents:
        try:
            c = e.centroid
            d = ((c.x - before_centroid[0]) ** 2 +
                 (c.y - before_centroid[1]) ** 2 +
                 (c.z - before_centroid[2]) ** 2)
            if best_d is None or d < best_d:
                best_d = d
                best = e
        except Exception:
            continue
    return best or ents[0]
