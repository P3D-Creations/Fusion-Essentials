"""Data classes describing the content of a setup sheet.

Plain dicts could work, but lightweight dataclasses make the code easier to
read and maintain without adding any external dependency.
"""

from __future__ import annotations
import hashlib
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
    guid: str = ""  # toolJson "guid": the tool's library identity
    # Per-machine label ("T5", "T5_v2") for conflicts and the combined lists, assigned by
    # cam_data._assign_uids_and_detect_conflicts.  Drawings are filed by drawing_key().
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
    tip_length: float = 0.0  # cm — pilot length of a center drill / counterbore
    max_diameter: float = 0.0  # cm — DCX, the widest cutting diameter of a face mill
    thread_profile_angle: float = 0.0  # degrees — included angle of a thread form
    # Segments run bottom-to-top: index 0 sits nearest the tip.  Shaft
    # segments stack upward from the top of the shoulder (shoulder_length).
    shaft_sections: list = field(default_factory=list)  # [(h_mm, lower_d_mm, upper_d_mm), ...]
    holder_segments: list = field(default_factory=list)  # [(h_mm, lower_d_mm, upper_d_mm), ...]
    # Form-mill outline from toolJson ``geometry.profile``: [(z_mm, r_mm), ...]
    # measured up from the tip, arcs already tessellated.
    form_profile: list = field(default_factory=list)
    comment: str = ""  # toolJson post-process comment (tool_comment)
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
    insert_shape: str = ""        # raw toolJson SC code: "C", "V", "groove round", "thread iso double"
    insert_thickness: float = 0.0  # cm — S
    insert_width: float = 0.0     # cm — blade / threading insert width
    insert_length: float = 0.0    # cm — toolJson geometry OAL (grooving blade length)
    holder_style: str = ""        # raw toolJson THSC: "J", "L", "groove external", "custom"
    holder_shank_width: float = 0.0   # cm — W (diameter for a round-shank bar)
    holder_shank_height: float = 0.0  # cm — H
    holder_length: float = 0.0        # cm — holder OAL
    holder_head_length: float = 0.0   # cm — LH
    holder_cutting_width: float = 0.0  # cm — CW, back of shank (or bar axis) to the tip
    holder_round_shank: bool = False
    mount_angle: float = 0.0      # degrees — toolJson setup.angle (90 for a boring bar on Z)
    # Solid tool ground from one piece (no indexable insert).  Fusion has no
    # such flag, so it is read from a tag: see tool_json.SOLID_TAG_HELP.
    is_solid_tool: bool = False
    # Raster thumbnail (file path or data: URI) for the third slot of the
    # turning image package: holder + insert + tool block.  Fusion exposes
    # the 3-D block only as opaque geometry, so this is captured Fusion-side.
    block_image: str = ""
    # --- Turning feed/speed properties ---
    surface_speed: float = 0.0    # mm/min - CSS surface speed (formatters.surface_speed_mm_per_min)
    feed_per_rev: float = 0.0     # mm/rev - feed per revolution (formatters.feed_per_rev_mm)
    max_spindle_speed: float = 0.0  # RPM — CSS max spindle speed limit
    is_css: bool = False          # True when constant surface speed mode is active


def geometry_fingerprint(t: ToolInfo) -> tuple:
    """Key geometry of *t*, rounded so float noise does not split one tool in two."""
    return (
        round(t.diameter, 5),
        round(t.corner_radius, 5),
        round(t.flute_length, 4),
        round(t.overall_length, 4),
        round(t.length_below_holder, 4),
        round(t.tip_angle, 1),
        round(t.taper_angle, 1),
        t.holder_description,
        t.description,
    )


def drawing_key(t: ToolInfo) -> str:
    """The key a tool's drawing is filed under: tool number, identity and drawn geometry.

    Identity is the toolJson guid, else product id + vendor + number + description, so the
    same T-number holding different tools (two machines) never shares a drawing.
    """
    ident = (t.guid,) if t.guid else (t.part_number, t.vendor, t.tool_number, t.description)
    drawn = (t.tool_type, t.is_turning_tool, t.is_solid_tool, t.insert_shape,
             tuple(map(tuple, t.holder_segments)), tuple(map(tuple, t.shaft_sections)))
    digest = hashlib.sha1(repr((ident, geometry_fingerprint(t), drawn)).encode("utf-8"))
    return f"T{t.tool_number}_{digest.hexdigest()[:10]}"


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
