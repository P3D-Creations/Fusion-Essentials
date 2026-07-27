"""Offline unit tests for coating_data (no adsk, no pytest).

Checks table integrity and the growth helpers against the research-report
numbers.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import coating_data  # noqa: E402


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


def approx(a, b, tol=1e-9):
    return abs(a - b) <= tol


def run():
    # Every preset validates and carries all required fields.
    for key, preset in coating_data.PRESETS.items():
        ok(coating_data.validate_preset(preset), "validate failed: %s" % key)
        ok(preset["key"] == key, "key mismatch: %s" % key)
        ok(0.0 <= preset["buildup_fraction"] <= 1.0, "f range: %s" % key)

    # Expected presence of all researched presets + custom templates.
    expect_keys = {
        "type1_anodize", "type2_anodize", "type2_anodize_dyed",
        "type3_anodize", "type3_anodize_dyed", "electroless_nickel",
        "chem_film_gold", "chem_film_clear", "powder_coat",
        "custom_anodize", "custom_plating",
    }
    ok(set(coating_data.PRESETS.keys()) == expect_keys,
       "preset key set mismatch: %s" % sorted(coating_data.PRESETS.keys()))

    # --- Spot-check transcribed constants vs the report ----------------- #
    t2 = coating_data.get_preset("type2_anodize")
    ok(approx(t2["thickness_um"], 7.6), "type2 thickness")
    ok(approx(t2["buildup_fraction"], 0.30), "type2 f=0.30 (NOT MIL 0.5)")

    t3 = coating_data.get_preset("type3_anodize")
    ok(approx(t3["thickness_um"], 50.0), "type3 thickness 50")
    ok(approx(t3["buildup_fraction"], 0.50), "type3 f=0.50")

    en = coating_data.get_preset("electroless_nickel")
    ok(approx(en["buildup_fraction"], 1.0), "EN f=1.0")

    pc = coating_data.get_preset("powder_coat")
    ok(approx(pc["thickness_um"], 70.0) and approx(pc["buildup_fraction"], 1.0),
       "powder 70um f=1.0")

    # Chem films flagged zero-thickness / negligible.
    ok(coating_data.get_preset("chem_film_gold")["is_zero_thickness"],
       "chem_film_gold zero-thickness flag")
    ok(coating_data.get_preset("chem_film_clear")["is_zero_thickness"],
       "chem_film_clear zero-thickness flag")

    # --- Growth helper: Type III worked example ------------------------- #
    # t=50 +/-10, f=0.50 +/-0.05: nominal g=25, max=0.55*60=33, min=0.45*40=18.
    g, gmin, gmax = coating_data.growth_per_surface_um(t3)
    ok(approx(g, 25.0), "type3 nominal g=25um got %s" % g)
    ok(approx(gmax, 33.0), "type3 max g=33um got %s" % gmax)
    ok(approx(gmin, 18.0), "type3 min g=18um got %s" % gmin)

    # Diametral growth is 2x per-surface.
    dg, _, _ = coating_data.diametral_growth_um(t3)
    ok(approx(dg, 50.0), "type3 diametral nominal=50um got %s" % dg)

    # Type II: nominal g = 0.30*7.6 = 2.28 um (per-surface).
    g2, _, _ = coating_data.growth_per_surface_um(t2)
    ok(approx(g2, 2.28), "type2 nominal g=2.28um got %s" % g2)

    # EN: f=1.0 so g = t exactly (25um), no buildup uncertainty spread on f.
    gen, genmin, genmax = coating_data.growth_per_surface_um(en)
    ok(approx(gen, 25.0), "EN nominal g=25um got %s" % gen)
    ok(approx(genmax, 30.0), "EN max g=30um (30*1.0) got %s" % genmax)
    ok(approx(genmin, 20.0), "EN min g=20um got %s" % genmin)

    # Thickness-tol diametral spread (A2): full diametral range = 4*f*t_tol.
    # type3 = 4*0.5*10 = 20 um.
    ok(approx(coating_data.thickness_tol_diametral_spread_um(t3), 20.0),
       "type3 tol spread 4*f*t_tol = 20um")
    # EN: 4*1.0*5 = 20 um.
    ok(approx(coating_data.thickness_tol_diametral_spread_um(en), 20.0),
       "EN tol spread 4*f*t_tol = 20um")

    # make_custom validation.
    cust = coating_data.make_custom(30.0, 5.0, 5.0, 0.4, 0.1, name="X")
    ok(coating_data.validate_preset(cust), "make_custom valid")
    try:
        coating_data.make_custom(10.0, 1.0, 1.0, 1.5)  # f > 1
        ok(False, "make_custom should reject f>1")
    except ValueError:
        ok(True, "make_custom rejects f>1")

    print("test_coating_data: %d passed, %d failed" % (_PASS, _FAIL))
    for f in _FAILURES:
        print("   FAIL: " + f)
    return _FAIL == 0


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
