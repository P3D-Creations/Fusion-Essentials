"""ISO 286-1 limits & fits (PURE module -- no adsk imports).

Computes limit deviations for an ISO fit code (e.g. "25 H7", "60 p6") for
nominal sizes 0 < D <= 500 mm.

SCOPE
-----
* Standard tolerance grades IT1..IT18 (IT5..IT13 fully exercised by tests).
* Hole fundamental deviations : H, G, F, E, D, JS, K, M, N, P, R, S.
* Shaft fundamental deviations: h, g, f, e, d, js, k, m, n, p, r, s.

METHOD (documented so the math board can audit every number)
------------------------------------------------------------
1. Standard tolerance IT (ISO 286-1), for 3 < D <= 500 mm:
       i = 0.45 * D**(1/3) + 0.001 * D            [tolerance unit, um]
       IT(grade) = IT_MULTIPLIER[grade] * i       [rounded to whole um]
   where D is the GEOMETRIC MEAN of the size-step limits (D = sqrt(lo*hi)),
   and the grade multipliers follow the ISO R5 series 7,10,16,25,40,64,100,...
   The 0 < D <= 3 mm step is irregular in the standard and is provided by the
   published IT_0_3 table rather than the formula.

2. Fundamental (basic) deviations, ISO 286-1:
   Shafts a..h use the upper deviation es (0 or negative); shafts j..zc use the
   lower deviation ei (0 or positive). Clean closed-form formulas are used where
   they reproduce the published tables exactly:
       es(g) = -2.5 * D**0.34      es(f) = -5.5 * D**0.41
       es(e) = -11  * D**0.41      es(h) = 0
       ei(k) = +0.6 * D**(1/3)   (grades IT4..IT7 only; else 0)
       ei(m) = +(IT7 - IT6)        ei(n) = +5 * D**0.34
   The letters where the standard's published values deviate from a simple
   formula rounding (d, and the interference range p, r, s) are TABLE-based,
   transcribed from ISO 286-2. See _FUND_DEV_TABLE.

3. Hole deviations are derived from the corresponding shaft deviation:
   * A..H : general rule, EI(hole) = -es(shaft, same letter). (H => EI = 0.)
   * JS   : symmetric, +/- IT/2.
   * K..S : special ("delta") rule,
                ES(hole) = -ei(shaft, same letter) + delta
            delta = IT(grade) - IT(grade-1), applied for K,M,N up to grade IT8
            and for P..ZC up to grade IT7; otherwise delta = 0.
   In every case the second limit is filled in with the IT width.

SIGN / RETURN CONVENTION
------------------------
limits_mm(nominal, code) returns (lower_offset_mm, upper_offset_mm): SIGNED
offsets from the nominal size, in millimetres, with lower <= upper.
    e.g. 25 H7 -> (0.000, +0.021);  25 g6 -> (-0.020, -0.007).

VERIFIED against published ISO tables (see tests/test_iso_fits.py):
    25 H7  = +0.000 / +0.021      25 g6  = -0.020 / -0.007
    40 js6 = -0.008 / +0.008      60 p6  = +0.032 / +0.051
    25 K7  = -0.015 / +0.006      25 N7  = -0.028 / -0.007
    25 M7  = -0.021 / +0.000      40 f7  = -0.050 / -0.025
    25 s6  = +0.035 / +0.048      50 H8  = +0.000 / +0.039
"""

import math


# --------------------------------------------------------------------------- #
# Size steps and tolerance-unit machinery.
# --------------------------------------------------------------------------- #

# Standard 13 IT size steps (over, up_to] in mm, for 0 < D <= 500.
_STD_STEPS = [
    (0.0, 3.0), (3.0, 6.0), (6.0, 10.0), (10.0, 18.0), (18.0, 30.0),
    (30.0, 50.0), (50.0, 80.0), (80.0, 120.0), (120.0, 180.0),
    (180.0, 250.0), (250.0, 315.0), (315.0, 400.0), (400.0, 500.0),
]

# IT grade multipliers, in units of the tolerance unit i (ISO 286-1, IT5..IT18).
_IT_MULT = {
    5: 7, 6: 10, 7: 16, 8: 25, 9: 40, 10: 64, 11: 100, 12: 160,
    13: 250, 14: 400, 15: 640, 16: 1000, 17: 1600, 18: 2500,
}

# Published IT values (um) for the irregular first step 0 < D <= 3 mm.
_IT_0_3 = {
    1: 0.8, 2: 1.2, 3: 2.0, 4: 3.0, 5: 4.0, 6: 6.0, 7: 10.0, 8: 14.0,
    9: 25.0, 10: 40.0, 11: 60.0, 12: 100.0, 13: 140.0, 14: 250.0,
    15: 400.0, 16: 600.0, 17: 1000.0, 18: 1400.0,
}

# Published IT4 values (um) per standard step -- needed for the delta rule at
# grade IT5 (delta = IT5 - IT4). IT4 is outside the i-multiplier regime.
_IT4 = {
    (0.0, 3.0): 3.0, (3.0, 6.0): 4.0, (6.0, 10.0): 4.0, (10.0, 18.0): 5.0,
    (18.0, 30.0): 6.0, (30.0, 50.0): 7.0, (50.0, 80.0): 8.0,
    (80.0, 120.0): 10.0, (120.0, 180.0): 12.0, (180.0, 250.0): 14.0,
    (250.0, 315.0): 16.0, (315.0, 400.0): 18.0, (400.0, 500.0): 20.0,
}

# --------------------------------------------------------------------------- #
# Published ISO 286-1 standard tolerance grade table (um). Rows are IT1..IT18;
# each row is aligned to _STD_STEPS (13 size steps, over->up_to). These are the
# TABLE-of-record values (they supersede the i-formula, which is retained only as
# a fallback for grades not tabulated). Transcribed from ISO 286-1.
# --------------------------------------------------------------------------- #
_IT_ROWS = {
    1:  [0.8, 1, 1, 1.2, 1.5, 1.5, 2, 2.5, 3.5, 4.5, 6, 7, 8],
    2:  [1.2, 1.5, 1.5, 2, 2.5, 2.5, 3, 4, 5, 7, 8, 9, 10],
    3:  [2, 2.5, 2.5, 3, 4, 4, 5, 6, 8, 10, 12, 13, 15],
    4:  [3, 4, 4, 5, 6, 7, 8, 10, 12, 14, 16, 18, 20],
    5:  [4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23, 25, 27],
    6:  [6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32, 36, 40],
    7:  [10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63],
    8:  [14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97],
    9:  [25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155],
    10: [40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250],
    11: [60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400],
    12: [100, 120, 150, 180, 210, 250, 300, 350, 400, 460, 520, 570, 630],
    13: [140, 180, 220, 270, 330, 390, 460, 540, 630, 720, 810, 890, 970],
    14: [250, 300, 360, 430, 520, 620, 740, 870, 1000, 1150, 1300, 1400, 1550],
    15: [400, 480, 580, 700, 840, 1000, 1200, 1400, 1600, 1850, 2100, 2300, 2500],
    16: [600, 750, 900, 1100, 1300, 1600, 1900, 2200, 2500, 2900, 3200, 3600, 4000],
    17: [1000, 1200, 1500, 1800, 2100, 2500, 3000, 3500, 4000, 4600, 5200, 5700, 6300],
    18: [1400, 1800, 2200, 2700, 3300, 3900, 4600, 5400, 6300, 7200, 8100, 8900, 9700],
}


def _step_index(lo, hi):
    """Index of the (lo, hi] step in _STD_STEPS, or None."""
    try:
        return _STD_STEPS.index((lo, hi))
    except ValueError:
        return None


def _it_from_table(grade, lo, hi):
    """Published IT value (um) for a grade+step, or None if not tabulated."""
    row = _IT_ROWS.get(grade)
    if row is None:
        return None
    idx = _step_index(lo, hi)
    if idx is None or idx >= len(row):
        return None
    return float(row[idx])


def _round_iso(x):
    """Round to nearest whole um, half away from zero (ISO tolerance rounding).

    Python's built-in round() uses banker's rounding, which does not match the
    ISO tables; this helper rounds 0.5 away from zero.
    """
    if x >= 0:
        return math.floor(x + 0.5)
    return math.ceil(x - 0.5)


def _find_step(nominal_mm):
    """Return the (lo, hi] standard step tuple containing ``nominal_mm``."""
    if nominal_mm <= 0 or nominal_mm > 500.0:
        raise ValueError("nominal size must satisfy 0 < D <= 500 mm (got %r)"
                         % nominal_mm)
    for lo, hi in _STD_STEPS:
        if lo < nominal_mm <= hi:
            return (lo, hi)
    raise ValueError("no ISO size step for %r mm" % nominal_mm)


def _geo_mean(nominal_mm):
    """Geometric mean D (mm) of the size step containing ``nominal_mm``.

    For the first step (0, 3] the standard uses sqrt(1*3); callers that need IT
    for this step use the published _IT_0_3 table instead of the formula, but
    fundamental-deviation formulas fall back to this value.
    """
    lo, hi = _find_step(nominal_mm)
    if lo == 0.0:
        return math.sqrt(1.0 * hi)   # convention for the first step
    return math.sqrt(lo * hi)


def tolerance_unit_i(nominal_mm):
    """ISO 286-1 tolerance unit i (um) for the step containing nominal_mm."""
    d = _geo_mean(nominal_mm)
    return 0.45 * (d ** (1.0 / 3.0)) + 0.001 * d


def it_grade_um(grade, nominal_mm):
    """Standard tolerance IT value (um) for ``grade`` at ``nominal_mm``.

    Prefers the published ISO 286-1 table (_IT_ROWS, grades IT1..IT18 across all
    13 size steps) so the returned value matches the standard exactly. The
    i-formula is retained only as a FALLBACK for grades not tabulated.
    """
    lo, hi = _find_step(nominal_mm)
    tabled = _it_from_table(grade, lo, hi)
    if tabled is not None:
        return tabled
    # Fallbacks (grades outside the published table).
    if lo == 0.0:
        if grade not in _IT_0_3:
            raise ValueError("grade IT%s unsupported for 0<D<=3 step" % grade)
        return _IT_0_3[grade]
    if grade == 4:
        return _IT4[(lo, hi)]
    if grade not in _IT_MULT:
        raise ValueError("unsupported IT grade IT%s (supported 5..18)" % grade)
    return float(_round_iso(_IT_MULT[grade] * tolerance_unit_i(nominal_mm)))


# --------------------------------------------------------------------------- #
# Fundamental (basic) deviations.
#
# Table-based letters (transcribed from ISO 286-2). Values are the shaft
# fundamental deviation in um:
#   * es(d) is negative (upper deviation of an 'd' shaft), 13 standard steps.
#   * ei(p/r/s) is positive (lower deviation); p uses standard steps, r and s
#     subdivide several steps as the standard does. Keys are (over, up_to] mm.
# --------------------------------------------------------------------------- #

_ES_D = {
    (0.0, 3.0): -20.0, (3.0, 6.0): -30.0, (6.0, 10.0): -40.0,
    (10.0, 18.0): -50.0, (18.0, 30.0): -65.0, (30.0, 50.0): -80.0,
    (50.0, 80.0): -100.0, (80.0, 120.0): -120.0, (120.0, 180.0): -145.0,
    (180.0, 250.0): -170.0, (250.0, 315.0): -190.0, (315.0, 400.0): -210.0,
    (400.0, 500.0): -230.0,
}

# ei for shaft 'p' (positive), standard 13 steps.
_EI_P = {
    (0.0, 3.0): 6.0, (3.0, 6.0): 12.0, (6.0, 10.0): 15.0, (10.0, 18.0): 18.0,
    (18.0, 30.0): 22.0, (30.0, 50.0): 26.0, (50.0, 80.0): 32.0,
    (80.0, 120.0): 37.0, (120.0, 180.0): 43.0, (180.0, 250.0): 50.0,
    (250.0, 315.0): 56.0, (315.0, 400.0): 62.0, (400.0, 500.0): 68.0,
}

# ei for shaft 'r' (positive), subdivided steps per ISO 286-2.
_EI_R = {
    (0.0, 3.0): 10.0, (3.0, 6.0): 15.0, (6.0, 10.0): 19.0, (10.0, 18.0): 23.0,
    (18.0, 30.0): 28.0, (30.0, 50.0): 34.0, (50.0, 65.0): 41.0,
    (65.0, 80.0): 43.0, (80.0, 100.0): 51.0, (100.0, 120.0): 54.0,
    (120.0, 140.0): 63.0, (140.0, 160.0): 65.0, (160.0, 180.0): 68.0,
    (180.0, 200.0): 77.0, (200.0, 225.0): 80.0, (225.0, 250.0): 84.0,
    (250.0, 280.0): 94.0, (280.0, 315.0): 98.0, (315.0, 355.0): 108.0,
    (355.0, 400.0): 114.0, (400.0, 450.0): 126.0, (450.0, 500.0): 132.0,
}

# ei for shaft 's' (positive), subdivided steps per ISO 286-2.
_EI_S = {
    (0.0, 3.0): 14.0, (3.0, 6.0): 19.0, (6.0, 10.0): 23.0, (10.0, 18.0): 28.0,
    (18.0, 30.0): 35.0, (30.0, 50.0): 43.0, (50.0, 65.0): 53.0,
    (65.0, 80.0): 59.0, (80.0, 100.0): 71.0, (100.0, 120.0): 79.0,
    (120.0, 140.0): 92.0, (140.0, 160.0): 100.0, (160.0, 180.0): 108.0,
    (180.0, 200.0): 122.0, (200.0, 225.0): 130.0, (225.0, 250.0): 140.0,
    (250.0, 280.0): 158.0, (280.0, 315.0): 170.0, (315.0, 355.0): 190.0,
    (355.0, 400.0): 208.0, (400.0, 450.0): 232.0, (450.0, 500.0): 252.0,
}


# Published shaft fundamental deviations (um), transcribed from ISO 286-1/-2,
# replacing the closed-form approximations that drifted 1-2 um from the tables.
#   es(e), es(f) are UPPER deviations (negative); ei(m), ei(n) are LOWER
#   deviations (positive). Standard 13 steps.
_ES_E = {
    (0.0, 3.0): -14.0, (3.0, 6.0): -20.0, (6.0, 10.0): -25.0,
    (10.0, 18.0): -32.0, (18.0, 30.0): -40.0, (30.0, 50.0): -50.0,
    (50.0, 80.0): -60.0, (80.0, 120.0): -72.0, (120.0, 180.0): -85.0,
    (180.0, 250.0): -100.0, (250.0, 315.0): -110.0, (315.0, 400.0): -125.0,
    (400.0, 500.0): -135.0,
}
_ES_F = {
    (0.0, 3.0): -6.0, (3.0, 6.0): -10.0, (6.0, 10.0): -13.0,
    (10.0, 18.0): -16.0, (18.0, 30.0): -20.0, (30.0, 50.0): -25.0,
    (50.0, 80.0): -30.0, (80.0, 120.0): -36.0, (120.0, 180.0): -43.0,
    (180.0, 250.0): -50.0, (250.0, 315.0): -56.0, (315.0, 400.0): -62.0,
    (400.0, 500.0): -68.0,
}
_EI_M = {
    (0.0, 3.0): 2.0, (3.0, 6.0): 4.0, (6.0, 10.0): 6.0, (10.0, 18.0): 7.0,
    (18.0, 30.0): 8.0, (30.0, 50.0): 9.0, (50.0, 80.0): 11.0,
    (80.0, 120.0): 13.0, (120.0, 180.0): 15.0, (180.0, 250.0): 17.0,
    (250.0, 315.0): 20.0, (315.0, 400.0): 21.0, (400.0, 500.0): 23.0,
}
_EI_N = {
    (0.0, 3.0): 4.0, (3.0, 6.0): 8.0, (6.0, 10.0): 10.0, (10.0, 18.0): 12.0,
    (18.0, 30.0): 15.0, (30.0, 50.0): 17.0, (50.0, 80.0): 20.0,
    (80.0, 120.0): 23.0, (120.0, 180.0): 27.0, (180.0, 250.0): 31.0,
    (250.0, 315.0): 34.0, (315.0, 400.0): 37.0, (400.0, 500.0): 40.0,
}


def _lookup_stepped(table, nominal_mm):
    """Look up a value in a (lo, hi] -> value table for the interference letters."""
    if nominal_mm <= 0 or nominal_mm > 500.0:
        raise ValueError("nominal size must satisfy 0 < D <= 500 mm")
    for (lo, hi), val in table.items():
        if lo < nominal_mm <= hi:
            return val
    raise ValueError("no table entry for %r mm" % nominal_mm)


def _try_stepped(table, nominal_mm):
    """Like _lookup_stepped but returns None instead of raising (fallback hook)."""
    try:
        return _lookup_stepped(table, nominal_mm)
    except Exception:
        return None


# Which shaft letters delta-adjust holes, and up to which grade delta applies.
_DELTA_MAX_GRADE = {
    "k": 8, "m": 8, "n": 8,
    "p": 7, "r": 7, "s": 7,
}


def shaft_fundamental_dev_um(letter, grade, nominal_mm):
    """Fundamental deviation of a SHAFT (um).

    Returns es (0 or negative) for a..h, ei (0 or positive) for j..s. The value
    is the deviation NEAREST the zero line; the opposite limit is added using
    the IT width by limits_mm().
    """
    d = _geo_mean(nominal_mm)
    if letter == "h":
        return 0.0
    if letter == "g":
        return -2.5 * (d ** 0.34)
    if letter == "f":
        # Published table (falls back to the closed form only outside 0<D<=500).
        v = _try_stepped(_ES_F, nominal_mm)
        return v if v is not None else -5.5 * (d ** 0.41)
    if letter == "e":
        v = _try_stepped(_ES_E, nominal_mm)
        return v if v is not None else -11.0 * (d ** 0.41)
    if letter == "d":
        return _ES_D[_find_step(nominal_mm)]
    if letter == "k":
        # ei = +0.6 * cube_root(D) for grades IT4..IT7, else 0.
        if 4 <= grade <= 7:
            return 0.6 * (d ** (1.0 / 3.0))
        return 0.0
    if letter == "m":
        v = _try_stepped(_EI_M, nominal_mm)
        # Fallback: ei(m) = IT7 - IT6 (drifts 1 um on small steps vs the table).
        return v if v is not None else (it_grade_um(7, nominal_mm)
                                        - it_grade_um(6, nominal_mm))
    if letter == "n":
        v = _try_stepped(_EI_N, nominal_mm)
        return v if v is not None else 5.0 * (d ** 0.34)
    if letter == "p":
        return _lookup_stepped(_EI_P, nominal_mm)
    if letter == "r":
        return _lookup_stepped(_EI_R, nominal_mm)
    if letter == "s":
        return _lookup_stepped(_EI_S, nominal_mm)
    raise ValueError("unsupported shaft letter %r" % letter)


def _shaft_dev_rounded(letter, grade, nominal_mm):
    """Shaft fundamental deviation rounded to whole um (table values pass through)."""
    return float(_round_iso(shaft_fundamental_dev_um(letter, grade, nominal_mm)))


# --------------------------------------------------------------------------- #
# Fit-code parsing and limit computation.
# --------------------------------------------------------------------------- #

_HOLE_LETTERS = set("HGFEDKMNPRS")           # plus "JS" handled specially
_SHAFT_LETTERS = set("hgfedkmnprs")          # plus "js" handled specially


def parse_fit(code):
    """Parse an ISO fit code into (nominal_mm, letter, grade, is_hole).

    Accepts forms like "25 H7", "25H7", "60 p6", "40 js6" (case decides
    hole vs shaft: UPPER = hole, lower = shaft). Returns:
        nominal_mm : float
        letter     : "H".."S" (holes) or "h".."s" (shafts), or "JS"/"js"
        grade      : int IT grade
        is_hole    : bool
    """
    if not isinstance(code, str):
        raise ValueError("fit code must be a string")
    s = code.strip().replace("  ", " ")
    # Split leading numeric size from the fit symbol.
    i = 0
    while i < len(s) and (s[i].isdigit() or s[i] in ".+-"):
        i += 1
    size_part = s[:i].strip()
    sym = s[i:].strip()
    if not size_part or not sym:
        raise ValueError("cannot parse fit code %r" % code)
    nominal = float(size_part)

    # Trailing digits are the grade; leading alphabetic run is the letter code.
    j = 0
    while j < len(sym) and sym[j].isalpha():
        j += 1
    letters = sym[:j]
    grade_part = sym[j:]
    if not letters or not grade_part:
        raise ValueError("cannot parse fit symbol %r" % sym)
    grade = int(grade_part)

    up = letters.upper()
    if up == "JS":
        is_hole = letters == "JS"          # "JS" hole, "js" shaft
        return (nominal, "JS" if is_hole else "js", grade, is_hole)

    if len(letters) != 1:
        raise ValueError("unsupported multi-letter fit symbol %r" % letters)
    is_hole = letters.isupper()
    if is_hole and up not in _HOLE_LETTERS:
        raise ValueError("unsupported hole letter %r" % letters)
    if (not is_hole) and letters not in _SHAFT_LETTERS:
        raise ValueError("unsupported shaft letter %r" % letters)
    return (nominal, letters, grade, is_hole)


def deviations_um(nominal_mm, letter, grade, is_hole):
    """Return (lower_dev_um, upper_dev_um) SIGNED, lower <= upper.

    This is the single computational core; limits_mm() just converts to mm and
    adds the nominal.
    """
    it = it_grade_um(grade, nominal_mm)

    # --- Symmetric JS / js ------------------------------------------------- #
    if letter in ("JS", "js"):
        half = it / 2.0
        return (-half, +half)

    if is_hole:
        up = letter.upper()
        low = up.lower()
        if up == "H":
            # EI = 0, ES = +IT.
            return (0.0, it)
        if up in ("G", "F", "E", "D"):
            # General rule: EI(hole) = -es(shaft), ES = EI + IT.
            es = _shaft_dev_rounded(low, grade, nominal_mm)   # <= 0
            ei = -es                                          # >= 0
            return (ei, ei + it)
        if up in ("K", "M", "N", "P", "R", "S"):
            # Special (delta) rule: ES(hole) = -ei(shaft) + delta.
            ei_shaft = _shaft_dev_rounded(low, grade, nominal_mm)  # >= 0
            delta = 0.0
            if grade <= _DELTA_MAX_GRADE[low]:
                delta = it_grade_um(grade, nominal_mm) - it_grade_um(grade - 1,
                                                                     nominal_mm)
            es = -ei_shaft + delta
            ei = es - it
            return (ei, es)
        raise ValueError("unsupported hole letter %r" % letter)

    # --- Shafts ------------------------------------------------------------ #
    if letter in ("a", "b", "c", "d", "e", "f", "g", "h"):
        es = _shaft_dev_rounded(letter, grade, nominal_mm)    # <= 0
        return (es - it, es)
    if letter in ("k", "m", "n", "p", "r", "s"):
        ei = _shaft_dev_rounded(letter, grade, nominal_mm)    # >= 0
        return (ei, ei + it)
    raise ValueError("unsupported shaft letter %r" % letter)


def limits_um(nominal_mm, code):
    """(lower_offset_um, upper_offset_um) signed deviations for ``code``."""
    nominal, letter, grade, is_hole = parse_fit(code) if isinstance(code, str) \
        else code
    if isinstance(code, str):
        nominal_mm = nominal
    return deviations_um(nominal_mm, letter, grade, is_hole)


def limits_mm(nominal_mm, code):
    """(lower_offset_mm, upper_offset_mm) signed deviations for ``code``.

    ``code`` may be a string ("25 H7"); its embedded size overrides nominal_mm.
    Example: limits_mm(0, "25 H7") -> (0.0, 0.021).
    """
    if isinstance(code, str):
        nominal_mm, letter, grade, is_hole = parse_fit(code)
    else:
        letter, grade, is_hole = code
    lo_um, hi_um = deviations_um(nominal_mm, letter, grade, is_hole)
    return (lo_um / 1000.0, hi_um / 1000.0)


def dims_mm(nominal_mm, code):
    """Absolute (min_dim_mm, max_dim_mm) for a fit code.

    Example: dims_mm(0, "25 H7") -> (25.0, 25.021).
    """
    if isinstance(code, str):
        nominal_mm = parse_fit(code)[0]
    lo, hi = limits_mm(nominal_mm, code)
    return (nominal_mm + lo, nominal_mm + hi)
