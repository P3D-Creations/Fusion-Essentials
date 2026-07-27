"""Tolerance & coating compensation math (PURE module -- no adsk imports).

This is the math core the whole tool leans on. Read the SIGN CONVENTIONS block
below before touching anything: every sign in this file follows it, and the
coating direction is encoded in EXACTLY ONE place (COATING_DIRECTION).

=============================================================================
SIGN CONVENTIONS  (the single source of truth)
=============================================================================
Per-surface offset sign (applies to every offset this module returns):

    positive offset  = surface moves OUTWARD, AWAY from the solid's material
                       => it ADDS material / GROWS the solid at that surface.
    negative offset  = surface moves INWARD, INTO the solid
                       => it REMOVES material / SHRINKS the solid at that surface.

This is a per-face RADIAL/normal convention. For a cylindrical feature the
DIAMETRAL change is 2x the per-surface (radial) offset, because both walls move.

Worked examples (keep these in mind; the tests assert them):

  (A) A hole (INSIDE feature) that must end up LARGER after machining:
      per-surface offset = +g (each wall moves outward => bore opens up).
      diametral change   = +2g. A 130.000 mm bore with g such that 2g = 0.100
      becomes 130.100 mm -- NOT 0.100 mm. (Offsets are RELATIVE deltas.)

  (B) An OD / boss (OUTSIDE feature) that must end up SMALLER before coating:
      per-surface offset = -g (each wall moves inward => OD shrinks).
      diametral change   = -2g.

=============================================================================
COATING DIRECTION  (encoded ONCE, in COATING_DIRECTION below)
=============================================================================
A coating grows every surface OUTWARD by g = f*t. To land ON the target AFTER
coating, we machine so the pre-coat surface is offset the OPPOSITE way for
outside features and the SAME way (open it up) for inside features:

    INSIDE  features (holes, pockets, slots): the coating grows inward and
      eats the bore, so we must machine the bore BIGGER pre-coat. The surface
      moves OUTWARD  => machining offset = +g   (bore diametrally +2g).
    OUTSIDE features (ODs, bosses, outer walls): the coating grows outward and
      fattens the part, so we machine it SMALLER pre-coat. The surface moves
      INWARD         => machining offset = -g   (OD diametrally -2g).

That inside=+ / outside=- rule is stored ONLY in COATING_DIRECTION. Nothing
else in the codebase is allowed to hard-code the inside/outside sign; everyone
calls coating_compensation() / machining_target(). This makes it impossible to
get the direction backwards in one module and right in another.
=============================================================================
"""

try:
    # Normal in-package import (Fusion runtime).
    from . import coating_data
except ImportError:  # pragma: no cover - offline flat-import fallback for tests
    import coating_data


# --------------------------------------------------------------------------- #
# THE single source of truth for coating direction.
# Maps feature side -> sign applied to the (positive) per-surface growth g to
# get the per-surface MACHINING offset (positive = outward, per SIGN CONVENTIONS).
# --------------------------------------------------------------------------- #
COATING_DIRECTION = {
    "inside": +1.0,    # holes/pockets: open the surface outward pre-coat (+g)
    "outside": -1.0,   # ODs/bosses: pull the surface inward pre-coat (-g)
}

FEATURE_SIDES = tuple(COATING_DIRECTION.keys())

# Default assumed machining tolerance band (diametral / linear, mm) used for the
# tolerance-exceeded warning math when the shop capability is not otherwise
# supplied. +/-0.05 mm total 0.10 mm is a common general machining assumption.
DEFAULT_MACHINING_TOL_MM = 0.10

# Default overall part tolerance (full band, mm) for features with no explicit
# tolerance set. +/-0.1 mm -> full band 0.2 mm.
DEFAULT_OVERALL_TOL_MM = 0.20

# Floating point comparison epsilon (mm).
EPS = 1e-9


# --------------------------------------------------------------------------- #
# Unit conversion helpers.
# --------------------------------------------------------------------------- #

def um_to_mm(um):
    """Micrometres -> millimetres."""
    return um / 1000.0


def mm_to_um(mm):
    """Millimetres -> micrometres."""
    return mm * 1000.0


# --------------------------------------------------------------------------- #
# Band construction from user-entered limits.
# --------------------------------------------------------------------------- #

def band_from_limits(nominal, mode, a, b):
    """Build a tolerance band -> dict(dmin, dmax, dmean, width).

    All values in mm. ``nominal`` is the drawn nominal size N.

    mode == 'minmax':
        a = absolute MAXIMUM dimension, b = absolute MINIMUM dimension.
        (nominal is informational here; band is taken directly from a,b.) This
        matches the plusminus convention below and the dialog's field order
        (val_a = Upper/Max, val_b = Lower/Min): in BOTH modes ``a`` is the upper
        limit and ``b`` is the lower limit.

    mode == 'plusminus':
        a = UPPER offset from nominal (usually >= 0, e.g. +0.05)
        b = LOWER offset from nominal. It may be entered as a NEGATIVE number
            (-0.02, the true signed offset) OR as a POSITIVE magnitude (0.02),
            which is interpreted as -0.02. This mirrors how drawings are read
            ("N +0.05 / -0.02"): a user typing 0.02 for the lower means "minus
            twenty microns", not "plus".
            An explicitly negative b is taken as the signed offset as-is (so a
            bilateral band fully above nominal, e.g. +0.05/+0.02, is possible by
            entering b = +0.02 ... see note below).

    NOTE on plusminus lower sign: because a bare positive lower is treated as a
    subtraction, a band that lies entirely ABOVE nominal (both offsets positive,
    e.g. +0.041/+0.028 like an r6 shaft) must be entered via mode='minmax', or
    by passing the lower as its signed value through band_from_offsets(). This
    keeps the common "+x / -y" drawing entry unambiguous.

    Returns dict with keys: dmin, dmax, dmean, width. Raises ValueError if the
    resulting dmin > dmax.
    """
    if mode == "minmax":
        # a = maximum limit, b = minimum limit (a is upper in both modes).
        dmin, dmax = float(b), float(a)
    elif mode == "plusminus":
        upper = float(a)
        lower_in = float(b)
        # Positive magnitude => subtract; already-negative => use as-is.
        lower = lower_in if lower_in < 0 else -lower_in
        dmin = nominal + lower
        dmax = nominal + upper
    else:
        raise ValueError("mode must be 'minmax' or 'plusminus' (got %r)" % mode)

    if dmin > dmax + EPS:
        raise ValueError("dmin (%.6f) > dmax (%.6f); check limit entry"
                         % (dmin, dmax))
    dmean = (dmin + dmax) / 2.0
    return {"dmin": dmin, "dmax": dmax, "dmean": dmean, "width": dmax - dmin}


def band_from_offsets(nominal, lower_offset, upper_offset):
    """Band from explicitly SIGNED offsets (mm). No sign reinterpretation.

    Use this for bands that sit entirely above or below nominal (e.g. ISO fits
    like r6 / p6 where both deviations are positive). lower_offset <= upper_offset.
    """
    lo, hi = float(lower_offset), float(upper_offset)
    if lo > hi + EPS:
        raise ValueError("lower_offset (%.6f) > upper_offset (%.6f)" % (lo, hi))
    dmin = nominal + lo
    dmax = nominal + hi
    return {"dmin": dmin, "dmax": dmax, "dmean": (dmin + dmax) / 2.0,
            "width": dmax - dmin}


def band_from_iso(nominal, code):
    """Band from an ISO fit code via iso_fits (mm).

    NOTE: a STRING code carries its own size ("25 H7" -> 25 mm) and that size
    WINS over ``nominal`` inside iso_fits.limits_mm. That is the right rule for
    a normal set (the user typed the fit exactly as the drawing states it); the
    per-face path deliberately does NOT want it -- see band_from_iso_at.
    """
    try:
        from . import iso_fits
    except ImportError:  # pragma: no cover - offline flat-import fallback
        import iso_fits
    lo, hi = iso_fits.limits_mm(nominal, code)
    return band_from_offsets(nominal, lo, hi)


# --------------------------------------------------------------------------- #
# v0.8.0: PER-FACE NOMINAL.
#
# A tolerance set whose faces have NO single shared nominal (a plate of holes
# that are all "+0.03/-0 and Type II anodized", each drawn at its own size)
# cannot state one Nominal in the dialog. Per-face mode takes each face's
# EXISTING MODEL GEOMETRY as that face's nominal -- exactly what the automatic
# coating pass already does -- and then applies the set's band and/or coating
# relative to it.
#
# The only thing that is NOT a straight "nominal = measured" substitution is the
# ISO path: iso_fits.limits_mm lets a STRING code's embedded size override the
# nominal, so "25 H7" would stamp the 25 mm grade band onto a 12 mm hole. In
# per-face mode every hole must get ITS OWN grade band AT ITS OWN SIZE, so
# band_from_iso_at looks the deviations up at the measured size and keeps only
# the letter/grade from the code.
#
# PLANES: a plane has no measurable controlled dimension (the same reason the
# nominal auto-fill refuses to fill from one), so its per-face base is 0.0 in
# the existing 'linear_single_face' frame. The band around 0 then carries the
# band's MEAN SHIFT, which becomes the per-surface offset -- i.e. a plane in a
# +0.03/-0 set moves +0.015 mm, which is the same correction a cylinder gets on
# its radius. An ISO code on a plane has no measured size to look up, so it
# falls back to the code's own embedded size (documented, and the only honest
# option).
# --------------------------------------------------------------------------- #

def band_from_iso_at(base_dim_mm, code, size_mm=None):
    """ISO band built AROUND ``base_dim_mm`` using the grade at ``size_mm``.

    ``size_mm`` defaults to ``base_dim_mm``; a non-positive size (the planar
    per-face base of 0) falls back to the size embedded in a string code. Unlike
    band_from_iso, a string code's embedded size NEVER overrides a usable
    ``size_mm`` -- that is the whole point of the per-face path.
    """
    try:
        from . import iso_fits
    except ImportError:  # pragma: no cover - offline flat-import fallback
        import iso_fits
    size = base_dim_mm if size_mm is None else size_mm
    try:
        size = float(size)
    except (TypeError, ValueError):
        size = 0.0
    if isinstance(code, str):
        embedded, letter, grade, is_hole = iso_fits.parse_fit(code)
        if size <= 0.0:
            size = embedded
        lo, hi = iso_fits.limits_mm(size, (letter, grade, is_hole))
    else:
        lo, hi = iso_fits.limits_mm(size, code)
    return band_from_offsets(base_dim_mm, lo, hi)


def perface_band(base_dim_mm, tol_mode=None, tol_a=None, tol_b=None,
                 iso_code=None, iso_size_mm=None):
    """The tolerance band of a per-face set AT ONE FACE's own nominal.

    ``base_dim_mm`` is that face's current model dimension (a measured diameter
    for a cylinder/cone, 0.0 for a plane). Source priority matches solve_feature:
    ISO code, then a plus/minus / min/max entry, then a zero-width band.
    """
    if iso_code:
        return band_from_iso_at(base_dim_mm, iso_code, size_mm=iso_size_mm)
    if tol_mode is not None:
        return band_from_limits(base_dim_mm, tol_mode, tol_a, tol_b)
    return band_from_offsets(base_dim_mm, 0.0, 0.0)


# --------------------------------------------------------------------------- #
# Per-surface offset from a dimensional change (radial vs linear).
# --------------------------------------------------------------------------- #

def per_surface_offset(kind, current_dim, target_dim):
    """Per-surface offset (mm) to change a dimension from current to target.

    Follows the SIGN CONVENTIONS block: the returned value is positive when the
    surface must move OUTWARD (grow the solid) and negative when it must move
    INWARD, EXPRESSED PER SURFACE.

    kind == 'diametral':
        current_dim / target_dim are DIAMETERS. Both walls share the change, so
        per-surface (radial) offset = (target - current) / 2.
        For a bore, growing the diameter (target > current) means each wall
        moves outward => positive. This is consistent whether it is a hole or a
        boss because a positive diametral delta always means "bigger diameter".
        (The INSIDE/OUTSIDE distinction only enters for coating direction; a raw
        diameter change is unambiguous.)

    kind == 'linear_single_face':
        A single planar face controls the dimension; it absorbs the FULL delta.
        per-surface offset = target - current.

    Never mix these up: a cylindrical face uses 'diametral' (RADIAL half), a
    single flat face uses 'linear_single_face' (full delta). Confusing them is
    the classic 2x error.
    """
    if kind == "diametral":
        return (target_dim - current_dim) / 2.0
    if kind == "linear_single_face":
        return target_dim - current_dim
    raise ValueError("kind must be 'diametral' or 'linear_single_face' (got %r)"
                     % kind)


# --------------------------------------------------------------------------- #
# Coating compensation -- the ONLY place the inside/outside direction lives.
# --------------------------------------------------------------------------- #

def coating_compensation(feature_side, growth_per_surface):
    """Per-surface MACHINING offset (mm) to pre-compensate a coating.

    feature_side       : 'inside' | 'outside'
    growth_per_surface : g = f*t, a MAGNITUDE (>= 0), in mm.

    Returns the signed per-surface offset per SIGN CONVENTIONS:
        inside  -> +g  (open the surface outward; bore machined bigger)
        outside -> -g  (pull the surface inward; OD machined smaller)

    The sign comes solely from COATING_DIRECTION -- do not re-derive it anywhere
    else. Worked check: inside hole, g=0.05 mm -> +0.05 per wall -> +0.10 mm on
    the diameter -> a 130.00 bore is machined to 130.10 (then coats back to
    130.00). Outside OD, g=0.05 -> -0.05 per wall -> -0.10 on the diameter.
    """
    if feature_side not in COATING_DIRECTION:
        raise ValueError("feature_side must be one of %s (got %r)"
                         % (FEATURE_SIDES, feature_side))
    if growth_per_surface < 0:
        raise ValueError("growth_per_surface is a magnitude and must be >= 0")
    return COATING_DIRECTION[feature_side] * growth_per_surface


def coating_growth_mm(coating):
    """(nominal_g, min_g, max_g) per-surface growth in mm for a preset dict.

    Thin wrapper converting coating_data's um growth into mm. If ``coating`` is
    None, returns zeros (no coating).
    """
    if coating is None:
        return (0.0, 0.0, 0.0)
    g_um, gmin_um, gmax_um = coating_data.growth_per_surface_um(coating)
    return (um_to_mm(g_um), um_to_mm(gmin_um), um_to_mm(gmax_um))


# --------------------------------------------------------------------------- #
# Machining target -- combines mean-targeting + coating compensation.
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# v6 fix 2: FEASIBILITY WARNING, BANDED vs COATING-ONLY.
#
# Round-5 report: a 0.016 mm / f=0.3 coating (diametral spread 0.006 mm) on a
# 0.03 mm asymmetric band raised "predicted coated spread exceeds the feature
# tolerance band", and the text blamed the coating. It was not the coating: the
# predicted spread was machining 0.100 (the OVERALL part tolerance the user had
# typed) + coating 0.006, and the 0.100 term alone busted the band.
#
# That term is wrong for a BANDED set. When the user writes 128 +0.03/-0 on a
# feature, that band IS the machining commitment for that feature -- adding a
# separate whole-part machining assumption on top double-counts it and makes
# every tight band warn. For a banded set the only question the tool can answer
# is "does the coating's own thickness variation still leave room in the band",
# i.e. coating spread vs band width.
#
# A COATING-ONLY face (no band of its own) keeps the old two-term check, because
# there the band is a borrowed assumption (the overall part tolerance) and the
# machining term is genuinely separate information -- but the text must now break
# the two terms out so the user can see which one drives it.
#
# Thresholds: WARN when the coating spread does not fit the band (strict >, so an
# exactly-equal band still "fits" -- the long-standing boundary convention);
# INFO note at >= 50% of the band, where it fits but has little margin.
# --------------------------------------------------------------------------- #
BAND_NOTE_FRACTION = 0.50


def machining_target(final_band, feature_side, coating=None,
                     kind="diametral", modeled_nominal=None,
                     machining_tol_mm=DEFAULT_MACHINING_TOL_MM,
                     bias_to_center=False, banded=False):
    """Compute the pre-coat machining target for a feature.

    Parameters
    ----------
    final_band : dict from band_from_* -- the FINAL (as-measured, coated) part
        tolerance band. Its MEAN is the dimension we target after coating.
    feature_side : 'inside' | 'outside'.
    coating : coating preset dict or None. None = no coating (pure mean-target).
    kind : 'diametral' (cylindrical; per-surface = radial = diametral/2) or
        'linear_single_face' (one flat face absorbs the full delta).
    modeled_nominal : the size the user actually drew (mm). Defaults to the band
        mean (i.e. user modeled at mean already). Used to report the offset
        relative to the model.
    machining_tol_mm : assumed machining process tolerance (full band, mm) on
        the achieved dimension. Used only for the warning math.
    bias_to_center : if True and the achievable window is wider than the feature
        band, shift the target so the coated result is centered in the
        achievable window (here that equals the band mean, so it is a no-op for
        symmetric assumptions; the field is surfaced for callers/tests).
    banded : True when ``final_band`` came from an EXPLICIT tolerance the user
        entered on this feature (asymmetric / symmetric / ISO). The band is then
        the machining commitment itself, so the feasibility check is coating
        spread vs band and ``machining_tol_mm`` is reported but not added (v6
        fix 2). False (the default) keeps the two-term check for a coating-only
        face whose band is the borrowed overall part tolerance.

    Returns a dict:
      target_final_dim      : the coated dimension we aim for (= band mean, mm)
      machined_target_dim   : pre-coat dimension to machine to (mm)
      per_surface_offset    : signed per-surface offset vs modeled_nominal (mm)
      diametral_offset      : signed change on the diameter (mm); == per_surface
                              for 'linear_single_face', 2x for 'diametral'
      coating_per_surface   : signed coating-only per-surface offset (mm)
      growth_per_surface    : nominal g magnitude (mm)
      predicted_final_spread: full width of predicted coated result (mm); still
                              machining + coating, so the number is comparable
                              across both paths
      coating_spread_mm     : the coating-thickness term alone (mm)
      machining_tol_mm      : the machining term as supplied (mm)
      checked_spread_mm     : the term actually compared against the band
      banded                : echo of the ``banded`` argument
      feature_band_width    : final_band width (mm)
      band_usage_fraction   : checked_spread / band width (None for a zero band)
      warning               : None or a human-readable string
      note                  : None or a non-blocking INFO string (tight but fits)
      exceeds_band          : bool
    """
    if kind not in ("diametral", "linear_single_face"):
        raise ValueError("kind must be 'diametral' or 'linear_single_face'")
    factor = 2.0 if kind == "diametral" else 1.0

    target_final = final_band["dmean"]
    if modeled_nominal is None:
        modeled_nominal = target_final

    g, gmin, gmax = coating_growth_mm(coating)
    negligible = bool(coating is not None and coating.get("is_zero_thickness"))
    coat_per_surface = 0.0 if negligible else coating_compensation(feature_side, g)

    # Pre-coat machined dimension: shift the FINAL mean by the coating's
    # diametral (or linear) compensation. For inside the machined dim is BIGGER
    # (+factor*g), for outside SMALLER (-factor*g).
    machined_target = target_final + factor * coat_per_surface

    # Offset expressed relative to what the user modeled.
    # Per-surface (radial) offset for a diameter feature = (machined-N)/2.
    per_surface = per_surface_offset(kind, modeled_nominal, machined_target)
    diametral = machined_target - modeled_nominal

    # --- Warning math ---------------------------------------------------- #
    # Final-dim uncertainty = machining process band + coating-thickness spread.
    # Coating thickness tol contributes 4*f*t_tol diametrally (full range: each
    # surface's growth varies +/- f*t_tol, and both diameter walls carry it).
    # factor scales for linear single-face where only ONE surface carries it =>
    # factor/2 of the diametral value.
    coat_spread_um = 0.0
    if coating is not None and not negligible:
        coat_spread_um = coating_data.thickness_tol_diametral_spread_um(coating)
    coat_spread_mm = um_to_mm(coat_spread_um) * (factor / 2.0)
    predicted_spread = machining_tol_mm + coat_spread_mm

    feature_width = final_band["width"]

    # v6 fix 2, CORRECTED in v0.8: the band is ALWAYS the machining commitment
    # (banded sets: the user's entered band; coating-only faces: the overall
    # part tolerance the band was DERIVED from). Comparing machining+coating
    # against a band that already equals the machining term fired a warning on
    # every coated face (0.1+0.006 > 0.1 -- 69 of 71 faces magenta in live
    # round 7). Only the coating's own variation is ever a NEW threat.
    checked_spread = coat_spread_mm
    exceeds = checked_spread > feature_width + EPS
    usage = (checked_spread / feature_width) if feature_width > EPS else None

    # v7 item 3: ONE LINE, numbers first. These strings are emitted once per
    # FACE, so a run over 70 coated faces used to paste 70 copies of a
    # three-sentence paragraph into the summary. The caller tags them with the
    # set context and collapses identical lines to an "x<n>" count
    # (ui_logic.tagged_warning / compress_warnings); the prose that explained
    # what to do about it lives in the field tooltips and this module's header.
    warning = None
    note = None
    if exceeds:
        if banded:
            warning = (
                "WARN coating spread %.4f > band %.4f mm (machining %.4f mm not "
                "counted: the entered band IS the machining commitment)"
                % (coat_spread_mm, feature_width, machining_tol_mm))
        else:
            warning = (
                "WARN coating spread %.4f > overall tol band %.4f mm"
                % (coat_spread_mm, feature_width))
    elif usage is not None and usage >= BAND_NOTE_FRACTION and coat_spread_mm > EPS:
        note = (
            "INFO coating spread %.4f = %.0f%% of band %.4f mm (machining "
            "%.4f mm%s): fits, little margin"
            % (coat_spread_mm, usage * 100.0, feature_width, machining_tol_mm,
               " not counted" if banded else ""))

    if bias_to_center and predicted_spread <= feature_width + EPS:
        # The predicted coated window FITS inside the feature band: center it.
        # Mean-targeting already aims the coated result at target_final; shift it
        # so the coated result sits at the feature-band centre (dmean). Under the
        # symmetric prediction model desired_coated == target_final so the shift
        # is zero, but the computation is explicit (not a no-op recompute) and
        # would carry a real shift for any asymmetric target the caller supplies.
        desired_coated = final_band["dmean"]
        target_final = desired_coated
        machined_target = target_final + factor * coat_per_surface
        per_surface = per_surface_offset(kind, modeled_nominal, machined_target)
        diametral = machined_target - modeled_nominal

    return {
        "target_final_dim": target_final,
        "machined_target_dim": machined_target,
        "per_surface_offset": per_surface,
        "diametral_offset": diametral,
        "coating_per_surface": coat_per_surface,
        "growth_per_surface": g,
        "growth_min": gmin,
        "growth_max": gmax,
        "predicted_final_spread": predicted_spread,
        "coating_spread_mm": coat_spread_mm,
        "machining_tol_mm": machining_tol_mm,
        "checked_spread_mm": checked_spread,
        "banded": bool(banded),
        "feature_band_width": feature_width,
        "band_usage_fraction": usage,
        "warning": warning,
        "note": note,
        "exceeds_band": exceeds,
        "negligible_coating": negligible,
    }


# --------------------------------------------------------------------------- #
# Convenience: full solve from raw entry (asymmetric tol AND/OR coating).
# --------------------------------------------------------------------------- #

def solve_feature(nominal, feature_side, kind="diametral",
                  tol_mode=None, tol_a=None, tol_b=None, iso_code=None,
                  coating=None, modeled_nominal=None,
                  machining_tol_mm=DEFAULT_MACHINING_TOL_MM,
                  bias_to_center=False, overall_tol_mm=None, banded=None):
    """One-call solve for a feature: builds the band then the machining target.

    Tolerance source (choose one):
      * iso_code   : ISO fit string ("25 H7") -> band via iso_fits.
      * tol_mode + tol_a/tol_b : 'minmax' or 'plusminus' entry (band_from_limits).
      * overall_tol_mm (and none of the above): the feature has no explicit
        tolerance, so the OVERALL part tolerance band is assumed (symmetric about
        nominal) -- this feeds the tolerance-exceeded warning for unspecified
        features (spec: "anything not in a tolerance set is assumed modeled at
        nominal/mean; used for warning math").
      * none of the above: a zero-width band at ``nominal`` (pure coating comp).

    ``coating`` may be a preset dict or None. The FINAL band always describes the
    coated part; coating compensation is layered on top of mean-targeting.

    ``banded`` (v6 fix 2) selects the feasibility check. Left as None it is
    DERIVED: an iso_code or a tol_mode means the user gave this feature its own
    band, so the band is the machining commitment and only the coating spread is
    checked against it; an overall_tol_mm band (or none at all) is a borrowed
    assumption and keeps the machining + coating check. Pass it explicitly to
    override the derivation.
    """
    if iso_code is not None:
        band = band_from_iso(nominal, iso_code)
        derived_banded = True
    elif tol_mode is not None:
        band = band_from_limits(nominal, tol_mode, tol_a, tol_b)
        derived_banded = True
    elif overall_tol_mm is not None:
        band = overall_default_band(nominal, overall_tol_mm)
        derived_banded = False
    else:
        band = band_from_offsets(nominal, 0.0, 0.0)
        derived_banded = False

    result = machining_target(band, feature_side, coating=coating, kind=kind,
                              modeled_nominal=modeled_nominal,
                              machining_tol_mm=machining_tol_mm,
                              bias_to_center=bias_to_center,
                              banded=(derived_banded if banded is None
                                      else bool(banded)))
    result["band"] = band
    return result


def solve_perface(measured_dim_mm, feature_side, kind="diametral",
                  tol_mode=None, tol_a=None, tol_b=None, iso_code=None,
                  coating=None, machining_tol_mm=DEFAULT_MACHINING_TOL_MM,
                  overall_tol_mm=None, iso_size_mm=None, bias_to_center=False):
    """solve_feature for a PER-FACE NOMINAL set (v0.8.0).

    The face's OWN current dimension is both the nominal the band is built
    around and the modeled nominal the offset is measured from, so the result's
    ``per_surface_offset`` is purely "band mean shift + coating compensation" --
    never a nominal correction. Everything downstream (frames, signs, warning
    math) is the untouched machining_target path.

    ``iso_size_mm`` overrides the size the ISO grade is looked up at; leave it
    None to use the measured dimension (the normal case) and pass None for a
    plane, whose base is 0 and whose grade therefore comes from the code.
    """
    banded = bool(iso_code) or tol_mode is not None
    if not banded and overall_tol_mm is not None:
        # No band of its own: the overall part tolerance is assumed, centred on
        # this face's own dimension (the coating-only per-face case).
        band = overall_default_band(measured_dim_mm, overall_tol_mm)
    else:
        band = perface_band(measured_dim_mm, tol_mode=tol_mode, tol_a=tol_a,
                            tol_b=tol_b, iso_code=iso_code,
                            iso_size_mm=iso_size_mm)
    result = machining_target(band, feature_side, coating=coating, kind=kind,
                              modeled_nominal=measured_dim_mm,
                              machining_tol_mm=machining_tol_mm,
                              bias_to_center=bias_to_center, banded=banded)
    result["band"] = band
    result["perface_nominal"] = measured_dim_mm
    return result


# --------------------------------------------------------------------------- #
# Reporting helpers for the UI (per-set totals).
# --------------------------------------------------------------------------- #

def totals_for_display(result, kind="diametral"):
    """Return (per_surface_delta_mm, diametral_delta_mm) for UI display.

    per_surface_delta is the RADIAL (or linear) offset applied to each face;
    diametral_delta is the total change on the controlled dimension. For a
    'linear_single_face' the two are equal.
    """
    per_surface = result["per_surface_offset"]
    diametral = result["diametral_offset"]
    return (per_surface, diametral)


def overall_default_band(nominal, overall_tol_mm=DEFAULT_OVERALL_TOL_MM):
    """Default symmetric band for features with no explicit tolerance set.

    overall_tol_mm is the FULL band (e.g. 0.20 for +/-0.10). The feature is
    assumed modeled at nominal/mean.
    """
    half = overall_tol_mm / 2.0
    return band_from_offsets(nominal, -half, +half)
