"""Extract CAM data from the active Fusion 360 document.

All Fusion API calls are contained here so the rest of the code-base
operates on plain :class:`SheetData` objects.

Fusion 360 CAM API notes
-------------------------
- ``adsk.cam.Tool`` exposes geometry via typed parameter collections, NOT
  plain Python attributes.  Use ``tool.parameters.itemByName("...")`` with
  the official parameter IDs (``tool_diameter``, ``tool_fluteLength``, …).
- Setup-level parameters like ``job_machine`` return a *boolean* (enabled
  flag); the machine *name* comes from ``Setup.operationMachineId`` or the
  ``machineConfiguration``.
- Stock bounding box is ``Setup.stockBoundingBox`` (may raise if unsaved).
- All lengths returned by ``.value`` are in **cm** (Fusion internal units).
"""

from __future__ import annotations

import datetime
import math
import os
import re
import tempfile
from typing import TYPE_CHECKING

import adsk.cam  # type: ignore
import adsk.core  # type: ignore
import adsk.fusion  # type: ignore

from . import sheet_data as _sheet_data_mod
SheetData = _sheet_data_mod.SheetData
SetupInfo = _sheet_data_mod.SetupInfo
ToolInfo = _sheet_data_mod.ToolInfo
OperationInfo = _sheet_data_mod.OperationInfo
from . import formatters as _fmt
format_dim_xyz = _fmt.format_dim_xyz
detect_units = _fmt.detect_units
resolve_units = _fmt.resolve_units

if TYPE_CHECKING:
    pass  # keeps mypy happy without runtime cost


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def collect_setup_data(
    cam: adsk.cam.CAM,
    doc_name: str,
    project_name: str,
    settings: dict | None = None,
) -> SheetData:
    """Walk the selected (or all) setups and return a populated SheetData."""
    global _debug_dumped, _debug_enabled
    _debug_dumped = False          # reset so every run gets a fresh dump
    _debug_enabled = (settings or {}).get("debug_logging", False)
    doc_units = detect_units(cam)
    stock_units = resolve_units(
        (settings or {}).get("stock_units", "document"), doc_units
    )
    sheet = SheetData(
        document_name=doc_name,
        project_name=project_name,
        timestamp=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    )

    setups = _get_target_setups(cam)
    machines_seen: set[str] = set()

    for setup in setups:
        info = _read_setup(setup, stock_units, cam)
        sheet.setups.append(info)
        if info.machine_name:
            machines_seen.add(info.machine_name)

    if len(machines_seen) > 1:
        sheet.machine_warning = (
            "WARNING: Multiple machines detected across setups — "
            + ", ".join(sorted(machines_seen))
        )

    # Rename default setup names (Setup1, Setup2, Setup1(1), etc.) → Op1, Op2…
    _rename_default_setups(sheet)

    # Assign UIDs and detect tool-number conflicts across all setups.
    _assign_uids_and_detect_conflicts(sheet)

    return sheet


# ---------------------------------------------------------------------------
# Setup renaming
# ---------------------------------------------------------------------------

_DEFAULT_SETUP_RE = re.compile(
    r'^Setup\s*\d+(?:\s*\(\d+\))?$', re.IGNORECASE
)


def _rename_default_setups(sheet: SheetData) -> None:
    """Rename any default-named setups to Op1, Op2, … based on order."""
    # Always store original name for API lookup (viewport, activation).
    for si in sheet.setups:
        if not si.original_name:
            si.original_name = si.name
    all_default = all(_DEFAULT_SETUP_RE.match(si.name) for si in sheet.setups)
    if not all_default or not sheet.setups:
        return
    for idx, si in enumerate(sheet.setups, 1):
        si.name = f"Op{idx}"


# ---------------------------------------------------------------------------
# Tool-number conflict detection
# ---------------------------------------------------------------------------

def _geometry_fingerprint(t: ToolInfo) -> tuple:
    """Return a tuple of key geometry values for dedup / conflict detection.

    Rounds aggressively to avoid false positives from float noise.
    """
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


def _assign_uids_and_detect_conflicts(sheet: SheetData) -> None:
    """Assign ``uid`` to every tool and flag tool-number conflicts.

    A *conflict* is when two or more tools share the same ``tool_number``
    **on the same machine** but differ in description or geometry.  Both
    (or all) variants are flagged with ``is_conflict = True`` and a
    human-readable ``conflict_reason``.

    Tools that share a tool number but belong to different machines are
    **not** considered conflicts — the existing machine-warning banner
    covers that situation.
    """
    from . import formatters as _fmt_mod
    _cm_to_mm = _fmt_mod.cm_to_mm

    # Collect all tools from every setup, tracking the machine each
    # tool belongs to so we can scope conflict detection per-machine.
    by_machine_and_number: dict[tuple[str, int], list[ToolInfo]] = {}
    for si in sheet.setups:
        machine = si.machine_name or ""
        for t in si.tools:
            by_machine_and_number.setdefault(
                (machine, t.tool_number), []
            ).append(t)

    for (machine, num), tools in by_machine_and_number.items():
        # Sub-group by geometry fingerprint.
        geo_groups: dict[tuple, list[ToolInfo]] = {}
        for t in tools:
            geo = _geometry_fingerprint(t)
            geo_groups.setdefault(geo, []).append(t)

        if len(geo_groups) == 1:
            # All instances have identical geometry — no conflict.
            for t in tools:
                t.uid = f"T{num}"
        else:
            # Multiple distinct geometries on the SAME machine → conflict.
            variant = 0
            for _geo, group in geo_groups.items():
                variant += 1
                uid = f"T{num}" if variant == 1 else f"T{num}_v{variant}"
                for t in group:
                    t.uid = uid
                    t.is_conflict = True
                    t.conflict_reason = _build_conflict_reason(
                        t, tools, _cm_to_mm,
                    )


def _build_conflict_reason(
    tool: ToolInfo,
    all_variants: list[ToolInfo],
    cm_to_mm,
) -> str:
    """Return a human-readable summary of what differs from the other variant(s)."""
    diffs: set[str] = set()
    for other in all_variants:
        if other is tool:
            continue
        if other.description != tool.description:
            diffs.add("description")
        if abs(other.diameter - tool.diameter) > 1e-5:
            diffs.add("diameter")
        if abs(other.length_below_holder - tool.length_below_holder) > 1e-5:
            diffs.add("stickout")
        if abs(other.flute_length - tool.flute_length) > 1e-5:
            diffs.add("flute length")
        if abs(other.overall_length - tool.overall_length) > 1e-5:
            diffs.add("overall length")
        if abs(other.corner_radius - tool.corner_radius) > 1e-5:
            diffs.add("corner radius")
        if other.holder_description != tool.holder_description:
            diffs.add("holder")
        if abs(other.tip_angle - tool.tip_angle) > 0.5:
            diffs.add("tip angle")
        if abs(other.taper_angle - tool.taper_angle) > 0.5:
            diffs.add("taper angle")
    if not diffs:
        return "Tool number used multiple times"
    return "Different " + ", ".join(sorted(diffs))


# ---------------------------------------------------------------------------
# Internal — setup level
# ---------------------------------------------------------------------------

def _get_target_setups(cam: adsk.cam.CAM) -> list:
    """Return the selected setups, or all setups if nothing is selected."""
    app = adsk.core.Application.get()
    ui = app.userInterface
    selected: list = []

    for i in range(ui.activeSelections.count):
        sel = ui.activeSelections.item(i).entity
        if isinstance(sel, adsk.cam.Setup):
            selected.append(sel)

    if selected:
        return selected
    # Fallback: return every setup in the document.
    return [cam.setups.item(i) for i in range(cam.setups.count)]


def _read_setup(setup: adsk.cam.Setup, units: str, cam) -> SetupInfo:
    info = SetupInfo(name=setup.name)

    # --- WCS ---------------------------------------------------------------
    try:
        info.wcs_id = _wcs_label(setup)
    except Exception:
        info.wcs_id = "Unknown"
    try:
        origin_param = setup.parameters.itemByName("wcs_origin_boxPoint")
        if origin_param:
            info.wcs_mode = origin_param.expression
    except Exception:
        pass

    # --- Stock & Part BBox from operation params (WCS-aligned) ---------------
    # Both stock and part use operation parameters for consistent WCS alignment.
    # The setup.stockBoundingBox and setup.models give model-space AABBs which
    # may have different axis ordering than the WCS.
    try:
        info.stock_shape = _stock_shape_name(setup)
    except Exception:
        pass

    try:
        ops = _collect_operations_recursive(setup)
        if ops:
            op_p = _collect_all_params(ops[0])

            # Stock from op params (WCS-aligned)
            stk_x_hi = _get_float(op_p, "stockXHigh")
            stk_x_lo = _get_float(op_p, "stockXLow")
            stk_y_hi = _get_float(op_p, "stockYHigh")
            stk_y_lo = _get_float(op_p, "stockYLow")
            stk_z_hi = _get_float(op_p, "stockZHigh")
            stk_z_lo = _get_float(op_p, "stockZLow")
            sdx = abs(stk_x_hi - stk_x_lo)
            sdy = abs(stk_y_hi - stk_y_lo)
            sdz = abs(stk_z_hi - stk_z_lo)
            if sdx > 0 or sdy > 0 or sdz > 0:
                info.stock_size = format_dim_xyz(sdx, sdy, sdz, units)

            # Part bbox from surface params (WCS-aligned)
            sx_hi = _get_float(op_p, "surfaceXHigh")
            sx_lo = _get_float(op_p, "surfaceXLow")
            sy_hi = _get_float(op_p, "surfaceYHigh")
            sy_lo = _get_float(op_p, "surfaceYLow")
            sz_hi = _get_float(op_p, "surfaceZHigh")
            sz_lo = _get_float(op_p, "surfaceZLow")
            dx = abs(sx_hi - sx_lo)
            dy = abs(sy_hi - sy_lo)
            dz = abs(sz_hi - sz_lo)
            if dx > 0 or dy > 0 or dz > 0:
                info.part_bbox_size = format_dim_xyz(dx, dy, dz, units)
    except Exception:
        pass

    # Fallback: stockBoundingBox / stockSolid (model-space)
    if not info.stock_size:
        try:
            sx, sy, sz = _stock_extents(setup)
            info.stock_size = format_dim_xyz(sx, sy, sz, units)
        except Exception:
            info.stock_size = "N/A"

    # Fallback: setup.models bounding box (may match stock for "From Solid").
    if not info.part_bbox_size:
        try:
            bbox = _model_bounding_box(setup)
            if bbox:
                dx = abs(bbox.maxPoint.x - bbox.minPoint.x)
                dy = abs(bbox.maxPoint.y - bbox.minPoint.y)
                dz = abs(bbox.maxPoint.z - bbox.minPoint.z)
                info.part_bbox_size = format_dim_xyz(dx, dy, dz, units)
        except Exception:
            pass

    # --- Machine -----------------------------------------------------------
    info.machine_name = _get_machine_name(setup)

    # --- Post processor ----------------------------------------------------
    try:
        # Try reading the post-processor file name from parameters.
        pp_param = setup.parameters.itemByName("job_postProcessor")
        if pp_param:
            raw = pp_param.expression
            # The parameter often stores a file path; extract just the name.
            if "/" in raw or "\\" in raw:
                raw = os.path.splitext(os.path.basename(raw))[0]
            info.post_processor = raw
    except Exception:
        pass

    # --- NC program --------------------------------------------------------
    try:
        nc = setup.parameters.itemByName("job_programName")
        if nc:
            raw_nc = nc.expression.strip().strip("'\"")
            # Suppress the default '1001' program name.
            if raw_nc and raw_nc != "1001":
                info.nc_program_name = raw_nc
    except Exception:
        pass

    # --- Operations & tools ------------------------------------------------
    all_ops = _collect_operations_recursive(setup)

    tool_map: dict[tuple, ToolInfo] = {}
    total_time = 0.0
    tool_changes = 0
    last_tool_key = None

    for op in all_ops:
        op_info = _read_operation(op, units, cam)
        info.operations.append(op_info)
        total_time += op_info.cycle_time_seconds

        tool = _read_tool(op, units)

        # Copy machining time from op_info to tool as well.
        tool.cycle_time_seconds = op_info.cycle_time_seconds

        # Skip phantom tools (e.g. operations with no real tool such as
        # spindle avoidance, comments, or failed reads).
        if tool.tool_number <= 0 and not tool.description:
            continue

        # Dedup key includes geometry fingerprint so that the same T# with
        # different geometry (e.g. different stickout) produces separate entries.
        geo = _geometry_fingerprint(tool)
        key = (tool.tool_number, geo)

        # Tool-change counting still uses (number, description) only,
        # so a geometry variant of the same T# counts as a change.
        tc_key = (tool.tool_number, tool.description)
        if tc_key != last_tool_key:
            tool_changes += 1
            last_tool_key = tc_key

        if key not in tool_map:
            tool_map[key] = tool
        else:
            existing = tool_map[key]
            existing.cycle_time_seconds += tool.cycle_time_seconds
            if tool.max_rpm > existing.max_rpm:
                existing.max_rpm = tool.max_rpm
            if tool.max_feedrate > existing.max_feedrate:
                existing.max_feedrate = tool.max_feedrate

    info.tool_change_count = max(0, tool_changes - 1)
    info.cycle_time_seconds = total_time
    info.tools = sorted(tool_map.values(),
                        key=lambda t: (t.tool_number, t.description))

    return info


# ---------------------------------------------------------------------------
# Internal — collect operations (handles folders / patterns)
# ---------------------------------------------------------------------------

def _collect_operations_recursive(parent) -> list:
    """Flatten all operations from a setup, including nested folders."""
    # Prefer allOperations — flat list including nested operations.
    try:
        coll = parent.allOperations
        if coll and coll.count > 0:
            return [coll.item(i) for i in range(coll.count)]
    except Exception:
        pass
    # Fallback: walk children recursively.
    ops: list = []
    for attr_name in ("children", "operations"):
        coll = getattr(parent, attr_name, None)
        if coll is None:
            continue
        try:
            for i in range(coll.count):
                child = coll.item(i)
                if hasattr(child, "allOperations") or hasattr(child, "children"):
                    ops.extend(_collect_operations_recursive(child))
                else:
                    ops.append(child)
        except Exception:
            pass
        if ops:
            break
    return ops


# ---------------------------------------------------------------------------
# Internal — operation level
# ---------------------------------------------------------------------------

def _read_operation(op, units: str, cam=None) -> OperationInfo:
    oi = OperationInfo(name=_safe_attr(op, "name", ""))
    try:
        oi.strategy = _safe_attr(op, "strategy", "")
    except Exception:
        pass
    try:
        tool = op.tool
        op_p = _collect_all_params(op)
        tool_p = _collect_all_params(tool) if tool else {}
        oi.tool_number = (
            _get_int(op_p, "tool_number")
            or _get_int(tool_p, "tool_number", "number")
            or (_safe_int_attr(tool, "number") if tool else 0)
        )
    except Exception:
        pass
    # Machining time: prefer cam.getMachiningTime(), fall back to heuristics.
    try:
        oi.cycle_time_seconds = _machining_time_via_cam(op, cam)
    except Exception:
        pass
    if oi.cycle_time_seconds <= 0:
        try:
            oi.cycle_time_seconds = _machining_time(op)
        except Exception:
            pass
    return oi


def _read_tool(op, units: str) -> ToolInfo:
    """Extract tool data using discovery-based parameter search.

    Collects ALL parameters from both operation and tool objects into flat
    dicts, then looks up by exact name first, keyword second, and direct
    attribute last.  Also writes a one-time diagnostic dump on the first call.
    """
    global _debug_dumped
    t = ToolInfo()
    try:
        tool = op.tool

        # --- One-time diagnostic dump (first operation only) ---------------
        if _debug_enabled and not _debug_dumped:
            _debug_dumped = True
            try:
                _dump_debug(op, tool)
            except Exception:
                pass

        # --- Collect all parameters from both sources ----------------------
        op_p = _collect_all_params(op)
        tool_p = _collect_all_params(tool)

        # --- Tool number & offsets -----------------------------------------
        t.tool_number = (
            _get_int(op_p, "tool_number")
            or _get_int(tool_p, "tool_number", "number")
            or _kw_int(op_p, "tool_number")
            or _kw_int(tool_p, "number", exclude="flute")
            or _safe_int_attr(tool, "number")
        )
        t.length_offset = (
            _get_int(op_p, "tool_lengthOffset")
            or _get_int(tool_p, "tool_lengthOffset", "lengthOffset")
            or t.tool_number
        )
        t.diameter_offset = (
            _get_int(op_p, "tool_diameterOffset")
            or _get_int(tool_p, "tool_diameterOffset", "diameterOffset")
            or t.tool_number
        )

        # --- Description & part number -------------------------------------
        # tool.description is a direct attribute that works.
        # tool.productId does NOT exist — must read from parameters.
        if tool:
            t.description = _safe_attr(tool, "description", "")
        if not t.description:
            t.description = (
                _get_str(op_p, "tool_description")
                or _get_str(tool_p, "tool_description", "description")
            )
        t.part_number = (
            _get_str(op_p, "tool_productId")
            or _get_str(tool_p, "tool_productId", "productId")
        )

        # --- Vendor --------------------------------------------------------
        t.vendor = (
            _get_str(op_p, "tool_vendor")
            or _get_str(tool_p, "tool_vendor", "vendor")
            or _safe_attr(tool, "vendor", "")
        )

        # --- Tool type (from params — may be overridden by toolJson) -------
        t.tool_type = (
            _get_str(op_p, "tool_type")
            or _get_str(tool_p, "tool_type", "type")
            or _safe_attr(tool, "typeName", "")
        )

        # --- Geometry (Fusion internal unit: cm) ---------------------------
        t.diameter = (
            _get_float(op_p, "tool_diameter")
            or _get_float(tool_p, "tool_diameter", "diameter")
            or _kw_float(op_p, "diameter", exclude="offset")
            or _kw_float(tool_p, "diameter", exclude="offset")
            or _safe_float_attr(tool, "diameter")
        )
        t.corner_radius = (
            _get_float(op_p, "tool_cornerRadius")
            or _get_float(tool_p, "tool_cornerRadius", "cornerRadius")
            or _kw_float(op_p, "cornerradius")
            or _kw_float(tool_p, "cornerradius")
            or _safe_float_attr(tool, "cornerRadius")
        )
        t.number_of_flutes = (
            _get_int(op_p, "tool_numberOfFlutes")
            or _get_int(tool_p, "tool_numberOfFlutes", "numberOfFlutes")
            or _kw_int(op_p, "flute", exclude="length")
            or _kw_int(tool_p, "flute", exclude="length")
            or _safe_int_attr(tool, "numberOfFlutes")
        )
        t.flute_length = (
            _get_float(op_p, "tool_fluteLength")
            or _get_float(tool_p, "tool_fluteLength", "fluteLength")
            or _kw_float(op_p, "flutelength")
            or _kw_float(tool_p, "flutelength")
            or _safe_float_attr(tool, "fluteLength")
        )
        t.body_length = (
            _get_float(op_p, "tool_bodyLength")
            or _get_float(tool_p, "tool_bodyLength", "bodyLength")
            or _kw_float(op_p, "bodylength")
            or _kw_float(tool_p, "bodylength")
            or _safe_float_attr(tool, "bodyLength")
        )
        t.overall_length = (
            _get_float(op_p, "tool_overallLength")
            or _get_float(tool_p, "tool_overallLength", "overallLength")
            or _kw_float(op_p, "overalllength")
            or _kw_float(tool_p, "overalllength")
            or _safe_float_attr(tool, "overallLength")
        )
        shaft_length = (
            _get_float(op_p, "tool_shaftLength")
            or _get_float(tool_p, "tool_shaftLength", "shaftLength")
            or _safe_float_attr(tool, "shaftLength")
        )
        t.length_below_holder = (
            (t.body_length + shaft_length) if shaft_length else t.body_length
        )
        # Sanity: stickout can never exceed overall tool length.
        if t.overall_length > 0 and t.length_below_holder > t.overall_length:
            t.length_below_holder = t.overall_length

        # --- Holder --------------------------------------------------------
        # tool.holder does NOT exist as an attribute — read from parameters.
        t.holder_description = (
            _get_str(op_p, "holder_description")
            or _get_str(tool_p, "holder_description")
        )
        t.holder_id = (
            _get_str(op_p, "holder_productId")
            or _get_str(tool_p, "holder_productId")
        )

        # --- Feeds & speeds from the operation -----------------------------
        t.max_rpm = (
            _get_float(op_p, "tool_spindleSpeed")
            or _get_float(tool_p, "tool_spindleSpeed", "spindleSpeed")
            or _kw_float(op_p, "spindlespeed")
            or _kw_float(tool_p, "spindlespeed")
            or _safe_float_attr(tool, "spindleSpeed")
        )
        t.max_feedrate = (
            _get_float(op_p, "tool_feedCutting")
            or _get_float(tool_p, "tool_feedCutting", "feedCutting")
            or _kw_float(op_p, "feedcutting")
            or _kw_float(tool_p, "feedcutting")
            or _safe_float_attr(tool, "feedCutting")
        )
        t.cycle_time_seconds = _machining_time(op)

        # --- Holder segments & shaft diameter from toolJson ----------------
        # op.toolJson gives the full tool definition as a JSON string which
        # contains the real holder segment profile (far more accurate than
        # the estimated proportions used when this data is unavailable).
        try:
            import json as _json
            json_str = getattr(op, "toolJson", None)
            if json_str:
                tj = _json.loads(json_str)
                geo_unit = tj.get("unit", "millimeters")
                to_mm = 25.4 if geo_unit == "inches" else 1.0
                to_cm = 2.54 if geo_unit == "inches" else 0.1

                # Holder segments — stored as (h_mm, lower_d_mm, upper_d_mm)
                holder_data = tj.get("holder", {})
                raw_segs = holder_data.get("segments", [])
                for seg in raw_segs:
                    h = seg.get("height", 0) * to_mm
                    ld = seg.get("lower-diameter", 0) * to_mm
                    ud = seg.get("upper-diameter", 0) * to_mm
                    if h > 0:
                        t.holder_segments.append((h, ld, ud))

                # Shaft segments — same structure as holder.
                shaft_data = tj.get("shaft", {})
                raw_shaft_segs = shaft_data.get("segments", [])
                if raw_shaft_segs:
                    t.shaft_sections = []  # prefer toolJson over param fallback
                    for seg in raw_shaft_segs:
                        h = seg.get("height", 0) * to_mm
                        ld = seg.get("lower-diameter", 0) * to_mm
                        ud = seg.get("upper-diameter", 0) * to_mm
                        if h > 0:
                            t.shaft_sections.append((h, ld, ud))

                # Tool type from toolJson (authoritative).
                tj_type = tj.get("type", "")
                if tj_type:
                    t.tool_type = tj_type

                # Vendor from toolJson (authoritative if present).
                tj_vendor = tj.get("vendor", "")
                if tj_vendor:
                    t.vendor = tj_vendor

                # Shaft diameter, shoulder, and length below holder
                geom = tj.get("geometry", {})

                # Corner radius from toolJson RE field (authoritative).
                re_val = geom.get("RE", None)
                if re_val is not None:
                    t.corner_radius = float(re_val) * to_cm

                # Tip/point angle (drills, center drills, countersinks).
                # Only use toolJson geometry if tool_tipAngle param wasn't found.
                # SIG = half-angle (degrees); tip-angle = full angle.
                if t.tip_angle == 0:
                    sig = geom.get("SIG", 0)
                    if sig > 0:
                        t.tip_angle = float(sig) * 2  # full point angle
                    ta_full = geom.get("tip-angle", 0)
                    if ta_full > 0 and t.tip_angle == 0:
                        t.tip_angle = float(ta_full)
                    csa = geom.get("CSA", 0)
                    if csa > 0 and t.tip_angle == 0:
                        t.tip_angle = float(csa)

                # Taper half-angle (chamfer mills, dovetails, tapered, engraving).
                ta = geom.get("TA", 0)
                if ta > 0:
                    t.taper_angle = float(ta)
                ta2 = geom.get("taper-angle", 0)
                if ta2 > 0 and t.taper_angle == 0:
                    t.taper_angle = float(ta2)

                # Tip diameter (dovetail, lollipop, thread mill, etc.).
                tip_d = geom.get("tip-diameter", 0)
                if tip_d > 0:
                    t.tip_diameter = float(tip_d) * to_cm
                # DC2 is sometimes used for the minor/tip diameter.
                dc2 = geom.get("DC2", 0)
                if dc2 > 0 and t.tip_diameter == 0:
                    t.tip_diameter = float(dc2) * to_cm

                sfdm = geom.get("SFDM", 0)
                if sfdm > 0:
                    t.shaft_diameter = sfdm * to_cm  # cm (Fusion internal)

                sh_dia = geom.get("shoulder-diameter", 0)
                if sh_dia > 0:
                    t.shoulder_diameter = sh_dia * to_cm

                # Turning-specific toolJson geometry fields.
                ic_val = geom.get("IC", 0) or geom.get("inscribed-circle-diameter", 0)
                if ic_val > 0 and t.inscribed_circle == 0:
                    t.inscribed_circle = float(ic_val) * to_cm
                nr_val = geom.get("NR", 0) or geom.get("nose-radius", 0)
                if nr_val > 0 and t.nose_radius == 0:
                    t.nose_radius = float(nr_val) * to_cm
                el_val = geom.get("LE", 0) or geom.get("edge-length", 0)
                if el_val > 0 and t.edge_length == 0:
                    t.edge_length = float(el_val) * to_cm
                gw_val = geom.get("GW", 0) or geom.get("groove-width", 0)
                if gw_val > 0 and t.groove_width == 0:
                    t.groove_width = float(gw_val) * to_cm
                sh_len = geom.get("shoulder-length", 0)
                if sh_len > 0:
                    t.shoulder_length = sh_len * to_cm

                # Compute length_below_holder from assembly/holder gauge
                agl = geom.get("assemblyGaugeLength", 0)
                hgl = holder_data.get("gaugeLength", 0)
                if agl > 0 and hgl > 0:
                    lbh_mm = agl - hgl
                    if lbh_mm > 0:
                        t.length_below_holder = lbh_mm * to_cm

                # Shaft sections from operation parameters (only if
                # toolJson didn't already provide segments).
                if not t.shaft_sections:
                    try:
                        seg_h = _get_float(op_p, "tool_shaftSegmentHeight")
                        seg_ld = _get_float(op_p, "tool_shaftSegmentDiameterLower")
                        seg_ud = _get_float(op_p, "tool_shaftSegmentDiameterUpper")
                        if seg_h > 0:
                            t.shaft_sections.append(
                                (seg_h * 10, seg_ld * 10, seg_ud * 10)
                            )
                    except Exception:
                        pass
        except Exception:
            pass

        # --- Angle extraction from parameters (preferred for drills) ------
        # tool_tipAngle is Fusion's authoritative parameter for drill point
        # angles and should take priority over toolJson geometry fields.
        param_tip = (
            _get_float(op_p, "tool_tipAngle")
            or _get_float(tool_p, "tool_tipAngle", "tipAngle")
            or _kw_float(op_p, "tipangle")
            or _kw_float(tool_p, "tipangle")
        )
        if param_tip > 0:
            # Fusion may store this in radians — convert if small.
            if param_tip < math.pi * 1.1:
                param_tip = math.degrees(param_tip)
            t.tip_angle = param_tip

        # If parameter didn't provide tip_angle, toolJson geometry values
        # (SIG, tip-angle, CSA) were already extracted above.

        if t.taper_angle == 0:
            t.taper_angle = (
                _get_float(op_p, "tool_taperedAngle")
                or _get_float(tool_p, "tool_taperedAngle", "taperedAngle")
                or _kw_float(op_p, "taperedangle")
                or _kw_float(tool_p, "taperedangle")
            )
            if 0 < t.taper_angle < math.pi * 1.1:
                t.taper_angle = math.degrees(t.taper_angle)

        # --- Turning / lathe tool properties ---
        # Detect turning tool from type string or API method or attribute.
        _tt = (t.tool_type or "").lower()
        if "turning" in _tt:
            t.is_turning_tool = True
        if not t.is_turning_tool:
            try:
                val = getattr(tool, "isTurningTool", None)
                if val is not None:
                    if callable(val):
                        t.is_turning_tool = bool(val())
                    else:
                        t.is_turning_tool = bool(val)
            except Exception:
                pass
        # Some Fusion builds expose tool.type as an integer enum. The
        # turning range is typically 30-39 (TOOL_TURNING_*).
        if not t.is_turning_tool:
            try:
                raw_type = getattr(tool, "type", None)
                if raw_type is not None:
                    type_int = int(raw_type)
                    if 30 <= type_int <= 39:
                        t.is_turning_tool = True
            except (TypeError, ValueError):
                pass
        # Populate tool_type from the integer type if it was blank.
        if not t.tool_type and t.is_turning_tool:
            t.tool_type = "turning general"

        if t.is_turning_tool:
            _extract_turning_data(t, tool, op_p, tool_p)

    except Exception:
        pass
    return t


# ---------------------------------------------------------------------------
# Insert descriptions — mirrors the CPS reference enum order.
# ---------------------------------------------------------------------------
_INSERT_DESCRIPTIONS = [
    "User defined",
    "ISO A 85\u00b0", "ISO B 82\u00b0", "ISO C 80\u00b0",
    "ISO D 55\u00b0", "ISO E 75\u00b0", "ISO H 120\u00b0",
    "ISO K 55\u00b0", "ISO L 90\u00b0", "ISO M 86\u00b0",
    "ISO O 135\u00b0", "ISO P 108\u00b0",
    "ISO R round", "ISO S square", "ISO T triangle",
    "ISO V 35\u00b0", "ISO W 80\u00b0",
    "Round", "Radius", "Square", "Chamfer", "40\u00b0",
    "ISO double", "ISO triple",
    "UTS double", "UTS triple",
    "ISO double V", "ISO triple V",
    "UTS double V", "UTS triple V",
]

_HOLDER_DESCRIPTIONS = [
    "No holder",
    "ISO A", "ISO B", "ISO C", "ISO D", "ISO E", "ISO F",
    "ISO G", "ISO H", "ISO J", "ISO K", "ISO L", "ISO M",
    "ISO N", "ISO P", "ISO Q", "ISO R", "ISO S", "ISO T",
    "ISO U", "ISO V", "ISO W", "ISO Y",
    "Offset", "Straight",
    "External", "Internal", "Face",
    "Straight", "Offset", "Face",
    "Boring bar ISO F", "Boring bar ISO G", "Boring bar ISO J",
    "Boring bar ISO K", "Boring bar ISO L", "Boring bar ISO P",
    "Boring bar ISO Q", "Boring bar ISO S", "Boring bar ISO U",
    "Boring bar ISO W", "Boring bar ISO Y", "Boring bar ISO X",
]


def _extract_turning_data(t: ToolInfo, tool, op_p: dict, tool_p: dict) -> None:
    """Populate turning-specific fields on *t* from API attributes and params."""
    # Insert type (enum index → description string).
    try:
        if hasattr(tool, "getInsertType") and callable(tool.getInsertType):
            idx = int(tool.getInsertType())
            if 0 <= idx < len(_INSERT_DESCRIPTIONS):
                t.insert_type = _INSERT_DESCRIPTIONS[idx]
    except Exception:
        pass

    # Holder type.
    try:
        if hasattr(tool, "getHolderType") and callable(tool.getHolderType):
            idx = int(tool.getHolderType())
            if 0 <= idx < len(_HOLDER_DESCRIPTIONS):
                t.holder_type = _HOLDER_DESCRIPTIONS[idx]
    except Exception:
        pass

    # Hand (L/R/N).
    try:
        h = getattr(tool, "hand", "") or ""
        if h in ("L", "R", "N"):
            t.hand = h
    except Exception:
        pass

    # Inscribed circle diameter (IC).
    t.inscribed_circle = (
        _safe_float_attr(tool, "inscribedCircleDiameter")
        or _get_float(op_p, "tool_inscribedCircleDiameter")
        or _get_float(tool_p, "tool_inscribedCircleDiameter", "inscribedCircleDiameter")
        or _kw_float(op_p, "inscribedcircle")
        or _kw_float(tool_p, "inscribedcircle")
    )

    # Edge length.
    t.edge_length = (
        _safe_float_attr(tool, "edgeLength")
        or _get_float(op_p, "tool_edgeLength")
        or _get_float(tool_p, "tool_edgeLength", "edgeLength")
        or _kw_float(op_p, "edgelength")
        or _kw_float(tool_p, "edgelength")
    )

    # Nose radius (turning-specific, separate from corner_radius).
    t.nose_radius = (
        _safe_float_attr(tool, "noseRadius")
        or _get_float(op_p, "tool_noseRadius")
        or _get_float(tool_p, "tool_noseRadius", "noseRadius")
        or _kw_float(op_p, "noseradius")
        or _kw_float(tool_p, "noseradius")
    )
    if t.nose_radius == 0 and t.corner_radius > 0:
        t.nose_radius = t.corner_radius  # fallback

    # Relief angle.
    t.relief_angle = (
        _safe_float_attr(tool, "reliefAngle")
        or _get_float(op_p, "tool_reliefAngle")
        or _get_float(tool_p, "tool_reliefAngle", "reliefAngle")
        or _kw_float(op_p, "reliefangle")
        or _kw_float(tool_p, "reliefangle")
    )

    # Groove (parting blade) width.
    t.groove_width = (
        _safe_float_attr(tool, "grooveWidth")
        or _get_float(op_p, "tool_grooveWidth")
        or _get_float(tool_p, "tool_grooveWidth", "grooveWidth")
        or _kw_float(op_p, "groovewidth")
        or _kw_float(tool_p, "groovewidth")
    )

    # Thread pitch.
    t.thread_pitch = (
        _safe_float_attr(tool, "pitch")
        or _get_float(op_p, "tool_pitch")
        or _get_float(tool_p, "tool_pitch", "pitch")
        or _kw_float(op_p, "threadpitch")
        or _kw_float(tool_p, "threadpitch")
    )

    # Compensation mode.
    try:
        if hasattr(tool, "getCompensationMode") and callable(tool.getCompensationMode):
            _COMP_MAP = {
                0: "Insert center",   # TOOL_COMPENSATION_INSERT_CENTER
                1: "Tip",             # TOOL_COMPENSATION_TIP
                2: "Tip center",      # TOOL_COMPENSATION_TIP_CENTER
                3: "Tip tangent",     # TOOL_COMPENSATION_TIP_TANGENT
            }
            mode = int(tool.getCompensationMode())
            t.compensation_mode = _COMP_MAP.get(mode, "")
    except Exception:
        pass

    # Compensation offset (turning equivalent of diameter_offset).
    t.compensation_offset = (
        _safe_int_attr(tool, "compensationOffset")
        or _get_int(op_p, "tool_compensationOffset")
        or _get_int(tool_p, "tool_compensationOffset", "compensationOffset")
    )

    # --- Constant Surface Speed (CSS) detection ---
    # tool.surfaceSpeed is in mm/min or in/min depending on document units.
    # tool.getSpindleMode() returns 0 for RPM, 1 for CSS.
    try:
        spindle_mode = None
        if hasattr(tool, "getSpindleMode") and callable(tool.getSpindleMode):
            spindle_mode = int(tool.getSpindleMode())
        elif hasattr(tool, "spindleMode"):
            spindle_mode = int(getattr(tool, "spindleMode", 0))
        if spindle_mode == 1:  # SPINDLE_CONSTANT_SURFACE_SPEED
            t.is_css = True
    except Exception:
        pass

    # Surface speed (mm/min or in/min).
    t.surface_speed = (
        _safe_float_attr(tool, "surfaceSpeed")
        or _get_float(op_p, "tool_surfaceSpeed")
        or _get_float(tool_p, "tool_surfaceSpeed", "surfaceSpeed")
        or _kw_float(op_p, "surfacespeed")
        or _kw_float(tool_p, "surfacespeed")
    )

    # Feed per revolution (mm/rev or in/rev).
    t.feed_per_rev = (
        _get_float(op_p, "tool_feedCuttingRel")
        or _get_float(tool_p, "tool_feedCuttingRel", "feedCuttingRel")
        or _kw_float(op_p, "feedcuttingrel")
        or _kw_float(tool_p, "feedcuttingrel")
    )

    # Maximum spindle speed (RPM limit under CSS mode).
    t.max_spindle_speed = (
        _get_float(op_p, "tool_maximumSpindleSpeed")
        or _get_float(tool_p, "tool_maximumSpindleSpeed", "maximumSpindleSpeed")
        or _kw_float(op_p, "maximumspindlespeed")
        or _kw_float(tool_p, "maximumspindlespeed")
        or _safe_float_attr(tool, "maximumSpindleSpeed")
    )


# ---------------------------------------------------------------------------
# Helpers — multi-source parameter readers
# ---------------------------------------------------------------------------
# These try: (1) op.parameters  (2) tool.parameters  (3) direct tool attrs
# This mirrors how post-processors access tool data in Fusion 360.

def _param_float(op, tool, *param_ids) -> float:
    """Read a float from op → tool → direct attr, first non-zero wins."""
    for pid in param_ids:
        v = _op_param_val(op, pid)
        if v != 0.0:
            return v
    if tool is not None:
        for pid in param_ids:
            v = _tool_param_val(tool, pid)
            if v != 0.0:
                return v
        # Try iterating tool.parameters by keyword match.
        for pid in param_ids:
            v = _tool_param_search(tool, pid)
            if v != 0.0:
                return v
        # Try direct attribute (strip "tool_" prefix).
        for pid in param_ids:
            attr = pid.replace("tool_", "", 1) if pid.startswith("tool_") else pid
            v = _safe_float_attr(tool, attr)
            if v != 0.0:
                return v
    return 0.0


def _param_int(op, tool, *param_ids) -> int:
    """Read an int from op → tool → direct attr, first non-zero wins."""
    for pid in param_ids:
        v = _op_param_int(op, pid)
        if v != 0:
            return v
    if tool is not None:
        for pid in param_ids:
            v = _tool_param_int(tool, pid)
            if v != 0:
                return v
        for pid in param_ids:
            attr = pid.replace("tool_", "", 1) if pid.startswith("tool_") else pid
            v = _safe_int_attr(tool, attr)
            if v != 0:
                return v
            # Also try camelCase variant (e.g. "numberOfFlutes").
            camel = _to_camel(attr)
            if camel != attr:
                v = _safe_int_attr(tool, camel)
                if v != 0:
                    return v
    return 0


def _param_str(op, tool, *param_ids) -> str:
    """Read a string from op → tool → direct attr, first non-empty wins."""
    for pid in param_ids:
        try:
            p = op.parameters.itemByName(pid)
            if p and p.expression:
                return str(p.expression)
        except Exception:
            pass
    if tool is not None:
        for pid in param_ids:
            v = _tool_param_str(tool, pid)
            if v:
                return v
        for pid in param_ids:
            attr = pid.replace("tool_", "", 1) if pid.startswith("tool_") else pid
            v = _safe_attr(tool, attr, "")
            if v:
                return v
    return ""


def _to_camel(snake: str) -> str:
    """Convert underscore_name to camelCase."""
    parts = snake.split("_")
    if len(parts) <= 1:
        return snake
    return parts[0] + "".join(p.capitalize() for p in parts[1:])


# ---------------------------------------------------------------------------
# Helpers — single-source parameter access
# ---------------------------------------------------------------------------

def _tool_param_val(tool, param_id: str, default: float = 0.0) -> float:
    """Read a float from tool.parameters."""
    try:
        params = tool.parameters
        p = params.itemByName(param_id)
        if p is not None:
            return float(p.value)
    except Exception:
        pass
    return default


def _tool_param_int(tool, param_id: str, default: int = 0) -> int:
    """Read an int from tool.parameters."""
    try:
        params = tool.parameters
        p = params.itemByName(param_id)
        if p is not None:
            return int(float(p.value))
    except Exception:
        pass
    return default


def _tool_param_str(tool, param_id: str) -> str:
    """Read a string from tool.parameters (expression)."""
    try:
        params = tool.parameters
        p = params.itemByName(param_id)
        if p is not None:
            v = p.expression
            return str(v) if v else ""
    except Exception:
        pass
    return ""


def _tool_param_search(tool, param_id: str) -> float:
    """Iterate tool.parameters looking for a keyword match (case-insensitive)."""
    keyword = param_id.split("_")[-1].lower()  # e.g. "diameter"
    try:
        params = tool.parameters
        for i in range(params.count):
            p = params.item(i)
            if keyword in p.name.lower():
                v = float(p.value)
                if v != 0.0:
                    return v
    except Exception:
        pass
    return 0.0


def _op_param_val(op, param_id: str, default: float = 0.0) -> float:
    """Read a float from operation.parameters."""
    try:
        p = op.parameters.itemByName(param_id)
        if p is not None:
            return float(p.value)
    except Exception:
        pass
    return default


def _op_param_int(op, param_id: str, default: int = 0) -> int:
    try:
        p = op.parameters.itemByName(param_id)
        if p is not None:
            return int(float(p.value))
    except Exception:
        pass
    return default


# ---------------------------------------------------------------------------
# Helpers — safe attribute access (fallback for direct properties)
# ---------------------------------------------------------------------------

def _safe_attr(obj, attr: str, default="") -> str:
    try:
        val = getattr(obj, attr, default)
        return str(val) if val else default
    except Exception:
        return default


def _safe_float_attr(obj, attr: str) -> float:
    try:
        val = getattr(obj, attr, None)
        if val is not None:
            return float(val)
    except Exception:
        pass
    return 0.0


def _safe_int_attr(obj, attr: str) -> int:
    try:
        val = getattr(obj, attr, None)
        if val is not None:
            return int(val)
    except Exception:
        pass
    return 0


# ---------------------------------------------------------------------------
# Discovery-based parameter readers (v2)
# ---------------------------------------------------------------------------
# Instead of guessing exact parameter names, iterate ALL available parameters
# and look up by exact name or keyword.  This handles Fusion API variations.

_debug_dumped = False
_debug_enabled = False


def _collect_all_params(obj) -> dict:
    """Iterate obj.parameters by index and return ``{name: value}`` dict.

    Fusion 360 CAM parameters return typed wrapper objects
    (FloatParameterValue, IntegerParameterValue, etc.) from ``p.value``.
    The actual Python float/int/str lives in ``p.value.value``.

    Values are returned in Fusion internal units (cm for lengths,
    radians for angles, cm/s for feeds, RPM as-is).
    """
    result: dict = {}
    if obj is None:
        return result
    try:
        params = obj.parameters
        if params is None:
            return result
        count = params.count
        for i in range(count):
            try:
                p = params.item(i)
                name = str(p.name)
                val = _unwrap_cam_param(p)
                if val is not None:
                    result[name] = val
                    result[name.lower()] = val
            except Exception:
                continue
    except Exception:
        pass
    return result


def _unwrap_cam_param(p):
    """Extract a usable Python value from a CAMParameter.

    Priority:
    1. ``p.value.value`` — unwraps typed ParameterValue wrapper.
       For lengths this gives **cm** (Fusion internal unit).
       For feed rates this gives **mm/min** (Fusion CAM convention).
    2. SWIG ``.cast()`` to typed ParameterValue subclass.
    3. Parse ``p.expression`` as a fallback.
    """
    # Try 1: unwrap the ParameterValue wrapper → raw Python value.
    try:
        pv = p.value
        if hasattr(pv, "value"):
            raw = pv.value
            if raw is not None:
                return raw
    except Exception:
        pass

    # Try 2: SWIG cast to typed subclass (handles cases where base
    # ParameterValue doesn't expose .value but the subclass does).
    try:
        pv = p.value
        if pv is not None:
            tn = type(pv).__name__
            casted = None
            if "Float" in tn:
                casted = adsk.cam.FloatParameterValue.cast(pv)
            elif "Integer" in tn:
                casted = adsk.cam.IntegerParameterValue.cast(pv)
            elif "Boolean" in tn:
                casted = adsk.cam.BooleanParameterValue.cast(pv)
            elif "String" in tn:
                casted = adsk.cam.StringParameterValue.cast(pv)
            elif "Choice" in tn:
                casted = adsk.cam.ChoiceParameterValue.cast(pv)
            if casted is not None and hasattr(casted, "value"):
                raw = casted.value
                if raw is not None:
                    return raw
    except Exception:
        pass

    # Try 2: parse the expression string.
    try:
        expr = str(p.expression).strip()
        if not expr:
            return None
        # String parameter expressions are single-quoted: 'some text'
        if expr.startswith("'") and expr.endswith("'") and len(expr) > 1:
            return expr[1:-1]
        # Try as a simple number (handles '6.', '3', '35000.', '0.0').
        # Strip known unit suffixes first.
        cleaned = expr
        for suffix in ("mmpm", "mm", "deg", "rad", "in", "bar", "s"):
            if cleaned.endswith(suffix):
                cleaned = cleaned[: -len(suffix)].strip()
                break
        try:
            if "." in cleaned:
                return float(cleaned)
            return int(cleaned)
        except ValueError:
            pass
        # Non-numeric expression (formula or reference) — skip.
    except Exception:
        pass
    return None


def _get_float(params: dict, *names) -> float:
    """Look up value by one or more exact parameter names (case-insensitive)."""
    for n in names:
        for key in (n, n.lower()):
            val = params.get(key)
            if val is not None:
                try:
                    v = float(val)
                    if v != 0.0:
                        return v
                except (ValueError, TypeError):
                    pass
    return 0.0


def _get_int(params: dict, *names) -> int:
    """Look up value by one or more exact parameter names (case-insensitive)."""
    for n in names:
        for key in (n, n.lower()):
            val = params.get(key)
            if val is not None:
                try:
                    v = int(float(val))
                    if v != 0:
                        return v
                except (ValueError, TypeError):
                    pass
    return 0


def _get_str(params: dict, *names) -> str:
    """Look up value by one or more exact parameter names (case-insensitive)."""
    _skip = {"0", "0.0", "none", "false", "true", ""}
    for n in names:
        for key in (n, n.lower()):
            val = params.get(key)
            if val is not None:
                s = str(val).strip()
                if s.lower() not in _skip:
                    return s
    return ""


def _kw_float(params: dict, keyword: str, exclude: str = "") -> float:
    """Search all parameter names for *keyword* substring, return float."""
    kw = keyword.lower()
    excl = exclude.lower() if exclude else ""
    for name, val in params.items():
        nl = name.lower()
        if kw in nl:
            if excl and excl in nl:
                continue
            try:
                v = float(val)
                if v != 0.0:
                    return v
            except (ValueError, TypeError):
                pass
    return 0.0


def _kw_int(params: dict, keyword: str, exclude: str = "") -> int:
    """Search all parameter names for *keyword* substring, return int."""
    kw = keyword.lower()
    excl = exclude.lower() if exclude else ""
    for name, val in params.items():
        nl = name.lower()
        if kw in nl:
            if excl and excl in nl:
                continue
            try:
                v = int(float(val))
                if v != 0:
                    return v
            except (ValueError, TypeError):
                pass
    return 0


def _dump_debug(op, tool) -> None:
    """Write a comprehensive diagnostic dump of tool/op parameters to a file.

    Written to ``%TEMP%/SetupSheets_debug.txt``.  Version 3 adds machining-
    time diagnostics, full operation attribute listing, and ALL operation
    parameters (not just tool_/holder_ prefixed).
    """
    path = os.path.join(tempfile.gettempdir(), "SetupSheets_debug.txt")
    lines: list[str] = []
    lines.append("=" * 60)
    lines.append("SETUPSHEETS DIAGNOSTIC DUMP (v3)")
    lines.append("=" * 60)

    # --- Operation ---------------------------------------------------------
    lines.append("\n--- OPERATION ---")
    lines.append(f"  type   : {type(op)}")
    lines.append(f"  name   : {getattr(op, 'name', '?')}")
    lines.append(f"  strategy: {getattr(op, 'strategy', '?')}")
    lines.append(f"  hasToolpath: {getattr(op, 'hasToolpath', '?')}")

    # --- Operation direct attributes (non-callable) -----------------------
    lines.append("\n--- OPERATION DIRECT ATTRS ---")
    try:
        for attr_name in sorted(dir(op)):
            if attr_name.startswith("_"):
                continue
            try:
                val = getattr(op, attr_name)
                if callable(val):
                    continue
                lines.append(f"  op.{attr_name} = {val!r}")
            except Exception as e:
                lines.append(f"  op.{attr_name} -> ERROR: {e}")
    except Exception as e:
        lines.append(f"  dir(op) ERROR: {e}")

    # --- Machining time diagnostics ---------------------------------------
    lines.append("\n--- MACHINING TIME DIAGNOSTICS ---")
    # Try toolpathStatistics first (most reliable in many builds).
    try:
        has_tp = getattr(op, "hasToolpath", "NO_ATTR")
        lines.append(f"  op.hasToolpath = {has_tp!r}")
        stats = getattr(op, "toolpathStatistics", "NO_ATTR")
        lines.append(f"  op.toolpathStatistics = {stats!r}  (type={type(stats).__name__})")
        if stats not in (None, "NO_ATTR"):
            for sattr in dir(stats):
                if sattr.startswith("_"):
                    continue
                try:
                    sv = getattr(stats, sattr, "no_attr")
                    lines.append(f"    stats.{sattr} = {sv!r}  (type={type(sv).__name__})")
                except Exception as se:
                    lines.append(f"    stats.{sattr} -> ERROR: {se}")
    except Exception as e:
        lines.append(f"  toolpathStatistics ERROR: {e}")

    # Explore generatedDataCollection — may hold toolpath statistics.
    try:
        gdc = getattr(op, "generatedDataCollection", "NO_ATTR")
        lines.append(f"  op.generatedDataCollection = {gdc!r}  (type={type(gdc).__name__})")
        if gdc not in (None, "NO_ATTR"):
            cnt = getattr(gdc, "count", "?")
            lines.append(f"    gdc.count = {cnt}")
            # Enumerate public attrs on the collection itself.
            for ga in sorted(set(dir(gdc))):
                if ga.startswith("_"):
                    continue
                try:
                    gv = getattr(gdc, ga, "no_attr")
                    if callable(gv):
                        lines.append(f"    gdc.{ga}() = <callable>")
                    else:
                        lines.append(f"    gdc.{ga} = {gv!r}  (type={type(gv).__name__})")
                except Exception as ge:
                    lines.append(f"    gdc.{ga} -> ERROR: {ge}")
            # Iterate items in the collection.
            try:
                for gi in range(min(int(cnt), 5)):
                    try:
                        gd = gdc.item(gi)
                        lines.append(f"    gdc[{gi}] = {gd!r}  (type={type(gd).__name__})")
                        for gda in sorted(set(dir(gd))):
                            if gda.startswith("_"):
                                continue
                            try:
                                gdv = getattr(gd, gda, "no_attr")
                                if callable(gdv):
                                    continue
                                lines.append(
                                    f"      gd.{gda} = {gdv!r}  "
                                    f"(type={type(gdv).__name__})"
                                )
                            except Exception as gde:
                                lines.append(f"      gd.{gda} -> ERROR: {gde}")
                    except Exception as gie:
                        lines.append(f"    gdc[{gi}] ERROR: {gie}")
            except Exception:
                pass
    except Exception as e:
        lines.append(f"  generatedDataCollection ERROR: {e}")

    # Try OperationBase cast
    try:
        ob = adsk.cam.OperationBase.cast(op)
        lines.append(f"  OperationBase.cast(op): {ob!r}")
        if ob is not None:
            for attr in ("machiningTime", "operationTime", "cycleTime",
                         "cutTime", "totalTime", "hasToolpath"):
                try:
                    v = getattr(ob, attr, "NO_ATTR")
                    lines.append(f"    ob.{attr} = {v!r}  (type={type(v).__name__})")
                except Exception as e:
                    lines.append(f"    ob.{attr} -> ERROR: {e}")
    except Exception as e:
        lines.append(f"  OperationBase cast ERROR: {e}")
    # Try Operation cast
    try:
        oc = adsk.cam.Operation.cast(op)
        lines.append(f"  Operation.cast(op): {oc!r}")
        if oc is not None:
            for attr in ("machiningTime", "hasToolpath"):
                try:
                    v = getattr(oc, attr, "NO_ATTR")
                    lines.append(f"    oc.{attr} = {v!r}  (type={type(v).__name__})")
                except Exception as e:
                    lines.append(f"    oc.{attr} -> ERROR: {e}")
    except Exception as e:
        lines.append(f"  Operation cast ERROR: {e}")
    # Try direct access on op
    for attr in ("machiningTime", "operationTime", "cycleTime"):
        try:
            v = getattr(op, attr, "NO_ATTR")
            lines.append(f"  op.{attr} = {v!r}  (type={type(v).__name__})")
        except Exception as e:
            lines.append(f"  op.{attr} -> ERROR: {e}")
    # Try calling methods that exist in the post-processor context.
    for method in ("getCycleTime", "getCuttingDistance", "getRapidDistance",
                   "getMaximumFeedrate", "getMaximumSpindleSpeed"):
        try:
            fn = getattr(op, method, None)
            if fn is not None and callable(fn):
                v = fn()
                lines.append(f"  op.{method}() = {v!r}")
        except Exception as e:
            lines.append(f"  op.{method}() -> ERROR: {e}")

    # Search ALL op params for time/distance/cycle keywords.
    lines.append("\n--- TIME/DISTANCE PARAM SEARCH ---")
    try:
        all_p = _collect_all_params(op)
        for pname, pval in sorted(all_p.items()):
            pl = pname.lower()
            if any(kw in pl for kw in ("time", "cycle", "distance",
                                       "rapid", "duration", "travel")):
                lines.append(f"  {pname} = {pval!r}")
    except Exception as e:
        lines.append(f"  search ERROR: {e}")

    # Show first 80 op params with unwrapped values.
    lines.append("\n--- ALL OPERATION PARAMETERS ---")
    try:
        params = op.parameters
        lines.append(f"  op.parameters.count: {params.count}")
        for i in range(min(params.count, 80)):
            try:
                p = params.item(i)
                try:
                    expr = repr(p.expression)
                except Exception:
                    expr = "!EXPR_ERR"
                unwrapped = "?"
                try:
                    pv = p.value
                    if hasattr(pv, "value"):
                        unwrapped = repr(pv.value)
                    else:
                        unwrapped = f"no .value attr ({type(pv).__name__})"
                except Exception as e2:
                    unwrapped = f"ERR: {e2}"
                lines.append(
                    f"    [{i:3d}] {p.name!r:42s}  "
                    f"unwrapped={unwrapped:30s}  expr={expr}"
                )
            except Exception as e:
                lines.append(f"    [{i:3d}] ERROR: {e}")
    except Exception as e:
        lines.append(f"  op.parameters ERROR: {e}")

    # --- Collected params (ALL, unfiltered) --------------------------------
    lines.append("\n--- COLLECTED OP PARAMS (ALL) ---")
    try:
        op_p = _collect_all_params(op)
        for name, val in sorted(op_p.items()):
            # Skip lowercase duplicates to reduce noise.
            if name != name.lower():
                lines.append(f"    {name:42s} = {val!r}  ({type(val).__name__})")
    except Exception as e:
        lines.append(f"  ERROR: {e}")

    lines.append("\n--- COLLECTED TOOL PARAMS ---")
    try:
        tool_p = _collect_all_params(tool)
        for name, val in sorted(tool_p.items()):
            if name.startswith(("tool_", "holder_")):
                lines.append(f"    {name:42s} = {val!r}  ({type(val).__name__})")
    except Exception as e:
        lines.append(f"  ERROR: {e}")

    # --- Tool direct attributes -------------------------------------------
    lines.append("\n--- TOOL DIRECT ATTRS ---")
    if tool is None:
        lines.append("  tool is None!")
    else:
        lines.append(f"  type: {type(tool)}")
        for attr_name in sorted(dir(tool)):
            if attr_name.startswith("_"):
                continue
            try:
                val = getattr(tool, attr_name)
                if callable(val):
                    continue
                lines.append(f"  tool.{attr_name} = {val!r}")
            except Exception as e:
                lines.append(f"  tool.{attr_name} -> ERROR: {e}")

    lines.append("\n" + "=" * 60)
    lines.append(f"Debug file: {path}")

    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except Exception:
        pass


def _machining_time_via_cam(op, cam) -> float:
    """Return machining time in seconds using cam.getMachiningTime().

    Parameters:
    - feedScale: 1.0 = 100% programmed feed rate
    - rapidVelocity: 166.67 cm/s ≈ 100 m/min (typical rapid speed)
    - toolChangeTime: 0 seconds (tool changes tracked separately)

    The API requires the operation to have a valid toolpath.
    The result includes cutting time at the programmed feed plus rapids
    at the specified velocity. Returns a MachiningTime object whose
    .machiningTime gives seconds.
    """
    if cam is None:
        return 0.0
    try:
        has_tp = getattr(op, "hasToolpath", False)
        if not has_tp:
            return 0.0
        # cam.getMachiningTime(operation, feedScale, rapidVelocity_cm_s, toolChangeTime_s)
        mt = cam.getMachiningTime(op, 1.0, 166.67, 0)
        if mt is not None:
            # MachiningTime object — try .machiningTime (seconds)
            val = getattr(mt, "machiningTime", None)
            if val is not None and float(val) > 0:
                return float(val)
            # Fallback: try .totalTime or direct float
            for attr in ("totalTime", "cuttingTime"):
                v = getattr(mt, attr, None)
                if v is not None and float(v) > 0:
                    return float(v)
            # Maybe it's directly a number
            try:
                fv = float(mt)
                if fv > 0:
                    return fv
            except (ValueError, TypeError):
                pass
    except Exception:
        pass
    return 0.0


def _machining_time(op) -> float:
    """Return machining time in seconds for *op*.

    Fusion 360 CAM API versions vary wildly.  We try every known source
    in priority order:

    1. ``op.generatedDataCollection`` → ``GeneratedData.machiningTime``.
    2. ``op.toolpathStatistics``.
    3. Direct attributes on ``OperationBase`` / ``Operation``.
    4. Discovery search through operation parameters.
    """
    # Try 1: generatedDataCollection — works in many current Fusion builds.
    try:
        gdc = getattr(op, "generatedDataCollection", None)
        if gdc is not None:
            cnt = getattr(gdc, "count", 0)
            for i in range(int(cnt)):
                try:
                    gd = gdc.item(i)
                    for attr in ("machiningTime", "totalTime",
                                 "cuttingTime", "cycleTime"):
                        v = getattr(gd, attr, None)
                        if v is not None:
                            fv = float(v)
                            if fv > 0:
                                return fv
                except Exception:
                    continue
    except Exception:
        pass

    # Try 2: toolpathStatistics.
    try:
        if hasattr(op, "hasToolpath") and op.hasToolpath:
            stats = getattr(op, "toolpathStatistics", None)
            if stats is not None:
                for attr in ("machiningTime", "totalTime", "cuttingTime"):
                    v = getattr(stats, attr, None)
                    if v is not None:
                        fv = float(v)
                        if fv > 0:
                            return fv
    except Exception:
        pass

    # Try 3: SWIG-cast to OperationBase.
    try:
        ob = adsk.cam.OperationBase.cast(op)
        if ob is not None:
            for attr in ("machiningTime", "cycleTime"):
                v = getattr(ob, attr, None)
                if v is not None:
                    try:
                        fv = float(v)
                        if fv > 0:
                            return fv
                    except (ValueError, TypeError):
                        pass
    except Exception:
        pass

    # Try 4: direct attribute access on the raw object.
    for attr_name in ("machiningTime", "operationTime", "cycleTime",
                      "cutTime", "totalTime"):
        try:
            v = getattr(op, attr_name, None)
            if v is not None:
                fv = float(v)
                if fv > 0:
                    return fv
        except Exception:
            continue

    # Try 5: from operation parameters.
    try:
        op_p = _collect_all_params(op)
        for kw in ("machiningtime", "operation_machiningtime",
                   "cycletime", "time", "duration"):
            v = _kw_float(op_p, kw, exclude="tolerance")
            if v > 0:
                return v
    except Exception:
        pass

    return 0.0


# ---------------------------------------------------------------------------
# Helpers — machine name
# ---------------------------------------------------------------------------

def _get_machine_name(setup) -> str:
    """Extract the human-readable machine name.

    Tries multiple API paths because Fusion stores machine info differently
    depending on version, Setup type, and machine library configuration.
    """
    _SKIP = {"", "true", "false", "0", "1", "none"}

    # Try 1: machineConfiguration object on the setup.
    for obj_attr in ("machineConfiguration", "machine"):
        try:
            mc = getattr(setup, obj_attr, None)
            if mc is None:
                continue
            for prop in ("model", "description", "machineName", "name", "vendor"):
                v = getattr(mc, prop, "")
                if v and str(v).strip().lower() not in _SKIP:
                    return str(v).strip()
        except Exception:
            pass

    # Try 2: Enumerate ALL setup parameters looking for machine info.
    try:
        params = setup.parameters
        for i in range(params.count):
            p = params.item(i)
            pname = p.name.lower()
            if "machine" in pname and "enable" not in pname and "job_machine" != p.name:
                expr = str(p.expression).strip()
                if expr.lower() not in _SKIP:
                    return expr
    except Exception:
        pass

    # Try 3: Known parameter IDs.
    for pid in ("job_machineName", "job_machineDescription",
                "job_machine_model", "job_description"):
        try:
            p = setup.parameters.itemByName(pid)
            if p:
                v = str(p.expression).strip()
                if v.lower() not in _SKIP:
                    return v
        except Exception:
            pass

    # Try 4: operationType as a last-resort label.
    try:
        ot = setup.operationType
        _OP_MAP = {
            0: "Milling",
            1: "Turning",
            2: "Mill/Turn",
            3: "Additive",
            4: "Cutting",
            5: "Probing",
        }
        return _OP_MAP.get(int(ot), f"Setup Type {ot}")
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------
# Helpers — stock / geometry
# ---------------------------------------------------------------------------

_STOCK_SHAPE_MAP = {
    0: "Box",
    1: "Cylinder",
    2: "From Solid",
    3: "From Selection",
}


def _stock_shape_name(setup) -> str:
    try:
        # stockMode: 0=Fixed Size Box, 1=Relative Size Box, 2=Cylinder, etc.
        mode_param = setup.parameters.itemByName("job_stockMode")
        if mode_param:
            mode_val = mode_param.expression.lower().strip()
            for keyword, label in [
                ("preceding", "From Preceding Setup"),
                ("previous", "From Preceding Setup"),
                ("fixed", "Fixed-Size Box"),
                ("relative", "Relative-Size Box"),
                ("cylinder", "Cylinder"),
                ("solid", "From Solid"),
                ("body", "From Body"),
                ("selection", "From Selection"),
            ]:
                if keyword in mode_val:
                    return label
            # Also try numeric mode interpretation.
            try:
                mode_int = int(float(mode_param.value))
                _MODE_MAP = {
                    0: "Fixed-Size Box",
                    1: "Relative-Size Box",
                    2: "Cylinder",
                    3: "From Solid",
                    4: "From Selection",
                    5: "From Preceding Setup",
                }
                if mode_int in _MODE_MAP:
                    return _MODE_MAP[mode_int]
            except (ValueError, TypeError):
                pass
    except Exception:
        pass

    # Fallback: check job_stockType or other known params.
    try:
        params = setup.parameters
        for i in range(params.count):
            p = params.item(i)
            pname = p.name.lower()
            if "stock" in pname and ("mode" in pname or "type" in pname):
                expr = str(p.expression).lower()
                for keyword, label in [
                    ("preceding", "From Preceding Setup"),
                    ("previous", "From Preceding Setup"),
                    ("fixed", "Fixed-Size Box"),
                    ("relative", "Relative-Size Box"),
                    ("cylinder", "Cylinder"),
                    ("solid", "From Solid"),
                    ("body", "From Body"),
                    ("selection", "From Selection"),
                ]:
                    if keyword in expr:
                        return label
    except Exception:
        pass

    return "Box"


def _stock_extents(setup) -> tuple[float, float, float]:
    """Return stock extents as (x, y, z) in cm."""
    # Primary: stockBoundingBox.
    try:
        bb = setup.stockBoundingBox
        if bb:
            dx = abs(bb.maxPoint.x - bb.minPoint.x)
            dy = abs(bb.maxPoint.y - bb.minPoint.y)
            dz = abs(bb.maxPoint.z - bb.minPoint.z)
            if dx > 0 or dy > 0 or dz > 0:
                return (dx, dy, dz)
    except Exception:
        pass

    # Fallback 2: stockSolid bounding box.
    try:
        solid = setup.stockSolid
        if solid:
            bb = solid.boundingBox
            if bb:
                dx = abs(bb.maxPoint.x - bb.minPoint.x)
                dy = abs(bb.maxPoint.y - bb.minPoint.y)
                dz = abs(bb.maxPoint.z - bb.minPoint.z)
                if dx > 0 or dy > 0 or dz > 0:
                    return (dx, dy, dz)
    except Exception:
        pass

    # Fallback 3: model bounding box (for "From Solid" stock ≈ model).
    try:
        bb = _model_bounding_box(setup)
        if bb:
            dx = abs(bb.maxPoint.x - bb.minPoint.x)
            dy = abs(bb.maxPoint.y - bb.minPoint.y)
            dz = abs(bb.maxPoint.z - bb.minPoint.z)
            if dx > 0 or dy > 0 or dz > 0:
                return (dx, dy, dz)
    except Exception:
        pass

    # Fallback 4: fixed-size parameters.
    w = _op_param_val_setup(setup, "job_stockFixedWidth")
    h = _op_param_val_setup(setup, "job_stockFixedHeight")
    d = _op_param_val_setup(setup, "job_stockFixedDepth")
    return (w, h, d)


def _op_param_val_setup(setup, param_id: str, default: float = 0.0) -> float:
    """Read a numeric parameter from a setup's parameter collection."""
    try:
        p = setup.parameters.itemByName(param_id)
        if p is not None:
            return float(p.value)
    except Exception:
        pass
    return default


def _model_bounding_box(setup):
    """Return the aggregate bounding box of setup models."""
    try:
        models = setup.models
        if models.count == 0:
            return None
        combined = None
        for i in range(models.count):
            body = models.item(i)
            bb = getattr(body, "boundingBox", None)
            if bb is None:
                continue
            if combined is None:
                combined = bb.copy()
            else:
                combined.combine(bb)
        return combined
    except Exception:
        return None


def _wcs_label(setup) -> str:
    """Build a human-readable WCS label like ``G54``."""
    try:
        wcs_param = setup.parameters.itemByName("wcs_offset_number")
        if wcs_param:
            num = int(float(wcs_param.value))
            if 1 <= num <= 6:
                return f"G{53 + num}"
            return f"G54.1 P{num - 6}" if num > 6 else f"WCS {num}"
    except Exception:
        pass
    return "G54"
