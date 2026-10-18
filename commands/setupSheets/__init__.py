"""Setup Sheets: capture CAM setups and publish them as a setup sheet.

Migrated from the standalone P3D "SetupSheets" add-in (github.com/P3D-Creations/SetupSheets). That
add-in shipped a bespoke loader.py to import its own modules from a network path; here the files are
an ordinary package and use ordinary relative imports, and its two JSON config files collapsed into
one Fusion-Essentials side-file. The pipeline modules are otherwise the originals.

Modules that import ``adsk`` are marked (*):

    entry.py           (*) command registration, the panel/tab wiring, start/stop
    generate_cmd.py    (*) the Generate Setup Sheet button and the pipeline that runs behind it
    settings_cmd.py    (*) the Setup Sheet Settings dialog
    cam_data.py        (*) read setups, tools and operations out of the CAM product
    viewport.py        (*) drive the viewport and capture one image per setup
    clipboard.py           put a captured image on the Windows clipboard
    tool_renderer.py       draw each tool as an SVG (turning tools: a 3-image package)
    tool_json.py           decode a tool's JSON (Tool.toJson / op.toolJson) into a ToolInfo
    markdown_writer.py     write the Obsidian note
    pdf_writer.py          write the optional PDF (vendors fpdf2 on first use)
    formatters.py          units, dimensions, feeds/speeds and duration formatting
    sheet_data.py          the dataclasses the pipeline passes around
    settings_store.py      the JSON side-file holding this module's settings
"""
