"""PDF setup-sheet export.

Mirrors the Obsidian markdown layout as closely as possible using the
lightweight ``fpdf2`` library.  If ``fpdf2`` is not installed the module
will attempt to pip-install it into a local ``vendor/`` directory on first
use.  A graceful error is shown if that fails.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from . import formatters as _fmt
detect_units = _fmt.detect_units
resolve_units = _fmt.resolve_units
format_dim = _fmt.format_dim
format_feedrate = _fmt.format_feedrate
format_rpm = _fmt.format_rpm
seconds_to_hms = _fmt.seconds_to_hms

if TYPE_CHECKING:
    from .sheet_data import SheetData, SetupInfo, ToolInfo

# ---------------------------------------------------------------------------
# Lazy import of fpdf with auto-install fallback
# ---------------------------------------------------------------------------

# Beside this module, so a vendored fpdf2 lands inside the Setup Sheets module rather than in
# the add-in's shared commands/ directory.
_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")


def _ensure_fpdf():
    """Import fpdf2, installing into vendor/ if necessary."""
    if _VENDOR_DIR not in sys.path:
        sys.path.insert(0, _VENDOR_DIR)
    try:
        from fpdf import FPDF  # type: ignore

        return FPDF
    except ImportError:
        pass

    # Attempt auto-install.
    import subprocess

    os.makedirs(_VENDOR_DIR, exist_ok=True)
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "--target", _VENDOR_DIR, "fpdf2"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    from fpdf import FPDF  # type: ignore

    return FPDF


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def write_pdf(
    sheet: "SheetData",
    image_paths: dict[str, str],
    settings: dict,
    tool_svg_paths: dict[str, str] | None = None,
) -> str | None:
    """Generate a PDF and return the file path, or ``None`` on failure."""
    try:
        FPDF = _ensure_fpdf()
    except Exception as exc:
        _show_warning(f"PDF export unavailable (fpdf2 not installed):\n{exc}")
        return None

    doc_units = detect_units(None)
    tool_units = resolve_units(settings.get("tool_units", "document"), doc_units)
    combine = settings.get("combine_tool_lists", True)
    svg_map = tool_svg_paths or {}

    pdf_dir = settings.get("pdf_output_path", "")
    if not pdf_dir or not os.path.isdir(pdf_dir):
        pdf_dir = os.path.join(os.path.expanduser("~"), "Documents")
    os.makedirs(pdf_dir, exist_ok=True)

    safe_name = _safe_filename(sheet.document_name)
    pdf_path = os.path.join(pdf_dir, f"{safe_name}.pdf")

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # --- Title & header block -----------------------------------------------
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, sheet.document_name, ln=True)
    pdf.ln(2)

    _pdf_header_table(pdf, sheet)
    pdf.ln(4)

    if sheet.machine_warning:
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(180, 0, 0)
        pdf.multi_cell(0, 6, sheet.machine_warning)
        pdf.set_text_color(0, 0, 0)
        pdf.ln(3)

    # --- Per-setup sections -------------------------------------------------
    for si in sheet.setups:
        _pdf_setup_section(pdf, si, image_paths, tool_units, combine, svg_map)

    # --- Combined tool lists ------------------------------------------------
    if combine:
        _pdf_combined_tools(pdf, sheet, tool_units, svg_map)

    pdf.output(pdf_path)
    return pdf_path


# ---------------------------------------------------------------------------
# PDF layout helpers
# ---------------------------------------------------------------------------

def _pdf_header_table(pdf, sheet: "SheetData") -> None:
    pdf.set_font("Helvetica", "", 9)
    rows = [
        ("Document", sheet.document_name),
        ("Project", sheet.project_name),
        ("Generated", sheet.timestamp),
    ]
    if sheet.setups:
        rows.append(("Machine", sheet.setups[0].machine_name or "—"))
        rows.append(("Post Processor", sheet.setups[0].post_processor or "—"))

    col_w = [40, 140]
    for label, val in rows:
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(col_w[0], 6, label, border=1)
        pdf.set_font("Helvetica", "", 9)
        pdf.cell(col_w[1], 6, val, border=1, ln=True)


def _pdf_setup_section(pdf, si: "SetupInfo", image_paths, units, combine, svg_map) -> None:
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 8, si.name, ln=True)
    pdf.ln(2)

    # Image.
    img = image_paths.get(si.name)
    if img and os.path.isfile(img):
        try:
            # Fit image to page width minus margins.
            usable_w = pdf.w - pdf.l_margin - pdf.r_margin
            pdf.image(img, w=usable_w)
            pdf.ln(3)
        except Exception:
            pass

    # Details table.
    detail_rows = [
        ("Stock Shape", si.stock_shape),
        ("Stock Size", si.stock_size),
        ("Part Bounding Box", si.part_bbox_size or "—"),
        ("WCS", f"{si.wcs_id}  {si.wcs_mode}".strip()),
        ("Machine", si.machine_name or "—"),
        ("NC Program", si.nc_program_name or "—"),
        ("Cycle Time", seconds_to_hms(si.cycle_time_seconds)),
        ("Tool Changes", str(si.tool_change_count)),
    ]
    col_w = [40, 140]
    pdf.set_font("Helvetica", "", 8)
    for label, val in detail_rows:
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(col_w[0], 5, label, border=1)
        pdf.set_font("Helvetica", "", 8)
        pdf.cell(col_w[1], 5, val, border=1, ln=True)

    pdf.ln(3)

    if not combine and si.tools:
        _pdf_tool_cards(pdf, si.tools, si.machine_name, units, svg_map)


def _pdf_tool_cards(pdf, tools: list, machine: str, units: str, svg_map: dict) -> None:
    """Draw tool cards in a 2-column grid layout."""
    pdf.set_font("Helvetica", "B", 10)
    title = f"Tool List — {machine}" if machine else "Tool List"
    pdf.cell(0, 7, title, ln=True)
    pdf.ln(2)

    usable_w = pdf.w - pdf.l_margin - pdf.r_margin
    card_w = (usable_w - 4) / 2  # 4mm gap between two columns
    card_gap = 4

    for idx, t in enumerate(tools):
        offsets = _offsets_str(t)
        rows = [
            ("Dia", format_dim(t.diameter, units)),
            ("CR", format_dim(t.corner_radius, units) if t.corner_radius else "—"),
            ("Flutes", str(t.number_of_flutes)),
            ("Flute L", format_dim(t.flute_length, units)),
            ("Below H", format_dim(t.length_below_holder, units)),
            ("Assy L", format_dim(t.overall_length, units)),
        ]
        if offsets != "—":
            rows.append(("Offsets", offsets))
        rows.extend([
            ("Holder", (t.holder_description or "—")[:24]),
            ("Part #", (t.part_number or "—")[:18]),
        ])

        # Speed/feed — CSS-aware for turning tools.
        if getattr(t, "is_css", False) and getattr(t, "surface_speed", 0) > 0:
            ss = t.surface_speed
            if units == "mm":
                ss_display = f"{ss / 1000:.0f} m/min"
            else:
                ss_display = f"{ss / 12:.1f} ft/min"
            rows.append(("Sfc Spd", ss_display))
            fpr = getattr(t, "feed_per_rev", 0)
            if fpr > 0:
                fpr_unit = "mm/rev" if units == "mm" else "in/rev"
                rows.append(("Feed/Rev", f"{fpr:.3f} {fpr_unit}"))
            mss = getattr(t, "max_spindle_speed", 0)
            if mss > 0:
                rows.append(("Max RPM", format_rpm(mss)))
        elif getattr(t, "is_turning_tool", False):
            rows.append(("Max RPM", format_rpm(t.max_rpm)))
            fpr = getattr(t, "feed_per_rev", 0)
            if fpr > 0:
                fpr_unit = "mm/rev" if units == "mm" else "in/rev"
                rows.append(("Feed/Rev", f"{fpr:.3f} {fpr_unit}"))
            else:
                rows.append(("Max Feed", format_feedrate(t.max_feedrate, units)))
        else:
            rows.append(("Max RPM", format_rpm(t.max_rpm)))
            rows.append(("Max Feed", format_feedrate(t.max_feedrate, units)))

        rows.append(("Time", seconds_to_hms(t.cycle_time_seconds)))

        col = idx % 2
        if col == 0:
            # Check if we need a new page (estimate card height ~40mm).
            if pdf.get_y() + 42 > pdf.h - pdf.b_margin:
                pdf.add_page()
            start_y = pdf.get_y()

        x0 = pdf.l_margin + col * (card_w + card_gap)
        y0 = start_y

        # Card border.
        card_h = 4.5 + len(rows) * 3.5 / 2 + 2  # header + 2-col body + padding
        # Calculate actual height: header 5, then ceil(rows/2) * 3.5
        body_rows = (len(rows) + 1) // 2
        card_h = 5 + body_rows * 3.5 + 2
        pdf.rect(x0, y0, card_w, card_h)

        # Header line: T# + description.
        pdf.set_xy(x0 + 1, y0 + 1)
        pdf.set_font("Helvetica", "B", 8)
        pdf.set_text_color(74, 144, 217)
        pdf.cell(12, 4, f"T{t.tool_number}")
        pdf.set_text_color(0, 0, 0)
        pdf.set_font("Helvetica", "B", 7)
        pdf.cell(card_w - 14, 4, t.description[:30])

        # Body: 2-column key-value pairs.
        body_x = x0 + 1
        body_y = y0 + 6
        half_w = (card_w - 2) / 2
        for i, (label, val) in enumerate(rows):
            r = i // 2
            c = i % 2
            px = body_x + c * half_w
            py = body_y + r * 3.5
            pdf.set_xy(px, py)
            pdf.set_font("Helvetica", "", 5.5)
            pdf.set_text_color(130, 130, 130)
            pdf.cell(12, 3, label)
            pdf.set_text_color(0, 0, 0)
            pdf.set_font("Helvetica", "", 6)
            pdf.cell(half_w - 12, 3, val)

        # If this was the right column, advance Y.
        if col == 1 or idx == len(tools) - 1:
            pdf.set_y(start_y + card_h + 2)

    pdf.ln(3)


def _pdf_combined_tools(pdf, sheet: "SheetData", units: str, svg_map: dict) -> None:
    """Merged tool card grids per machine."""
    from copy import deepcopy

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
                machine_tools[key][uid] = deepcopy(t)

    for machine, tmap in machine_tools.items():
        pdf.add_page()
        sorted_tools = sorted(tmap.values(),
                              key=lambda t: (t.tool_number, t.uid))
        _pdf_tool_cards(pdf, sorted_tools, machine, units, svg_map)


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _offsets_str(t) -> str:
    parts = []
    if t.length_offset and t.length_offset != t.tool_number:
        parts.append(f"H{t.length_offset}")
    if t.diameter_offset and t.diameter_offset != t.tool_number:
        parts.append(f"D{t.diameter_offset}")
    return " ".join(parts) if parts else "—"


def _safe_filename(name: str) -> str:
    keep = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_- ")
    return "".join(c if c in keep else "_" for c in name).strip()


def _show_warning(msg: str) -> None:
    try:
        import adsk.core  # type: ignore

        app = adsk.core.Application.get()
        if app and app.userInterface:
            app.userInterface.messageBox(msg, "SetupSheets PDF Warning")
    except Exception:
        pass
