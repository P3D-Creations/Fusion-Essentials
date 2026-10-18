# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""A tool's JSON (Tool.toJson) read into the plain facts matching and previews need. Pure - no adsk.

WHY JSON, NOT THE PARAMETER API
    Measured live (2026-10-18): writing a tool or a whole library through its JSON keeps each
    preset's "expressions" - what the user actually typed ("600 fpm", plunge = "tool_feedCutting*.3")
    - while editing ToolPreset parameters through the API silently drops them. So the sync engine
    reads and writes tools as JSON, and this module is the one place that knows its layout.

UNITS
    A tool's numbers are in its own unit ("inches" or "millimeters"). Summaries convert lengths to mm
    so two tools in different units still compare; the JSON itself is never converted here.
"""

INCH = 25.4

#: Geometry keys that are lengths (converted to mm); every other numeric key is an angle or a count.
LENGTH_KEYS = frozenset({
    'DC', 'LCF', 'OAL', 'LB', 'RE', 'SFDM', 'shoulder-length', 'shoulder-diameter', 'tip-diameter',
    'tip-length', 'tip-offset', 'assemblyGaugeLength', 'TP', 'upper-radius', 'lower-radius',
    'profile-radius', 'axial-distance', 'chamfer-width', 'thread-tip-width', 'thread-tip-radius',
    'kerf-width', 'nozzle-diameter', 'head-clearance',
})

#: Length below holder lives in geometry as 'LB' (the tool_bodyLength parameter), verified live.
LBH_KEY = 'LB'


def unit_factor(tool_json):
    """mm per unit of this tool's numbers."""
    return INCH if str(tool_json.get('unit', '')).lower().startswith('inch') else 1.0


def post(tool_json):
    return tool_json.get('post-process') or {}


def presets(tool_json):
    return ((tool_json.get('start-values') or {}).get('presets')) or []


def geometry_mm(tool_json):
    """The geometry block with lengths in mm (numbers only)."""
    factor = unit_factor(tool_json)
    out = {}
    for key, value in (tool_json.get('geometry') or {}).items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        out[key] = value * factor if key in LENGTH_KEYS else value
    return out


def summarize(tool_json):
    """The facts a match screen shows and a matcher compares, lengths in mm."""
    g = geometry_mm(tool_json)
    holder = tool_json.get('holder') or {}
    return {
        'guid': tool_json.get('guid', ''),
        'type': tool_json.get('type', ''),
        'name': tool_json.get('description', ''),
        'comment': post(tool_json).get('comment', ''),
        'number': post(tool_json).get('number'),
        'vendor': tool_json.get('vendor', ''),
        'product_id': tool_json.get('product-id', ''),
        'unit': tool_json.get('unit', ''),
        'diameter_mm': g.get('DC'),
        'flutes': g.get('NOF'),
        'corner_radius_mm': g.get('RE'),
        'flute_length_mm': g.get('LCF'),
        'overall_length_mm': g.get('OAL'),
        'lbh_mm': g.get(LBH_KEY),
        'holder': holder.get('description', ''),
        'holder_guid': holder.get('guid', ''),
        # A holder carries its own unit.
        'holder_gauge_mm': (holder.get('gaugeLength') or 0) * unit_factor(holder) if holder else None,
        'presets': [p.get('name', '') for p in presets(tool_json)],
    }
