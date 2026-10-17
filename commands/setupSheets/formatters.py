"""Formatting helpers — units, durations, dimension strings.

Fusion 360 CAM internal units:
- Lengths: cm (centimetres)
- Feed rates: mm/min (already in display units from the CAM API)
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
