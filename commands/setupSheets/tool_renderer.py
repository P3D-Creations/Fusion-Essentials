"""Generate SVG graphics of tool assemblies.

Milling / drilling / probing tools
----------------------------------
A 2-D side profile, holder at the top and the tip pointing down, drawn to
scale from the tool's own geometry (``ToolInfo``: Fusion's tool fields plus
the holder and shaft segments from ``toolJson``).

Every tool is first built as ONE half-outline in millimetres: a list of
``(z, r)`` points, ``z`` measured up from the tip and ``r`` the radius.  The
tip shape is type specific (ball, corner radius, tapered cone, dovetail,
thread teeth, ...); above it the shoulder and then the shaft are generic:

    z = 0 .. flute_length        flute zone     (the cutting length)
    flute_length .. shoulder_len  shoulder zone  (non-cutting reach / neck)
    shoulder_len .. LBH           shaft zone     (shaft segments, then the
                                                  shank at shaft_diameter)

The outline is mirrored about the axis and cut at those z values into one
polygon per zone, so each zone gets its own colour, and it is cut at the
gauge line (length below holder) so the tool never pokes through the holder.
Shaft segments stack upward from the TOP OF THE SHOULDER (``shoulder_length``)
and may run past the gauge line into the holder, where they are hidden.  A
holder much taller than the stickout is drawn only up to a few stickouts and
ends in a zig-zag break, so a 6 mm tool in a 300 mm assembly stays visible.

Geometry conventions read from Fusion's library data (all measured across a
library of ~80 real tools, see tests/unit/test_setup_sheet_tool_renderer.py):

- tapered mill: ``diameter`` is the diameter of the taper cone at the tip
  plane; the cone widens upward at ``taper_angle`` (half angle) and the tip
  is rounded by ``corner_radius`` (a full ball when the fillet meets the
  axis).  The cone runs until it reaches ``shoulder_diameter``.
- dovetail: ``diameter`` is the widest (bottom) diameter; the cutter narrows
  upward at ``taper_angle``.
- chamfer mill: a cone from ``tip_diameter`` at ``taper_angle`` up to
  ``diameter``.
- center drill: a ``tip_angle`` point on a ``tip_diameter`` pilot of
  ``tip_length``, then a ``taper_angle`` countersink cone.
- angles: ``tip_angle`` is the full point angle and ``taper_angle`` the half
  angle from the axis for every type (``tool_json.taper_half_angle``).
- radius (corner-rounding) mill: ``diameter`` is the pilot at the tip; a
  concave ``corner_radius`` arc flares out to ``diameter + 2 * radius``.
- probe: a ruby ball of ``diameter`` on a stem of ``shaft_diameter``.

Colours (fill, outline) are mid-luminance so each zone reads on a white page
and on Obsidian's dark theme alike; see ``STYLE``.

Turning tools
-------------
Drawn in top view from the toolJson insert (shape, size, nose radius) and
holder (shank width, head length, cutting width, style, hand) data.
:func:`render_turning_package_svg` lays out three images side by side, for
the sheet to place UNDER the tool's table: the insert alone, holder + insert,
and holder + insert + tool block.  Fusion exposes a tool block only as
opaque 3-D geometry, so the third slot shows ``ToolInfo.block_image`` (a
raster captured Fusion-side) when one is set and a labelled placeholder
otherwise.  A tool tagged ``[solid]`` (see ``tool_json``) is drawn as one
solid body instead of holder + stand-in insert.

The SVG is self-contained (inline styles, no ids, no external refs) and can
be saved as a standalone .svg file or embedded directly in HTML / markdown.
"""

from __future__ import annotations

import base64
import math
import os
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape as _xml_escape

from .formatters import cm_to_mm, format_dim
from .sheet_data import drawing_key
from .tool_json import INSERT_ANGLES

if TYPE_CHECKING:
    from .sheet_data import ToolInfo


# ---------------------------------------------------------------------------
# Colour palette — (fill, stroke)
# ---------------------------------------------------------------------------
# Fills sit in the middle of the luminance range so a shape keeps its edge
# against both #ffffff and Obsidian's #1e1e1e; strokes are darker shades of
# the same hue.  Flute / shoulder / shaft use three clearly separated hues
# (blue / amber / steel) so the zones read at a glance; the holder is a
# darker neutral so it never competes with the tool.
STYLE: dict[str, tuple[str, str]] = {
    "flute":    ("#3d8fdb", "#1b5591"),
    "shoulder": ("#e6a532", "#8a5a0a"),
    "shaft":    ("#aab7c4", "#536170"),
    "holder":   ("#7b8189", "#3b4046"),
    "probe":    ("#d93d4f", "#7a1420"),
    "insert":   ("#e8c040", "#8f6f12"),
    "solid":    ("#5fb3a6", "#235f56"),
    "jet":      ("#7b8189", "#3b4046"),
}
_COL_GAUGE = "#e5483b"
_COL_COMP = "#e5483b"
_STROKE_W = 0.6


# ---------------------------------------------------------------------------
# Tool-type classification
# ---------------------------------------------------------------------------

def _classify(tool: "ToolInfo") -> str:
    """Return a normalised tool-type key for rendering dispatch."""
    tt = (tool.tool_type or "").lower().strip()

    # Lathe types first: "turning boring" / "turning threading" would
    # otherwise match the milling "boring" / "thread" keywords below.
    if tt.startswith("turning"):
        return "turning"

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
# Small geometry / SVG helpers
# ---------------------------------------------------------------------------

def _mm(val_cm) -> float:
    return cm_to_mm(val_cm) if val_cm else 0.0


def _f(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if abs(v) < 1e6 else "0"


def _svg_open(width: float, height: float, xlink: bool = False) -> str:
    ns = ' xmlns:xlink="http://www.w3.org/1999/xlink"' if xlink else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg"{ns} '
            f'width="{int(round(width))}" height="{int(round(height))}" '
            f'viewBox="0 0 {_f(width)} {_f(height)}">')


def _polygon(pts, style: str, sw: float = _STROKE_W, fill: bool = True,
             stroke: bool = True) -> str:
    f, s = STYLE[style]
    pts_s = " ".join(f"{_f(x)},{_f(y)}" for x, y in pts)
    fill_s = f if fill else "none"
    stroke_s = (f'stroke="{s}" stroke-width="{_f(sw)}" stroke-linejoin="round"'
                if stroke else 'stroke="none"')
    return f'<polygon fill="{fill_s}" {stroke_s} points="{pts_s}"/>'


def _line(x1, y1, x2, y2, colour, sw=0.6, dash: str = "") -> str:
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (f'<line stroke="{colour}" stroke-width="{_f(sw)}"{d} '
            f'x1="{_f(x1)}" y1="{_f(y1)}" x2="{_f(x2)}" y2="{_f(y2)}"/>')


def _clip_z(pts, a: float, b: float) -> list:
    """Return the part of a z-monotonic outline with ``a <= z <= b``.

    Crossings are interpolated.  Where the outline steps sideways exactly on
    a boundary (several points sharing that z), only the innermost point of
    the step is kept on each side, so the zone above and the zone below meet
    on a single edge instead of overlapping.
    """
    out: list = []
    prev = None
    for p in pts:
        if prev is not None and p[0] > prev[0]:
            for zc in (a, b):
                if prev[0] < zc < p[0]:
                    t = (zc - prev[0]) / (p[0] - prev[0])
                    out.append((zc, prev[1] + (p[1] - prev[1]) * t))
        if a - 1e-9 <= p[0] <= b + 1e-9:
            out.append(p)
        prev = p
    while len(out) > 1 and abs(out[0][0] - a) < 1e-9 and abs(out[1][0] - a) < 1e-9:
        out.pop(0)
    while len(out) > 1 and abs(out[-1][0] - b) < 1e-9 and abs(out[-2][0] - b) < 1e-9:
        out.pop()
    return out


def _monotonic(pts) -> list:
    """Force z to be non-decreasing and r non-negative (defensive cleanup)."""
    out = []
    z_prev = -1e18
    for z, r in pts:
        z = max(z, z_prev)
        out.append((z, max(r, 0.0)))
        z_prev = z
    return out


def _hull(points) -> list:
    """Convex hull (monotone chain), counter-clockwise."""
    pts = sorted(set((round(x, 6), round(y, 6)) for x, y in points))
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _clip_rect(poly, x0, y0, x1, y1) -> list:
    """Sutherland-Hodgman clip of a polygon to an axis-aligned rectangle."""
    def clip(pts, inside, inter):
        out = []
        for i, cur in enumerate(pts):
            prev = pts[i - 1]
            if inside(cur):
                if not inside(prev):
                    out.append(inter(prev, cur))
                out.append(cur)
            elif inside(prev):
                out.append(inter(prev, cur))
        return out

    def ix(xc):
        return lambda p, q: (xc, p[1] + (q[1] - p[1]) * (xc - p[0]) / ((q[0] - p[0]) or 1e-12))

    def iy(yc):
        return lambda p, q: (p[0] + (q[0] - p[0]) * (yc - p[1]) / ((q[1] - p[1]) or 1e-12), yc)

    pts = list(poly)
    for inside, inter in (
        (lambda p: p[0] >= x0, ix(x0)), (lambda p: p[0] <= x1, ix(x1)),
        (lambda p: p[1] >= y0, iy(y0)), (lambda p: p[1] <= y1, iy(y1)),
    ):
        if not pts:
            break
        pts = clip(pts, inside, inter)
    return pts


def _circle_pts(cx, cy, r, n=48) -> list:
    return [(cx + r * math.cos(2 * math.pi * i / n),
             cy + r * math.sin(2 * math.pi * i / n)) for i in range(n)]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def render_tool_svg(tool: "ToolInfo", height_px: int = 200,
                    max_width_px: int | None = None) -> str:
    """Return an SVG string depicting the tool assembly.

    *height_px* is the target height; a wide tool (face mill, slot cutter)
    is fitted into *max_width_px* (default 1.25 x height) instead and comes
    out shorter.  A turning tool returns its holder + insert view (the
    middle image of :func:`render_turning_package_svg`).
    """
    max_w = max_width_px or int(height_px * 1.25)

    # Check the is_turning_tool flag FIRST: _classify() keyword fallbacks
    # would mis-match "turning boring" as a milling boring bar and
    # "turning threading" as a thread mill.
    if getattr(tool, "is_turning_tool", False) or _classify(tool) == "turning":
        model = _turning_model(tool)
        return _render_turning_view(model, height_px, max_w)

    kind = _classify(tool)
    if kind == "holder_only":
        return _render_holder_only_svg(tool, height_px, max_w)
    if kind == "jet":
        return _render_jet_svg(tool, height_px, max_w)
    return _render_milling_svg(tool, kind, height_px, max_w)


# ---------------------------------------------------------------------------
# Milling: geometry
# ---------------------------------------------------------------------------

class _Geo:
    """The tool's dimensions in millimetres, with Fusion's gaps filled."""

    def __init__(self, tool: "ToolInfo", kind: str):
        self.kind = kind
        self.D = max(_mm(tool.diameter), 0.0)
        if self.D <= 0:
            self.D = 1.0
        self.R = self.D / 2
        self.LCF = _mm(tool.flute_length)
        self.RE = max(_mm(tool.corner_radius), 0.0)
        self.SFDM = _mm(tool.shaft_diameter) or self.D
        self.tipD = _mm(getattr(tool, "tip_diameter", 0))
        self.tipL = _mm(getattr(tool, "tip_length", 0))
        self.shD = _mm(getattr(tool, "shoulder_diameter", 0))
        self.shL = _mm(getattr(tool, "shoulder_length", 0))
        self.DCX = _mm(getattr(tool, "max_diameter", 0))
        self.TA = float(getattr(tool, "taper_angle", 0) or 0)
        self.SIG = float(getattr(tool, "tip_angle", 0) or 0)
        self.TP = _mm(getattr(tool, "thread_pitch", 0))
        self.thread_angle = float(getattr(tool, "thread_profile_angle", 0) or 0) or 60.0
        self.profile = list(getattr(tool, "form_profile", None) or [])
        self.OAL = _mm(tool.overall_length)
        self.LBH = _mm(tool.length_below_holder)
        if self.LCF <= 0:
            self.LCF = min(self.D, self.LBH) if self.LBH > 0 else self.D
        if self.shL < self.LCF:
            self.shL = self.LCF
        self.shaft_sections = [tuple(s) for s in (tool.shaft_sections or []) if s[0] > 0]
        self.holder = [tuple(s) for s in (tool.holder_segments or []) if s[0] > 0]


def _fillet_corner(r_side: float, re: float, n: int = 10) -> list:
    """Bottom corner rounded by *re* between the flat end and a straight side."""
    re = min(max(re, 0.0), r_side)
    if re <= 1e-9:
        return [(0.0, r_side)]
    return [(re - re * math.cos(math.pi / 2 * i / n),
             r_side - re + re * math.sin(math.pi / 2 * i / n)) for i in range(n + 1)]


def _cone(r_tip: float, r_top: float, half_angle_deg: float, z0: float = 0.0) -> list:
    """A cone from *r_tip* at *z0* widening to *r_top* at *half_angle_deg*."""
    if half_angle_deg >= 89.5 or r_top <= r_tip:
        return [(z0, r_tip), (z0, r_top)]
    h = (r_top - r_tip) / math.tan(math.radians(half_angle_deg))
    return [(z0, r_tip), (z0 + h, r_top)]


def _head(g: _Geo) -> tuple[list, float | None]:
    """Type-specific tip outline ``[(z, r), ...]`` and an optional override
    for the shoulder radius (for tools whose neck is not ``min(D, SFDM)``)."""
    k, R, LCF, RE = g.kind, g.R, g.LCF, g.RE

    if k == "ball":
        return _fillet_corner(R, R) + [(LCF, R)], None
    if k in ("bull", "flat", "form"):
        if k == "form" and len(g.profile) >= 2:
            return _monotonic(g.profile), None
        return _fillet_corner(R, RE) + [(LCF, R)], None

    if k in ("drill",):
        return _cone(0.0, R, (g.SIG or 118) / 2) + [(LCF, R)], None
    if k == "spot_drill":
        return _cone(min(g.tipD / 2, R), R, (g.SIG or 90) / 2) + [(LCF, R)], None
    if k == "countersink":
        return _cone(min(g.tipD / 2, R), R, (g.SIG or 90) / 2) + [(LCF, R)], None
    if k == "center_drill":
        rp = g.tipD / 2 if 0 < g.tipD < g.D else R * 0.4
        lp = g.tipL if g.tipL > 0 else rp * 2.5
        pts = _cone(0.0, rp, (g.SIG or 118) / 2)
        z = max(pts[-1][0], lp)
        pts.append((z, rp))
        pts += _cone(rp, R, g.TA or 30, z)[1:]
        return pts + [(LCF, R)], None
    if k in ("chamfer", "engrave"):
        r_tip = g.tipD / 2 if 0 < g.tipD < g.D else 0.0
        return _cone(r_tip, R, g.TA or 45) + [(LCF, R)], None

    if k == "dovetail":
        half = math.radians(g.TA or 45)
        r_bot = g.tipD / 2 if 0 < g.tipD <= g.D else R
        pts = [(0.0, r_bot)]
        if r_bot < R:
            pts.append((R - r_bot, R))
        z_w = pts[-1][0]
        r_top = max(R - max(LCF - z_w, 0) * math.tan(half), R * 0.1)
        pts.append((max(LCF, z_w), r_top))
        return pts, (g.shD / 2 if g.shD > 0 else r_top)

    if k == "tapered":
        return _tapered_head(g)

    if k == "face":
        r_tip = g.tipD / 2 if 0 < g.tipD < g.D else max(R - RE, 0.0)
        pts = _fillet_corner(R, R - r_tip)
        rx = g.DCX / 2 if g.DCX > g.D else R
        if rx > R:
            pts += _cone(R, rx, g.TA or 45, pts[-1][0])[1:]
        pts.append((max(LCF, pts[-1][0]), rx))
        return pts, (g.shD / 2 if g.shD > 0 else rx)

    if k == "lollipop":
        neck = (g.shD / 2 if 0 < g.shD < g.D
                else g.SFDM / 2 if 0 < g.SFDM < g.D else R * 0.5)
        phi_end = math.pi - math.asin(min(neck / R, 1.0))
        n = 24
        pts = [(R - R * math.cos(phi_end * i / n), R * math.sin(phi_end * i / n))
               for i in range(n + 1)]
        return pts, neck

    if k == "slot":
        return _fillet_corner(R, RE) + [(LCF, R)], None

    if k == "radius":
        n = 12
        pts = [(RE * math.sin(math.pi / 2 * i / n),
                R + RE - RE * math.cos(math.pi / 2 * i / n)) for i in range(n + 1)]
        if LCF > RE:
            pts.append((LCF, R + RE))
        return pts, (g.shD / 2 if g.shD > 0 else R + RE)

    if k == "thread":
        return _thread_head(g), None
    if k == "tap":
        return _tap_head(g), None

    if k == "reamer":
        ch = min(0.06 * g.D, LCF * 0.1)
        return [(0.0, R - ch), (ch, R), (LCF, R)], None
    if k == "counterbore":
        if 0 < g.tipD < g.D and g.tipL > 0:
            rp = g.tipD / 2
            return [(0.0, rp), (g.tipL, rp), (g.tipL, R), (max(LCF, g.tipL), R)], None
        return [(0.0, R), (LCF, R)], None
    if k == "boring":
        rb = g.SFDM / 2 if 0 < g.SFDM < g.D else R * 0.6
        return [(0.0, rb), (LCF, rb)], rb
    if k == "probe":
        stem = g.SFDM / 2 if 0 < g.SFDM < g.D else R * 0.5
        return [(R, stem)], stem

    return _fillet_corner(R, RE) + [(LCF, R)], None


def _tapered_head(g: _Geo) -> tuple[list, float | None]:
    """Tapered mill: cone of half angle TA whose extension has diameter D at
    the tip plane, tip rounded by RE, running up to the shoulder diameter."""
    if g.TA <= 0:
        return _fillet_corner(g.R, g.RE) + [(g.LCF, g.R)], None
    th = math.radians(g.TA)
    r0, re = g.R, g.RE
    xc = max(r0 + re * math.tan(th) - re / math.cos(th), 0.0)
    if re > 0:
        phi_end = math.pi / 2 - th
        n = 12
        pts = [(re - re * math.cos(phi_end * i / n), xc + re * math.sin(phi_end * i / n))
               for i in range(n + 1)]
    else:
        pts = [(0.0, r0)]
    sr = g.shD / 2 if g.shD > 0 else r0 + g.LCF * math.tan(th)
    z_c = (sr - r0) / math.tan(th)
    z_c = min(max(z_c, pts[-1][0]), max(g.shL, g.LCF))
    pts.append((z_c, r0 + z_c * math.tan(th)))
    return pts, max(sr, pts[-1][1]) if g.shD <= 0 else sr


def _thread_head(g: _Geo) -> list:
    """Thread mill: V teeth of pitch TP between the major and minor radius."""
    R, P = g.R, g.TP
    depth = (P / 2) / math.tan(math.radians(g.thread_angle / 2)) if P > 0 else 0
    r_min = max(R - depth, R * 0.15)
    n = int(round(g.LCF / P)) if P > 0 else 0
    if n < 1 or n > 80:
        return [(0.0, R), (g.LCF, R)]
    pts = [(0.0, r_min)]
    for i in range(n):
        pts += [(i * P + P / 2, R), ((i + 1) * P, r_min)]
    if n * P < g.LCF:
        pts.append((g.LCF, r_min))
    return pts


def _tap_head(g: _Geo) -> list:
    """Tap: chamfered lead, then thread teeth between major and minor radius."""
    R, P, L = g.R, g.TP, g.LCF
    if P <= 0:
        P = max(g.D * 0.15, 0.2)
    depth = min(0.6 * P, R * 0.25)
    r_min = R - depth
    lead = min(3 * P, L * 0.3)
    pts = [(0.0, max(r_min - depth, R * 0.5)), (lead, R)]
    n = int((L - lead) / P)
    if 1 <= n <= 80:
        for i in range(n):
            z = lead + i * P
            pts += [(z + P / 2, r_min), (z + P, R)]
    pts.append((L, R))
    return pts


def _tool_outline(g: _Geo, z_top: float) -> tuple[list, list]:
    """Full half-outline from the tip to *z_top*, plus overlay shapes."""
    head, shoulder_override = _head(g)
    pts = list(head)
    z, r = pts[-1]

    shoulder_r = shoulder_override
    if shoulder_r is None:
        shoulder_r = (g.shD if g.shD > 0 else min(g.D, g.SFDM)) / 2
    if z < g.shL:
        if abs(shoulder_r - r) > 1e-9:
            pts.append((z, shoulder_r))
        pts.append((g.shL, shoulder_r))
        z, r = g.shL, shoulder_r

    shank_r = g.SFDM / 2
    if g.shaft_sections:
        for h, ld, ud in g.shaft_sections:
            pts.append((z, ld / 2))
            z += h
            pts.append((z, ud / 2))
        r = pts[-1][1]
        if z < z_top:
            pts.append((z, shank_r))
    elif abs(shank_r - r) > 1e-9 and z < z_top:
        # No segments: a 45 degree transition from the neck to the shank.
        z += abs(shank_r - r)
        pts.append((z, shank_r))
    if pts[-1][0] < z_top:
        pts.append((z_top, pts[-1][1]))

    overlays = []
    if g.kind == "probe":
        overlays.append(("circle", (g.R, 0.0, g.R), "probe"))
    if g.kind == "boring":
        rb = head[0][1]
        w = (g.R - rb) + rb * 0.3
        h = min(g.LCF, w * 0.7) if g.LCF > 0 else w * 0.7
        overlays.append(("poly", [(0.0, g.R), (0.0, g.R - w), (h, g.R - w),
                                  (h, g.R - w * 0.3)], "insert"))
    return _clip_z(_monotonic(pts), 0.0, z_top), overlays


def _holder_outline(segs, z0: float) -> list:
    pts = []
    z = z0
    for h, ld, ud in segs:
        pts.append((z, ld / 2))
        z += h
        pts.append((z, ud / 2))
    return pts


def _zone_polygon(pts) -> list:
    """Mirror a half-outline into a closed polygon in (z, x) coordinates."""
    if not pts:
        return []
    return [(z, r) for z, r in pts] + [(z, -r) for z, r in reversed(pts)]


# ---------------------------------------------------------------------------
# Milling: drawing
# ---------------------------------------------------------------------------

def _render_milling_svg(tool: "ToolInfo", kind: str, height_px: int, max_w: int) -> str:
    g = _Geo(tool, kind)
    has_holder = bool(g.holder)

    # How much tool is visible: up to the gauge line with a holder, else
    # the whole tool (with the gauge line marked when it falls short).
    lbh = g.LBH if g.LBH > 0 else max(g.OAL, g.shL)
    z_top = lbh if has_holder else max(g.OAL, lbh)
    outline, overlays = _tool_outline(g, z_top)

    holder_pts, truncated = [], False
    if has_holder:
        full = _holder_outline(g.holder, lbh)
        tool_w = max([r for _, r in outline] + [g.R]) * 2
        visible = max(1.8 * lbh, 1.2 * tool_w)
        z_cap = lbh + visible
        truncated = full[-1][0] > z_cap + 1e-6
        holder_pts = _clip_z(full, lbh, z_cap) if truncated else full

    z_vis = holder_pts[-1][0] if holder_pts else z_top
    r_max = max([r for _, r in outline] + [r for _, r in holder_pts] + [g.R, 0.5])
    for kind_o, data, _ in overlays:
        if kind_o == "poly":
            r_max = max(r_max, max(abs(x) for _, x in data))

    pad = 6.0
    scale = min((height_px - 2 * pad) / max(z_vis, 1e-6),
                (max_w - 2 * pad) / (2 * r_max))
    width = max(2 * r_max * scale + 2 * pad, 40.0)
    height = z_vis * scale + 2 * pad
    cx = width / 2
    y_tip = pad + z_vis * scale

    def px(z, x):
        return (cx + x * scale, y_tip - z * scale)

    parts = [_svg_open(width, height)]

    zones = [("flute", 0.0, g.LCF), ("shoulder", g.LCF, g.shL), ("shaft", g.shL, z_top)]
    for style, a, b in zones:
        if b - a <= 1e-9:
            continue
        seg = _clip_z(outline, a, b)
        if len(seg) < 2:
            continue
        if kind == "probe":
            style = "shaft"
        poly = _zone_polygon(seg)
        parts.append(_polygon([px(z, x) for z, x in poly], style))

    if kind in ("thread", "tap") and _thread_head_is_plain(g):
        parts += _hatch(g, px)

    for kind_o, data, style in overlays:
        if kind_o == "circle":
            zc, xc, rr = data
            x, y = px(zc, xc)
            f, s = STYLE[style]
            parts.append(f'<circle fill="{f}" stroke="{s}" stroke-width="{_STROKE_W}" '
                         f'cx="{_f(x)}" cy="{_f(y)}" r="{_f(rr * scale)}"/>')
        else:
            parts.append(_polygon([px(z, x) for z, x in data], style))

    if holder_pts:
        poly = _zone_polygon(holder_pts)
        if truncated:
            poly = _with_break(holder_pts, scale)
        parts.append(_polygon([px(z, x) for z, x in poly], "holder"))

    if has_holder or z_top - lbh > 1e-6:
        gl = r_max * scale + 4
        _, yg = px(lbh, 0)
        parts.append(_line(cx - gl, yg, cx + gl, yg, _COL_GAUGE, 0.8, "3,2"))

    parts.append("</svg>")
    return "\n".join(parts)


def _thread_head_is_plain(g: _Geo) -> bool:
    """True when the teeth were too fine (or the pitch unknown) to draw."""
    P = g.TP
    if g.kind == "thread":
        n = int(round(g.LCF / P)) if P > 0 else 0
        return n < 1 or n > 80
    P = P if P > 0 else max(g.D * 0.15, 0.2)
    n = int((g.LCF - min(3 * P, g.LCF * 0.3)) / P)
    return not 1 <= n <= 80


def _hatch(g: _Geo, px) -> list:
    """Thread lines across the flutes when individual teeth are too fine."""
    out = []
    n = 8
    for i in range(1, n):
        z = g.LCF * i / n
        x1, y = px(z, -g.R)
        x2, _ = px(z, g.R)
        out.append(_line(x1, y, x2, y, STYLE["flute"][1], 0.4))
    return out


def _with_break(half, scale: float) -> list:
    """Holder polygon whose top edge is a zig-zag break line."""
    z_t = half[-1][0]
    r_r = half[-1][1]
    amp = 2.5 / scale
    n = max(4, int(2 * r_r * scale / 6))
    zig = []
    for i in range(n + 1):
        x = r_r - 2 * r_r * i / n
        zig.append((z_t - (amp if i % 2 else 0.0), x))
    right = [(z, r) for z, r in half]
    left = [(z, -r) for z, r in reversed(half)]
    return right + zig[1:-1] + left


# ---------------------------------------------------------------------------
# Holder-only and jet renderers
# ---------------------------------------------------------------------------

def _render_holder_only_svg(tool: "ToolInfo", height_px: int = 200,
                            max_w: int = 250) -> str:
    """Render a holder-only library entry — the holder body, no tool."""
    segs = [tuple(s) for s in (tool.holder_segments or []) if s[0] > 0]
    if not segs:
        dia = max(_mm(tool.diameter), 10.0)
        segs = [(dia * 2, dia, dia)]
    half = _holder_outline(segs, 0.0)
    z_vis = max(half[-1][0], 1e-6)
    r_max = max([r for _, r in half] + [0.5])
    pad = 6.0
    scale = min((height_px - 2 * pad) / z_vis, (max_w - 2 * pad) / (2 * r_max))
    width, height = max(2 * r_max * scale + 2 * pad, 40.0), z_vis * scale + 2 * pad
    cx, y0 = width / 2, pad + z_vis * scale
    parts = [_svg_open(width, height)]
    parts.append(_polygon([(cx + x * scale, y0 - z * scale)
                           for z, x in _zone_polygon(half)], "holder"))
    gl = r_max * scale + 4
    parts.append(_line(cx - gl, y0, cx + gl, y0, _COL_GAUGE, 0.8, "3,2"))
    parts.append("</svg>")
    return "\n".join(parts)


def _render_jet_svg(tool: "ToolInfo", height_px: int = 200, max_w: int = 250) -> str:
    """Render a jet-type tool (laser / waterjet / plasma / marker) as a nozzle."""
    dia = max(_mm(tool.diameter), 2.0)
    body_r = dia * 1.5
    segs = [tuple(s) for s in (tool.holder_segments or []) if s[0] > 0]
    nozzle_h = dia * 4
    beam = dia * 3
    holder = _holder_outline(segs, beam + nozzle_h) if segs else []
    z_vis = holder[-1][0] if holder else beam + nozzle_h
    r_max = max([body_r] + [r for _, r in holder])
    pad = 6.0
    scale = min((height_px - 2 * pad) / z_vis, (max_w - 2 * pad) / (2 * r_max))
    width, height = max(2 * r_max * scale + 2 * pad, 40.0), z_vis * scale + 2 * pad
    cx, y0 = width / 2, pad + z_vis * scale

    def px(z, x):
        return (cx + x * scale, y0 - z * scale)

    parts = [_svg_open(width, height)]
    if holder:
        parts.append(_polygon([px(z, x) for z, x in _zone_polygon(holder)], "holder"))
    nozzle = [(beam, dia / 2), (beam + nozzle_h, body_r)]
    parts.append(_polygon([px(z, x) for z, x in _zone_polygon(nozzle)], "jet"))
    x1, y1 = px(beam, 0)
    x2, y2 = px(0, 0)
    parts.append(_line(x1, y1, x2, y2, "#ff6600", 1.2, "3,3"))
    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Turning / lathe tools
# ---------------------------------------------------------------------------

def _classify_turning(tool: "ToolInfo") -> str:
    """Return a turning sub-type key: general, boring, grooving, threading."""
    tt = (tool.tool_type or "").lower()
    shape = (getattr(tool, "insert_shape", "") or "").lower()
    if "boring" in tt:
        return "boring"
    if (any(k in tt for k in ("groove", "grooving", "part", "cutoff", "cut-off"))
            or shape.startswith("groove")):
        return "grooving"
    if "thread" in tt or shape.startswith("thread"):
        return "threading"
    # "turning general", "turning profiling", "turning facing", etc.
    return "general"


# Major cutting-edge (lead) angle kappa_r per ISO holder style letter.
_HOLDER_KAPPA: dict[str, float] = {
    "A": 90, "B": 75, "C": 90, "D": 45, "E": 60, "F": 90, "G": 90,
    "H": 107.5, "J": 93, "K": 75, "L": 95, "M": 50, "N": 63, "P": 117.5,
    "Q": 107.5, "R": 75, "S": 45, "T": 60, "U": 93, "V": 72.5, "W": 60,
    "X": 117.5, "Y": 85,
}

# Interior angles of each insert outline, walked from the cutting corner.
def _insert_angles(code: str) -> list[float] | None:
    a = INSERT_ANGLES.get(code)
    if a is None or a >= 360:
        return None
    if code == "T":
        return [60.0, 60.0, 60.0]
    if code in ("S", "L"):
        return [90.0] * 4
    if code == "W":
        return [80.0, 160.0] * 3
    if code in ("P", "H", "O"):
        n = {"P": 5, "H": 6, "O": 8}[code]
        return [180.0 - 360.0 / n] * n
    return [a, 180.0 - a, a, 180.0 - a]


def _walk_polygon(angles: list[float], side: float, heading_deg: float) -> list:
    """Polygon with the given interior angles, first corner at the origin,
    first edge leaving at *heading_deg*, walked counter-clockwise."""
    pts = [(0.0, 0.0)]
    h = math.radians(heading_deg)
    x = y = 0.0
    for i in range(1, len(angles)):
        x += side * math.cos(h)
        y += side * math.sin(h)
        pts.append((x, y))
        h += math.radians(180.0 - angles[i])
    return pts


def _inradius(pts) -> float:
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    best = float("inf")
    for i, (x1, y1) in enumerate(pts):
        x2, y2 = pts[(i + 1) % len(pts)]
        L = math.hypot(x2 - x1, y2 - y1) or 1e-12
        best = min(best, abs((x2 - x1) * (y1 - cy) - (x1 - cx) * (y2 - y1)) / L)
    return best


def _round_corners(pts, radius: float, n: int = 8) -> list:
    """Replace each corner of a convex CCW polygon by an arc of *radius*."""
    if radius <= 0 or len(pts) < 3:
        return list(pts)
    out = []
    m = len(pts)
    for i in range(m):
        p0, p1, p2 = pts[i - 1], pts[i], pts[(i + 1) % m]
        v1 = (p0[0] - p1[0], p0[1] - p1[1])
        v2 = (p2[0] - p1[0], p2[1] - p1[1])
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        if l1 < 1e-9 or l2 < 1e-9:
            out.append(p1)
            continue
        u1 = (v1[0] / l1, v1[1] / l1)
        u2 = (v2[0] / l2, v2[1] / l2)
        cosang = max(-1.0, min(1.0, u1[0] * u2[0] + u1[1] * u2[1]))
        ang = math.acos(cosang)
        if ang > math.pi - 1e-3:
            out.append(p1)
            continue
        r = min(radius, 0.45 * min(l1, l2) * math.tan(ang / 2))
        t = r / math.tan(ang / 2)
        a = (p1[0] + u1[0] * t, p1[1] + u1[1] * t)
        b = (p1[0] + u2[0] * t, p1[1] + u2[1] * t)
        bis = (u1[0] + u2[0], u1[1] + u2[1])
        lb = math.hypot(*bis) or 1e-12
        d = r / math.sin(ang / 2)
        c = (p1[0] + bis[0] / lb * d, p1[1] + bis[1] / lb * d)
        a0 = math.atan2(a[1] - c[1], a[0] - c[0])
        a1 = math.atan2(b[1] - c[1], b[0] - c[0])
        while a1 - a0 > math.pi:
            a1 -= 2 * math.pi
        while a0 - a1 > math.pi:
            a1 += 2 * math.pi
        for j in range(n + 1):
            aa = a0 + (a1 - a0) * j / n
            out.append((c[0] + r * math.cos(aa), c[1] + r * math.sin(aa)))
    return out


class _TurnModel:
    """A lathe tool in top view, millimetres, tip at the origin, y up.

    ``shapes`` is a draw-ordered list of ``(points, style)`` polygons;
    ``insert`` the insert polygon alone; ``ic`` an optional dashed
    inscribed circle ``(cx, cy, r)`` for the insert image.
    """

    def __init__(self):
        self.shapes: list = []
        self.insert: list = []
        self.ic = None
        self.tip = (0.0, 0.0)
        self.solid = False
        self.sub = "general"
        self.break_top = False
        self.caption_insert = ""
        self.caption_holder = ""


def _turning_model(tool: "ToolInfo", units: str = "mm") -> _TurnModel:
    m = _TurnModel()
    sub = _classify_turning(tool)
    m.sub = sub
    m.solid = bool(getattr(tool, "is_solid_tool", False))
    shape = (getattr(tool, "insert_shape", "") or "").strip()
    code = shape.upper() if len(shape) == 1 else ""
    if not code:
        # Older ToolInfo (cam_data API path) carries "ISO D 55°" text only.
        it = (tool.insert_type or "").upper()
        for c in INSERT_ANGLES:
            if f"ISO {c} " in it or it == f"ISO {c}":
                code = c
                break
    nose = _mm(tool.nose_radius) or _mm(tool.corner_radius)
    ic = _mm(tool.inscribed_circle)
    edge = _mm(tool.edge_length)
    style_raw = (getattr(tool, "holder_style", "") or "").strip()
    sx = -1.0 if (tool.hand or "R").upper() == "L" else 1.0

    # ---- Insert -----------------------------------------------------------
    low_y = None  # lowest insert corner behind the tip: where the head's seat ends
    if sub == "grooving":
        w = (_mm(getattr(tool, "insert_width", 0)) or _mm(tool.groove_width)
             or (ic * 0.25 if ic else 3.0))
        lb = _mm(getattr(tool, "insert_length", 0)) or 5 * w
        lb = min(max(lb, 2.5 * w), 12 * w)
        if "round" in shape.lower():
            arc = [(-w / 2 + w / 2 * math.cos(math.pi + math.pi * i / 16),
                    w / 2 + w / 2 * math.sin(math.pi + math.pi * i / 16)) for i in range(17)]
            ins = arc + [(0.0, lb), (-w, lb)]
            m.tip = (-w / 2, 0.0)
        else:
            ins = _round_corners([(-w, 0.0), (0.0, 0.0), (0.0, lb), (-w, lb)],
                                 min(nose, w * 0.4)) if nose else \
                [(-w, 0.0), (0.0, 0.0), (0.0, lb), (-w, lb)]
            m.tip = (0.0, 0.0)
        m.caption_insert = f"groove w {_fmt_len(w, units)}"
    elif sub == "threading":
        alpha = float(getattr(tool, "thread_profile_angle", 0) or 0) or 60.0
        side = ic * math.sqrt(3) if ic else (
            _mm(getattr(tool, "insert_width", 0)) / (2 * math.sin(math.radians(alpha / 2)))
            if getattr(tool, "insert_width", 0) else 10.0)
        p1 = (side * math.cos(math.radians(90 - alpha / 2)),
              side * math.sin(math.radians(90 - alpha / 2)))
        p2 = (side * math.cos(math.radians(90 + alpha / 2)),
              side * math.sin(math.radians(90 + alpha / 2)))
        ins = [(0.0, 0.0), p1, p2]
        m.caption_insert = f"thread {alpha:g}°"
        if tool.thread_pitch:
            m.caption_insert += f"  pitch {_fmt_len(_mm(tool.thread_pitch), units)}"
    else:
        angles = _insert_angles(code or "D")
        if code == "R":
            d = ic or edge or 10.0
            ins = _circle_pts(0.0, d / 2, d / 2, 40)
            m.caption_insert = f"R round ø{_fmt_len(d, units)}"
        else:
            kappa = _HOLDER_KAPPA.get(style_raw.upper(), 45.0 if code == "S" else 95.0)
            raw = _walk_polygon(angles, 1.0, kappa)
            if edge > 0:
                side = edge
            else:
                side = (ic or 9.525) / (2 * _inradius(raw))
            raw = _walk_polygon(angles, side, kappa)
            r_in = _inradius(raw)
            cxp = sum(p[0] for p in raw) / len(raw)
            cyp = sum(p[1] for p in raw) / len(raw)
            m.ic = (cxp, cyp, r_in)
            low_y = min(y for _, y in raw[1:])
            ins = _round_corners(raw, nose) if nose else raw
            ang = INSERT_ANGLES.get(code or "D", 55)
            m.caption_insert = f"{code or 'D'} {ang:g}°  IC {_fmt_len(2 * r_in, units)}"
        if nose:
            m.caption_insert += f"  r{_fmt_len(nose, units)}"
        if sub == "boring":
            # A boring bar feeds along its own axis (down the page), so the
            # whole insert turns by -90 degrees relative to an OD tool.
            ins = [(y, -x) for x, y in ins]
            if m.ic:
                m.ic = (m.ic[1], -m.ic[0], m.ic[2])

    m.insert = ins

    # ---- Holder -----------------------------------------------------------
    xs = [p[0] for p in ins]
    ys = [p[1] for p in ins]
    ins_w = max(xs) - min(xs)
    ins_h = max(ys) - min(ys)
    W = _mm(getattr(tool, "holder_shank_width", 0)) or max(ins_w, ins_h) * 1.8
    oal = _mm(getattr(tool, "holder_length", 0)) or W * 6
    LH = _mm(getattr(tool, "holder_head_length", 0)) or max(ins_h * 1.4, W * 0.8)
    CW = _mm(getattr(tool, "holder_cutting_width", 0))
    round_shank = bool(getattr(tool, "holder_round_shank", False)) or sub == "boring"

    vis = min(oal, max(LH * 2.2, W * 2.5, ins_h * 3.0))
    m.break_top = oal > vis + 1e-6

    if round_shank:
        xc = CW if CW > 0 else W / 2 + ins_w * 0.1
        if sub != "boring":
            xc = -xc
        y0 = max(min(ys) + ins_h * 0.15, 0.0) if sub == "boring" else LH
        bar = [(xc - W / 2, y0), (xc + W / 2, y0), (xc + W / 2, vis), (xc - W / 2, vis)]
        head_pts = [(xc - W / 2, y0), (xc + W / 2, y0),
                    (xc - W / 2, y0 + ins_h * 1.3), (xc + W / 2, y0 + ins_h * 1.3)] + ins
        shank = bar
    else:
        xb = -(CW if CW > 0 else W)
        xf = xb + W
        y_head = min(LH, vis * 0.6)
        shank = [(xb, y_head), (xf, y_head), (xf, vis), (xb, vis)]
        # The head reaches a little way up inside the shank so the two fills
        # overlap: an exactly shared edge leaves an anti-aliased seam.
        y_in = y_head + 0.05 * W
        top = [(xb, y_in), (xf, y_in), (xb, y_head), (xf, y_head)]
        if sub == "grooving":
            seat = max(ys) * 0.45
            head_pts = top + [(min(xs), seat), (max(xs), seat),
                              (min(xs) - ins_w * 0.25, seat)]
        else:
            seat = low_y if low_y is not None else max(ys) * 0.5
            head_pts = top + [(xb, seat)] + ins
    head = _hull(head_pts)

    def mirror(poly):
        return [(sx * x, y) for x, y in poly]

    body_style = "solid" if m.solid else "holder"
    m.shapes.append((mirror(shank), body_style))
    m.shapes.append((mirror(head), body_style))
    m.shapes.append((mirror(ins), "solid" if m.solid else "insert"))
    m.insert = mirror(ins)
    m.tip = (sx * m.tip[0], m.tip[1])
    if m.ic:
        m.ic = (sx * m.ic[0], m.ic[1], m.ic[2])
    hand = (tool.hand or "R").upper()
    label = getattr(tool, "holder_type", "") or (style_raw or "")
    m.caption_holder = " ".join(x for x in (label, f"{hand} hand") if x)
    m.vis_top = vis
    return m


def _fmt_len(mm: float, units: str = "mm") -> str:
    return format_dim(mm / 10.0, units)


def _fit(boxes_pts, box, pad=6.0):
    """Scale + translate for points (mm, y up) into *box* = (x, y, w, h) px."""
    xs = [p[0] for pts in boxes_pts for p in pts]
    ys = [p[1] for pts in boxes_pts for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    bx, by, bw, bh = box
    s = min((bw - 2 * pad) / max(x1 - x0, 1e-6), (bh - 2 * pad) / max(y1 - y0, 1e-6))
    ox = bx + (bw - (x1 - x0) * s) / 2 - x0 * s
    oy = by + (bh - (y1 - y0) * s) / 2 + y1 * s
    return (lambda x, y: (ox + x * s, oy - y * s)), s, (x0, y0, x1, y1)


def _draw_shapes(m: _TurnModel, shapes, tf, scale, clip=None) -> list:
    """Emit polygons.  The body pieces (shank + head, and for a solid tool
    the cutting tip too) merge into one silhouette: every piece is stroked,
    then the fills are repainted without a stroke, so internal seams vanish
    and only the outer outline stays.  An insert is drawn on top, outlined."""
    out = []
    body, rest = [], []
    for pts, style in shapes:
        if clip is not None:
            pts = _clip_rect(pts, *clip)
            if len(pts) < 3:
                continue
        poly = ([tf(x, y) for x, y in pts], style)
        (body if style in ("holder", "solid") else rest).append(poly)
    for pts, style in body:
        out.append(_polygon(pts, style, sw=1.2))
    for pts, style in body:
        out.append(_polygon(pts, style, stroke=False))
    for pts, style in rest:
        out.append(_polygon(pts, style))
    return out


def _comp_point(tf, m: _TurnModel) -> str:
    x, y = tf(*m.tip)
    return (f'<circle fill="{_COL_COMP}" fill-opacity="0.75" stroke="none" '
            f'cx="{_f(x)}" cy="{_f(y)}" r="2.2"/>')


def _render_turning_view(m: _TurnModel, height_px: int, max_w: int) -> str:
    """Holder + insert top view as a standalone SVG."""
    pts_all = [pts for pts, _ in m.shapes]
    xs = [p[0] for pts in pts_all for p in pts]
    ys = [p[1] for pts in pts_all for p in pts]
    aspect = (max(xs) - min(xs)) / max(max(ys) - min(ys), 1e-6)
    h = float(height_px)
    w = min(max(h * aspect + 12, 40.0), float(max_w))
    tf, s, _ = _fit(pts_all, (0, 0, w, h))
    parts = [_svg_open(w, h)]
    parts += _draw_shapes(m, _with_turn_break(m), tf, s)
    parts.append(_comp_point(tf, m))
    parts.append("</svg>")
    return "\n".join(parts)


def _with_turn_break(m: _TurnModel) -> list:
    """Shapes with the shank's top edge drawn as a zig-zag break line."""
    if not m.break_top:
        return m.shapes
    shank, style = m.shapes[0]
    xs = [p[0] for p in shank]
    x0, x1 = min(xs), max(xs)
    yt = max(p[1] for p in shank)
    yb = min(p[1] for p in shank)
    amp = (x1 - x0) * 0.06
    n = 6
    zig = [(x1 - (x1 - x0) * i / n, yt - (amp if i % 2 else 0.0)) for i in range(n + 1)]
    poly = [(x0, yb), (x1, yb)] + zig + [(x0, yb)]
    return [(poly[:-1], style)] + m.shapes[1:]


def package_layout(panel_px: int = 150) -> dict:
    """Geometry of the turning package strip, in SVG px.

    ``boxes`` are the three image panels ``(x, y, w, h)``; captions sit in
    the ``caption_h`` band under each.  The PDF writer reads this to place
    its own captions, because fpdf2 does not draw SVG ``<text>``.
    """
    gap, margin, cap_h = 12.0, 4.0, 30.0
    pw = ph = float(panel_px)
    return {
        "width": margin * 2 + pw * 3 + gap * 2,
        "height": margin * 2 + ph + cap_h,
        "boxes": [(margin + i * (pw + gap), margin, pw, ph) for i in range(3)],
        "caption_h": cap_h,
    }


def turning_package_captions(tool: "ToolInfo", units: str = "mm") -> list:
    """``[(title, detail), ...]`` for the three package panels."""
    return _package_captions(_turning_model(tool, units))


def _package_captions(m: _TurnModel) -> list:
    block = "Tool + block" if m.solid else "Holder + insert + block"
    if m.solid:
        return [("Cutting tip", "solid tool, no insert"),
                ("Solid tool", m.caption_holder), (block, "")]
    return [("Insert", m.caption_insert), ("Holder + insert", m.caption_holder),
            (block, "")]


def render_turning_package_svg(tool: "ToolInfo", units: str = "mm",
                               panel_px: int = 150, captions: bool = True) -> str:
    """Three-image strip for a turning tool, meant to sit under its table:

    1. the insert alone (inscribed circle dashed) — for a ``[solid]`` tool,
       a close-up of the ground cutting tip instead;
    2. holder + insert (or the solid tool as one body);
    3. holder + insert + tool block: ``tool.block_image`` (a raster file
       path or data URI captured Fusion-side) when set, else a placeholder.

    Caption text uses ``currentColor`` so it follows the page's text colour
    (light or dark theme) when the SVG is inlined in HTML.
    """
    m = _turning_model(tool, units)
    lay = package_layout(panel_px)
    boxes = lay["boxes"]
    image, img_size = _image_href(getattr(tool, "block_image", "") or "")
    parts = [_svg_open(lay["width"], lay["height"], xlink=bool(image))]

    frame_col = "#8a8f98"
    for bx, by, bw, bh in boxes:
        parts.append(f'<rect x="{_f(bx)}" y="{_f(by)}" width="{_f(bw)}" height="{_f(bh)}" '
                     f'rx="4" fill="none" stroke="{frame_col}" stroke-width="0.6" '
                     f'stroke-opacity="0.6"/>')

    # 1 — insert (or solid tip close-up).
    if m.solid:
        xs = [p[0] for p in m.insert]
        ys = [p[1] for p in m.insert]
        ext = max(max(xs) - min(xs), max(ys) - min(ys)) * 0.9
        clip = (min(xs) - ext, min(ys) - ext * 0.3, max(xs) + ext, max(ys) + ext * 1.2)
        tf, s, _ = _fit([[(clip[0], clip[1]), (clip[2], clip[3])]], boxes[0])
        parts += _draw_shapes(m, m.shapes, tf, s, clip=clip)
    else:
        pts = [m.insert]
        if m.ic:
            cx, cy, r = m.ic
            pts.append(_circle_pts(cx, cy, r))
        tf, s, _ = _fit(pts, boxes[0], pad=14.0)
        parts += _draw_shapes(m, [(m.insert, "insert")], tf, s)
        if m.ic:
            cx, cy, r = m.ic
            x, y = tf(cx, cy)
            parts.append(f'<circle fill="none" stroke="{frame_col}" stroke-width="0.7" '
                         f'stroke-dasharray="3,2" cx="{_f(x)}" cy="{_f(y)}" r="{_f(r * s)}"/>')
    parts.append(_comp_point(tf, m))

    # 2 — holder + insert.
    shapes = _with_turn_break(m)
    tf, s, _ = _fit([p for p, _ in shapes], boxes[1])
    parts += _draw_shapes(m, shapes, tf, s)
    parts.append(_comp_point(tf, m))

    # 3 — holder + insert + tool block.
    bx, by, bw, bh = boxes[2]
    if image:
        # Fit the raster ourselves: fpdf2 ignores preserveAspectRatio.
        iw, ih = img_size or (bw, bh)
        k = min((bw - 4) / iw, (bh - 4) / ih)
        w, h = iw * k, ih * k
        parts.append(f'<image x="{_f(bx + (bw - w) / 2)}" y="{_f(by + (bh - h) / 2)}" '
                     f'width="{_f(w)}" height="{_f(h)}" '
                     f'href="{image}" xlink:href="{image}"/>')
    else:
        parts.append(f'<rect x="{_f(bx + 10)}" y="{_f(by + 10)}" width="{_f(bw - 20)}" '
                     f'height="{_f(bh - 20)}" rx="6" fill="none" stroke="{frame_col}" '
                     f'stroke-width="1" stroke-dasharray="5,4"/>')
        if captions:
            parts.append(_text(bx + bw / 2, by + bh / 2 - 4, "no block image", 10, 0.75))
            parts.append(_text(bx + bw / 2, by + bh / 2 + 10, "(3-D tool block)", 9, 0.55))

    if captions:
        for (bx, by, bw, bh), (title, sub) in zip(boxes, _package_captions(m)):
            parts.append(_text(bx + bw / 2, by + bh + 13, title, 10.5, 1.0, bold=True))
            if sub:
                parts.append(_text(bx + bw / 2, by + bh + 25, sub, 9, 0.7))
    parts.append("</svg>")
    return "\n".join(parts)


def _text(x, y, s, size, opacity=1.0, bold=False) -> str:
    weight = ' font-weight="bold"' if bold else ""
    op = f' fill-opacity="{_f(opacity)}"' if opacity < 1 else ""
    return (f'<text x="{_f(x)}" y="{_f(y)}" text-anchor="middle" '
            f'font-family="Helvetica, Arial, sans-serif" font-size="{_f(size)}"'
            f'{weight} fill="currentColor"{op}>{_xml_escape(s)}</text>')


def _png_size(data: bytes):
    """(width, height) from a PNG header, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return None


def _image_href(src: str):
    """``(data_uri, (w, h) or None)`` for *src*: a data URI, or a PNG / JPEG
    file path.  An unreadable or unsupported source gives ``("", None)``."""
    if not src:
        return "", None
    if src.startswith("data:"):
        size = None
        if src.startswith("data:image/png;base64,"):
            try:
                size = _png_size(base64.b64decode(src.split(",", 1)[1][:64] + "=="))
            except Exception:
                size = None
        return src, size
    ext = os.path.splitext(src)[1].lower()
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(ext)
    if not mime or not os.path.isfile(src):
        return "", None
    with open(src, "rb") as fh:
        data = fh.read()
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii"), _png_size(data)


# ---------------------------------------------------------------------------
# File I/O
# ---------------------------------------------------------------------------

def zone_legend_html() -> str:
    """One-line HTML key for the milling zone colours (no newlines, so it
    can sit inside an Obsidian callout line)."""
    items = []
    for key, label in (("flute", "flute"), ("shoulder", "shoulder"),
                       ("shaft", "shaft"), ("holder", "holder")):
        fill, stroke = STYLE[key]
        items.append(
            f'<span style="white-space:nowrap;margin-right:6px;">'
            f'<span style="display:inline-block;width:9px;height:9px;'
            f'background:{fill};border:1px solid {stroke};margin-right:3px;'
            f'vertical-align:middle;"></span>{label}</span>')
    return f'<div style="font-size:10px;opacity:0.8;margin-top:2px;">{"".join(items)}</div>'


def tool_svg_markup(tool: "ToolInfo", height_px: int = 200, units: str = "mm") -> str:
    """The graphic a setup sheet shows: the 3-image package for a turning
    tool, the side profile for everything else."""
    if getattr(tool, "is_turning_tool", False):
        return render_turning_package_svg(tool, units)
    return render_tool_svg(tool, height_px)


def save_tool_svg(tool: "ToolInfo", output_dir: str, doc_name: str,
                  height_px: int = 200, units: str = "mm") -> str:
    svg = tool_svg_markup(tool, height_px, units)
    os.makedirs(output_dir, exist_ok=True)
    key = drawing_key(tool)
    desc_slug = _safe(tool.description)[:30] if tool.description else ""
    if desc_slug:
        safe = _safe(f"{doc_name}_{key}_{desc_slug}")
    else:
        safe = _safe(f"{doc_name}_{key}")
    path = os.path.join(output_dir, f"{safe}.svg")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(svg)
    return path


def save_all_tool_svgs(tools: list["ToolInfo"], output_dir: str,
                       doc_name: str, height_px: int = 200,
                       units: str = "mm") -> tuple[dict[str, str], list[str]]:
    """Save each tool's drawing on its own.  Returns ``({drawing_key: path}, failures)``,
    one failure line per tool whose drawing could not be made."""
    paths: dict[str, str] = {}
    failures: list[str] = []
    for t in tools:
        key = drawing_key(t)
        if key in paths:
            continue
        try:
            paths[key] = save_tool_svg(t, output_dir, doc_name, height_px, units)
        except Exception as exc:
            label = f"T{t.tool_number} {t.description}".strip()
            failures.append(f"{label}: {type(exc).__name__}: {exc}")
    return paths, failures


def _safe(name: str) -> str:
    keep = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
    return "".join(c if c in keep else "_" for c in name).strip("_")
