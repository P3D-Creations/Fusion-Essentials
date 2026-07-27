"""Offline unit tests for the PURE decision logic in measure_verify (no adsk).

Covers C1's confirm-restore decision (restore_confirmed) and the pure verify_*
helpers. measure_verify guards its adsk / futil imports so it can be imported
here without a live Fusion; only the dict-in/dict-out helpers are exercised.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import measure_verify as mv  # noqa: E402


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


def _snap(volume, face_count, bbox=None):
    if bbox is None:
        bbox = ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0))
    return {"volume": volume, "face_count": face_count, "bbox": bbox}


def run():
    # --- C1: restore_confirmed decision logic --------------------------- #

    # 1. Perfect restore: identical snapshots -> confirmed.
    before = {"tokA": _snap(10.0, 20)}
    after = {"tokA": _snap(10.0, 20)}
    conf, reason = mv.restore_confirmed(before, after)
    ok(conf and reason == "", "identical snapshot -> confirmed")

    # 2. deleteMe silently failed: geometry still offset (volume grew a lot,
    #    face count unchanged) -> NOT confirmed (this is the double-offset trap).
    after_bad = {"tokA": _snap(11.0, 20)}
    conf, reason = mv.restore_confirmed(before, after_bad)
    ok((not conf) and "volume" in reason,
       "un-restored volume -> not confirmed (%s)" % reason)

    # 3. Face count not restored (feature left a split) -> not confirmed.
    after_fc = {"tokA": _snap(10.0, 22)}
    conf, reason = mv.restore_confirmed(before, after_fc)
    ok((not conf) and "face count" in reason, "face-count mismatch -> not confirmed")

    # 4. Body vanished after undo (cannot re-measure) -> conservative: not confirmed.
    conf, reason = mv.restore_confirmed(before, {})
    ok((not conf) and "not re-measurable" in reason,
       "missing body after undo -> not confirmed")

    # 5. bbox gross jump after undo -> not confirmed.
    after_bbox = {"tokA": _snap(10.0, 20,
                                bbox=((0.0, 0.0, 0.0), (2.0, 1.0, 1.0)))}
    conf, reason = mv.restore_confirmed(before, after_bbox)
    ok((not conf) and "bbox" in reason, "bbox jump -> not confirmed")

    # 6. Tiny volume noise within tolerance -> still confirmed.
    after_noise = {"tokA": _snap(10.0 + mv.RESTORE_VOL_ABS_CM3 * 0.5, 20)}
    conf, _ = mv.restore_confirmed(before, after_noise)
    ok(conf, "sub-tolerance volume noise -> confirmed")

    # 7. Multi-body: one restored, one not -> not confirmed overall.
    b2 = {"a": _snap(5.0, 8), "b": _snap(7.0, 12)}
    a2 = {"a": _snap(5.0, 8), "b": _snap(9.0, 12)}
    conf, reason = mv.restore_confirmed(b2, a2)
    ok((not conf) and "b" in reason, "multi-body partial restore -> not confirmed")

    # 8. Empty before -> trivially confirmed (nothing to restore).
    conf, _ = mv.restore_confirmed({}, {})
    ok(conf, "empty before -> confirmed")

    # --- Pure verify_face behavior (cone/torus inconclusive) ------------- #

    # 9. Cone: analytic radius-delta is UNRELIABLE -> inconclusive (B3), so the
    #    caller can pass it on body sanity instead of forcing RED.
    cone_b = {"kind": "cone", "ok": True, "radius": 1.0}
    cone_a = {"kind": "cone", "ok": True, "radius": 1.3}
    v = mv.verify_face(cone_b, cone_a, 0.005, -0.005)
    ok(v.get("inconclusive") and not v["ok"] and not v["catastrophic"],
       "cone verify inconclusive (not catastrophic)")

    # 10. Torus/other: also inconclusive (C2/B8).
    tor_b = {"kind": "torus", "ok": True}
    tor_a = {"kind": "torus", "ok": True}
    vt = mv.verify_face(tor_b, tor_a, 0.005, -0.005)
    ok(vt.get("inconclusive"), "torus verify inconclusive")

    # 11. Cylinder still uses the analytic radius check (radius delta matches).
    cyl_b = {"kind": "cylinder", "ok": True, "radius": 6.5}   # cm
    cyl_a = {"kind": "cylinder", "ok": True, "radius": 6.505}
    vc = mv.verify_face(cyl_b, cyl_a, 0.005, -0.005)
    ok(vc["ok"] and not vc.get("inconclusive"),
       "cylinder analytic radius check still passes")

    # 12. The 130mm-hole radius/offset blowup is still CATASTROPHIC on a cylinder.
    big_b = {"kind": "cylinder", "ok": True, "radius": 6.5}
    big_a = {"kind": "cylinder", "ok": True, "radius": 0.005}  # collapsed
    vb = mv.verify_face(big_b, big_a, 0.005, -0.005)
    ok(vb["catastrophic"] and not vb["ok"], "catastrophic radius collapse caught")

    # --- v3: plane verification uses the FACE normal, not geometry.normal --- #
    #
    # Root cause of the 24 false REDs in live-test round 2. On a face with
    # isParamReversed=True the BRep face normal is the OPPOSITE of the plane
    # geometry normal. OffsetFacesFeature moves the face along the FACE normal,
    # so a CORRECT offset measured against the geometry normal comes back with
    # the wrong sign and a mismatch of exactly 2x the offset.

    def plane(pt, geom_normal, face_normal=None, reversed_=False):
        m = {"kind": "plane", "ok": True, "area": 1.0,
             "plane_pt": pt, "normal": geom_normal,
             "param_reversed": reversed_}
        if face_normal is not None:
            m["face_normal"] = face_normal
        return m

    # 13. REVERSED-PARAM plane, correct offset: the face normal is -Z while the
    #     geometry normal is +Z. The plane physically moved +0.00048 cm in Z,
    #     i.e. -0.00048 along the FACE normal -- exactly what was expected.
    off = 0.00048
    rb = plane((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), True)
    ra = plane((0.0, 0.0, off), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), True)
    v = mv.verify_face(rb, ra, 0.0, -off)
    ok(v["ok"] and not v["catastrophic"],
       "reversed-param plane verifies OK against the face normal (%s)"
       % v.get("reason", ""))
    ok(abs(v["measured"] - (-off)) < 1e-12,
       "reversed-param plane displacement measured along the face normal")

    # 14. The exact v2 bug: measuring the SAME move against the geometry normal
    #     yields +off vs expected -off -- a mismatch of 2x the offset. Proven by
    #     dropping face_normal (the pre-fix snapshot shape).
    ob = plane((0.0, 0.0, 0.0), (0.0, 0.0, 1.0))
    oa = plane((0.0, 0.0, off), (0.0, 0.0, 1.0))
    vo = mv.verify_face(ob, oa, 0.0, -off)
    ok((not vo["ok"]) and abs(vo["mismatch"] - 2 * off) < 1e-12,
       "geometry-normal fallback reproduces the 2x-offset false mismatch")

    # 15. NORMAL (non-reversed) plane still verifies -- the fix must not flip
    #     the sign for the majority of planes that were already passing.
    nb = plane((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, 1.0), False)
    na = plane((0.0, 0.0, -off), (0.0, 0.0, 1.0), (0.0, 0.0, 1.0), False)
    vn = mv.verify_face(nb, na, 0.0, -off)
    ok(vn["ok"], "non-reversed plane still verifies with the face normal")

    # 16. A genuinely WRONG-DIRECTION result must still FAIL (the fix must not
    #     turn the sign guard into a rubber stamp).
    wb = plane((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), True)
    wa = plane((0.0, 0.0, -off), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), True)
    vw = mv.verify_face(wb, wa, 0.0, -off)
    ok(not vw["ok"], "wrong-direction plane offset still fails verification")

    # 17. In-plane drift of the reference point cancels (projection only).
    db = plane((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), True)
    da = plane((5.0, -3.0, off), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), True)
    vd = mv.verify_face(db, da, 0.0, -off)
    ok(vd["ok"], "in-plane reference drift does not affect the displacement")

    # 18. A non-unit face normal is normalised by the projection.
    ub = plane((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -4.0), True)
    ua = plane((0.0, 0.0, off), (0.0, 0.0, 1.0), (0.0, 0.0, -4.0), True)
    vu = mv.verify_face(ub, ua, 0.0, -off)
    ok(vu["ok"], "non-unit face normal is normalised before projection")

    # 19. Catastrophic plane blowups are still caught with the new axis.
    cb = plane((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), True)
    ca = plane((0.0, 0.0, -1.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), True)
    vcat = mv.verify_face(cb, ca, 0.0, -off)
    ok(vcat["catastrophic"], "gross plane displacement still catastrophic")

    print("test_measure_verify: %d passed, %d failed" % (_PASS, _FAIL))
    for f in _FAILURES:
        print("   FAIL: " + f)
    return _FAIL == 0


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
