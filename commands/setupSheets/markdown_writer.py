"""Generate an Obsidian-compatible markdown note for the setup sheet.

Note behaviour:
- The note is named after the document title.
- Front-matter includes ``tags: [setupsheet]``.
- If the note already exists:
  - Setups with the **same name** have their image and tool list *replaced*.
  - Setups with a **new name** are *appended*.
- Each setup gets its own section with image, details table, and tool list.
- Tool lists can be combined per machine across setups (configurable).
- Tools are rendered as compact HTML card blocks with optional SVG graphics.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

from . import formatters as _fmt
from .tool_renderer import zone_legend_html
detect_units = _fmt.detect_units
resolve_units = _fmt.resolve_units
format_dim = _fmt.format_dim
format_feedrate = _fmt.format_feedrate
format_rpm = _fmt.format_rpm
seconds_to_hms = _fmt.seconds_to_hms

if TYPE_CHECKING:
    from .sheet_data import SheetData, SetupInfo, ToolInfo


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def write_obsidian_note(
    sheet: "SheetData",
    image_paths: dict[str, str],
    settings: dict,
    tool_svg_paths: dict[str, str] | None = None,
) -> str:
    """Write (or update) an Obsidian markdown note. Returns the file path."""
    vault = settings["obsidian_vault_path"]
    note_folder = settings.get("obsidian_note_folder", "Setup Sheets")
    combine = settings.get("combine_tool_lists", True)
    svg_map = tool_svg_paths or {}

    note_dir = os.path.join(vault, note_folder)
    os.makedirs(note_dir, exist_ok=True)

    safe_title = _safe_filename(sheet.document_name)
    note_path = os.path.join(note_dir, f"{safe_title}.md")

    doc_units = detect_units(None)
    tool_units = resolve_units(settings.get("tool_units", "document"), doc_units)

    # Extract existing per-setup notes from the file (if it exists).
    existing_notes: dict[str, str] = {}
    if os.path.isfile(note_path):
        existing_text = _read_file(note_path)
        existing_notes = _extract_setup_notes(existing_text)

    # Build new content for each setup (preserving existing notes).
    new_sections: dict[str, str] = {}
    for si in sheet.setups:
        img_link = _obsidian_image_link(si.name, image_paths, vault)
        notes = existing_notes.get(si.name, "")
        section = _render_setup_section(si, img_link, tool_units, combine, svg_map,
                                        existing_notes=notes)
        new_sections[si.name] = section

    # Combined tool list section (appended after all setups).
    combined_tools_md = ""
    if combine:
        combined_tools_md = _render_combined_tool_lists(sheet, tool_units, svg_map)

    if os.path.isfile(note_path):
        existing = _read_file(note_path)
        merged = _merge_note(existing, sheet, new_sections, combined_tools_md, combine)
    else:
        merged = _build_full_note(sheet, new_sections, combined_tools_md, combine)

    with open(note_path, "w", encoding="utf-8") as fh:
        fh.write(merged)

    return note_path


# ---------------------------------------------------------------------------
# Note construction
# ---------------------------------------------------------------------------

def _build_full_note(
    sheet: "SheetData",
    sections: dict[str, str],
    combined_tools_md: str,
    combine: bool,
) -> str:
    """Build a brand-new note from scratch."""
    lines: list[str] = []
    lines.append(_front_matter(sheet))
    lines.append("")
    lines.append(f"# {sheet.document_name}")
    lines.append("")
    lines.append(_header_block(sheet))
    lines.append("")

    if sheet.machine_warning:
        lines.append(f"> [!warning] {sheet.machine_warning}")
        lines.append("")

    for si in sheet.setups:
        lines.append(sections[si.name])
        lines.append("")

    if combine and combined_tools_md:
        lines.append(combined_tools_md)

    return "\n".join(lines)


def _front_matter(sheet: "SheetData") -> str:
    return (
        "---\n"
        "tags:\n"
        "  - setupsheet\n"
        f"date: {sheet.timestamp.split(' ')[0]}\n"
        f"document: \"{sheet.document_name}\"\n"
        f"project: \"{sheet.project_name}\"\n"
        "---"
    )


def _header_block(sheet: "SheetData") -> str:
    """Render the document-level info block."""
    rows = [
        ("Document", sheet.document_name),
        ("Project", sheet.project_name),
        ("Generated", sheet.timestamp),
    ]
    # Machine — use first setup's machine (warn separately if mixed).
    if sheet.setups:
        m = sheet.setups[0].machine_name or "—"
        rows.append(("Machine", m))
        pp = sheet.setups[0].post_processor or "—"
        rows.append(("Post Processor", pp))

    lines = ["| Field | Value |", "|---|---|"]
    for label, val in rows:
        lines.append(f"| **{label}** | {val} |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Per-setup section
# ---------------------------------------------------------------------------

def _render_setup_section(
    si: "SetupInfo",
    img_link: str,
    units: str,
    combine: bool,
    svg_map: dict[str, str] | None = None,
    existing_notes: str = "",
) -> str:
    """Render markdown for a single setup."""
    parts: list[str] = []
    parts.append(f"## {si.name}")
    parts.append("")

    # Per-setup notes block — preserved across regeneration.
    parts.append(f"%%NOTES_START:{si.name}%%")
    if existing_notes:
        parts.append(existing_notes)
    else:
        parts.append("")
    parts.append(f"%%NOTES_END:{si.name}%%")
    parts.append("")

    # Image.
    if img_link:
        parts.append(img_link)
        parts.append("")

    # Details table.
    detail_rows = [
        ("Stock Shape", si.stock_shape),
        ("Stock Size", si.stock_size),
        ("Part Bounding Box", si.part_bbox_size or "—"),
        ("WCS", f"{si.wcs_id}  {si.wcs_mode}".strip()),
        ("Machine", si.machine_name or "—"),
    ]
    if si.nc_program_name:
        detail_rows.append(("NC Program", si.nc_program_name))
    detail_rows.extend([
        ("Cycle Time", seconds_to_hms(si.cycle_time_seconds)),
        ("Tool Changes", str(si.tool_change_count)),
    ])
    parts.append("| Detail | Value |")
    parts.append("|---|---|")
    for label, val in detail_rows:
        parts.append(f"| **{label}** | {val} |")
    parts.append("")

    # Per-setup tool list (only if NOT combining).
    if not combine and si.tools:
        parts.append(_render_tool_cards(si.tools, si.machine_name, units, svg_map))
        parts.append("")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Tool cards — pure-markdown compact blocks (Obsidian-safe)
# ---------------------------------------------------------------------------


def _render_tool_cards(
    tools: list["ToolInfo"],
    machine: str,
    units: str,
    svg_map: dict[str, str] | None = None,
) -> str:
    """Render each tool as a compact markdown block.

    Uses native markdown (callout heading + 4-column table) so it renders
    correctly in Obsidian live-preview and reading mode.
    """
    svg_map = svg_map or {}
    header_label = f"### Tool List — {machine}" if machine else "### Tool List"
    parts: list[str] = [header_label, ""]

    for t in tools:
        parts.append(_single_tool_block(t, units, svg_map))
        parts.append("")

    return "\n".join(parts)


def _single_tool_block(
    t: "ToolInfo",
    units: str,
    svg_map: dict[str, str],
) -> str:
    """Build one tool block using a callout + compact table with SVG on right.

    The SVG is embedded as inline ``<svg>`` markup within a ``<div>`` that
    is floated right.  This works reliably in Obsidian callouts because
    Obsidian renders inline HTML (including ``<svg>``) directly.  Wikilink
    embeds and ``<img src>`` both fail inside callout blockquotes.
    """
    lines: list[str] = []

    offsets = _offsets_str(t)

    # Callout type: warning for conflicts, abstract for normal.
    if t.is_conflict:
        lines.append(
            f"> [!warning]+ \u26A0\uFE0F **T{t.tool_number}** — {t.description}"
        )
        lines.append(">")
        lines.append(
            f'> <div style="background:#5c2b00;color:#ffcc80;'
            f'padding:4px 8px;border-radius:4px;margin-bottom:6px;">'
            f'\u26A0\uFE0F <b>TOOL NUMBER CONFLICT</b> — '
            f'{t.conflict_reason}</div>'
        )
    else:
        lines.append(f"> [!abstract]+ **T{t.tool_number}** — {t.description}")
    lines.append(">")
    lines.append(f"> - [ ] Tool checked and loaded")
    lines.append(">")

    # Tool graphic, read from its file and embedded inline.  A milling
    # tool's side profile floats right of the table with a colour key; a
    # turning tool's three-image package (insert / holder + insert /
    # holder + insert + block) is too wide for that and goes underneath.
    is_turning = getattr(t, "is_turning_tool", False)
    uid = t.uid or f"T{t.tool_number}"
    svg_path = svg_map.get(uid)
    svg_inline = _read_svg_inline(svg_path) if svg_path else ""
    if svg_inline and not is_turning:
        lines.append(
            f'> <div style="float:right;margin:0 0 4px 12px;text-align:center;">'
            f'{svg_inline}{zone_legend_html()}</div>'
        )
        lines.append(">")

    # Build rows — pair up the properties two-at-a-time.
    offsets = _offsets_str(t)

    if getattr(t, "is_turning_tool", False):
        props = _turning_props(t, units, offsets)
    else:
        props = _milling_props(t, units, offsets)

    # Common trailing properties.
    props.extend([
        ("**Holder**", t.holder_description or "—"),
        ("**Vendor**", t.vendor or "—"),
        ("**Part #**", t.part_number or "—"),
    ])

    # Speed/feed — turning CSS mode shows surface speed & feed/rev;
    # milling/RPM mode shows max RPM & max feedrate.
    if getattr(t, "is_css", False) and getattr(t, "surface_speed", 0) > 0:
        # Convert surface speed from mm/min to m/min (or in/min to ft/min).
        ss = t.surface_speed
        if units == "mm":
            ss_display = f"{ss / 1000:.0f} m/min"
        else:
            ss_display = f"{ss / 12:.1f} ft/min"
        props.append(("**Sfc Spd**", ss_display))
        fpr = getattr(t, "feed_per_rev", 0)
        if fpr > 0:
            fpr_unit = "mm/rev" if units == "mm" else "in/rev"
            props.append(("**Feed/Rev**", f"{fpr:.3f} {fpr_unit}"))
        mss = getattr(t, "max_spindle_speed", 0)
        if mss > 0:
            props.append(("**Max RPM**", format_rpm(mss)))
    elif getattr(t, "is_turning_tool", False):
        # Turning but not CSS — show RPM + feed/rev if available.
        props.append(("**Max RPM**", format_rpm(t.max_rpm)))
        fpr = getattr(t, "feed_per_rev", 0)
        if fpr > 0:
            fpr_unit = "mm/rev" if units == "mm" else "in/rev"
            props.append(("**Feed/Rev**", f"{fpr:.3f} {fpr_unit}"))
        else:
            props.append(("**Max Feed**", format_feedrate(t.max_feedrate, units)))
    else:
        props.append(("**Max RPM**", format_rpm(t.max_rpm)))
        props.append(("**Max Feed**", format_feedrate(t.max_feedrate, units)))

    props.append(("**Time**", seconds_to_hms(t.cycle_time_seconds)))

    # 4-column table: label | val | label | val
    lines.append("> | | | | |")
    lines.append("> |:--|:--|:--|:--|")
    for i in range(0, len(props), 2):
        left = props[i]
        right = props[i + 1] if i + 1 < len(props) else ("", "")
        lines.append(f"> | {left[0]} | {left[1]} | {right[0]} | {right[1]} |")

    if svg_inline and is_turning:
        lines.append(">")
        lines.append(f'> <div style="margin-top:6px;">{svg_inline}</div>')
    elif svg_inline:
        # Clear the float after the table.
        lines.append(">")
        lines.append("> <div style=\"clear:both\"></div>")

    return "\n".join(lines)


def _milling_props(t: "ToolInfo", units: str, offsets: str) -> list:
    """Property rows for milling / drilling tools."""
    props = [
        ("**Dia**", format_dim(t.diameter, units)),
        ("**CR**", format_dim(t.corner_radius, units) if t.corner_radius else "—"),
        ("**Flutes**", str(t.number_of_flutes)),
        ("**Flute L**", format_dim(t.flute_length, units)),
        ("**Below H**", format_dim(t.length_below_holder, units)),
        ("**Assy L**", format_dim(t.overall_length, units)),
    ]

    # Angle — shown for drills, chamfer mills, dovetail cutters, countersinks,
    # tapered mills, engraving cutters.
    tt_lower = (t.tool_type or "").lower()
    _ANGLE_TYPES = ("drill", "chamfer", "dovetail", "countersink",
                    "counter sink", "taper", "engrav", "center drill",
                    "spot drill")
    if any(kw in tt_lower for kw in _ANGLE_TYPES):
        angle_val = t.tip_angle or t.taper_angle
        if angle_val > 0:
            props.append(("**Angle**", f"{angle_val:.1f}°".rstrip("0").rstrip(".")))

    if offsets != "—":
        props.append(("**Offsets**", offsets))
    return props


def _turning_props(t: "ToolInfo", units: str, offsets: str) -> list:
    """Property rows for turning / lathe tools."""
    insert = getattr(t, "insert_type", None) or "—"
    if getattr(t, "is_solid_tool", False):
        insert = "Solid tool (no insert)"
    props = [
        ("**Insert**", insert),
        ("**Hand**", getattr(t, "hand", None) or "—"),
    ]

    # Inscribed circle diameter.
    ic = getattr(t, "inscribed_circle", None)
    props.append(("**IC**", format_dim(ic, units) if ic else "—"))

    # Nose radius.
    nr = getattr(t, "nose_radius", None)
    props.append(("**Nose R**", format_dim(nr, units) if nr else "—"))

    # Edge length.
    el = getattr(t, "edge_length", None)
    if el:
        props.append(("**Edge L**", format_dim(el, units)))

    # Groove width (grooving / parting).
    gw = getattr(t, "groove_width", None)
    if gw:
        props.append(("**Groove W**", format_dim(gw, units)))

    # Thread pitch (threading).
    tp = getattr(t, "thread_pitch", None)
    if tp:
        props.append(("**Pitch**", format_dim(tp, units)))

    # Relief angle.
    ra = getattr(t, "relief_angle", None)
    if ra and ra > 0:
        props.append(("**Relief**", f"{ra:.1f}°".rstrip("0").rstrip(".")))

    # Holder type.
    ht = getattr(t, "holder_type", None)
    if ht:
        props.append(("**Holder T**", ht))

    # Compensation mode / offset.
    cm = getattr(t, "compensation_mode", None)
    co = getattr(t, "compensation_offset", None)
    if cm:
        comp_str = cm
        if co is not None and co > 0:
            comp_str += f" #{co}"
        props.append(("**Comp**", comp_str))

    props.extend([
        ("**Below H**", format_dim(t.length_below_holder, units)),
        ("**Assy L**", format_dim(t.overall_length, units)),
    ])

    if offsets != "—":
        props.append(("**Offsets**", offsets))
    return props


def _offsets_str(t: "ToolInfo") -> str:
    """Format length/diameter offsets — show only if they differ from T#."""
    parts = []
    if t.length_offset and t.length_offset != t.tool_number:
        parts.append(f"H{t.length_offset}")
    if t.diameter_offset and t.diameter_offset != t.tool_number:
        parts.append(f"D{t.diameter_offset}")
    return " ".join(parts) if parts else "—"


# ---------------------------------------------------------------------------
# Combined tool lists
# ---------------------------------------------------------------------------

def _render_combined_tool_lists(
    sheet: "SheetData",
    units: str,
    svg_map: dict[str, str] | None = None,
) -> str:
    """Build one merged tool card grid per machine across all setups."""
    machine_tools: dict[str, dict[str, "ToolInfo"]] = {}

    for si in sheet.setups:
        key = si.machine_name or "Unknown Machine"
        if key not in machine_tools:
            machine_tools[key] = {}
        for t in si.tools:
            uid = t.uid or f"T{t.tool_number}"
            if uid in machine_tools[key]:
                existing = machine_tools[key][uid]
                existing.cycle_time_seconds += t.cycle_time_seconds
                if t.max_rpm > existing.max_rpm:
                    existing.max_rpm = t.max_rpm
                if t.max_feedrate > existing.max_feedrate:
                    existing.max_feedrate = t.max_feedrate
            else:
                # Copy so we don't mutate the original.
                from copy import deepcopy
                machine_tools[key][uid] = deepcopy(t)

    parts: list[str] = []
    parts.append("---")
    parts.append("")
    for machine, tmap in machine_tools.items():
        sorted_tools = sorted(tmap.values(),
                              key=lambda t: (t.tool_number, t.uid))
        parts.append(_render_tool_cards(sorted_tools, machine, units, svg_map))
        parts.append("")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Merge logic — update existing note
# ---------------------------------------------------------------------------

_SETUP_HEADING_RE = re.compile(r"^## (.+)$", re.MULTILINE)


def _merge_note(
    existing: str,
    sheet: "SheetData",
    new_sections: dict[str, str],
    combined_tools_md: str,
    combine: bool,
) -> str:
    """Merge new setup sections into an existing note.

    - Matching setup names → replace the section.
    - New setup names → append before the combined tool list.
    """
    # Split existing note into: front-matter, header block, setup sections,
    # combined tool block.
    fm, body = _split_front_matter(existing)

    # Rebuild front-matter (update timestamp).
    fm_new = _front_matter(sheet)

    # Parse existing setup sections keyed by heading name.
    existing_sections = _parse_setup_sections(body)

    # Determine ordering: existing sections first, then any new ones.
    ordered_names: list[str] = list(existing_sections.keys())
    for name in new_sections:
        if name not in ordered_names:
            ordered_names.append(name)

    # Replace or keep.
    merged_sections: dict[str, str] = {}
    for name in ordered_names:
        if name in new_sections:
            merged_sections[name] = new_sections[name]
        else:
            merged_sections[name] = existing_sections[name]

    # Rebuild.
    lines: list[str] = [fm_new, ""]
    lines.append(f"# {sheet.document_name}")
    lines.append("")
    lines.append(_header_block(sheet))
    lines.append("")

    if sheet.machine_warning:
        lines.append(f"> [!warning] {sheet.machine_warning}")
        lines.append("")

    for name in ordered_names:
        lines.append(merged_sections[name])
        lines.append("")

    if combine and combined_tools_md:
        lines.append(combined_tools_md)

    return "\n".join(lines)


def _split_front_matter(text: str) -> tuple[str, str]:
    """Return (front_matter, rest)."""
    if text.startswith("---"):
        end = text.find("---", 3)
        if end != -1:
            return text[: end + 3], text[end + 3 :].lstrip("\n")
    return "", text


def _parse_setup_sections(body: str) -> dict[str, str]:
    """Split body text into sections keyed by ``## Name``."""
    sections: dict[str, str] = {}
    matches = list(_SETUP_HEADING_RE.finditer(body))
    for i, m in enumerate(matches):
        name = m.group(1).strip()
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections[name] = body[start:end].rstrip()
    return sections


# Regex for extracting per-setup notes blocks.
_NOTES_BLOCK_RE = re.compile(
    r'%%NOTES_START:(.+?)%%\n(.*?)\n%%NOTES_END:\1%%',
    re.DOTALL,
)


def _extract_setup_notes(text: str) -> dict[str, str]:
    """Extract per-setup notes from an existing markdown file.

    Returns ``{setup_name: notes_content}`` where notes_content is the
    text between the ``%%NOTES_START:name%%`` and ``%%NOTES_END:name%%``
    sentinels.  Content is preserved exactly (including user edits).
    """
    notes: dict[str, str] = {}
    for m in _NOTES_BLOCK_RE.finditer(text):
        name = m.group(1).strip()
        content = m.group(2)
        # Preserve non-empty content; strip default placeholder.
        if content.strip():
            notes[name] = content
    return notes


# ---------------------------------------------------------------------------
# Image linking
# ---------------------------------------------------------------------------

def _obsidian_image_link(
    setup_name: str,
    image_paths: dict[str, str],
    vault: str,
) -> str:
    """Return an Obsidian wikilink embed for the setup image."""
    path = image_paths.get(setup_name)
    if not path:
        return ""
    # Obsidian wikilink only needs the filename (vault-relative is fine too).
    basename = os.path.basename(path)
    return f"![[{basename}]]"


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _safe_filename(name: str) -> str:
    keep = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_- ")
    return "".join(c if c in keep else "_" for c in name).strip()


def _read_file(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _read_svg_inline(svg_path: str) -> str:
    """Read an SVG file and return its content for inline embedding.

    Strips any XML declaration and collapses newlines so the entire SVG
    lives on a single line.  This is critical because the SVG is placed
    inside a callout blockquote (``> ...``); any bare newline would break
    out of the callout context.
    """
    try:
        with open(svg_path, "r", encoding="utf-8") as fh:
            content = fh.read().strip()
        # Strip XML prolog if present.
        if content.startswith("<?xml"):
            idx = content.find("?>")
            if idx != -1:
                content = content[idx + 2:].strip()
        # Collapse to single line — essential for callout compatibility.
        content = " ".join(content.split())
        return content
    except Exception:
        return ""
