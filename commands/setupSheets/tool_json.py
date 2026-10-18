"""Build a :class:`ToolInfo` from a Fusion tool's JSON (``Tool.toJson()``).

The setup-sheet pipeline reads a tool through an operation (``cam_data``),
but the tool-library sync UI only has the library tool's JSON.  Both feed
the same renderer, so both must fill ``ToolInfo`` the same way: this module
is that one decoder, and ``cam_data._read_tool`` calls :func:`apply_tool_json`
for the part an operation's ``toolJson`` supplies.

Units
-----
Every number in a tool JSON is in that tool's ``unit`` ("inches" or
"millimeters"); a milling holder carries its own ``unit``, so an inch tool
can sit in a mm holder.  ``ToolInfo`` keeps Fusion's internal convention,
matching what ``cam_data`` stores:

- scalar lengths (diameter, flute_length, ...) in **cm**;
- ``holder_segments`` / ``shaft_sections`` / ``form_profile`` in **mm**;
- ``tip_angle`` and ``taper_angle`` as :func:`tip_full_angle` and
  :func:`taper_half_angle` define them, for every tool type.

Length below holder is ``LB``.  Only without one is it
``assemblyGaugeLength`` (tool unit) minus ``holder.gaugeLength`` (holder
unit), each converted to cm by its own unit.  Either way it never exceeds
the overall length (:func:`clamp_length_below_holder`).

Solid (insert-less) turning tools
---------------------------------
Fusion models a solid-carbide boring bar or grooving tool as a holder plus
an insert; there is no field that says "this is one piece".  Mark such a
tool by putting the tag ``[solid]`` (or ``[solid carbide]``, any case) in
the tool's **Comment** (tool editor > Post Processor tab > Comment) or in
its **Description**.  The tag is removed from the description shown on the
sheet, and the renderer then draws the holder and the stand-in insert as one
solid body.  See :data:`SOLID_TAG_HELP`.
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import fields
from typing import Any

from .sheet_data import ToolInfo


SOLID_TAG_HELP = (
    "Add [solid] to the tool's Comment (Post Processor tab) or Description "
    "to render it as one solid body instead of holder + insert."
)

# ``[solid]`` or ``[solid carbide]`` / ``[solid-carbide]``, any case.  The
# brackets keep an ordinary description ("Solid Carbide Boring Bar") from
# switching the rendering on by accident.
_SOLID_TAG_RE = re.compile(r"\[\s*solid(?:[\s_-]*carbide)?\s*\]", re.IGNORECASE)

# ISO insert shape letters -> nose (included) angle in degrees.
INSERT_ANGLES: dict[str, float] = {
    "A": 85, "B": 82, "C": 80, "D": 55, "E": 75, "H": 120, "K": 55,
    "L": 90, "M": 86, "O": 135, "P": 108, "R": 360, "S": 90, "T": 60,
    "V": 35, "W": 80,
}
_INSERT_NAMES = {"R": "round", "S": "square", "T": "triangle", "W": "trigon"}


def has_solid_tag(*texts: str) -> bool:
    """True when any of *texts* carries the ``[solid]`` designation tag."""
    return any(_SOLID_TAG_RE.search(t or "") for t in texts)


_SOLID_TAG_SPAN_RE = re.compile(r"[ \t]*" + _SOLID_TAG_RE.pattern + r"[ \t]*",
                                re.IGNORECASE)


def strip_solid_tag(text: str) -> str:
    """Return *text* without the ``[solid]`` tag; whitespace away from the tag is kept."""
    def _gap(m):
        inner = m.start() > 0 and m.end() < len(m.string)
        return " " if inner else ""
    return _SOLID_TAG_SPAN_RE.sub(_gap, text or "")


# ---------------------------------------------------------------------------
# Angle conventions: the one place.  ToolInfo.tip_angle is the FULL point angle
# (118 for a jobber drill, 90 for a spot drill) and ToolInfo.taper_angle the
# HALF angle from the tool axis (45 for a 90 deg chamfer mill, 30 for a 60 deg
# center-drill countersink), for every tool type.  Both decoders (this module
# and cam_data's parameter reads) go through these two helpers.
# ---------------------------------------------------------------------------

def tip_full_angle(sig: float) -> float:
    """A point angle in degrees (JSON ``SIG``, ``tool_tipAngle``) as the full angle."""
    # LIVE CHECK: read geometry.SIG of a stock 118 deg jobber drill: 118 proves the full
    # angle (keep), 59 means the half angle (return sig * 2).
    return sig


def taper_half_angle(ta: float, tool_type: str = "") -> float:
    """A taper angle in degrees (JSON ``TA``, ``tool_taperedAngle``) as the half angle."""
    # LIVE CHECK: read geometry.TA of a stock 90 deg chamfer mill (45 = half) and of a
    # 60 deg center drill: 30 proves the half angle (keep); 60 means a center drill's TA is
    # included (return ta / 2 when "center drill" is in tool_type).
    return ta


def clamp_length_below_holder(t: ToolInfo) -> None:
    """Cap the stickout at the overall length; runs after every overlay."""
    if t.overall_length > 0 and t.length_below_holder > t.overall_length:
        t.length_below_holder = t.overall_length


def unit_scales(unit: str | None) -> tuple[float, float]:
    """Return ``(to_mm, to_cm)`` factors for a toolJson unit string.

    Anything that is not "inches" is millimetres, as ``cam_data`` has always
    assumed for a missing unit.
    """
    if (unit or "").strip().lower() in ("inches", "inch", "in"):
        return 25.4, 2.54
    return 1.0, 0.1


def insert_type_label(shape: str) -> str:
    """Human label for a toolJson insert shape code ("C" -> "ISO C 80°")."""
    code = (shape or "").strip()
    if len(code) == 1 and code.upper() in INSERT_ANGLES:
        c = code.upper()
        if c in _INSERT_NAMES:
            return f"ISO {c} {_INSERT_NAMES[c]}"
        return f"ISO {c} {INSERT_ANGLES[c]:g}°"
    return code[:1].upper() + code[1:] if code else ""


def holder_type_label(style: str) -> str:
    """Human label for a toolJson holder style ("J" -> "ISO J")."""
    s = (style or "").strip()
    if len(s) == 1 and s.isalpha():
        return f"ISO {s.upper()}"
    return s[:1].upper() + s[1:] if s else ""


def _num(d: dict, key: str) -> float:
    """Read a numeric field, treating a missing / non-numeric value as 0."""
    v = d.get(key, 0) if isinstance(d, dict) else 0
    if isinstance(v, bool):
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _segments(raw, to_mm: float) -> list:
    out = []
    for seg in raw or []:
        h = _num(seg, "height") * to_mm
        if h > 0:
            out.append((h,
                        _num(seg, "lower-diameter") * to_mm,
                        _num(seg, "upper-diameter") * to_mm))
    return out


def tessellate_profile(profile, to_mm: float) -> list:
    """Turn a form-mill ``geometry.profile`` into ``[(z_mm, r_mm), ...]``.

    Each entry is ``{"end": [x, z]}`` (a line from the previous point) or an
    arc ``{"arc": true, "ccw": bool, "center": [x, z], "end": [x, z]}``; ``x``
    is the radius and ``z`` the height above the tip.  The trailing points
    back on the axis (the closing edge at the top) are dropped: the renderer
    mirrors the outline about the axis itself.
    """
    pts: list = []
    for entry in profile or []:
        end = entry.get("end") if isinstance(entry, dict) else None
        if not end or len(end) < 2:
            continue
        x1, z1 = float(end[0]), float(end[1])
        if entry.get("arc") and pts and entry.get("center"):
            cx, cz = float(entry["center"][0]), float(entry["center"][1])
            x0, z0 = pts[-1][1] / to_mm, pts[-1][0] / to_mm
            r = math.hypot(x0 - cx, z0 - cz)
            a0 = math.atan2(z0 - cz, x0 - cx)
            a1 = math.atan2(z1 - cz, x1 - cx)
            if entry.get("ccw"):
                while a1 <= a0:
                    a1 += 2 * math.pi
            else:
                while a1 >= a0:
                    a1 -= 2 * math.pi
            n = max(4, int(abs(a1 - a0) / (math.pi / 24)))
            for i in range(1, n):
                a = a0 + (a1 - a0) * i / n
                pts.append(((cz + r * math.sin(a)) * to_mm,
                            (cx + r * math.cos(a)) * to_mm))
        pts.append((z1 * to_mm, x1 * to_mm))
    while len(pts) > 1 and pts[-1][1] <= 1e-9:
        pts.pop()
    return pts


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def load(tool_json: Any) -> dict:
    """Accept a JSON string (``Tool.toJson()``) or an already-parsed dict."""
    if isinstance(tool_json, dict):
        return tool_json
    data = json.loads(tool_json)
    if not isinstance(data, dict):
        raise ValueError(f"tool JSON must be an object, got {type(data).__name__}")
    return data


def from_tool_json(tool_json: Any) -> ToolInfo:
    """Return a :class:`ToolInfo` for a library tool's JSON.

    Fills everything the renderer and the sheet tables read.  Operation-only
    data (cycle time, the operation's feed and speed) stays at its default.
    """
    tj = load(tool_json)
    _, to_cm = unit_scales(tj.get("unit"))
    geom = tj.get("geometry") or {}
    post = tj.get("post-process") or {}
    holder = tj.get("holder") if isinstance(tj.get("holder"), dict) else {}

    t = ToolInfo()
    t.tool_type = tj.get("type", "") or ""
    t.description = tj.get("description", "") or ""
    t.vendor = tj.get("vendor", "") or ""
    t.part_number = tj.get("product-id", "") or ""
    t.tool_number = int(_num(post, "number"))
    t.length_offset = int(_num(post, "length-offset")) or t.tool_number
    t.diameter_offset = int(_num(post, "diameter-offset")) or t.tool_number
    t.holder_description = holder.get("description", "") or ""
    t.holder_id = holder.get("product-id", "") or ""

    t.diameter = _num(geom, "DC") * to_cm
    t.flute_length = _num(geom, "LCF") * to_cm
    t.overall_length = _num(geom, "OAL") * to_cm
    t.number_of_flutes = int(_num(geom, "NOF"))

    apply_tool_json(t, tj)
    if t.is_turning_tool:
        t.compensation_offset = int(_num(post, "compensation-offset"))
    clamp_length_below_holder(t)
    return t


def apply_tool_json(t: ToolInfo, tj: dict) -> None:
    """Overlay what a tool JSON defines onto *t* (shared with ``cam_data``), all or nothing.

    The JSON wins wherever it carries a value, except ``tip_angle``, filled only while
    still 0.  A decode that raises leaves *t* exactly as it was.
    """
    staged = copy.deepcopy(t)
    _overlay(staged, tj)
    for f in fields(t):
        setattr(t, f.name, getattr(staged, f.name))


def _overlay(t: ToolInfo, tj: dict) -> None:
    """Write the JSON's values into *t* (a staged copy: this may raise partway)."""
    to_mm, to_cm = unit_scales(tj.get("unit"))
    geom = tj.get("geometry") or {}
    post = tj.get("post-process") or {}
    holder = tj.get("holder") if isinstance(tj.get("holder"), dict) else {}

    tj_type = tj.get("type", "") or ""
    if tj_type:
        t.tool_type = tj_type
    if tj.get("guid"):
        t.guid = str(tj["guid"])
    if tj.get("vendor"):
        t.vendor = tj["vendor"]
    t.comment = post.get("comment", "") or t.comment
    if has_solid_tag(t.description, tj.get("description", ""), t.comment):
        t.is_solid_tool = True
    t.description = strip_solid_tag(t.description)

    # Holder segments use the holder's own unit when it states one.
    h_to_mm, h_to_cm = unit_scales(holder.get("unit") or tj.get("unit"))
    if holder.get("segments"):
        t.holder_segments = _segments(holder.get("segments"), h_to_mm)
    elif tj_type.lower() == "holder" and tj.get("segments"):
        # A holder-only library entry keeps its segments at the top level.
        t.holder_segments = _segments(tj.get("segments"), to_mm)

    shaft = tj.get("shaft") if isinstance(tj.get("shaft"), dict) else {}
    if shaft.get("segments"):
        t.shaft_sections = _segments(shaft.get("segments"), to_mm)

    if "RE" in geom:
        t.corner_radius = _num(geom, "RE") * to_cm

    if t.tip_angle == 0:
        t.tip_angle = tip_full_angle(_num(geom, "SIG") or _num(geom, "tip-angle")
                                     or _num(geom, "CSA"))
    ta = _num(geom, "TA") or _num(geom, "taper-angle")
    if ta > 0:
        t.taper_angle = taper_half_angle(ta, t.tool_type)

    tip_d = _num(geom, "tip-diameter")
    if tip_d > 0:
        t.tip_diameter = tip_d * to_cm
    elif _num(geom, "DC2") > 0 and t.tip_diameter == 0:
        t.tip_diameter = _num(geom, "DC2") * to_cm
    if _num(geom, "tip-length") > 0:
        t.tip_length = _num(geom, "tip-length") * to_cm
    if _num(geom, "DCX") > 0:
        t.max_diameter = _num(geom, "DCX") * to_cm
    if _num(geom, "SFDM") > 0:
        t.shaft_diameter = _num(geom, "SFDM") * to_cm
    if _num(geom, "shoulder-diameter") > 0:
        t.shoulder_diameter = _num(geom, "shoulder-diameter") * to_cm
    if _num(geom, "shoulder-length") > 0:
        t.shoulder_length = _num(geom, "shoulder-length") * to_cm
    if _num(geom, "TP") > 0:
        t.thread_pitch = _num(geom, "TP") * to_cm
    if _num(geom, "thread-profile-angle") > 0:
        t.thread_profile_angle = _num(geom, "thread-profile-angle")
    if isinstance(geom.get("profile"), list):
        t.form_profile = tessellate_profile(geom["profile"], to_mm)

    lb = _num(geom, "LB") * to_cm
    agl = _num(geom, "assemblyGaugeLength") * to_cm
    hgl = _num(holder, "gaugeLength") * h_to_cm
    if lb > 0:
        t.body_length = t.length_below_holder = lb
    elif agl > 0 and hgl > 0 and agl > hgl:
        # LIVE CHECK: an inch tool in a mm holder: assemblyGaugeLength * 25.4 minus
        # holder.gaugeLength (mm) should equal LB * 25.4, proving agl is in the tool's unit.
        t.length_below_holder = agl - hgl

    if tj_type.lower().startswith("turning"):
        t.is_turning_tool = True
        _apply_turning(t, tj, to_cm)


def _apply_turning(t: ToolInfo, tj: dict, to_cm: float) -> None:
    """Decode the insert (``geometry``), holder and ``setup`` of a lathe tool."""
    geom = tj.get("geometry") or {}
    holder = tj.get("holder") if isinstance(tj.get("holder"), dict) else {}
    setup = tj.get("setup") if isinstance(tj.get("setup"), dict) else {}
    _, h_to_cm = unit_scales(holder.get("unit") or tj.get("unit"))

    shape = str(geom.get("SC", "") or "")
    t.insert_shape = shape
    t.insert_type = insert_type_label(shape) or t.insert_type

    size = _num(geom, "INSD") * to_cm
    iso_shape = len(shape.strip()) == 1
    if size > 0 and iso_shape:
        # INSD is the inscribed circle unless the size is given as the
        # cutting-edge length (SIZE_SPECIFICATION_MODE "CE").
        if str(geom.get("SIZE_SPECIFICATION_MODE", "IC")).upper() == "CE":
            t.edge_length = size
        else:
            t.inscribed_circle = size
    nose = _num(geom, "RE") * to_cm
    if nose > 0:
        t.nose_radius = nose
    if _num(geom, "RA") > 0:
        t.relief_angle = _num(geom, "RA")
    t.insert_thickness = _num(geom, "S") * to_cm
    t.insert_width = _num(geom, "tool_insertWidth") * to_cm
    t.insert_length = _num(geom, "OAL") * to_cm
    if _num(geom, "tool_grooveWidth") > 0:
        t.groove_width = _num(geom, "tool_grooveWidth") * to_cm

    t.holder_style = str(holder.get("THSC", "") or "")
    t.holder_type = holder_type_label(t.holder_style) or t.holder_type
    t.holder_shank_width = _num(holder, "W") * h_to_cm
    t.holder_shank_height = _num(holder, "H") * h_to_cm
    t.holder_length = _num(holder, "OAL") * h_to_cm
    t.holder_head_length = _num(holder, "LH") * h_to_cm
    t.holder_cutting_width = _num(holder, "CW") * h_to_cm
    t.holder_round_shank = bool(holder.get("tool_roundShank", False))
    hand = str(holder.get("HAND", "") or "").upper()
    if hand in ("L", "R", "N"):
        t.hand = hand

    t.mount_angle = _num(setup, "angle")
    comp = str(setup.get("compensation", "") or "")
    if comp:
        t.compensation_mode = comp[:1].upper() + comp[1:]
