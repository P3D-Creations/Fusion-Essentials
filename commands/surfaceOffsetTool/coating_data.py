"""Coating / plating preset constants (PURE data module -- no adsk imports).

All numeric constants below are transcribed verbatim from the synthesized
coating research report (coating_research_report.md), which itself consolidated
four multi-source research threads. Citations are preserved next to every block
so the numbers can be audited against their sources.

UNITS
-----
Every stored thickness / tolerance value is in MICROMETRES (um). Callers that
work in millimetres must convert (1 um = 0.001 mm). Conversion helpers live in
tolerance_math (um_to_mm / mm_to_um); this module deliberately stores raw um so
the values match the source report line-for-line.

KEY DEFINITION -- buildup_fraction (f)
--------------------------------------
f = the fraction of the TOTAL coating thickness (t) that grows OUTWARD, above
the ORIGINAL substrate surface. The remainder (1 - f) is conversion / substrate
penetration that does NOT change the outer dimension. Anodize partially converts
the aluminium substrate (f ~ 0.3-0.5); electroless nickel and powder coat are
purely additive films (f = 1.0).

PER-SURFACE GROWTH
------------------
    g = f * t                (growth of ONE surface, radial for a bore/OD)

DIAMETRAL EFFECT of coating on a round feature = 2 * g = 2 * f * t.
  * An INSIDE feature (hole/bore) SHRINKS by 2g after coating.
  * An OUTSIDE feature (OD/boss) GROWS by 2g after coating.
The direction table that turns this into a machining pre-compensation offset is
encoded in EXACTLY ONE place -- tolerance_math.COATING_DIRECTION -- NOT here.
This module only reports magnitudes (>= 0). Do not bake sign/direction in here.
"""


# --------------------------------------------------------------------------- #
# Preset records.
#
# Each preset is a plain dict (py3.9-safe, no dataclasses / external deps) with:
#   key                        : stable machine identifier
#   name                       : human-readable display name
#   thickness_um               : nominal TOTAL coating thickness (um)
#   thickness_tol_plus_um      : + tolerance on total thickness (um)
#   thickness_tol_minus_um     : - tolerance on total thickness (um)
#   buildup_fraction           : f (outward-growth fraction, 0..1)
#   buildup_fraction_uncertainty : +/- uncertainty on f (0..1)
#   is_zero_thickness          : True => dimensionally negligible (chem film);
#                                tool treats growth as ~0 and says so.
#   is_custom                  : True => user-editable template (defaults shown)
#   citation                   : source string transcribed from the report
# --------------------------------------------------------------------------- #

_PRESET_LIST = [
    {
        "key": "type1_anodize",
        "name": "Type I anodize (chromic)",
        "thickness_um": 2.0,
        "thickness_tol_plus_um": 0.8,
        "thickness_tol_minus_um": 0.8,
        "buildup_fraction": 0.5,
        "buildup_fraction_uncertainty": 0.1,
        "is_zero_thickness": False,
        "is_custom": False,
        # FLAG: sparse Type-I-specific data; f extrapolated from the
        # MIL-A-8625F 6.10.1 general half-thickness rule.
        "citation": ("MIL-A-8625F (mtlphoto.com PDF) 6.10.1 + Table IV; "
                     "cmfinishing.com; sun-glo.com; tirapid.com; "
                     "bwcprofiles.co.uk"),
    },
    {
        "key": "type2_anodize",
        "name": "Type II anodize (sulfuric, clear)",
        "thickness_um": 7.6,
        "thickness_tol_plus_um": 2.3,
        "thickness_tol_minus_um": 2.3,
        "buildup_fraction": 0.30,
        "buildup_fraction_uncertainty": 0.10,
        "is_zero_thickness": False,
        "is_custom": False,
        # DISAGREEMENT FLAGGED: practitioner consensus 0.25-0.33 (Anoplate 33%,
        # finishing.com 20% on 6061, third source 40%). MIL-A-8625F 6.10.1
        # blanket 0.5 OVERSTATES Type II buildup per every type-specific source.
        "citation": ("anoplate.com impact-of-anodize-on-dimensions; "
                     "finishing.com/303/57.shtml; MIL-A-8625F 6.10.1; "
                     "legalclarity.org; bwcprofiles.co.uk"),
    },
    {
        "key": "type2_anodize_dyed",
        "name": "Type II anodize (dyed)",
        "thickness_um": 16.0,
        "thickness_tol_plus_um": 5.0,
        "thickness_tol_minus_um": 5.0,
        "buildup_fraction": 0.30,
        "buildup_fraction_uncertainty": 0.10,
        "is_zero_thickness": False,
        "is_custom": False,
        # Dyed runs thicker for colour depth; dye itself adds NO thickness
        # (absorbs into pores). Same oxide growth geometry as clear Type II.
        "citation": ("bwcprofiles.co.uk; legalclarity.org; "
                     "xometry.com anodized-aluminum-colors; anoplate.com"),
    },
    {
        "key": "type3_anodize",
        "name": "Type III anodize (hardcoat)",
        "thickness_um": 50.0,
        "thickness_tol_plus_um": 10.0,
        "thickness_tol_minus_um": 10.0,
        "buildup_fraction": 0.50,
        "buildup_fraction_uncertainty": 0.05,
        "is_zero_thickness": False,
        "is_custom": False,
        # 0.002 in MIL-A-8625F default "unless otherwise specified" -- the only
        # anodize with a true thickness spec. f=0.50 UNANIMOUS across sources.
        "citation": ("anoplex.com MIL-A-8625 extraction; "
                     "chemprocessing.com PageID=102; anoplate.com; "
                     "accuratemetalfl.com; pfonline.com hardcoat-consistency"),
    },
    {
        "key": "type3_anodize_dyed",
        "name": "Type III anodize (dyed)",
        "thickness_um": 50.0,
        "thickness_tol_plus_um": 10.0,
        "thickness_tol_minus_um": 10.0,
        "buildup_fraction": 0.50,
        "buildup_fraction_uncertainty": 0.05,
        "is_zero_thickness": False,
        "is_custom": False,
        # Identical to undyed Type III; no separate thickness class; dye
        # absorbed post-formation.
        "citation": ("same as type3_anodize; precisioncoating.com; rivcut.com"),
    },
    {
        "key": "electroless_nickel",
        "name": "Electroless nickel (mid-phos)",
        "thickness_um": 25.0,
        "thickness_tol_plus_um": 5.0,
        "thickness_tol_minus_um": 5.0,
        "buildup_fraction": 1.0,
        "buildup_fraction_uncertainty": 0.0,
        "is_zero_thickness": False,
        "is_custom": False,
        # 0.001 in nominal (AMS 2404 / ASTM B733 SC3). Pure autocatalytic
        # deposition, entirely additive (unanimous). For 0.0005 in use custom.
        "citation": ("armoloy.com astm-b733 + ams-2404; enduracoatings.com; "
                     "sharrettsplating.com; pioneermetal.com FAQ"),
    },
    {
        "key": "chem_film_gold",
        "name": "Chem film / alodine (gold, Class 1A)",
        "thickness_um": 1.0,
        "thickness_tol_plus_um": 1.0,
        "thickness_tol_minus_um": 0.75,
        "buildup_fraction": 0.5,
        "buildup_fraction_uncertainty": 0.5,
        "is_zero_thickness": True,
        "is_custom": False,
        # DIMENSIONALLY NEGLIGIBLE. buildup_fraction is a MODELING CONVENTION
        # ONLY -- weakest-evidence number in the report; sources disagree on
        # growth direction. Per-surface effect ~0.5 um max, below machining tol.
        "citation": ("jlypt.com mil-dtl-5541-class-3; besttechnologyinc.com; "
                     "anoplex.com MIL-DTL-5541; finishing.com/270/34"),
    },
    {
        "key": "chem_film_clear",
        "name": "Chem film / alodine (clear, Class 3)",
        "thickness_um": 0.2,
        "thickness_tol_plus_um": 0.3,
        "thickness_tol_minus_um": 0.15,
        "buildup_fraction": 0.5,
        "buildup_fraction_uncertainty": 0.5,
        "is_zero_thickness": True,
        "is_custom": False,
        # DIMENSIONALLY NEGLIGIBLE. Same convention/flag as Class 1A.
        "citation": ("jlypt.com; finishing.com/270/34; anoplex.com"),
    },
    {
        "key": "powder_coat",
        "name": "Powder coating (single coat)",
        "thickness_um": 70.0,
        "thickness_tol_plus_um": 25.0,
        "thickness_tol_minus_um": 25.0,
        "buildup_fraction": 1.0,
        "buildup_fraction_uncertainty": 0.0,
        "is_zero_thickness": False,
        "is_custom": False,
        # 2.75 mil centre of 60-80 um industrial sweet spot. Purely additive
        # film, no substrate penetration (unanimous). AAMA minimums are floors,
        # NOT nominals -- not used here.
        "citation": ("pfonline.com film-thickness-tolerance + "
                     "coating-thickness-guidelines; gz-supplies.com; "
                     "powdercoating.blog; precisioncoatingtech.com; "
                     "approvedsheetmetal.com; unionfab.com"),
    },
    # ----- Custom templates (user supplies / overrides on open) ----------- #
    {
        "key": "custom_anodize",
        "name": "Custom anodize (user thickness)",
        "thickness_um": 25.0,
        "thickness_tol_plus_um": 5.0,
        "thickness_tol_minus_um": 5.0,
        "buildup_fraction": 0.5,
        "buildup_fraction_uncertainty": 0.1,
        "is_zero_thickness": False,
        "is_custom": True,
        "citation": ("Custom template; defaults per coating_research_report.md "
                     "'custom_anodize' (25.0 +/-5.0, f=0.5, unc=0.1)"),
    },
    {
        "key": "custom_plating",
        "name": "Custom plating (user thickness)",
        "thickness_um": 12.7,
        "thickness_tol_plus_um": 2.5,
        "thickness_tol_minus_um": 2.5,
        "buildup_fraction": 1.0,
        "buildup_fraction_uncertainty": 0.0,
        "is_zero_thickness": False,
        "is_custom": True,
        "citation": ("Custom template; defaults per coating_research_report.md "
                     "'custom_plating' (12.7 +/-2.5, f=1.0)"),
    },
]

# Ordered mapping key -> preset dict. Kept ordered for deterministic UI listing.
PRESETS = {}
for _p in _PRESET_LIST:
    PRESETS[_p["key"]] = _p
del _p

# Required fields every preset (and every custom override) must carry.
_REQUIRED_FIELDS = (
    "key", "name", "thickness_um", "thickness_tol_plus_um",
    "thickness_tol_minus_um", "buildup_fraction",
    "buildup_fraction_uncertainty", "is_zero_thickness", "is_custom",
    "citation",
)


def get_preset(key):
    """Return the preset dict for ``key`` (raises KeyError if unknown)."""
    return PRESETS[key]


def list_presets():
    """Return the presets as an ordered list of dicts (UI iteration order)."""
    return list(_PRESET_LIST)


def make_custom(thickness_um, tol_plus_um, tol_minus_um, buildup_fraction,
                buildup_fraction_uncertainty=0.0, name="Custom coating",
                key="custom", is_zero_thickness=False):
    """Build a custom preset-shaped dict from user-supplied values.

    Validates ranges so downstream growth math cannot silently misbehave.
    """
    if thickness_um < 0:
        raise ValueError("thickness_um must be >= 0")
    if tol_plus_um < 0 or tol_minus_um < 0:
        raise ValueError("thickness tolerances must be >= 0")
    if not (0.0 <= buildup_fraction <= 1.0):
        raise ValueError("buildup_fraction must be in [0, 1]")
    if not (0.0 <= buildup_fraction_uncertainty <= 1.0):
        raise ValueError("buildup_fraction_uncertainty must be in [0, 1]")
    return {
        "key": key,
        "name": name,
        "thickness_um": float(thickness_um),
        "thickness_tol_plus_um": float(tol_plus_um),
        "thickness_tol_minus_um": float(tol_minus_um),
        "buildup_fraction": float(buildup_fraction),
        "buildup_fraction_uncertainty": float(buildup_fraction_uncertainty),
        "is_zero_thickness": bool(is_zero_thickness),
        "is_custom": True,
        "citation": "User-supplied custom coating.",
    }


def validate_preset(preset):
    """Raise ValueError if ``preset`` is missing fields or out of range."""
    for field in _REQUIRED_FIELDS:
        if field not in preset:
            raise ValueError("preset %r missing field %r"
                             % (preset.get("key", "?"), field))
    if preset["thickness_um"] < 0:
        raise ValueError("thickness_um must be >= 0 (%s)" % preset["key"])
    if preset["thickness_tol_plus_um"] < 0 or preset["thickness_tol_minus_um"] < 0:
        raise ValueError("thickness tolerances must be >= 0 (%s)" % preset["key"])
    if not (0.0 <= preset["buildup_fraction"] <= 1.0):
        raise ValueError("buildup_fraction out of [0,1] (%s)" % preset["key"])
    if not (0.0 <= preset["buildup_fraction_uncertainty"] <= 1.0):
        raise ValueError("buildup_fraction_uncertainty out of [0,1] (%s)"
                         % preset["key"])
    return True


def growth_per_surface_um(preset):
    """Per-surface OUTWARD growth (um): (nominal_g, min_g, max_g).

    All three are magnitudes >= 0. Direction (inward/outward machining offset)
    is NOT applied here -- see tolerance_math.COATING_DIRECTION.

        nominal_g = f * t
        max_g     = clamp(f + f_unc, 0..1) * (t + t_plus)      [worst case big]
        min_g     = clamp(f - f_unc, 0..1) * max(0, t - t_minus)[worst case small]

    The min/max envelope combines BOTH the thickness tolerance and the buildup
    fraction uncertainty, so callers get a conservative growth window for
    tolerance-exceeded warnings.

    Worked example -- Type III anodize (t=50, +/-10, f=0.50, f_unc=0.05):
        nominal_g = 0.50 * 50 = 25.0 um  (radial)   -> 50 um diametral
        max_g     = 0.55 * 60 = 33.0 um
        min_g     = 0.45 * 40 = 18.0 um
    Worked example -- chem film gold (t=1.0, +1.0/-0.75, f=0.5, f_unc=0.5):
        nominal_g = 0.5 * 1.0 = 0.5 um (negligible; is_zero_thickness True).
    """
    validate_preset(preset)
    t = preset["thickness_um"]
    tp = preset["thickness_tol_plus_um"]
    tm = preset["thickness_tol_minus_um"]
    f = preset["buildup_fraction"]
    fu = preset["buildup_fraction_uncertainty"]

    f_hi = min(1.0, f + fu)
    f_lo = max(0.0, f - fu)
    t_hi = t + tp
    t_lo = max(0.0, t - tm)

    nominal_g = f * t
    max_g = f_hi * t_hi
    min_g = f_lo * t_lo
    # Guard ordering against pathological inputs.
    if min_g > max_g:
        min_g, max_g = max_g, min_g
    return (nominal_g, min_g, max_g)


def diametral_growth_um(preset):
    """Diametral coating effect (um): 2 * per-surface growth (nominal, min, max)."""
    g, gmin, gmax = growth_per_surface_um(preset)
    return (2.0 * g, 2.0 * gmin, 2.0 * gmax)


def thickness_tol_diametral_spread_um(preset):
    """Diametral final-dim uncertainty contributed by coating-thickness tol.

    The coating thickness varies over the full band t +/- t_tol. Each surface
    grows by g = f*t, so the per-surface growth varies by +/- f*t_tol (a full
    per-surface spread of 2*f*t_tol). On a DIAMETER both surfaces carry that
    spread, so the full diametral range is 4 * f * t_tol. Uses the LARGER of the
    +/- thickness tolerances so the reported spread is conservative. Feeds the
    warning math in tolerance_math (which scales by factor/2 for a single linear
    face).
    """
    validate_preset(preset)
    f = preset["buildup_fraction"]
    t_tol = max(preset["thickness_tol_plus_um"], preset["thickness_tol_minus_um"])
    return 4.0 * f * t_tol
