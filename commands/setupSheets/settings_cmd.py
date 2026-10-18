"""'Settings' command handler — presents a dialog for user configuration."""

import adsk.core  # type: ignore

from .. import dialog_size
import traceback


def register_settings_command(
    cmd_def: adsk.core.CommandDefinition,
    handlers: list,
) -> None:
    handler = _SettingsCreatedHandler()
    cmd_def.commandCreated.add(handler)
    handlers.append(handler)


# ---------------------------------------------------------------------------
# Event handlers
# ---------------------------------------------------------------------------

class _SettingsCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args: adsk.core.CommandCreatedEventArgs) -> None:
        try:
            from .settings_store import load_settings

            cmd = args.command
            dialog_size.apply(cmd, 600, 680)
            inputs = cmd.commandInputs
            settings = load_settings()

            # --- Obsidian section -------------------------------------------
            inputs.addTextBoxCommandInput(
                "hdrObsidian", "", "<b>Obsidian Output</b>", 1, True,
            )
            inp = inputs.addStringValueInput(
                "obsidian_vault_path", "Vault Path",
                settings.get("obsidian_vault_path", ""),
            )
            inp.tooltip = "Root folder of your Obsidian vault"

            inputs.addStringValueInput(
                "obsidian_note_folder", "Note Folder",
                settings.get("obsidian_note_folder", "Setup Sheets"),
            )
            inputs.addStringValueInput(
                "obsidian_image_folder", "Image Folder",
                settings.get("obsidian_image_folder", "Setup Sheets/images"),
            )

            # --- PDF section ------------------------------------------------
            inputs.addTextBoxCommandInput(
                "hdrPdf", "", "<b>PDF Output</b>", 1, True,
            )
            inputs.addBoolValueInput(
                "pdf_enabled", "Enable PDF Export",
                True, "", settings.get("pdf_enabled", False),
            )
            inputs.addStringValueInput(
                "pdf_output_path", "PDF Output Path",
                settings.get("pdf_output_path", ""),
            )

            # --- Behaviour section ------------------------------------------
            inputs.addTextBoxCommandInput(
                "hdrBehaviour", "", "<b>Behaviour</b>", 1, True,
            )
            inputs.addBoolValueInput(
                "combine_tool_lists", "Combine Tool Lists (same machine)",
                True, "", settings.get("combine_tool_lists", True),
            )
            inputs.addBoolValueInput(
                "auto_clipboard", "Auto-copy Image to Clipboard",
                True, "", settings.get("auto_clipboard", True),
            )
            inputs.addBoolValueInput(
                "show_in_process_stock", "Show In-Process Stock",
                True, "", settings.get("show_in_process_stock", False),
            )
            inputs.addBoolValueInput(
                "debug_logging", "Enable Debug Logging",
                True, "", settings.get("debug_logging", False),
            )

            # --- Units section ----------------------------------------------
            inputs.addTextBoxCommandInput(
                "hdrUnits", "", "<b>Units</b>", 1, True,
            )
            _UNIT_OPTIONS = ["document", "mm", "in", "dual"]
            _UNIT_LABELS = {
                "document": "Document Units",
                "mm": "Millimetres (mm)",
                "in": "Decimal Inches (in)",
                "dual": "Dual — mm (in)",
            }

            tool_units_dd = inputs.addDropDownCommandInput(
                "tool_units", "Tool List Units",
                adsk.core.DropDownStyles.TextListDropDownStyle,
            )
            cur_tool = settings.get("tool_units", "document")
            for opt in _UNIT_OPTIONS:
                is_sel = (opt == cur_tool)
                tool_units_dd.listItems.add(_UNIT_LABELS[opt], is_sel)

            stock_units_dd = inputs.addDropDownCommandInput(
                "stock_units", "Stock / Model Units",
                adsk.core.DropDownStyles.TextListDropDownStyle,
            )
            cur_stock = settings.get("stock_units", "document")
            for opt in _UNIT_OPTIONS:
                is_sel = (opt == cur_stock)
                stock_units_dd.listItems.add(_UNIT_LABELS[opt], is_sel)

            # --- Image section ----------------------------------------------
            inputs.addTextBoxCommandInput(
                "hdrImage", "", "<b>Capture Settings</b>", 1, True,
            )
            inputs.addIntegerSpinnerCommandInput(
                "image_width", "Image Width (px)",
                640, 7680, 160,
                settings.get("image_width", 1920),
            )
            inputs.addIntegerSpinnerCommandInput(
                "image_height", "Image Height (px)",
                480, 4320, 120,
                settings.get("image_height", 1080),
            )

            # Wire OK handler.
            ok_handler = _SettingsOKHandler()
            cmd.execute.add(ok_handler)
            _keep_alive.append(ok_handler)
        except Exception:
            _show_error(traceback.format_exc())


class _SettingsOKHandler(adsk.core.CommandEventHandler):
    """Persist changed settings when the user clicks OK."""

    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        try:
            from .settings_store import load_settings, save_settings

            inputs = args.command.commandInputs
            settings = load_settings()

            _KEYS_STRING = [
                "obsidian_vault_path",
                "obsidian_note_folder",
                "obsidian_image_folder",
                "pdf_output_path",
            ]
            _KEYS_BOOL = [
                "pdf_enabled",
                "combine_tool_lists",
                "auto_clipboard",
                "show_in_process_stock",
                "debug_logging",
            ]
            _KEYS_INT = ["image_width", "image_height"]

            # Dropdown keys — map selected label back to setting value.
            _UNIT_LABEL_TO_VALUE = {
                "Document Units": "document",
                "Millimetres (mm)": "mm",
                "Decimal Inches (in)": "in",
                "Dual — mm (in)": "dual",
            }
            _KEYS_DROPDOWN = ["tool_units", "stock_units"]

            for key in _KEYS_STRING:
                inp = inputs.itemById(key)
                if inp:
                    settings[key] = inp.value

            for key in _KEYS_BOOL:
                inp = inputs.itemById(key)
                if inp:
                    settings[key] = inp.value

            for key in _KEYS_INT:
                inp = inputs.itemById(key)
                if inp:
                    settings[key] = inp.value

            for key in _KEYS_DROPDOWN:
                inp = inputs.itemById(key)
                if inp:
                    sel = inp.selectedItem
                    if sel:
                        settings[key] = _UNIT_LABEL_TO_VALUE.get(
                            sel.name, "document"
                        )

            save_settings(settings)
        except Exception:
            _show_error(traceback.format_exc())


_keep_alive: list = []


def _show_error(tb: str) -> None:
    try:
        app = adsk.core.Application.get()
        if app and app.userInterface:
            app.userInterface.messageBox(f"SetupSheets Settings error:\n{tb}")
    except Exception:
        pass
