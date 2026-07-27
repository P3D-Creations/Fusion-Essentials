"""Offline unit tests for tolerance_math (no adsk, no pytest).

>= 20 cases covering: sign conventions, hole vs shaft coating direction (incl.
the "130mm hole -> 130.1 not 0.1" guard), asymmetric bands in both entry modes,
combined coating+tolerance, warning triggers, zero-thickness chem-film no-op,
Type II vs III fraction differences, and unit conversions.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tolerance_math as tm  # noqa: E402
import coating_data          # noqa: E402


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


def approx(a, b, tol=1e-6):
    return abs(a - b) <= tol


# The base a PLANE uses as its per-face nominal (v0.8.0). Mirrors
# ui_logic.PERFACE_PLANE_BASE_MM; kept as a literal here so this module stays
# free of any dialog-layer import.
_PLANE_BASE = 0.0


def run():
    # 1. Coating direction is encoded exactly once, with the correct signs.
    ok(tm.COATING_DIRECTION == {"inside": 1.0, "outside": -1.0},
       "COATING_DIRECTION signs")

    # 2. coating_compensation: inside opens outward (+), outside pulls in (-).
    ok(approx(tm.coating_compensation("inside", 0.05), +0.05),
       "inside comp = +g")
    ok(approx(tm.coating_compensation("outside", 0.05), -0.05),
       "outside comp = -g")

    # 3. Growth magnitude cannot be negative.
    try:
        tm.coating_compensation("inside", -0.01)
        ok(False, "negative growth should raise")
    except ValueError:
        ok(True, "negative growth raises")

    # 4. per_surface_offset diametral halves the delta; linear takes it whole.
    ok(approx(tm.per_surface_offset("diametral", 20.0, 20.10), 0.05),
       "diametral per-surface = delta/2")
    ok(approx(tm.per_surface_offset("linear_single_face", 20.0, 20.10), 0.10),
       "linear per-surface = full delta")

    # 5. THE 130mm-hole guard: a 130 bore with 0.10 mm diametral coating comp
    #    must be machined to 130.10, NOT 0.10 (offsets are relative deltas).
    coat_50um = coating_data.make_custom(100.0, 0.0, 0.0, 0.5)  # g = 50um = .05mm
    band130 = tm.band_from_offsets(130.0, 0.0, 0.0)             # nominal bore
    r = tm.machining_target(band130, "inside", coating=coat_50um,
                            kind="diametral")
    ok(approx(r["machined_target_dim"], 130.10),
       "130 hole -> 130.10 machined, got %s" % r["machined_target_dim"])
    ok(r["machined_target_dim"] > 130.0,
       "130 hole machined dim must exceed 130 (bigger pre-coat)")
    ok(not approx(r["machined_target_dim"], 0.10),
       "machined dim must NOT be the raw 0.10 delta")
    ok(approx(r["diametral_offset"], 0.10), "130 hole diametral offset 0.10")
    ok(approx(r["per_surface_offset"], 0.05), "130 hole per-surface 0.05")

    # 6. Same coating on an OUTSIDE 130 boss goes the OTHER way: 129.90.
    r_od = tm.machining_target(band130, "outside", coating=coat_50um,
                               kind="diametral")
    ok(approx(r_od["machined_target_dim"], 129.90),
       "130 boss -> 129.90, got %s" % r_od["machined_target_dim"])
    ok(approx(r_od["diametral_offset"], -0.10), "boss diametral -0.10")

    # 7. Inside and outside are exact opposites for the same coating.
    ok(approx(r["diametral_offset"], -r_od["diametral_offset"]),
       "inside/outside diametral offsets are opposite")

    # 8-9. Asymmetric band via minmax and plusminus agree (sign handling).
    # A1: minmax takes a=MAX (upper), b=MIN (lower) -- same field order as
    # plusminus (a=upper, b=lower) and the dialog (val_a=Upper/Max).
    bmm = tm.band_from_limits(50.0, "minmax", 50.04, 49.98)   # a=max, b=min
    bpm = tm.band_from_limits(50.0, "plusminus", 0.04, 0.02)  # lower 0.02 => -0.02
    ok(approx(bmm["dmean"], 50.01) and approx(bpm["dmean"], 50.01),
       "asym mean 50.01 both modes")
    ok(approx(bmm["dmin"], bpm["dmin"]) and approx(bmm["dmax"], bpm["dmax"]),
       "minmax and plusminus produce same band")
    ok(approx(bmm["dmin"], 49.98) and approx(bmm["dmax"], 50.04),
       "A1: minmax dmin=min(b), dmax=max(a)")

    # 10. plusminus accepts an already-signed negative lower unchanged.
    bneg = tm.band_from_limits(50.0, "plusminus", 0.04, -0.02)
    ok(approx(bneg["dmin"], 49.98), "plusminus signed-negative lower")

    # 11. band_from_limits rejects a genuinely inverted minmax entry (max<min).
    try:
        tm.band_from_limits(50.0, "minmax", 49.9, 50.1)   # a=max=49.9 < b=min=50.1
        ok(False, "inverted band should raise")
    except ValueError:
        ok(True, "inverted band raises")

    # 12. Mean-targeting only (no coating): machined dim == band mean.
    r_mean = tm.machining_target(bmm, "inside", coating=None, kind="diametral",
                                 modeled_nominal=50.0)
    ok(approx(r_mean["machined_target_dim"], 50.01),
       "no-coat machined = mean 50.01")
    ok(approx(r_mean["diametral_offset"], 0.01),
       "no-coat diametral offset = mean shift 0.01")

    # 13. Combined asymmetric tol AND coating (Type III) on a 50mm hole.
    t3 = coating_data.get_preset("type3_anodize")  # g=25um -> diametral 0.05mm
    r_comb = tm.machining_target(bmm, "inside", coating=t3, kind="diametral",
                                 modeled_nominal=50.0)
    # machined = mean(50.01) + diametral coat(0.05) = 50.06
    ok(approx(r_comb["machined_target_dim"], 50.06),
       "combined machined = 50.06, got %s" % r_comb["machined_target_dim"])
    ok(approx(r_comb["target_final_dim"], 50.01),
       "combined coated part still measures mean 50.01")

    # 14. Zero-thickness chem film is a no-op (no offset, negligible flagged).
    chem = coating_data.get_preset("chem_film_gold")
    r_chem = tm.machining_target(band130, "inside", coating=chem,
                                 kind="diametral")
    ok(approx(r_chem["machined_target_dim"], 130.0),
       "chem film no-op machined = 130.0")
    ok(approx(r_chem["coating_per_surface"], 0.0), "chem film comp = 0")
    ok(r_chem["negligible_coating"], "chem film flagged negligible")

    # 15. Type II vs Type III give different machining offsets (fraction diff).
    t2 = coating_data.get_preset("type2_anodize")  # g=2.28um
    r_t2 = tm.machining_target(band130, "inside", coating=t2, kind="diametral")
    r_t3 = tm.machining_target(band130, "inside", coating=t3, kind="diametral")
    ok(not approx(r_t2["diametral_offset"], r_t3["diametral_offset"]),
       "Type II and III diametral offsets differ")
    ok(approx(r_t2["diametral_offset"], 2 * 0.00228),
       "Type II diametral = 2*2.28um = 0.00456mm")
    ok(approx(r_t3["diametral_offset"], 0.05),
       "Type III diametral = 0.05mm")

    # 16. Warning triggers: tight band vs default machining + coating spread.
    tight = tm.band_from_offsets(50.0, -0.005, +0.005)   # width 0.01mm
    r_warn = tm.machining_target(tight, "inside", coating=t3, kind="diametral",
                                 machining_tol_mm=0.10)
    ok(r_warn["exceeds_band"] and r_warn["warning"] is not None,
       "tight band triggers warning")

    # 17. No warning for a wide band + tight machining, no coating.
    wide = tm.band_from_offsets(50.0, -0.25, +0.25)      # width 0.5mm
    r_nowarn = tm.machining_target(wide, "inside", coating=None,
                                   kind="diametral", machining_tol_mm=0.05)
    ok((not r_nowarn["exceeds_band"]) and r_nowarn["warning"] is None,
       "wide band, no warning")

    # 18. Linear single-face coating on an OUTSIDE face (factor 1, not 2).
    band_lin = tm.band_from_offsets(10.0, 0.0, 0.0)
    r_lin = tm.machining_target(band_lin, "outside", coating=coat_50um,
                                kind="linear_single_face")
    # outside linear: machined = 10 - g = 10 - 0.05 = 9.95 (single g, not 2g)
    ok(approx(r_lin["machined_target_dim"], 9.95),
       "linear outside face = 9.95, got %s" % r_lin["machined_target_dim"])
    ok(approx(r_lin["per_surface_offset"], r_lin["diametral_offset"]),
       "linear: per-surface == 'diametral' field (single face)")

    # 19. solve_feature end-to-end with an ISO fit code.
    sol = tm.solve_feature(25.0, "inside", iso_code="25 H7", coating=None)
    # H7 band mean = (0 + 0.021)/2 = 0.0105 above 25 -> 25.0105
    ok(approx(sol["target_final_dim"], 25.0105),
       "solve H7 mean 25.0105, got %s" % sol["target_final_dim"])

    # 20. solve_feature ISO + coating combined.
    sol2 = tm.solve_feature(25.0, "inside", iso_code="25 H7", coating=t3,
                            modeled_nominal=25.0)
    ok(approx(sol2["machined_target_dim"], 25.0105 + 0.05),
       "solve H7 + type3 machined, got %s" % sol2["machined_target_dim"])

    # 21. Unit conversions round-trip.
    ok(approx(tm.um_to_mm(1000.0), 1.0), "um_to_mm")
    ok(approx(tm.mm_to_um(1.0), 1000.0), "mm_to_um")
    ok(approx(tm.mm_to_um(tm.um_to_mm(37.0)), 37.0), "um<->mm round trip")

    # 22. overall_default_band is symmetric about nominal.
    dband = tm.overall_default_band(30.0, 0.20)
    ok(approx(dband["dmin"], 29.9) and approx(dband["dmax"], 30.1),
       "overall default band +/-0.1")

    # 23. totals_for_display returns (per_surface, diametral).
    ps, dia = tm.totals_for_display(r)  # the 130 hole case
    ok(approx(ps, 0.05) and approx(dia, 0.10), "totals for display")

    # 24. bias_to_center flag runs and keeps the coated part on the mean.
    r_bias = tm.machining_target(bmm, "inside", coating=t3, kind="diametral",
                                 modeled_nominal=50.0, bias_to_center=True)
    ok(approx(r_bias["target_final_dim"], 50.01), "bias keeps coated mean")

    # 25. A2: coating-thickness contributes 4*f*t_tol diametrally to predicted
    #     spread. Type III: f=0.5, t_tol=10um -> 4*0.5*10 = 20um = 0.020mm.
    band0 = tm.band_from_offsets(50.0, 0.0, 0.0)
    r_spread = tm.machining_target(band0, "inside", coating=t3, kind="diametral",
                                   machining_tol_mm=0.0)
    ok(approx(r_spread["predicted_final_spread"], 0.020),
       "A2: diametral coating spread 4*f*t_tol = 0.020mm, got %s"
       % r_spread["predicted_final_spread"])
    # Linear single-face carries factor/2 -> half the diametral spread (0.010mm).
    r_spread_lin = tm.machining_target(band0, "outside", coating=t3,
                                       kind="linear_single_face",
                                       machining_tol_mm=0.0)
    ok(approx(r_spread_lin["predicted_final_spread"], 0.010),
       "A2: linear single-face spread = 0.010mm, got %s"
       % r_spread_lin["predicted_final_spread"])

    # 26. A1: solve_feature min/max entry mode end-to-end (a=max, b=min).
    sol_mm = tm.solve_feature(50.0, "inside", kind="diametral",
                              tol_mode="minmax", tol_a=50.04, tol_b=49.98)
    ok(approx(sol_mm["target_final_dim"], 50.01),
       "A1: solve minmax mean 50.01, got %s" % sol_mm["target_final_dim"])

    # 27. C5/A5: unspecified feature uses the overall part tolerance band for the
    #     warning math (a tight overall band + coating triggers the warning).
    r_ov = tm.solve_feature(50.0, "inside", kind="diametral", coating=t3,
                            overall_tol_mm=0.01, machining_tol_mm=0.01)
    ok(r_ov["band"]["width"] > 0.0 and r_ov["exceeds_band"],
       "C5: overall_tol_mm builds the band + warns on tight overall tol")

    # ------------------------------------------------------------------ #
    # v3: SYMMETRIC tolerance type (nominal +/- a single value v).
    #
    # The dialog feeds this through band_from_limits in 'plusminus' mode with
    # a = b = v, so the band is [N-v, N+v] and its mean is exactly N. Full
    # coating compensation applies on top, exactly as for an asymmetric band.
    # ------------------------------------------------------------------ #

    # 28. The band is symmetric about the nominal and 2v wide.
    sym = tm.band_from_limits(20.0, "plusminus", 0.05, 0.05)
    ok(approx(sym["dmin"], 19.95) and approx(sym["dmax"], 20.05),
       "symmetric band = [N-v, N+v]")
    ok(approx(sym["dmean"], 20.0), "symmetric band mean == nominal")
    ok(approx(sym["width"], 0.10), "symmetric band width == 2v")

    # 29. A zero-width symmetric band (v = 0) is legal: pure mean-targeting.
    sym0 = tm.band_from_limits(20.0, "plusminus", 0.0, 0.0)
    ok(approx(sym0["width"], 0.0) and approx(sym0["dmean"], 20.0),
       "v = 0 -> zero-width band at nominal")

    # 30. Symmetric + coating on a HOLE (inside): the bore is machined OPEN by
    #     g per wall so the coating fills it back to the band mean.
    sym_hole = tm.solve_feature(20.0, "inside", kind="diametral",
                                tol_mode="plusminus", tol_a=0.05, tol_b=0.05,
                                coating=t3, modeled_nominal=20.0,
                                machining_tol_mm=0.0)
    ok(approx(sym_hole["target_final_dim"], 20.0),
       "symmetric hole targets the band mean (== nominal)")
    ok(approx(sym_hole["per_surface_offset"], +0.025),
       "symmetric hole + Type III: per-surface +g, got %s"
       % sym_hole["per_surface_offset"])
    ok(approx(sym_hole["diametral_offset"], +0.050),
       "symmetric hole + coating: diametral +2g")
    ok(approx(sym_hole["machined_target_dim"], 20.05),
       "symmetric hole machined pre-coat at 20.05, not 0.05")

    # 31. Symmetric + coating on a BOSS (outside): mirror image, machined SMALL.
    sym_boss = tm.solve_feature(20.0, "outside", kind="diametral",
                                tol_mode="plusminus", tol_a=0.05, tol_b=0.05,
                                coating=t3, modeled_nominal=20.0,
                                machining_tol_mm=0.0)
    ok(approx(sym_boss["per_surface_offset"], -0.025),
       "symmetric boss + Type III: per-surface -g")
    ok(approx(sym_boss["diametral_offset"], -0.050),
       "symmetric boss + coating: diametral -2g")
    ok(approx(sym_hole["per_surface_offset"],
              -sym_boss["per_surface_offset"]),
       "symmetric hole and boss offsets are exact mirrors")

    # 32. Symmetric with NO coating: nothing to compensate, offset is zero.
    sym_bare = tm.solve_feature(20.0, "inside", kind="diametral",
                                tol_mode="plusminus", tol_a=0.05, tol_b=0.05,
                                modeled_nominal=20.0, machining_tol_mm=0.0)
    ok(approx(sym_bare["per_surface_offset"], 0.0),
       "symmetric band, no coating, modeled at mean -> zero offset")

    # 33. COATING FEASIBILITY WARNING. Type III's thickness tolerance carries
    #     4*f*t_tol = 20 um = 0.020 mm diametrally. A symmetric band wider than
    #     that has a fighting chance (no warning); a tighter one does not.
    ok(approx(sym_hole["predicted_final_spread"], 0.020),
       "symmetric+coating predicted spread = coating spread at zero machining "
       "tol, got %s" % sym_hole["predicted_final_spread"])
    ok(not sym_hole["exceeds_band"] and sym_hole["warning"] is None,
       "v=0.05 (band 0.10) comfortably fits the 0.020 coated spread")

    # 34. Boundary: band width == predicted spread is NOT a warning (equality
    #     fits); one micron tighter IS.
    at_edge = tm.solve_feature(20.0, "inside", kind="diametral",
                               tol_mode="plusminus", tol_a=0.010, tol_b=0.010,
                               coating=t3, modeled_nominal=20.0,
                               machining_tol_mm=0.0)
    ok(approx(at_edge["band"]["width"], 0.020) and not at_edge["exceeds_band"],
       "band exactly equal to the predicted spread does not warn")
    over_edge = tm.solve_feature(20.0, "inside", kind="diametral",
                                 tol_mode="plusminus", tol_a=0.0099,
                                 tol_b=0.0099, coating=t3, modeled_nominal=20.0,
                                 machining_tol_mm=0.0)
    ok(over_edge["exceeds_band"] and over_edge["warning"] is not None,
       "a symmetric band tighter than the coated spread warns")
    # v7 item 3: the warning is ONE line, numbers first (it is emitted per face
    # and used to be a three-sentence paragraph).
    ok("coating spread" in over_edge["warning"]
       and "band" in over_edge["warning"],
       "the banded warning states the coating spread vs the band")
    ok(over_edge["warning"].startswith("WARN ")
       and "\n" not in over_edge["warning"],
       "v7: the banded warning is a single WARN-prefixed line")

    # ------------------------------------------------------------------ #
    # v6 fix 2: for a BANDED feature the machining term is NOT added.
    #
    # Round-5 report: 0.016 mm / f=0.3 coating (diametral spread 0.006 mm) on a
    # 0.03 mm band warned, and the text blamed the coating. The real driver was
    # the user's 0.1 mm OVERALL part tolerance being used as a machining
    # assumption on top of a band that already IS the machining commitment.
    # ------------------------------------------------------------------ #

    # 35. Machining tolerance still adds up for a COATING-ONLY face (banded
    #     False), but a banded feature judges the coating spread alone.
    with_mach = tm.solve_feature(20.0, "inside", kind="diametral",
                                 tol_mode="plusminus", tol_a=0.015, tol_b=0.015,
                                 coating=t3, modeled_nominal=20.0,
                                 machining_tol_mm=0.020)
    ok(approx(with_mach["predicted_final_spread"], 0.040),
       "predicted_final_spread still reports machining + coating (0.040)")
    ok(approx(with_mach["coating_spread_mm"], 0.020)
       and approx(with_mach["checked_spread_mm"], 0.020),
       "banded feature checks the 0.020 coating spread, not the 0.040 sum")
    ok(with_mach["banded"] and not with_mach["exceeds_band"],
       "v6: a 0.030 band does NOT warn on a 0.020 coating spread even with a "
       "0.020 machining assumption")
    # v0.8 CORRECTION (live round 7: 69/71 faces magenta): a coating-only face's
    # band comes FROM the overall/machining tolerance, so summing machining +
    # coating against it always exceeded and every coated face warned. Both
    # banded and coating-only now judge the COATING SPREAD ALONE vs the band.
    unbanded_same = tm.machining_target(
        tm.band_from_limits(20.0, "plusminus", 0.015, 0.015), "inside",
        coating=t3, kind="diametral", modeled_nominal=20.0,
        machining_tol_mm=0.020, banded=False)
    ok(approx(unbanded_same["checked_spread_mm"], 0.020)
       and not unbanded_same["exceeds_band"],
       "v0.8: coating-only checks the 0.020 coating spread alone vs the 0.030 "
       "band -- no warn (the old machining+coating sum falsely warned)")
    tight = tm.machining_target(
        tm.band_from_limits(20.0, "plusminus", 0.005, 0.005), "inside",
        coating=t3, kind="diametral", modeled_nominal=20.0,
        machining_tol_mm=0.010, banded=False)
    ok(tight["exceeds_band"]
       and (tight["warning"] or "").startswith("WARN ")
       and "\n" not in (tight["warning"] or ""),
       "v0.8: coating-only DOES warn when the coating spread (0.020) exceeds "
       "the band (0.010), one WARN-prefixed line")

    # 35b. The exact round-5 case: Type II dyed (t=16um, tol=5um, f=0.3) gives a
    #      diametral spread of 4*0.3*5 = 6 um = 0.006 mm against a 0.030 mm
    #      band. It must NOT warn, and must not even emit the tight-fit note
    #      (0.006 / 0.030 = 20%).
    t2d = coating_data.get_preset("type2_anodize_dyed")
    round5 = tm.solve_feature(128.0, "inside", kind="diametral",
                              tol_mode="plusminus", tol_a=0.03, tol_b=0.0,
                              coating=t2d, modeled_nominal=128.0,
                              machining_tol_mm=0.10)
    ok(approx(round5["coating_spread_mm"], 0.006),
       "round-5 coating spread = 4*f*t_tol = 0.006 mm, got %s"
       % round5["coating_spread_mm"])
    ok(approx(round5["band"]["width"], 0.030), "round-5 band width 0.030 mm")
    ok(not round5["exceeds_band"] and round5["warning"] is None,
       "v6: 0.006 mm coating spread in a 0.030 mm band raises NO warning "
       "(the 0.1 mm overall machining term is not counted)")
    ok(round5["note"] is None,
       "20%% band usage is below the 50%% note threshold")

    # 35c. The tight-fit INFO note: >= 50% of the band but still fitting.
    tight_fit = tm.solve_feature(20.0, "inside", kind="diametral",
                                 tol_mode="plusminus", tol_a=0.0125,
                                 tol_b=0.0125, coating=t3, modeled_nominal=20.0,
                                 machining_tol_mm=0.10)
    ok(not tight_fit["exceeds_band"] and tight_fit["note"] is not None,
       "coating spread 0.020 in a 0.025 band fits but emits an INFO note")
    ok(tight_fit["warning"] is None and "INFO" in tight_fit["note"],
       "the tight-fit message is a NOTE, not a warning")
    ok(approx(tight_fit["band_usage_fraction"], 0.8),
       "band usage fraction reported (0.020 / 0.025 = 0.8), got %s"
       % tight_fit["band_usage_fraction"])

    # 35d. THE USER'S EXACT QUESTION: does asymmetric + coating actually
    #      combine? 128 +0.03/-0 -> band mean 128.015. Type II dyed on an
    #      inside/hole face machines OPEN by 2*g per diameter, g = f*t =
    #      0.3 * 0.016 = 0.0048 mm, so the pre-coat bore is 128.0246 mm.
    ok(approx(round5["band"]["dmean"], 128.015),
       "asym +0.03/-0 band mean = 128.015, got %s" % round5["band"]["dmean"])
    ok(approx(round5["target_final_dim"], 128.015),
       "the COATED target is the band mean 128.015")
    ok(approx(round5["growth_per_surface"], 0.0048),
       "Type II dyed growth g = f*t = 0.3*0.016 = 0.0048 mm, got %s"
       % round5["growth_per_surface"])
    ok(approx(round5["machined_target_dim"], 128.0246),
       "asym + coating on a hole: machine to 128.015 + 2*0.0048 = 128.0246 mm, "
       "got %s" % round5["machined_target_dim"])
    # The offset vs the MODEL decomposes into the two independent terms the user
    # asked about: +0.015 mm of band-mean targeting (the model is drawn at 128
    # nominal, the band mean is 128.015) plus +0.0096 mm of coating clearance.
    ok(approx(round5["diametral_offset"], +0.0246),
       "asym + coating combine: 0.015 mean shift + 0.0096 coating = 0.0246 mm "
       "on the diameter, got %s" % round5["diametral_offset"])
    ok(approx(round5["per_surface_offset"], +0.0123),
       "per-surface is half the diametral change, got %s"
       % round5["per_surface_offset"])
    ok(approx(round5["diametral_offset"]
              - (round5["band"]["dmean"] - 128.0), +0.0096),
       "removing the mean-shift term leaves exactly 2g of coating clearance")

    # 36. A zero-thickness (chem film) coating on a symmetric band is a no-op
    #     and never warns about coating spread.
    chem = coating_data.get_preset("chem_film_clear")
    sym_chem = tm.solve_feature(20.0, "inside", kind="diametral",
                                tol_mode="plusminus", tol_a=0.002, tol_b=0.002,
                                coating=chem, modeled_nominal=20.0,
                                machining_tol_mm=0.0)
    ok(approx(sym_chem["per_surface_offset"], 0.0)
       and sym_chem["negligible_coating"],
       "chem film on a symmetric band is dimensionally negligible")

    # 37. Symmetric on a single flat face: the face absorbs the FULL delta, and
    #     only ONE surface carries the coating spread (half the diametral one).
    sym_lin = tm.solve_feature(10.0, "outside", kind="linear_single_face",
                               tol_mode="plusminus", tol_a=0.05, tol_b=0.05,
                               coating=t3, modeled_nominal=10.0,
                               machining_tol_mm=0.0)
    ok(approx(sym_lin["per_surface_offset"], -0.025)
       and approx(sym_lin["diametral_offset"], -0.025),
       "symmetric linear face: per-surface == full delta")
    ok(approx(sym_lin["predicted_final_spread"], 0.010),
       "symmetric linear face carries half the diametral coating spread")

    # ----------------------------------------------------------------------- #
    # v0.8.0: PER-FACE NOMINAL.
    #
    # The face's own model geometry is its nominal, so the offset must be
    # nothing but "band mean shift + coating compensation" -- never a nominal
    # correction -- and an ISO grade must be looked up at THAT face's size.
    # ----------------------------------------------------------------------- #

    # 38. THE USER'S WORKED CASE: a 12.24 mm hole in a "+0.03/-0, Type II dyed"
    #     per-face set. Band [12.240, 12.270] -> mean 12.255; coating g = 0.3 *
    #     0.016 = 0.0048 mm per surface -> +2g = 0.0096 mm on the diameter ->
    #     machine to 12.2646 mm.
    t2d = coating_data.get_preset("type2_anodize_dyed")
    pf = tm.solve_perface(12.24, "inside", kind="diametral",
                          tol_mode="plusminus", tol_a=0.03, tol_b=0.0,
                          coating=t2d, machining_tol_mm=0.0)
    ok(approx(pf["band"]["dmin"], 12.24) and approx(pf["band"]["dmax"], 12.27),
       "per-face asym band is built around the MEASURED 12.24, got %s"
       % pf["band"])
    ok(approx(pf["band"]["dmean"], 12.255),
       "per-face band mean 12.255, got %s" % pf["band"]["dmean"])
    ok(approx(pf["growth_per_surface"], 0.0048),
       "Type II dyed g = 0.3*0.016 = 0.0048 mm, got %s"
       % pf["growth_per_surface"])
    ok(approx(pf["machined_target_dim"], 12.2646),
       "per-face hole 12.24 +0.03/-0 + Type II dyed -> machine 12.2646 mm, "
       "got %s" % pf["machined_target_dim"])
    ok(approx(pf["diametral_offset"], 0.0246)
       and approx(pf["per_surface_offset"], 0.0123),
       "per-face offset = 0.015 mean shift + 0.0096 coating (half per surface), "
       "got %s / %s" % (pf["diametral_offset"], pf["per_surface_offset"]))
    ok(approx(pf["perface_nominal"], 12.24),
       "the result records the per-face nominal it used")

    # 39. The SAME set on a different hole: only the absolute numbers move, the
    #     offset is identical -- that is the whole point of per-face mode.
    pf2 = tm.solve_perface(25.0, "inside", kind="diametral",
                           tol_mode="plusminus", tol_a=0.03, tol_b=0.0,
                           coating=t2d, machining_tol_mm=0.0)
    ok(approx(pf2["machined_target_dim"], 25.0246)
       and approx(pf2["per_surface_offset"], pf["per_surface_offset"]),
       "a second face in the same per-face set gets its own target but the "
       "same offset, got %s" % pf2["machined_target_dim"])

    # 40. Symmetric per-face: the band straddles the measurement, so with no
    #     coating there is NOTHING to do (mean == measured -> zero offset).
    pf_sym = tm.solve_perface(8.0, "outside", kind="diametral",
                              tol_mode="plusminus", tol_a=0.02, tol_b=0.02,
                              coating=None, machining_tol_mm=0.0)
    ok(approx(pf_sym["band"]["dmean"], 8.0) and approx(pf_sym["band"]["width"], 0.04),
       "per-face symmetric band [7.98, 8.02] about the measurement")
    ok(approx(pf_sym["per_surface_offset"], 0.0),
       "a symmetric per-face band with no coating is a no-op, got %s"
       % pf_sym["per_surface_offset"])
    pf_sym_c = tm.solve_perface(8.0, "outside", kind="diametral",
                                tol_mode="plusminus", tol_a=0.02, tol_b=0.02,
                                coating=t2d, machining_tol_mm=0.0)
    ok(approx(pf_sym_c["per_surface_offset"], -0.0048),
       "symmetric per-face + coating on an OD is pure -g per surface, got %s"
       % pf_sym_c["per_surface_offset"])

    # 41. ISO PER-FACE: the grade is evaluated at EACH FACE's own size. H7 is
    #     +0.018 over 10-18 mm but +0.021 over 18-30 mm, so one "25 H7" set
    #     covering a 12.24 and a 25.0 hole must give the two DIFFERENT bands.
    iso_small = tm.perface_band(12.24, iso_code="25 H7")
    iso_big = tm.perface_band(25.0, iso_code="25 H7")
    ok(approx(iso_small["dmin"], 12.24) and approx(iso_small["dmax"], 12.258),
       "H7 at the face's own 12.24 mm -> [12.240, 12.258], got %s" % iso_small)
    ok(approx(iso_big["dmin"], 25.0) and approx(iso_big["dmax"], 25.021),
       "H7 at the face's own 25 mm -> [25.000, 25.021], got %s" % iso_big)
    ok(not approx(iso_small["width"], iso_big["width"]),
       "two sizes in ONE per-face ISO set get different grade widths")
    # The contrast that makes the helper necessary: the normal path lets the
    # code's embedded size win, which would stamp the 25 mm band on a 12 mm hole.
    ok(approx(tm.band_from_iso(12.24, "25 H7")["dmax"], 12.261),
       "band_from_iso still honours the code's embedded size (unchanged)")
    ok(approx(tm.band_from_iso_at(12.24, "25 H7", size_mm=25.0)["dmax"], 12.261),
       "an explicit size_mm overrides the measurement, got %s"
       % tm.band_from_iso_at(12.24, "25 H7", size_mm=25.0))
    ok(approx(tm.band_from_iso_at(0.0, "25 H7")["dmax"], 0.021),
       "a non-positive base falls back to the code's embedded size for the "
       "grade lookup (the planar case), got %s" % tm.band_from_iso_at(0.0, "25 H7"))

    pf_iso = tm.solve_perface(12.24, "inside", kind="diametral",
                              iso_code="25 H7", coating=None,
                              machining_tol_mm=0.0, iso_size_mm=12.24)
    ok(approx(pf_iso["per_surface_offset"], 0.0045),
       "per-face H7 on a 12.24 hole: mean shift 0.009 -> +0.0045 per surface, "
       "got %s" % pf_iso["per_surface_offset"])

    # 42. PLANES: base 0 in the linear frame, so the band's MEAN SHIFT is the
    #     whole per-surface offset (one face absorbs the full delta).
    pf_plane = tm.solve_perface(_PLANE_BASE, "outside",
                                kind="linear_single_face",
                                tol_mode="plusminus", tol_a=0.03, tol_b=0.0,
                                coating=None, machining_tol_mm=0.0)
    ok(approx(pf_plane["band"]["dmin"], 0.0)
       and approx(pf_plane["band"]["dmax"], 0.03),
       "a per-face plane bands [0, +0.03] about its 0 base, got %s"
       % pf_plane["band"])
    ok(approx(pf_plane["per_surface_offset"], 0.015)
       and approx(pf_plane["diametral_offset"], 0.015),
       "a per-face plane moves by the band's mean shift alone, got %s"
       % pf_plane["per_surface_offset"])
    pf_plane_c = tm.solve_perface(_PLANE_BASE, "outside",
                                  kind="linear_single_face",
                                  tol_mode="plusminus", tol_a=0.03, tol_b=0.0,
                                  coating=t2d, machining_tol_mm=0.0)
    ok(approx(pf_plane_c["per_surface_offset"], 0.015 - 0.0048),
       "plane: mean shift + outside coating -g, got %s"
       % pf_plane_c["per_surface_offset"])

    # 43. COATING-ONLY per-face set: no band of its own, so the overall part
    #     tolerance is assumed AROUND THIS FACE and the offset is pure coating.
    pf_coat = tm.solve_perface(12.24, "inside", kind="diametral",
                               coating=t2d, machining_tol_mm=0.0,
                               overall_tol_mm=0.2)
    ok(approx(pf_coat["band"]["dmean"], 12.24)
       and approx(pf_coat["band"]["width"], 0.2),
       "a coating-only per-face set centres the overall band on the face")
    ok(approx(pf_coat["per_surface_offset"], 0.0048)
       and not pf_coat["banded"],
       "coating-only per-face offset is exactly +g on a hole, got %s"
       % pf_coat["per_surface_offset"])

    # 44. A zero-width per-face band (no tolerance, no overall tol) with no
    #     coating is an honest no-op rather than a raise.
    pf_zero = tm.solve_perface(12.24, "inside", kind="diametral",
                               coating=None, machining_tol_mm=0.0)
    ok(approx(pf_zero["per_surface_offset"], 0.0)
       and approx(pf_zero["band"]["width"], 0.0),
       "an empty per-face assignment produces a zero band and no offset")

    print("test_tolerance_math: %d passed, %d failed" % (_PASS, _FAIL))
    for f in _FAILURES:
        print("   FAIL: " + f)
    return _FAIL == 0


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
