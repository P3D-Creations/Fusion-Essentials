"""Data classes describing the content of a setup sheet.

Plain dicts could work, but lightweight dataclasses make the code easier to
read and maintain without adding any external dependency.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ToolInfo:
    """Properties for a single cutting tool."""
    tool_number: int = 0
    length_offset: int = 0
    diameter_offset: int = 0
    description: str = ""
    vendor: str = ""
    part_number: str = ""
    # Unique identifier for dedup & SVG keying.  Assigned by
    # ``_assign_uids_and_detect_conflicts`` after extraction.
    uid: str = ""
    is_conflict: bool = False       # True when tool_number is reused with different geometry
    conflict_reason: str = ""       # human-readable description of what differs
    tool_type: str = ""  # e.g. "flat end mill", "ball end mill", "turning general"
    diameter: float = 0.0
    corner_radius: float = 0.0
    tip_angle: float = 0.0  # degrees — full point angle (drills, center drills, countersinks)
    taper_angle: float = 0.0  # degrees — half taper angle (chamfer, dovetail, tapered, engraving)
    number_of_flutes: int = 0
    flute_length: float = 0.0
    body_length: float = 0.0
    overall_length: float = 0.0
    length_below_holder: float = 0.0
    holder_description: str = ""
    holder_id: str = ""
    shaft_diameter: float = 0.0  # cm (Fusion internal)
    shoulder_diameter: float = 0.0  # cm
    shoulder_length: float = 0.0  # cm
    tip_diameter: float = 0.0  # cm — non-zero for dovetail, lollipop, thread mill tip
    shaft_sections: list = field(default_factory=list)  # [(h_mm, lower_d_mm, upper_d_mm), ...]
    holder_segments: list = field(default_factory=list)  # [(h_mm, lower_d_mm, upper_d_mm), ...]
    max_rpm: float = 0.0
    max_feedrate: float = 0.0
    cycle_time_seconds: float = 0.0
    # SVG markup will be populated by tool_renderer.
    svg_graphic: str = ""
    # --- Turning / lathe tool properties ---
    is_turning_tool: bool = False
    insert_type: str = ""         # ISO insert shape, e.g. "ISO D 55deg", "ISO R round"
    holder_type: str = ""         # ISO holder, e.g. "ISO A", "Boring bar ISO F"
    hand: str = ""                # "L", "R", or "N" (left / right / neutral)
    inscribed_circle: float = 0.0 # cm — IC diameter of the insert
    edge_length: float = 0.0     # cm — cutting edge length
    nose_radius: float = 0.0     # cm — nose radius (turning-specific, distinct from corner_radius)
    relief_angle: float = 0.0    # degrees — insert relief angle
    groove_width: float = 0.0    # cm — blade width for grooving / parting
    thread_pitch: float = 0.0    # cm — pitch for threading inserts
    compensation_mode: str = ""   # "Insert center", "Tip", "Tip center", "Tip tangent"
    compensation_offset: int = 0  # turning tool compensation register
    # --- Turning feed/speed properties ---
    surface_speed: float = 0.0    # mm/min (or in/min) — CSS surface speed
    feed_per_rev: float = 0.0     # mm/rev (or in/rev) — feed per revolution
    max_spindle_speed: float = 0.0  # RPM — CSS max spindle speed limit
    is_css: bool = False          # True when constant surface speed mode is active


@dataclass
class OperationInfo:
    """Minimal info about a single CAM operation."""
    name: str = ""
    strategy: str = ""
    tool_number: int = 0
    cycle_time_seconds: float = 0.0


@dataclass
class SetupInfo:
    """All data for one CAM setup."""
    name: str = ""
    original_name: str = ""  # Fusion API name (for viewport lookup)
    wcs_id: str = ""
    wcs_mode: str = ""
    stock_shape: str = ""
    stock_size: str = ""  # human-readable "X × Y × Z"
    part_bbox_size: str = ""
    machine_name: str = ""
    post_processor: str = ""
    nc_program_name: str = ""
    cycle_time_seconds: float = 0.0
    tool_change_count: int = 0
    tools: list[ToolInfo] = field(default_factory=list)
    operations: list[OperationInfo] = field(default_factory=list)


@dataclass
class SheetData:
    """Top-level container for the whole setup sheet."""
    document_name: str = ""
    project_name: str = ""
    timestamp: str = ""
    setups: list[SetupInfo] = field(default_factory=list)
    machine_warning: Optional[str] = None  # set if machines differ
