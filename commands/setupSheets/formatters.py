"""Formatting helpers — units, durations, dimension strings.

Fusion 360 CAM internal units:
- Lengths: cm (centimetres), feed per revolution included
- Feed rates and surface speed: mm/min
- Angles: degrees (from expression) or radians (from internal)
- RPM: as-is

Unit settings:
- ``"document"`` — detect from Fusion document (mm or in).
- ``"mm"``       — always millimetres.
- ``"in"``       — always decimal inches.
- ``"dual"``     — show both, e.g. ``12.7 mm (0.5 in)``.
"""

from __future__ import annotations

# Valid values for the tool_units / stock_units settings.
VALID_UNIT_SETTINGS = ("document", "mm", "in", "dual")


def seconds_to_hms(total: float) -> str:
    """Convert seconds to ``H:MM:SS`` or ``M:SS`` string."""
    if total <= 0:
        return "N/A"
    h = int(total // 3600)
    m = int((total % 3600) // 60)
    s = int(total % 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def cm_to_mm(val: float) -> float:
    return round(val * 10.0, 4)


def cm_to_inch(val: float) -> float:
    return round(val / 2.54, 5)


def _smart_num(val: float, max_decimals: int) -> str:
    """Format a number with up to *max_decimals* places, stripping trailing zeros.

    If the result is an integer, no decimal point is shown.
    """
    formatted = f"{val:.{max_decimals}f}"
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted


# ---------------------------------------------------------------------------
# Unit resolution
# ---------------------------------------------------------------------------

def resolve_units(setting: str, doc_units: str = "mm") -> str:
    """Map a unit setting value to an effective display mode.

    Parameters
    ----------
    setting : str
        One of ``"document"``, ``"mm"``, ``"in"``, ``"dual"``.
    doc_units : str
        The document's detected base units (``"mm"`` or ``"in"``), used
        when *setting* is ``"document"``.

    Returns
    -------
    str
        ``"mm"``, ``"in"``, or ``"dual"``.
    """
    if setting == "dual":
        return "dual"
    if setting == "mm":
        return "mm"
    if setting == "in":
        return "in"
    # "document" or any unrecognised value → use document units.
    return doc_units


# ---------------------------------------------------------------------------
# Dimension formatting
# ---------------------------------------------------------------------------

def format_dim(val_cm: float, units: str = "mm") -> str:
    """Format a length value (stored in cm) with unit suffix.

    - ``"mm"``:   up to 2 decimal places, no trailing zeros.
    - ``"in"``:   up to 3 decimal places, no trailing zeros.
    - ``"dual"``: both, e.g. ``12.7 mm (0.5 in)``.
    """
    if units == "dual":
        mm_str = f"{_smart_num(cm_to_mm(val_cm), 2)} mm"
        in_str = f"{_smart_num(cm_to_inch(val_cm), 3)} in"
        return f"{mm_str} ({in_str})"
    if units == "in":
        return f"{_smart_num(cm_to_inch(val_cm), 3)} in"
    return f"{_smart_num(cm_to_mm(val_cm), 2)} mm"


def format_dim_xyz(x: float, y: float, z: float, units: str = "mm") -> str:
    """Format a 3D extent like ``100 × 50 × 25 mm``."""
    if units == "dual":
        mm_part = (
            f"{_smart_num(cm_to_mm(x), 2)} × "
            f"{_smart_num(cm_to_mm(y), 2)} × "
            f"{_smart_num(cm_to_mm(z), 2)} mm"
        )
        in_part = (
            f"{_smart_num(cm_to_inch(x), 3)} × "
            f"{_smart_num(cm_to_inch(y), 3)} × "
            f"{_smart_num(cm_to_inch(z), 3)} in"
        )
        return f"{mm_part} ({in_part})"
    if units == "in":
        return (
            f"{_smart_num(cm_to_inch(x), 3)} × "
            f"{_smart_num(cm_to_inch(y), 3)} × "
            f"{_smart_num(cm_to_inch(z), 3)} in"
        )
    return (
        f"{_smart_num(cm_to_mm(x), 2)} × "
        f"{_smart_num(cm_to_mm(y), 2)} × "
        f"{_smart_num(cm_to_mm(z), 2)} mm"
    )


def format_feedrate(val_mm_per_min: float, units: str = "mm") -> str:
    """Format a feed rate.

    Fusion CAM API returns feed rates in mm/min (metric) regardless of
    internal length unit (cm).  No ×10 conversion needed.
    """
    if val_mm_per_min <= 0:
        return "—"
    if units == "dual":
        mm_str = f"{_smart_num(val_mm_per_min, 0)} mm/min"
        in_str = f"{_smart_num(val_mm_per_min / 25.4, 1)} in/min"
        return f"{mm_str} ({in_str})"
    if units == "in":
        # mm/min → in/min
        return f"{_smart_num(val_mm_per_min / 25.4, 1)} in/min"
    return f"{_smart_num(val_mm_per_min, 0)} mm/min"


def format_rpm(val: float) -> str:
    if val <= 0:
        return "—"
    return f"{_smart_num(val, 0)}"


# ---------------------------------------------------------------------------
# Turning rates.  A CAM parameter's .value.value is not one unit system: feeds
# read mm/min (measured: "35in/min" reads 889) while lengths read cm, Fusion's
# internal length unit.  Each raw read goes through ONE helper per quantity.
# ---------------------------------------------------------------------------

_MM_PER_FT = 304.8
_MM_PER_IN = 25.4


def surface_speed_mm_per_min(raw: float) -> float:
    """``tool_surfaceSpeed`` as ``.value.value`` reads it, in mm/min."""
    # The live turning-preset sweep row writes "180000 mm/min" and reads 180000 back.
    # LIVE CHECK: set tool_surfaceSpeed to "200 m/min" on a CSS turning OPERATION and read
    # .value.value: 200000 proves mm/min (keep), 20000 means cm/min (return raw * 10).
    return raw


def feed_per_rev_mm(raw: float) -> float:
    """``tool_feedCuttingRel`` as ``.value.value`` reads it, in mm per revolution."""
    # A length per rev in internal cm: the live turning-preset row reads "0.18 mm" as 0.018.
    # LIVE CHECK: set tool_feedCuttingRel to "0.2 mm" on a turning OPERATION and read
    # .value.value: 0.02 proves cm (keep), 0.2 means mm (return raw).
    return raw * 10.0


def rate_units(units: str, doc_units: str = "mm") -> str:
    """``"mm"`` or ``"in"`` for a one-unit rate cell; ``"dual"`` shows the document's unit."""
    if units in ("mm", "in"):
        return units
    return "in" if doc_units == "in" else "mm"


def format_surface_speed(mm_per_min: float, units: str = "mm", doc_units: str = "mm") -> str:
    """Surface speed in m/min, or ft/min (1 ft = 304.8 mm) for inch."""
    if mm_per_min <= 0:
        return "-"
    if rate_units(units, doc_units) == "in":
        return f"{_smart_num(mm_per_min / _MM_PER_FT, 0)} ft/min"
    return f"{_smart_num(mm_per_min / 1000.0, 0)} m/min"


def format_feed_per_rev(mm_per_rev: float, units: str = "mm", doc_units: str = "mm") -> str:
    """Feed per revolution in mm/rev, or in/rev for inch."""
    if mm_per_rev <= 0:
        return "-"
    if rate_units(units, doc_units) == "in":
        return f"{_smart_num(mm_per_rev / _MM_PER_IN, 4)} in/rev"
    return f"{_smart_num(mm_per_rev, 3)} mm/rev"


def speed_feed_rows(t, units: str, doc_units: str = "mm") -> list:
    """``[(label, value), ...]`` speed and feed rows of a tool card, shared by both writers."""
    rows = []
    if t.is_css and t.surface_speed > 0:
        rows.append(("Sfc Spd", format_surface_speed(t.surface_speed, units, doc_units)))
        if t.feed_per_rev > 0:
            rows.append(("Feed/Rev", format_feed_per_rev(t.feed_per_rev, units, doc_units)))
        if t.max_spindle_speed > 0:
            rows.append(("Max RPM", format_rpm(t.max_spindle_speed)))
    elif t.is_turning_tool:
        rows.append(("Max RPM", format_rpm(t.max_rpm)))
        if t.feed_per_rev > 0:
            rows.append(("Feed/Rev", format_feed_per_rev(t.feed_per_rev, units, doc_units)))
        else:
            rows.append(("Max Feed", format_feedrate(t.max_feedrate, units)))
    else:
        rows.append(("Max RPM", format_rpm(t.max_rpm)))
        rows.append(("Max Feed", format_feedrate(t.max_feedrate, units)))
    return rows


def detect_units(cam) -> str:
    """Return ``'mm'`` or ``'in'`` based on the document's unit system."""
    try:
        import adsk.core  # type: ignore
        app = adsk.core.Application.get()
        units_mgr = app.activeProduct.unitsManager
        default_units = units_mgr.defaultLengthUnits
        if "in" in default_units:
            return "in"
    except Exception:
        pass
    return "mm"
