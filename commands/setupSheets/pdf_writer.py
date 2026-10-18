"""PDF setup-sheet export.

Mirrors the Obsidian markdown layout as closely as possible using the
lightweight ``fpdf2`` library.  If ``fpdf2`` is not installed the module
will attempt to pip-install it into a local ``vendor/`` directory on first
use.  A graceful error is shown if that fails.
"""

from __future__ import annotations

import os
import re
import sys
from typing import TYPE_CHECKING

from . import formatters as _fmt
from . import tool_renderer as _tool_renderer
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


# fpdf2's built-in Helvetica covers Latin-1 only and RAISES on anything else,
# so a single "—" placeholder (printed for every empty field) used to abort
# the whole export.  Text is folded to Latin-1 at fpdf2's one entry point.
_LATIN1_FOLD = str.maketrans({
    "—": "-", "–": "-", "…": "...", "‘": "'", "’": "'",
    "“": '"', "”": '"', "″": '"', "′": "'", "•": "*",
})


def _latin1(text: str) -> str:
    return text.translate(_LATIN1_FOLD).encode("latin-1", "replace").decode("latin-1")


def _core_font_safe(FPDF):
    """An FPDF subclass whose text is folded to Latin-1 before encoding."""
    class _SafeFPDF(FPDF):
        def normalize_text(self, text):
            return super().normalize_text(_latin1(text))
    return _SafeFPDF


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

    pdf = _core_font_safe(FPDF)(orientation="P", unit="mm", format="A4")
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
    """Draw tool cards in a 2-column grid layout.

    A milling tool's side profile sits at the right edge of its card; a
    turning tool's three-image package (insert / holder + insert / holder +
    insert + block) runs full card width underneath its rows.  fpdf2 draws
    SVG shapes but not SVG ``<text>``, so the package captions are written
    here at the positions ``tool_renderer.package_layout`` gives.
    """
    pdf.set_font("Helvetica", "B", 10)
    title = f"Tool List — {machine}" if machine else "Tool List"
    pdf.cell(0, 7, title, ln=True)
    pdf.ln(2)

    usable_w = pdf.w - pdf.l_margin - pdf.r_margin
    card_gap = 4
    card_w = (usable_w - card_gap) / 2
    row_h = 0.0
    start_y = pdf.get_y()

    for idx, t in enumerate(tools):
        rows = _card_rows(t, units)
        uid = t.uid or f"T{t.tool_number}"
        svg_path = svg_map.get(uid)
        if svg_path and not os.path.isfile(svg_path):
            svg_path = None
        turning = getattr(t, "is_turning_tool", False)

        side_w = 16.0 if (svg_path and not turning) else 0.0
        body_rows = (len(rows) + 1) // 2
        body_h = 5 + body_rows * 3.5 + 2
        pkg_h = 0.0
        if svg_path and turning:
            lay = _tool_renderer.package_layout()
            pkg_h = (card_w - 2) * lay["height"] / lay["width"]
        card_h = max(body_h, 30.0 if side_w else 0.0) + pkg_h

        col = idx % 2
        if col == 0:
            start_y = pdf.get_y()
            row_h = 0.0
            if start_y + card_h > pdf.h - pdf.b_margin:
                pdf.add_page()
                start_y = pdf.get_y()
        x0 = pdf.l_margin + col * (card_w + card_gap)
        y0 = start_y
        row_h = max(row_h, card_h)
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
        half_w = (card_w - 2 - side_w) / 2
        for i, (label, val) in enumerate(rows):
            pdf.set_xy(x0 + 1 + (i % 2) * half_w, y0 + 6 + (i // 2) * 3.5)
            pdf.set_font("Helvetica", "", 5.5)
            pdf.set_text_color(130, 130, 130)
            pdf.cell(12, 3, label)
            pdf.set_text_color(0, 0, 0)
            pdf.set_font("Helvetica", "", 6)
            pdf.cell(half_w - 12, 3, str(val)[:24])

        if svg_path and not turning:
            _pdf_svg(pdf, svg_path, x0 + card_w - side_w - 1, y0 + 5,
                     side_w, card_h - 6)
        elif svg_path:
            _pdf_package(pdf, t, units, svg_path, x0 + 1, y0 + body_h, card_w - 2)

        if col == 1 or idx == len(tools) - 1:
            pdf.set_y(start_y + row_h + 2)

    pdf.ln(3)


def _card_rows(t, units: str) -> list:
    """Label / value rows for one PDF tool card."""
    offsets = _offsets_str(t)
    if getattr(t, "is_turning_tool", False):
        insert = "Solid (no insert)" if getattr(t, "is_solid_tool", False) \
            else (t.insert_type or "—")
        rows = [("Insert", insert), ("Hand", t.hand or "—")]
        if t.inscribed_circle:
            rows.append(("IC", format_dim(t.inscribed_circle, units)))
        if t.edge_length:
            rows.append(("Edge L", format_dim(t.edge_length, units)))
        if t.nose_radius:
            rows.append(("Nose R", format_dim(t.nose_radius, units)))
        if t.groove_width:
            rows.append(("Groove W", format_dim(t.groove_width, units)))
        if t.thread_pitch:
            rows.append(("Pitch", format_dim(t.thread_pitch, units)))
        if t.holder_type:
            rows.append(("Holder T", t.holder_type))
        if t.compensation_mode:
            rows.append(("Comp", t.compensation_mode))
    else:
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
    return rows


_SVG_SIZE_RE = re.compile(r'<svg[^>]*?\bwidth="([\d.]+)"[^>]*?\bheight="([\d.]+)"')


def _pdf_svg(pdf, svg_path: str, x: float, y: float, w: float, h: float) -> None:
    """Place an SVG inside the (w x h) mm box, centred, aspect kept.

    A drawing fpdf2 cannot parse is skipped: the card's rows still print.
    """
    try:
        with open(svg_path, "r", encoding="utf-8") as fh:
            m = _SVG_SIZE_RE.search(fh.read(2000))
        sw, sh = (float(m.group(1)), float(m.group(2))) if m else (w, h)
        k = min(w / sw, h / sh)
        pdf.image(svg_path, x=x + (w - sw * k) / 2, y=y + (h - sh * k) / 2,
                  w=sw * k, h=sh * k)
    except Exception:
        pass


def _pdf_package(pdf, t, units: str, svg_path: str, x: float, y: float, w: float) -> None:
    """The turning package strip at (x, y), *w* mm wide, plus its captions."""
    lay = _tool_renderer.package_layout()
    k = w / lay["width"]
    try:
        pdf.image(svg_path, x=x, y=y, w=w, h=lay["height"] * k)
    except Exception:
        return
    try:
        captions = _tool_renderer.turning_package_captions(t, units)
    except Exception:
        return
    has_block = bool(getattr(t, "block_image", ""))
    for i, ((bx, by, bw, bh), (title, sub)) in enumerate(zip(lay["boxes"], captions)):
        cx = x + (bx + bw / 2) * k
        if i == 2 and not has_block:
            pdf.set_font("Helvetica", "", 5.5)
            pdf.set_text_color(120, 120, 120)
            _centred(pdf, cx, y + (by + bh / 2) * k, "no block image")
        pdf.set_text_color(0, 0, 0)
        pdf.set_font("Helvetica", "B", 6)
        _centred(pdf, cx, y + (by + bh + 12) * k, title)
        if sub:
            pdf.set_font("Helvetica", "", 5)
            pdf.set_text_color(90, 90, 90)
            _centred(pdf, cx, y + (by + bh + 24) * k, sub)
    pdf.set_text_color(0, 0, 0)


def _centred(pdf, cx: float, baseline_y: float, text: str) -> None:
    pdf.text(cx - pdf.get_string_width(text) / 2, baseline_y, text)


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
