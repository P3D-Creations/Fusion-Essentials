"""'Generate Setup Sheet' command handler.

Orchestrates the full generation pipeline:
1. Read CAM data for selected (or all) setups.
2. Capture viewport images.
3. Copy image to clipboard.
4. Write Obsidian markdown note.
5. Optionally export PDF.
"""

import adsk.core  # type: ignore
import adsk.cam  # type: ignore
import traceback


def register_generate_command(
    cmd_def: adsk.core.CommandDefinition,
    handlers: list,
) -> None:
    """Wire up the Created event for the generate command."""
    handler = _GenerateCreatedHandler()
    cmd_def.commandCreated.add(handler)
    handlers.append(handler)


# ---------------------------------------------------------------------------
# Event handlers
# ---------------------------------------------------------------------------

class _GenerateCreatedHandler(adsk.core.CommandCreatedEventHandler):
    """Handles the initial command creation (builds inputs, wires execute)."""

    def notify(self, args: adsk.core.CommandCreatedEventArgs) -> None:
        try:
            cmd = args.command
            # No additional inputs needed — execute immediately on click.
            exe_handler = _GenerateExecuteHandler()
            cmd.execute.add(exe_handler)
            # Keep reference alive.
            cmd.isOKButtonVisible = False
            _keep_alive.append(exe_handler)
        except Exception:
            _show_error(traceback.format_exc())


class _GenerateExecuteHandler(adsk.core.CommandEventHandler):
    """Runs the full setup-sheet pipeline."""

    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        try:
            _run_pipeline()
        except Exception:
            _show_error(traceback.format_exc())


# Keep handler references alive for the lifetime of the command.
_keep_alive: list = []


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def _run_pipeline() -> None:
    """Main generation pipeline — called from the execute handler."""
    import os
    import re
    from . import tool_renderer
    from .settings_store import load_settings
    from .cam_data import collect_setup_data
    from .viewport import capture_setup_images
    from .clipboard import copy_image_to_clipboard
    from .markdown_writer import write_obsidian_note
    from .pdf_writer import write_pdf

    app = adsk.core.Application.get()
    ui = app.userInterface
    settings = load_settings()

    # 1. Collect CAM data ------------------------------------------------
    cam_product = adsk.cam.CAM.cast(app.activeProduct)
    if cam_product is None:
        ui.messageBox("Please switch to the CAM workspace first.")
        return

    # Strip Fusion's trailing version number (e.g. " v5", " v12").
    raw_doc_name = app.activeDocument.name
    doc_name = re.sub(r'\s+v\d+$', '', raw_doc_name, flags=re.IGNORECASE)
    project_name = ""
    try:
        project_name = app.activeDocument.dataFile.parentFolder.parentProject.name
    except Exception:
        pass

    sheet_data = collect_setup_data(cam_product, doc_name, project_name, settings)
    if not sheet_data.setups:
        ui.messageBox("No setups found in this document.")
        return

    num_setups = len(sheet_data.setups)
    total_steps = num_setups + 2          # captures + SVGs + output
    progress = ui.createProgressDialog()
    progress.cancelButtonText = "Cancel"
    progress.isCancelButtonShown = False
    progress.show("SetupSheets", f"Capturing setup 1 of {num_setups}…",
                  0, total_steps, 0)
    adsk.doEvents()                       # let the dialog paint

    # 2. Capture viewport images -----------------------------------------
    def _on_capture(idx, total, name):
        progress.message = f"Capturing setup {idx + 1} of {total}: {name}…"
        progress.progressValue = idx
        adsk.doEvents()

    image_paths = capture_setup_images(
        cam_product, sheet_data, settings, app.activeViewport,
        progress_callback=_on_capture,
    )

    # 2b. Generate SVG tool graphics -------------------------------------
    progress.progressValue = num_setups
    progress.message = "Generating tool graphics…"
    adsk.doEvents()
    vault = settings.get("obsidian_vault_path", "")
    img_folder = settings.get("obsidian_image_folder", "Setup Sheets/images")
    if vault and os.path.isdir(vault):
        svg_dir = os.path.join(vault, img_folder)
    else:
        import tempfile
        svg_dir = os.path.join(tempfile.gettempdir(), "SetupSheets")
    os.makedirs(svg_dir, exist_ok=True)

    # Every tool of every setup; save_all_tool_svgs draws each drawing key once, so
    # the same T-number holding different tools on two machines gets two drawings.
    all_tools = []
    for si in sheet_data.setups:
        all_tools.extend(si.tools)

    from .formatters import detect_units, resolve_units
    tool_units = resolve_units(settings.get("tool_units", "document"),
                               detect_units(cam_product))
    tool_svg_paths, drawing_failures = tool_renderer.save_all_tool_svgs(
        all_tools, svg_dir, doc_name, units=tool_units,
    )

    # 3. Clipboard -------------------------------------------------------
    progress.progressValue = num_setups + 1
    progress.message = "Writing setup sheet…"
    adsk.doEvents()
    if settings.get("auto_clipboard", True) and image_paths:
        first_image = list(image_paths.values())[0]
        copy_image_to_clipboard(first_image)

    # 4. Obsidian markdown -----------------------------------------------
    vault = settings.get("obsidian_vault_path", "")
    if vault and os.path.isdir(vault):
        write_obsidian_note(sheet_data, image_paths, settings, tool_svg_paths)
    else:
        ui.messageBox(
            "Obsidian vault path is not set or invalid.\n"
            "Open Setup Sheet Settings to configure it."
        )

    # 5. PDF (optional) --------------------------------------------------
    if settings.get("pdf_enabled", False):
        pdf_dir = settings.get("pdf_output_path", "")
        if pdf_dir and os.path.isdir(pdf_dir):
            write_pdf(sheet_data, image_paths, settings, tool_svg_paths)

    # 6. Success popup ---------------------------------------------------
    progress.hide()
    # Collect conflict warnings.
    conflicts: list[str] = []
    seen_conflict_uids: set[str] = set()
    for si in sheet_data.setups:
        for t in si.tools:
            if t.is_conflict and t.uid not in seen_conflict_uids:
                seen_conflict_uids.add(t.uid)
                conflicts.append(
                    f"  T{t.tool_number} — {t.description}: "
                    f"{t.conflict_reason}"
                )

    msg = ("Setup sheet generated, but some tool drawings failed." if drawing_failures
           else "Setup sheet generated successfully.")
    if conflicts:
        msg += (
            "\n\n\u26A0 TOOL NUMBER CONFLICTS DETECTED:\n"
            + "\n".join(conflicts)
            + "\n\nConflicting tools are highlighted in the setup sheet."
        )
    if drawing_failures:
        msg += (
            "\n\nThese tools have no drawing on the sheet:\n  "
            + "\n  ".join(drawing_failures)
        )

    if settings.get("debug_logging", False):
        import tempfile
        debug_file = os.path.join(tempfile.gettempdir(), "SetupSheets_debug.txt")
        msg += f"\n\nDiagnostic dump:\n{debug_file}"

    ui.messageBox(msg, "SetupSheets")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _show_error(tb: str) -> None:
    try:
        app = adsk.core.Application.get()
        if app and app.userInterface:
            app.userInterface.messageBox(f"SetupSheets Generate error:\n{tb}")
    except Exception:
        pass
