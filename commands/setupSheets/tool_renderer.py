"""Generate SVG graphics of tool assemblies.

Produces a 2-D profile view of each tool using actual holder segment
geometry from Fusion 360's ``toolJson`` data when available.  Distinct
colours are used for each zone:

    holder   (warm gray, real profile from toolJson segments)
    shaft    (light steel, rendered at correct shaft_diameter)
    shoulder (medium gray, transition from flute to shaft)
    flutes   (blue)
    tip      (shape varies by tool type)

The SVG is self-contained (inline styles, no external refs) and can be
saved as a standalone .svg file or embedded directly in HTML / markdown.

Supported tool types (matching Fusion 360 toolJson ``type`` values):
  flat end mill, ball end mill, bull nose end mill,
  drill, center drill, spot drill,
  chamfer mill, face mill, lollipop mill, tapered mill,
  tap right hand, tap left hand,
  reamer, boring bar, counter bore, counter sink,
  thread mill, slot mill, dovetail mill,
  radius mill, form mill, engrave / engraving cutter,
  probe, turning general (and other turning variants).
"""

from __future__ import annotations

import math
import os
from typing import TYPE_CHECKING

from .formatters import cm_to_mm

if TYPE_CHECKING:
    from .sheet_data import ToolInfo


# ---------------------------------------------------------------------------
# Colour palette
# ---------------------------------------------------------------------------
_COL_HOLDER      = "#9a9a9a"
_COL_HOLDER_S    = "#555"
_COL_SHAFT       = "#c0c0c0"
_COL_SHAFT_S     = "#666"
_COL_SHOULDER    = "#b0b0b0"
_COL_SHOULDER_S  = "#666"
_COL_FLUTE       = "#4a90d9"
_COL_FLUTE_S     = "#2b5a8c"
_COL_TIP         = "#4a90d9"
_COL_TIP_S       = "#2b5a8c"
_COL_GAUGE       = "#d32"
_COL_INSERT      = "#e8c040"
_COL_INSERT_S    = "#a08020"


# ---------------------------------------------------------------------------
# Tool-type classification
# ---------------------------------------------------------------------------

def _classify(tool: "ToolInfo") -> str:
    """Return a normalised tool-type key for rendering dispatch."""
    tt = (tool.tool_type or "").lower().strip()

    # Direct matches (order matters — more specific before general).
    _MAP = {
        "ball end mill":      "ball",
        "bull nose end mill": "bull",
        "flat end mill":      "flat",
        "chamfer mill":       "chamfer",
        "dovetail mill":      "dovetail",
        "tapered mill":       "tapered",
        "face mill":          "face",
        "lollipop mill":      "lollipop",
        "thread mill":        "thread",
        "slot mill":          "slot",
        "radius mill":        "radius",
        "form mill":          "form",
        "center drill":       "center_drill",
        "spot drill":         "spot_drill",
        "drill":              "drill",
        "counter sink":       "countersink",
        "countersink":        "countersink",
        "counter bore":       "counterbore",
        "counterbore":        "counterbore",
        "reamer":             "reamer",
        "boring bar":         "boring",
        "tap right hand":     "tap",
        "tap left hand":      "tap",
        "engrave":            "engrave",
        "engraving cutter":   "engrave",
        "probe":              "probe",
        "holder only":        "holder_only",
        "laser cutter":       "jet",
        "waterjet":           "jet",
        "plasma cutter":      "jet",
        "marker":             "jet",
    }
    for key, val in _MAP.items():
        if key in tt:
            return val

    # Keyword fallback.
    if "ball" in tt:              return "ball"
    if "bull" in tt:              return "bull"
    if "chamfer" in tt:           return "chamfer"
    if "dovetail" in tt:          return "dovetail"
    if "taper" in tt:             return "tapered"
    if "drill" in tt:             return "drill"
    if "thread" in tt:            return "thread"
    if "slot" in tt or "t-slot" in tt or "woodruff" in tt: return "slot"
    if "lollipop" in tt:          return "lollipop"
    if "face" in tt:              return "face"
    if "countersink" in tt:       return "countersink"
    if "counterbore" in tt:       return "counterbore"
    if "ream" in tt:              return "reamer"
    if "bore" in tt or "boring" in tt: return "boring"
    if "tap" in tt:               return "tap"
    if "radius" in tt:            return "radius"
    if "engrav" in tt:            return "engrave"
    if "probe" in tt:             return "probe"
    if "turning" in tt:           return "turning"
    if "form" in tt:              return "form"
    if "holder" in tt:            return "holder_only"
    if any(k in tt for k in ("laser", "waterjet", "plasma", "marker", "jet")):
        return "jet"

    # Ultimate fallback: infer from geometry.
    cr = cm_to_mm(tool.corner_radius) if tool.corner_radius else 0
    dia = cm_to_mm(tool.diameter) if tool.diameter else 0
    if cr > 0 and dia > 0 and cr >= dia / 2 - 0.01:
        return "ball"
    if cr > 0:
        return "bull"
    return "flat"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def render_tool_svg(tool: "ToolInfo", height_px: int = 200) -> str:
    """Return an SVG string depicting the tool assembly profile."""

    # Turning / lathe tools have a fundamentally different geometry
    # (rectangular shank + indexable insert) — use a dedicated renderer
    # that bypasses the cylindrical holder→shaft→shoulder→flutes pipeline.
    # Check the is_turning_tool flag FIRST because _classify() keyword
    # fallbacks can mis-match turning sub-types (e.g. "turning boring"
    # matches "boring" → milling boring bar, "turning threading" matches
    # "thread" → thread mill).
    if getattr(tool, 'is_turning_tool', False):
        return _render_turning_svg(tool, height_px)

    kind = _classify(tool)
    if kind == "turning":
        return _render_turning_svg(tool, height_px)

    # Holder-only and jet/laser/waterjet/plasma tools use simplified
    # renderers since they have no standard cutting geometry.
    if kind == "holder_only":
        return _render_holder_only_svg(tool, height_px)
    if kind == "jet":
        return _render_jet_svg(tool, height_px)

    dia = max(cm_to_mm(tool.diameter), 1.0)
    flute_len = max(cm_to_mm(tool.flute_length), 0.5)
    cr = cm_to_mm(tool.corner_radius)
    shaft_dia = cm_to_mm(tool.shaft_diameter) if tool.shaft_diameter else dia
    shoulder_dia = cm_to_mm(tool.shoulder_diameter) if getattr(tool, 'shoulder_diameter', 0) else dia
    shoulder_len = cm_to_mm(tool.shoulder_length) if getattr(tool, 'shoulder_length', 0) else 0
    tip_dia = cm_to_mm(tool.tip_diameter) if getattr(tool, 'tip_diameter', 0) else 0

    # Stickout = length below holder (tool portion visible below holder).
    stickout = cm_to_mm(tool.length_below_holder) if tool.length_below_holder else 0
    if stickout < flute_len:
        stickout = flute_len + 2.0

    # Shaft sections (if provided from toolJson or params).
    shaft_sections = list(tool.shaft_sections) if getattr(tool, 'shaft_sections', None) else []

    # Shoulder height: from toolJson shoulder-length or body_length - fluteLen.
    # When shaft sections define the upper geometry, skip the body_length
    # fallback — body_length often includes the shaft and would create a
    # massive false taper that swallows the shaft section space.
    if shoulder_len > 0:
        shoulder_h = max(shoulder_len - flute_len, 0)
    elif shaft_sections:
        shoulder_h = 0
    else:
        body_len_mm = cm_to_mm(tool.body_length) if tool.body_length else flute_len
        shoulder_h = max(body_len_mm - flute_len, 0)

    # Shaft height = stickout minus flutes minus shoulder.
    remaining_shaft = max(stickout - flute_len - shoulder_h, 0)

    # Holder segments.
    has_holder = bool(tool.holder_segments)
    holder_segs = list(tool.holder_segments) if has_holder else []
    holder_h = sum(s[0] for s in holder_segs)

    # Compute total height.
    # Shaft sections represent real geometry — never scale them.
    # If LBH leaves more space than defined sections fill, a gap-fill
    # cylinder is drawn at the topmost section diameter (see below).
    if shaft_sections:
        shaft_total = sum(s[0] for s in shaft_sections)
        gap_fill_h = max(remaining_shaft - shaft_total, 0)
        visible_shaft_h = shaft_total + gap_fill_h
    else:
        shaft_total = 0
        gap_fill_h = 0
        visible_shaft_h = remaining_shaft

    tool_h = flute_len + shoulder_h + visible_shaft_h
    total_h = tool_h + (holder_h if has_holder else 2) + 4  # 4px padding

    # Maximum width — include dovetail/lollipop expansion.
    max_w = max(dia, shaft_dia, shoulder_dia, tip_dia)
    kind = _classify(tool)
    if kind == "dovetail":
        taper = getattr(tool, 'taper_angle', 0) or 45
        bot_hw = dia / 2 + flute_len * math.tan(math.radians(taper))
        if tip_dia > 0:
            bot_hw = tip_dia / 2
        max_w = max(max_w, bot_hw * 2)
    for s in holder_segs:
        max_w = max(max_w, s[1], s[2])

    scale = height_px / total_h
    width_px = max(int(max_w * scale) + 24, 60)
    cx = width_px / 2

    parts: list[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width_px}" height="{height_px}" '
        f'viewBox="0 0 {width_px} {height_px}">'
    )

    y = 2 * scale

    # ---- Holder ----
    if has_holder:
        y = _draw_holder(parts, holder_segs, scale, cx, y)

    # ---- Gauge line ----
    gl_w = max_w * scale / 2 + 4
    parts.append(
        f'<line stroke="{_COL_GAUGE}" stroke-width="0.6" stroke-dasharray="3,2" '
        f'x1="{cx - gl_w:.1f}" y1="{y:.1f}" '
        f'x2="{cx + gl_w:.1f}" y2="{y:.1f}"/>'
    )

    # ---- Shaft ----
    if shaft_sections:
        # If LBH leaves space above the defined sections, fill the gap
        # with a plain cylinder at tool_shaftDiameter.
        if gap_fill_h > 0:
            y = _draw_plain_shaft(parts, shaft_dia, gap_fill_h, scale, cx, y)
        y = _draw_shaft_sections(parts, shaft_sections, scale, cx, y)
    elif remaining_shaft > 0:
        y = _draw_plain_shaft(parts, shaft_dia, remaining_shaft, scale, cx, y)

    # ---- Shoulder ----
    if shoulder_h > 0:
        # When shaft sections exist, the shoulder top connects at the
        # bottom shaft section's lower diameter, not at shaft_dia.
        if shaft_sections:
            shoulder_top = shaft_sections[0][1]   # bottom seg lower_d
        else:
            shoulder_top = shaft_dia

        # For tool types whose cutting section handles its own width
        # transition (e.g. slot mills have a narrow neck then a wide
        # disc; lollipop mills have a neck then a ball), the shoulder
        # must connect at the neck diameter, not the cutting diameter.
        if kind in ("slot", "lollipop"):
            shoulder_bot = cm_to_mm(tool.shaft_diameter) if tool.shaft_diameter else dia * 0.5
        else:
            shoulder_bot = dia

        y = _draw_shoulder(parts, shoulder_top, shoulder_bot, shoulder_h, scale, cx, y)

    # ---- Flutes / cutting portion (type-specific) ----
    _draw_cutting(parts, kind, tool, dia, flute_len, cr, tip_dia, scale, cx, y)

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Drawing helpers — upper assembly (shared across all tool types)
# ---------------------------------------------------------------------------

def _draw_holder(parts: list[str], holder_segs, scale, cx, y) -> float:
    for h_mm, lower_d, upper_d in reversed(holder_segs):
        sh = h_mm * scale
        if sh < 0.15:
            y += sh
            continue
        tw = upper_d * scale / 2
        bw = lower_d * scale / 2
        parts.append(
            f'<polygon fill="{_COL_HOLDER}" stroke="{_COL_HOLDER_S}" stroke-width="0.5" '
            f'points="{cx - tw:.1f},{y:.1f} {cx + tw:.1f},{y:.1f} '
            f'{cx + bw:.1f},{y + sh:.1f} {cx - bw:.1f},{y + sh:.1f}"/>'
        )
        y += sh
    return y


def _draw_shaft_sections(parts, shaft_sections, scale, cx, y) -> float:
    # Shaft segments use the same bottom-to-top convention as holder
    # segments in toolJson (index 0 = nearest shoulder/cutting end,
    # last index = nearest holder).  Reverse to draw top-down.
    for sh_h, sh_ld, sh_ud in reversed(shaft_sections):
        if sh_h <= 0:
            continue
        seg_h_px = sh_h * scale
        tw = sh_ud * scale / 2
        bw = sh_ld * scale / 2
        parts.append(
            f'<polygon fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
            f'points="{cx - tw:.1f},{y:.1f} {cx + tw:.1f},{y:.1f} '
            f'{cx + bw:.1f},{y + seg_h_px:.1f} {cx - bw:.1f},{y + seg_h_px:.1f}"/>'
        )
        y += seg_h_px
    return y


def _draw_plain_shaft(parts, shaft_dia, height_mm, scale, cx, y) -> float:
    sw = shaft_dia * scale / 2
    sh_px = height_mm * scale
    parts.append(
        f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
        f'x="{cx - sw:.1f}" y="{y:.1f}" '
        f'width="{sw * 2:.1f}" height="{sh_px:.1f}"/>'
    )
    return y + sh_px


def _draw_shoulder(parts, shaft_dia, flute_dia, shoulder_h, scale, cx, y) -> float:
    sw_top = shaft_dia * scale / 2
    sw_bot = flute_dia * scale / 2
    sh2 = shoulder_h * scale
    parts.append(
        f'<polygon fill="{_COL_SHOULDER}" stroke="{_COL_SHOULDER_S}" stroke-width="0.5" '
        f'points="{cx - sw_top:.1f},{y:.1f} {cx + sw_top:.1f},{y:.1f} '
        f'{cx + sw_bot:.1f},{y + sh2:.1f} {cx - sw_bot:.1f},{y + sh2:.1f}"/>'
    )
    return y + sh2


# ---------------------------------------------------------------------------
# Drawing helpers — cutting portion (type-specific)
# ---------------------------------------------------------------------------

def _draw_cutting(parts, kind, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    """Dispatch to the correct cutting-profile renderer."""
    dispatch = {
        "flat":         _cut_flat,
        "ball":         _cut_ball,
        "bull":         _cut_bull,
        "drill":        _cut_drill,
        "center_drill": _cut_drill,
        "spot_drill":   _cut_drill,
        "chamfer":      _cut_chamfer,
        "countersink":  _cut_countersink,
        "dovetail":     _cut_dovetail,
        "tapered":      _cut_tapered,
        "face":         _cut_face,
        "lollipop":     _cut_lollipop,
        "thread":       _cut_thread,
        "slot":         _cut_slot,
        "radius":       _cut_radius,
        "form":         _cut_flat,
        "counterbore":  _cut_counterbore,
        "reamer":       _cut_reamer,
        "boring":       _cut_boring,
        "tap":          _cut_tap,
        "engrave":      _cut_engrave,
        "probe":        _cut_probe,
    }
    fn = dispatch.get(kind, _cut_flat)
    fn(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y)


# ---- Flat end mill ----
def _cut_flat(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - fw:.1f}" y="{y:.1f}" '
        f'width="{fw * 2:.1f}" height="{fh:.1f}"/>'
    )


# ---- Ball end mill ----
def _cut_ball(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    rect_h = max(fh - fw, 0)
    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - fw:.1f}" y="{y:.1f}" '
        f'width="{fw * 2:.1f}" height="{rect_h:.1f}"/>'
    )
    arc_y = y + rect_h
    parts.append(
        f'<path fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'd="M {cx - fw:.1f},{arc_y:.1f} '
        f'A {fw:.1f},{fw:.1f} 0 0 0 {cx + fw:.1f},{arc_y:.1f} Z"/>'
    )


# ---- Bull nose end mill (corner radius) ----
def _cut_bull(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    r_px = min(cr * scale, fw, fh)       # clamp to half-width / height
    if r_px < 0.5:
        # Negligible radius — fall back to flat rect.
        _cut_flat(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y)
        return
    # Path: square top edge, straight sides, radiused bottom corners.
    lx = cx - fw              # left x
    rx_ = cx + fw             # right x
    ty = y                    # top y
    by = y + fh               # bottom y
    parts.append(
        f'<path fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'd="M {lx:.1f},{ty:.1f} '
        f'L {rx_:.1f},{ty:.1f} '
        f'L {rx_:.1f},{by - r_px:.1f} '
        f'A {r_px:.1f},{r_px:.1f} 0 0 1 {rx_ - r_px:.1f},{by:.1f} '
        f'L {lx + r_px:.1f},{by:.1f} '
        f'A {r_px:.1f},{r_px:.1f} 0 0 1 {lx:.1f},{by - r_px:.1f} Z"/>'
    )


# ---- Drill / center drill / spot drill ----
def _cut_drill(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    point_angle = getattr(tool, 'tip_angle', 0) or 118
    half_angle = math.radians(point_angle / 2)
    tip_h_mm = (dia / 2) / math.tan(half_angle) if half_angle > 0 else dia * 0.3
    tip_h = min(tip_h_mm * scale, fh * 0.5)
    body_h = max(fh - tip_h, 0)

    if body_h > 0:
        parts.append(
            f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
            f'x="{cx - fw:.1f}" y="{y:.1f}" '
            f'width="{fw * 2:.1f}" height="{body_h:.1f}"/>'
        )
    py = y + body_h
    parts.append(
        f'<polygon fill="{_COL_TIP}" stroke="{_COL_TIP_S}" stroke-width="0.5" '
        f'points="{cx - fw:.1f},{py:.1f} {cx + fw:.1f},{py:.1f} '
        f'{cx:.1f},{py + tip_h:.1f}"/>'
    )


# ---- Chamfer mill ----
def _cut_chamfer(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    taper_angle = getattr(tool, 'taper_angle', 0) or 45
    tip_hw_mm = max(dia / 2 - flute_len * math.tan(math.radians(taper_angle)), 0)
    tip_hw = tip_hw_mm * scale
    td = cm_to_mm(getattr(tool, 'tip_diameter', 0) or 0)
    if td > 0:
        tip_hw = td * scale / 2

    parts.append(
        f'<polygon fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'points="{cx - fw:.1f},{y:.1f} {cx + fw:.1f},{y:.1f} '
        f'{cx + tip_hw:.1f},{y + fh:.1f} {cx - tip_hw:.1f},{y + fh:.1f}"/>'
    )
    if tip_hw > 0.5:
        parts.append(
            f'<line stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
            f'x1="{cx - tip_hw:.1f}" y1="{y + fh:.1f}" '
            f'x2="{cx + tip_hw:.1f}" y2="{y + fh:.1f}"/>'
        )


# ---- Countersink ----
def _cut_countersink(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    parts.append(
        f'<polygon fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'points="{cx - fw:.1f},{y:.1f} {cx + fw:.1f},{y:.1f} '
        f'{cx:.1f},{y + fh:.1f}"/>'
    )


# ---- Dovetail mill (inverted taper — wider at bottom) ----
def _cut_dovetail(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw_top = dia * scale / 2
    fh = flute_len * scale
    taper_angle = getattr(tool, 'taper_angle', 0) or 45
    bot_hw_mm = dia / 2 + flute_len * math.tan(math.radians(taper_angle))
    bot_hw = bot_hw_mm * scale
    td = cm_to_mm(getattr(tool, 'tip_diameter', 0) or 0)
    if td > 0:
        bot_hw = td * scale / 2

    parts.append(
        f'<polygon fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'points="{cx - fw_top:.1f},{y:.1f} {cx + fw_top:.1f},{y:.1f} '
        f'{cx + bot_hw:.1f},{y + fh:.1f} {cx - bot_hw:.1f},{y + fh:.1f}"/>'
    )


# ---- Tapered end mill ----
def _cut_tapered(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    taper_angle = getattr(tool, 'taper_angle', 0) or 3
    tip_hw_mm = max(dia / 2 - flute_len * math.tan(math.radians(taper_angle)), 0.2)
    tip_hw = max(tip_hw_mm * scale, 0.5)

    parts.append(
        f'<polygon fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'points="{cx - fw:.1f},{y:.1f} {cx + fw:.1f},{y:.1f} '
        f'{cx + tip_hw:.1f},{y + fh:.1f} {cx - tip_hw:.1f},{y + fh:.1f}"/>'
    )


# ---- Face mill ----
def _cut_face(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    chamfer = min(fh * 0.15, fw * 0.1)
    parts.append(
        f'<polygon fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'points="{cx - fw:.1f},{y:.1f} {cx + fw:.1f},{y:.1f} '
        f'{cx + fw:.1f},{y + fh - chamfer:.1f} '
        f'{cx + fw - chamfer:.1f},{y + fh:.1f} '
        f'{cx - fw + chamfer:.1f},{y + fh:.1f} '
        f'{cx - fw:.1f},{y + fh - chamfer:.1f}"/>'
    )


# ---- Lollipop / undercut mill ----
def _cut_lollipop(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    neck_dia = cm_to_mm(tool.shaft_diameter) if tool.shaft_diameter else dia * 0.5
    neck_w = neck_dia * scale / 2
    ball_r = fw
    neck_h = max(fh - ball_r * 2, 0)

    if neck_h > 0:
        parts.append(
            f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
            f'x="{cx - neck_w:.1f}" y="{y:.1f}" '
            f'width="{neck_w * 2:.1f}" height="{neck_h:.1f}"/>'
        )
    ball_cy = y + neck_h + ball_r
    parts.append(
        f'<circle fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'cx="{cx:.1f}" cy="{ball_cy:.1f}" r="{ball_r:.1f}"/>'
    )


# ---- Thread mill ----
def _cut_thread(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    thread_w = fw
    body_w = fw * 0.65
    body_h = max(fh * 0.5, 1)
    thread_h = fh - body_h

    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - body_w:.1f}" y="{y:.1f}" '
        f'width="{body_w * 2:.1f}" height="{body_h:.1f}"/>'
    )
    ty = y + body_h
    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - thread_w:.1f}" y="{ty:.1f}" '
        f'width="{thread_w * 2:.1f}" height="{thread_h:.1f}"/>'
    )
    n_lines = max(int(thread_h / (2.5 * scale if scale > 0 else 1)), 2)
    step = thread_h / (n_lines + 1)
    for i in range(1, n_lines + 1):
        ly = ty + step * i
        parts.append(
            f'<line stroke="{_COL_FLUTE_S}" stroke-width="0.3" '
            f'x1="{cx - thread_w:.1f}" y1="{ly:.1f}" '
            f'x2="{cx + thread_w:.1f}" y2="{ly:.1f}"/>'
        )


# ---- Slot / T-slot / woodruff cutter ----
def _cut_slot(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    neck_dia_mm = cm_to_mm(tool.shaft_diameter) if tool.shaft_diameter else dia * 0.5
    neck_w = neck_dia_mm * scale / 2
    disc_h = min(fh * 0.3, fw * 0.4)
    neck_h = max(fh - disc_h, 0)

    if neck_h > 0:
        parts.append(
            f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
            f'x="{cx - neck_w:.1f}" y="{y:.1f}" '
            f'width="{neck_w * 2:.1f}" height="{neck_h:.1f}"/>'
        )
    dy = y + neck_h
    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - fw:.1f}" y="{dy:.1f}" '
        f'width="{fw * 2:.1f}" height="{disc_h:.1f}" '
        f'rx="{min(disc_h * 0.3, 2):.1f}"/>'
    )


# ---- Radius / convex mill ----
def _cut_radius(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    r_bulge = cr * scale if cr > 0 else fw * 0.3
    mid_y = y + fh / 2
    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - fw:.1f}" y="{y:.1f}" '
        f'width="{fw * 2:.1f}" height="{fh:.1f}"/>'
    )
    parts.append(
        f'<path fill="none" stroke="{_COL_FLUTE_S}" stroke-width="0.8" '
        f'd="M {cx - fw:.1f},{y:.1f} '
        f'Q {cx - fw - r_bulge:.1f},{mid_y:.1f} {cx - fw:.1f},{y + fh:.1f}"/>'
    )
    parts.append(
        f'<path fill="none" stroke="{_COL_FLUTE_S}" stroke-width="0.8" '
        f'd="M {cx + fw:.1f},{y:.1f} '
        f'Q {cx + fw + r_bulge:.1f},{mid_y:.1f} {cx + fw:.1f},{y + fh:.1f}"/>'
    )


# ---- Counterbore ----
def _cut_counterbore(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    pilot_dia = tip_dia if tip_dia > 0 else dia * 0.4
    pilot_w = pilot_dia * scale / 2
    pilot_h = min(fh * 0.35, fw)
    body_h = max(fh - pilot_h, 0)

    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - fw:.1f}" y="{y:.1f}" '
        f'width="{fw * 2:.1f}" height="{body_h:.1f}"/>'
    )
    py = y + body_h
    parts.append(
        f'<rect fill="{_COL_TIP}" stroke="{_COL_TIP_S}" stroke-width="0.5" '
        f'x="{cx - pilot_w:.1f}" y="{py:.1f}" '
        f'width="{pilot_w * 2:.1f}" height="{pilot_h:.1f}"/>'
    )


# ---- Reamer ----
def _cut_reamer(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    chamfer_h = min(fh * 0.08, fw * 0.3)
    body_h = max(fh - chamfer_h, 0)

    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - fw:.1f}" y="{y:.1f}" '
        f'width="{fw * 2:.1f}" height="{body_h:.1f}"/>'
    )
    cy = y + body_h
    tip_w = fw * 0.85
    parts.append(
        f'<polygon fill="{_COL_TIP}" stroke="{_COL_TIP_S}" stroke-width="0.5" '
        f'points="{cx - fw:.1f},{cy:.1f} {cx + fw:.1f},{cy:.1f} '
        f'{cx + tip_w:.1f},{cy + chamfer_h:.1f} {cx - tip_w:.1f},{cy + chamfer_h:.1f}"/>'
    )


# ---- Boring bar ----
def _cut_boring(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - fw:.1f}" y="{y:.1f}" '
        f'width="{fw * 2:.1f}" height="{fh:.1f}"/>'
    )
    insert_sz = min(fw * 0.5, fh * 0.15)
    ix = cx + fw
    iy = y + fh - insert_sz * 2
    parts.append(
        f'<polygon fill="#e8c040" stroke="#a08020" stroke-width="0.4" '
        f'points="{ix:.1f},{iy:.1f} '
        f'{ix + insert_sz:.1f},{iy + insert_sz:.1f} '
        f'{ix:.1f},{iy + insert_sz * 2:.1f} '
        f'{ix - insert_sz:.1f},{iy + insert_sz:.1f}"/>'
    )


# ---- Tap ----
def _cut_tap(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    chamfer_h = min(fh * 0.1, fw * 0.4)
    body_h = max(fh - chamfer_h, 0)

    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - fw:.1f}" y="{y:.1f}" '
        f'width="{fw * 2:.1f}" height="{body_h:.1f}"/>'
    )
    n_lines = max(int(body_h / (3 * scale if scale > 0 else 1)), 3)
    step = body_h / (n_lines + 1)
    for i in range(1, n_lines + 1):
        ly = y + step * i
        parts.append(
            f'<line stroke="{_COL_FLUTE_S}" stroke-width="0.3" '
            f'x1="{cx - fw:.1f}" y1="{ly:.1f}" '
            f'x2="{cx + fw:.1f}" y2="{ly:.1f}"/>'
        )
    cy = y + body_h
    tip_w = fw * 0.7
    parts.append(
        f'<polygon fill="{_COL_TIP}" stroke="{_COL_TIP_S}" stroke-width="0.5" '
        f'points="{cx - fw:.1f},{cy:.1f} {cx + fw:.1f},{cy:.1f} '
        f'{cx + tip_w:.1f},{cy + chamfer_h:.1f} {cx - tip_w:.1f},{cy + chamfer_h:.1f}"/>'
    )


# ---- Engraving / V-carve ----
def _cut_engrave(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    td = cm_to_mm(getattr(tool, 'tip_diameter', 0) or 0)
    tip_hw = max(td * scale / 2, 0)

    parts.append(
        f'<polygon fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'points="{cx - fw:.1f},{y:.1f} {cx + fw:.1f},{y:.1f} '
        f'{cx + tip_hw:.1f},{y + fh:.1f} {cx - tip_hw:.1f},{y + fh:.1f}"/>'
    )


# ---- Probe ----
def _cut_probe(parts, tool, dia, flute_len, cr, tip_dia, scale, cx, y):
    fw = dia * scale / 2
    fh = flute_len * scale
    stylus_w = fw * 0.25
    ball_r = fw
    stylus_h = max(fh - ball_r, 0)

    if stylus_h > 0:
        parts.append(
            f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
            f'x="{cx - stylus_w:.1f}" y="{y:.1f}" '
            f'width="{stylus_w * 2:.1f}" height="{stylus_h:.1f}"/>'
        )
    ball_cy = y + stylus_h + ball_r
    parts.append(
        f'<circle fill="#cc3333" stroke="#881111" stroke-width="0.5" '
        f'cx="{cx:.1f}" cy="{ball_cy:.1f}" r="{ball_r:.1f}"/>'
    )


# ---------------------------------------------------------------------------
# Holder-only renderer
# ---------------------------------------------------------------------------

def _render_holder_only_svg(tool: "ToolInfo", height_px: int = 200) -> str:
    """Render a holder-only tool — just the holder body, no cutting end."""
    has_holder = bool(tool.holder_segments)
    holder_segs = list(tool.holder_segments) if has_holder else []

    if not holder_segs:
        # Fabricate a stub if no segments at all.
        dia = max(cm_to_mm(tool.diameter), 10.0)
        holder_segs = [(dia * 2, dia, dia)]

    holder_h = sum(s[0] for s in holder_segs)
    max_w = max(max(s[1], s[2]) for s in holder_segs)
    total_h = holder_h + 4

    scale = height_px / total_h
    width_px = max(int(max_w * scale) + 24, 60)
    cx = width_px / 2

    parts: list[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width_px}" height="{height_px}" '
        f'viewBox="0 0 {width_px} {height_px}">'
    )
    y = 2 * scale
    _draw_holder(parts, holder_segs, scale, cx, y)
    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Jet tool renderer (laser / waterjet / plasma / marker)
# ---------------------------------------------------------------------------

def _render_jet_svg(tool: "ToolInfo", height_px: int = 200) -> str:
    """Render a jet-type tool as a simple nozzle profile."""
    dia = max(cm_to_mm(tool.diameter), 2.0)
    body_dia = dia * 3

    has_holder = bool(tool.holder_segments)
    holder_segs = list(tool.holder_segments) if has_holder else []
    holder_h = sum(s[0] for s in holder_segs)

    nozzle_h = dia * 4
    total_h = nozzle_h + (holder_h if has_holder else 2) + 4
    max_w = max(body_dia, max((max(s[1], s[2]) for s in holder_segs), default=0))

    scale = height_px / total_h
    width_px = max(int(max_w * scale) + 24, 60)
    cx = width_px / 2

    parts: list[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width_px}" height="{height_px}" '
        f'viewBox="0 0 {width_px} {height_px}">'
    )
    y = 2 * scale

    if has_holder:
        y = _draw_holder(parts, holder_segs, scale, cx, y)

    # Nozzle body — tapered from body_dia to a narrow tip.
    bw = body_dia * scale / 2
    tw = dia * scale / 2  # tip width
    nh = nozzle_h * scale
    parts.append(
        f'<polygon fill="#7a7a7a" stroke="#444" stroke-width="0.5" '
        f'points="{cx - bw:.1f},{y:.1f} '
        f'{cx + bw:.1f},{y:.1f} '
        f'{cx + tw:.1f},{y + nh:.1f} '
        f'{cx - tw:.1f},{y + nh:.1f}"/>'
    )

    # Beam / jet indicator (dashed line from nozzle tip).
    beam_y = y + nh
    beam_end = beam_y + dia * 3 * scale
    parts.append(
        f'<line stroke="#ff6600" stroke-width="1.2" stroke-dasharray="3,3" '
        f'x1="{cx:.1f}" y1="{beam_y:.1f}" '
        f'x2="{cx:.1f}" y2="{beam_end:.1f}"/>'
    )

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Turning / lathe tool renderer
# ---------------------------------------------------------------------------

def _classify_turning(tool: "ToolInfo") -> str:
    """Return a turning sub-type key from the tool_type string."""
    tt = (tool.tool_type or "").lower()
    if "boring" in tt:
        return "boring"
    if any(k in tt for k in ("groove", "grooving", "part", "cutoff", "cut-off")):
        return "grooving"
    if "thread" in tt:
        return "threading"
    # "turning general", "turning profiling", "turning facing", etc.
    return "general"


# ---------------------------------------------------------------------------
# ISO insert shape angles — maps ISO code letter to the included angle
# of the standard insert (degrees).  These are used to generate the
# correct polygonal profile for the insert diamond / triangle / etc.
# ---------------------------------------------------------------------------
_INSERT_ANGLE: dict[str, float] = {
    "A": 85,  "B": 82,  "C": 80,  "D": 55,  "E": 75,
    "H": 120, "K": 55,  "L": 90,  "M": 86,  "O": 135,
    "P": 108, "R": 360, "S": 90,  "T": 60,  "V": 35,
    "W": 80,
}


def _parse_insert_angle(tool: "ToolInfo") -> float:
    """Return the insert included angle in degrees from ``insert_type``.

    Falls back to 55° (ISO D) if the insert type is unknown —
    55° diamond is the most common general-purpose turning insert.
    """
    it = (tool.insert_type or "").upper()
    for code, angle in _INSERT_ANGLE.items():
        if f"ISO {code} " in it or f"ISO {code}" == it:
            return angle
    # Keyword fallbacks.
    if "ROUND" in it:
        return 360
    if "SQUARE" in it:
        return 90
    if "TRIANGLE" in it:
        return 60
    return 55  # default: 55° diamond (ISO D)


def _render_turning_svg(tool: "ToolInfo", height_px: int = 200) -> str:
    """Return a self-contained SVG for a turning/lathe tool.

    The profile is rendered in side view with the holder at top and the
    cutting tip pointing downward — matching the orientation of milling
    tools so turning and milling graphics sit consistently together.

    For general/boring tools the insert shape is derived from the ISO
    insert type (``insert_type``) field.  For grooving tools the blade
    width comes from ``groove_width``.  Threading inserts use a 60°
    V-shape.
    """
    sub = _classify_turning(tool)
    hand = (tool.hand or "R").upper()  # default right-hand

    # -- Dimensions (all in mm) --
    ic_mm = cm_to_mm(tool.inscribed_circle) if tool.inscribed_circle else 0
    dia = max(cm_to_mm(tool.diameter), 1.0)
    nr_mm = cm_to_mm(tool.nose_radius) if tool.nose_radius else 0
    gw_mm = cm_to_mm(tool.groove_width) if tool.groove_width else 0
    stickout = cm_to_mm(tool.length_below_holder) if tool.length_below_holder else 0
    flute_len = max(cm_to_mm(tool.flute_length), 0.5)

    # Insert size from IC or diameter.
    insert_sz = ic_mm if ic_mm > 0 else dia
    insert_sz = max(insert_sz, 1.0)

    # Shank cross-section width.
    shank_w = cm_to_mm(tool.shaft_diameter) if tool.shaft_diameter else max(insert_sz * 1.5, dia * 1.5)
    shank_w = max(shank_w, insert_sz * 1.1)

    if stickout < flute_len:
        stickout = flute_len + insert_sz * 2

    # Holder segments.
    has_holder = bool(tool.holder_segments)
    holder_segs = list(tool.holder_segments) if has_holder else []
    holder_h = sum(s[0] for s in holder_segs)

    # Shank height = stickout minus the insert/cutting portion.
    insert_h = max(insert_sz, flute_len)
    shank_h = max(stickout - insert_h, insert_sz)

    tool_h = shank_h + insert_h
    total_h = tool_h + (holder_h if has_holder else 2) + 4

    # Maximum width (account for offset inserts).
    max_w = shank_w
    if sub == "boring":
        max_w = max(max_w, insert_sz * 1.6)
    elif sub in ("general", "threading"):
        max_w = max(max_w, shank_w * 0.7 + insert_sz)
    for s in holder_segs:
        max_w = max(max_w, s[1], s[2])

    scale = height_px / total_h
    width_px = max(int(max_w * scale) + 24, 60)
    cx = width_px / 2

    parts: list[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width_px}" height="{height_px}" '
        f'viewBox="0 0 {width_px} {height_px}">'
    )

    y = 2 * scale

    # ---- Holder ----
    if has_holder:
        y = _draw_holder(parts, holder_segs, scale, cx, y)

    # ---- Gauge line ----
    gl_w = max_w * scale / 2 + 4
    parts.append(
        f'<line stroke="{_COL_GAUGE}" stroke-width="0.6" stroke-dasharray="3,2" '
        f'x1="{cx - gl_w:.1f}" y1="{y:.1f}" '
        f'x2="{cx + gl_w:.1f}" y2="{y:.1f}"/>'
    )

    # ---- Rectangular shank body ----
    sw = shank_w * scale / 2
    sh = shank_h * scale
    parts.append(
        f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
        f'x="{cx - sw:.1f}" y="{y:.1f}" '
        f'width="{sw * 2:.1f}" height="{sh:.1f}"/>'
    )
    y += sh

    # ---- Insert / cutting portion (sub-type specific) ----
    if sub == "grooving":
        _draw_insert_grooving(parts, tool, insert_sz, gw_mm, nr_mm,
                              insert_h, shank_w, hand, scale, cx, y)
    elif sub == "threading":
        _draw_insert_threading(parts, tool, insert_sz, insert_h,
                               shank_w, hand, scale, cx, y)
    elif sub == "boring":
        _draw_insert_boring(parts, tool, insert_sz, nr_mm, insert_h,
                            shank_w, hand, scale, cx, y)
    else:
        _draw_insert_general(parts, tool, insert_sz, nr_mm, insert_h,
                             shank_w, hand, scale, cx, y)

    parts.append("</svg>")
    return "\n".join(parts)


# -- Turning inserts (sub-type renderers) ----------------------------------

def _draw_insert_general(parts, tool, insert_sz, nr_mm, insert_h,
                         shank_w, hand, scale, cx, y):
    """General OD turning — ISO insert at bottom-corner of shank.

    The insert is offset toward the hand side of the shank, mimicking
    how a real turning insert sits in its pocket at the shank corner.
    The ISO included angle is derived from ``insert_type``
    (defaults to 55° diamond / ISO D).
    """
    angle_deg = _parse_insert_angle(tool)
    sw = shank_w * scale / 2
    ih = insert_h * scale
    ins = insert_sz * scale / 2
    sign = -1 if hand == "L" else 1

    # Offset insert horizontally toward the hand side.
    ins_cx = cx + sign * max(sw * 0.35, 1)

    # ---- Round insert (ISO R) ----
    if angle_deg >= 360:
        seat_h = max(ih - ins * 2, 0)
        if seat_h > 0:
            parts.append(
                f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
                f'x="{cx - sw:.1f}" y="{y:.1f}" '
                f'width="{sw * 2:.1f}" height="{seat_h:.1f}"/>'
            )
        ball_cy = y + seat_h + ins
        parts.append(
            f'<circle fill="{_COL_INSERT}" stroke="{_COL_INSERT_S}" stroke-width="0.5" '
            f'cx="{ins_cx:.1f}" cy="{ball_cy:.1f}" r="{ins:.1f}"/>'
        )
        _draw_comp_point(parts, ins_cx, ball_cy + ins)
        return

    # ---- Square insert (ISO S, 90°) ----
    if abs(angle_deg - 90) < 1 and "S" in (tool.insert_type or "").upper():
        seat_h = max(ih - ins * 2, 0)
        if seat_h > 0:
            parts.append(
                f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
                f'x="{cx - sw:.1f}" y="{y:.1f}" '
                f'width="{sw * 2:.1f}" height="{seat_h:.1f}"/>'
            )
        # Square rotated 45° so a corner points downward.
        iy = y + seat_h
        side = ins * math.sqrt(2)
        parts.append(
            f'<polygon fill="{_COL_INSERT}" stroke="{_COL_INSERT_S}" stroke-width="0.5" '
            f'points="{ins_cx:.1f},{iy:.1f} '
            f'{ins_cx + side / 2:.1f},{iy + side / 2:.1f} '
            f'{ins_cx:.1f},{iy + side:.1f} '
            f'{ins_cx - side / 2:.1f},{iy + side / 2:.1f}"/>'
        )
        _draw_nose_radius(parts, nr_mm, scale, ins_cx, iy + side)
        _draw_comp_point(parts, ins_cx, iy + side)
        return

    # ---- Diamond / rhombus insert (angle < 180°) ----
    half_a = math.radians(angle_deg / 2)
    hw = ins * math.sin(half_a)  # half-width at widest
    hh = ins * math.cos(half_a)  # half-height from centre to tip

    # Seat extension to fill the gap above the insert.
    diamond_h = hh * 2
    seat_h = max(ih - diamond_h, 0)
    if seat_h > 0:
        parts.append(
            f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
            f'x="{cx - sw:.1f}" y="{y:.1f}" '
            f'width="{sw * 2:.1f}" height="{seat_h:.1f}"/>'
        )

    # Diamond polygon centred on ins_cx: top-tip → right → bottom-tip → left.
    iy = y + seat_h
    mid = iy + hh
    parts.append(
        f'<polygon fill="{_COL_INSERT}" stroke="{_COL_INSERT_S}" stroke-width="0.5" '
        f'points="{ins_cx:.1f},{iy:.1f} '
        f'{ins_cx + sign * hw:.1f},{mid:.1f} '
        f'{ins_cx:.1f},{iy + diamond_h:.1f} '
        f'{ins_cx - sign * hw:.1f},{mid:.1f}"/>'
    )

    _draw_nose_radius(parts, nr_mm, scale, ins_cx, iy + diamond_h)
    _draw_comp_point(parts, ins_cx, iy + diamond_h)


def _draw_insert_boring(parts, tool, insert_sz, nr_mm, insert_h,
                        shank_w, hand, scale, cx, y):
    """Boring bar — cylindrical bar body with an offset insert.

    The bar diameter equals ``diameter``; the insert sits at the edge
    of the bar bottom.  Hand determines which side the insert protrudes.
    """
    angle_deg = _parse_insert_angle(tool)
    bar_w = insert_sz * scale / 2
    ih = insert_h * scale
    ins = min(bar_w * 0.5, ih * 0.25)
    ins = max(ins, 2)

    sign = -1 if hand == "L" else 1

    # Cylindrical boring bar body.
    body_h = max(ih - ins * 2, ih * 0.6)
    parts.append(
        f'<rect fill="{_COL_FLUTE}" stroke="{_COL_FLUTE_S}" stroke-width="0.5" '
        f'x="{cx - bar_w:.1f}" y="{y:.1f}" '
        f'width="{bar_w * 2:.1f}" height="{body_h:.1f}" '
        f'rx="{min(bar_w * 0.15, 2):.1f}"/>'
    )

    # Insert at the edge.
    iy = y + body_h - ins
    ix = cx + sign * bar_w

    if angle_deg >= 360:
        # Round insert.
        parts.append(
            f'<circle fill="{_COL_INSERT}" stroke="{_COL_INSERT_S}" stroke-width="0.4" '
            f'cx="{ix:.1f}" cy="{iy + ins:.1f}" r="{ins:.1f}"/>'
        )
        _draw_comp_point(parts, ix, iy + ins * 2)
    else:
        # Diamond insert.
        parts.append(
            f'<polygon fill="{_COL_INSERT}" stroke="{_COL_INSERT_S}" stroke-width="0.4" '
            f'points="{ix:.1f},{iy:.1f} '
            f'{ix + sign * ins:.1f},{iy + ins:.1f} '
            f'{ix:.1f},{iy + ins * 2:.1f} '
            f'{ix - sign * ins:.1f},{iy + ins:.1f}"/>'
        )
        _draw_comp_point(parts, ix, iy + ins * 2)


def _draw_insert_grooving(parts, tool, insert_sz, gw_mm, nr_mm,
                           insert_h, shank_w, hand, scale, cx, y):
    """Grooving / parting / cut-off — blade insert extending below holder jaws.

    The blade is centred on the shank and extends downward from between
    two clamping jaws.  Width comes from ``groove_width`` when available.
    """
    sw = shank_w * scale / 2
    blade_w_mm = gw_mm if gw_mm > 0 else insert_sz * 0.25
    blade_w = max(blade_w_mm * scale / 2, 1.5)
    ih = insert_h * scale

    # Jaw section — two jaws with a slot for the blade.
    jaw_h = max(ih * 0.35, 3)
    slot_half = blade_w * 1.2  # slot slightly wider than blade

    # Left jaw.
    left_jaw_w = max(sw - slot_half, 1)
    parts.append(
        f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
        f'x="{cx - sw:.1f}" y="{y:.1f}" '
        f'width="{left_jaw_w:.1f}" height="{jaw_h:.1f}"/>'
    )
    # Right jaw.
    right_x = cx + slot_half
    right_jaw_w = max(sw - slot_half, 1)
    parts.append(
        f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
        f'x="{right_x:.1f}" y="{y:.1f}" '
        f'width="{right_jaw_w:.1f}" height="{jaw_h:.1f}"/>'
    )

    # Blade insert — centred, starts partway up into the jaws (clamped)
    # and extends below them.
    clamp_overlap = jaw_h * 0.4
    by = y + jaw_h - clamp_overlap
    blade_h = max(ih - jaw_h + clamp_overlap, blade_w * 3)
    parts.append(
        f'<rect fill="{_COL_INSERT}" stroke="{_COL_INSERT_S}" stroke-width="0.5" '
        f'x="{cx - blade_w:.1f}" y="{by:.1f}" '
        f'width="{blade_w * 2:.1f}" height="{blade_h:.1f}" '
        f'rx="{min(blade_h * 0.02, 0.5):.1f}"/>'
    )

    # Nose radius indicators at the two bottom corners.
    if nr_mm > 0:
        nr = min(nr_mm * scale, blade_w * 0.8)
        for sx in (-1, 1):
            parts.append(
                f'<circle fill="none" stroke="{_COL_INSERT_S}" stroke-width="0.3" '
                f'cx="{cx + sx * (blade_w - nr):.1f}" '
                f'cy="{by + blade_h - nr:.1f}" r="{nr:.1f}"/>'
            )
    _draw_comp_point(parts, cx, by + blade_h)


def _draw_insert_threading(parts, tool, insert_sz, insert_h,
                           shank_w, hand, scale, cx, y):
    """Threading insert — V-shaped (60°) tip on a carrier extension.

    Uses a 60° included angle for standard metric/UNC threading inserts.
    The insert is offset toward the hand side, like general turning.
    """
    sw = shank_w * scale / 2
    ins_w = insert_sz * scale / 2
    ih = insert_h * scale
    sign = -1 if hand == "L" else 1

    # Offset insert toward the hand side.
    ins_cx = cx + sign * max(sw * 0.35, 1)

    # Carrier (shank extension / insert holder jaw).
    seat_h = max(ih * 0.35, 3)
    parts.append(
        f'<rect fill="{_COL_SHAFT}" stroke="{_COL_SHAFT_S}" stroke-width="0.5" '
        f'x="{cx - sw:.1f}" y="{y:.1f}" '
        f'width="{sw * 2:.1f}" height="{seat_h:.1f}"/>'
    )

    # Triangular V-shaped insert (60° point).
    vy = y + seat_h
    v_h = max(ih - seat_h, 3)
    half_angle = math.radians(30)  # 60° / 2
    tip_hw = v_h * math.tan(half_angle)  # half-width at top of triangle
    parts.append(
        f'<polygon fill="{_COL_INSERT}" stroke="{_COL_INSERT_S}" stroke-width="0.5" '
        f'points="{ins_cx - tip_hw:.1f},{vy:.1f} '
        f'{ins_cx + tip_hw:.1f},{vy:.1f} '
        f'{ins_cx:.1f},{vy + v_h:.1f}"/>'
    )
    _draw_comp_point(parts, ins_cx, vy + v_h)


def _draw_nose_radius(parts, nr_mm, scale, cx, tip_y):
    """Draw a small arc indicator at the bottom vertex of an insert."""
    if nr_mm <= 0:
        return
    nr = min(nr_mm * scale, 6)
    if nr < 0.3:
        return
    parts.append(
        f'<circle fill="none" stroke="{_COL_INSERT_S}" stroke-width="0.3" '
        f'cx="{cx:.1f}" cy="{tip_y - nr:.1f}" r="{nr:.1f}"/>'
    )


def _draw_comp_point(parts, cx, tip_y):
    """Draw a small red compensation-point indicator at the tool nose."""
    parts.append(
        f'<circle fill="red" fill-opacity="0.6" stroke="none" '
        f'cx="{cx:.1f}" cy="{tip_y:.1f}" r="2.5"/>'
    )


# ---------------------------------------------------------------------------
# File I/O
# ---------------------------------------------------------------------------

def save_tool_svg(tool: "ToolInfo", output_dir: str, doc_name: str,
                  height_px: int = 200) -> str:
    svg = render_tool_svg(tool, height_px)
    os.makedirs(output_dir, exist_ok=True)
    uid = tool.uid or f"T{tool.tool_number}"
    desc_slug = _safe(tool.description)[:30] if tool.description else ""
    if desc_slug:
        safe = _safe(f"{doc_name}_{uid}_{desc_slug}")
    else:
        safe = _safe(f"{doc_name}_{uid}")
    path = os.path.join(output_dir, f"{safe}.svg")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(svg)
    return path


def save_all_tool_svgs(tools: list["ToolInfo"], output_dir: str,
                       doc_name: str, height_px: int = 200) -> dict[str, str]:
    paths: dict[str, str] = {}
    for t in tools:
        uid = t.uid or f"T{t.tool_number}"
        paths[uid] = save_tool_svg(t, output_dir, doc_name, height_px)
    return paths


def _safe(name: str) -> str:
    keep = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
    return "".join(c if c in keep else "_" for c in name).strip("_")
