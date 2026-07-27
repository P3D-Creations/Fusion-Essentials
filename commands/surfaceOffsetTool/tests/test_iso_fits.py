"""Offline unit tests for iso_fits (no adsk, no pytest).

Every expected value below is a PUBLISHED ISO 286 limit deviation. Each assert
cites the fit. Deviations compared in micrometres (um) to avoid float noise.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import iso_fits  # noqa: E402


_PASS = 0
_FAIL = 0
_FAILURES = []


def _dev_um(code):
    """Return (lower_um, upper_um) rounded ints for a fit code."""
    lo_mm, hi_mm = iso_fits.limits_mm(0, code)
    return (round(lo_mm * 1000.0), round(hi_mm * 1000.0))


def check(code, exp_lo_um, exp_hi_um):
    global _PASS, _FAIL
    lo, hi = _dev_um(code)
    if lo == exp_lo_um and hi == exp_hi_um:
        _PASS += 1
    else:
        _FAIL += 1
        _FAILURES.append("%-9s expected (%+d, %+d) um  got (%+d, %+d) um"
                         % (code, exp_lo_um, exp_hi_um, lo, hi))


def check_it(grade, nominal, exp_um):
    global _PASS, _FAIL
    got = round(iso_fits.it_grade_um(grade, nominal))
    if got == exp_um:
        _PASS += 1
    else:
        _FAIL += 1
        _FAILURES.append("IT%d @ %gmm expected %d um got %d um"
                         % (grade, nominal, exp_um, got))


def run():
    # --- Published fit deviations (lower_um, upper_um) ------------------- #
    # Holes
    check("25 H7", 0, 21)      # classic reference: +0 / +0.021
    check("50 H8", 0, 39)      # IT8 @ 30-50? 50 in 30-50 -> 39 um
    check("25 K7", -15, 6)     # transition, delta rule: +6 / -15
    check("25 M7", -21, 0)     # delta rule: 0 / -0.021
    check("25 N7", -28, -7)    # delta rule: -7 / -0.028
    check("25 P7", -35, -14)   # delta rule (P, grade<=7): -14 / -0.035
    check("25 G7", 7, 28)      # general rule hole G: +7 / +0.028
    check("25 F8", 20, 53)     # hole F8: +20 / +0.053
    # Shafts
    check("25 g6", -20, -7)    # -0.007 / -0.020
    check("40 js6", -8, 8)     # symmetric +/-0.008
    check("60 p6", 32, 51)     # +0.032 / +0.051
    check("40 f7", -50, -25)   # -0.025 / -0.050
    check("30 h7", -21, 0)     # h shaft es=0: 0 / -0.021
    check("25 s6", 35, 48)     # interference: +0.035 / +0.048
    check("25 r6", 28, 41)     # interference: +0.028 / +0.041
    check("60 s6", 53, 72)     # subdivided step 50-65: +0.053 / +0.072
    check("50 s6", 43, 59)     # 50mm is in "over 30 up to 50": +0.043 / +0.059
    check("100 h6", -22, 0)    # h6 @ 80-120: 0 / -0.022
    check("25 k6", 2, 15)      # +0.002 / +0.015
    check("25 m6", 8, 21)      # +0.008 / +0.021
    check("25 n6", 15, 28)     # +0.015 / +0.028

    # --- A6: table-of-record fundamental deviations (e/f/m/n) ----------- #
    # es(e) @ (315,400] = -125 um.  e9 @ 350: IT9=140 -> (-265, -125).
    check("350 e9", -265, -125)
    # ei(n) @ (80,120] = +23 um.    n6 @ 100: IT6=22 -> (+23, +45).
    check("100 n6", 23, 45)
    # ei(m) @ (0,3] = +2 um (formula IT7-IT6 gave 4). m6 @ 2: IT6=6 -> (+2, +8).
    check("2 m6", 2, 8)
    # es(f) @ (180,250] = -50 um (formula ran 1 um high). f7 @ 200: IT7=46.
    check("200 f7", -96, -50)

    # --- Standard IT grade widths (published) --------------------------- #
    check_it(7, 25, 21)        # IT7 @ 18-30
    check_it(6, 25, 13)        # IT6 @ 18-30
    check_it(6, 40, 16)        # IT6 @ 30-50
    check_it(6, 60, 19)        # IT6 @ 50-80
    check_it(7, 60, 30)        # IT7 @ 50-80
    check_it(8, 25, 33)        # IT8 @ 18-30
    check_it(9, 25, 52)        # IT9 @ 18-30
    check_it(5, 25, 9)         # IT5 @ 18-30
    check_it(7, 3, 10)         # IT7 @ 0-3 (published table)
    check_it(10, 25, 84)       # IT10 @ 18-30

    # --- A6: table-of-record IT values the formula got wrong ------------- #
    check_it(6, 4, 8)          # IT6 @ (3,6]   = 8   (formula gave 7)
    check_it(7, 8, 15)         # IT7 @ (6,10]  = 15  (formula gave 14)
    check_it(7, 12, 18)        # IT7 @ (10,18] = 18  (formula gave 17)
    check_it(11, 450, 400)     # IT11 @ (400,500] = 400 (formula gave 389)
    check_it(6, 200, 29)       # IT6 @ (180,250] = 29
    check_it(12, 25, 210)      # IT12 @ 18-30 = 210

    # --- Parsing robustness --------------------------------------------- #
    global _PASS, _FAIL
    try:
        n, letter, grade, is_hole = iso_fits.parse_fit("25H7")
        assert n == 25.0 and letter == "H" and grade == 7 and is_hole
        n2, l2, g2, h2 = iso_fits.parse_fit("40 js6")
        assert l2 == "js" and not h2
        _PASS += 1
    except AssertionError:
        _FAIL += 1
        _FAILURES.append("parse_fit robustness failed")

    print("test_iso_fits: %d passed, %d failed" % (_PASS, _FAIL))
    for f in _FAILURES:
        print("   FAIL: " + f)
    return _FAIL == 0


if __name__ == "__main__":
    ok = run()
    sys.exit(0 if ok else 1)
