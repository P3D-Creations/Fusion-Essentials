# Fusion-Essentials

A set of quality-of-life improvements for your Fusion workflow, plus a local MCP server that lets an
AI assistant work inside your open Fusion session. Both ship in the same add-in, which runs inside
Fusion on your machine.

## Installation

Requires the **Autodesk Fusion desktop application**. Windows is the tested platform; the manifest
also targets macOS, but macOS support is unverified. Fusion supplies the Python runtime: using the
add-in does not require a separate Python, Node.js, or package installation.

### Quick install (macOS and Windows)

Download [`install/install-mac.command`](install/install-mac.command) (macOS - double-click it) or
[`install/install-windows.bat`](install/install-windows.bat) with its `install-windows.ps1`
(Windows - double-click the `.bat`). The installer downloads the latest release from GitHub into
Fusion's add-ins folder as **Fusion-Essentials-P3D**; restart Fusion and it runs. Running the
installer again updates an existing install, keeping the previous copy as
`Fusion-Essentials-P3D.previous`. It refuses to overwrite a git checkout or a symlinked development
copy.

**Automatic updates.** Once installed, the add-in checks GitHub for a newer release when Fusion
starts (at most every 12 hours) and asks before installing it; **Check for Updates** in the add-in's
panel checks on demand. Choose *Ask before installing*, *Install automatically* or *Off* under
**Fusion Essentials Settings > Updates**. A git checkout is never updated in place - use `git pull`.
Maintainers publish a release with `python3 dev/release.py --publish` after bumping the manifest
version.

### Manual install

1. Download and extract this repository, or clone it, into a folder named **Fusion-Essentials**.
   That folder must directly contain `Fusion-Essentials.py` and `Fusion-Essentials.manifest`, along
   with `commands/` and `lib/`; rename a ZIP's `Fusion-Essentials-main` folder if necessary.
2. In Fusion, open **Utilities > Add-Ins > Scripts and Add-Ins**, select the **Add-Ins** tab, and
   use **+** to register that folder's add-in. Select **Fusion-Essentials** and click **Run**.
   Fusion remembers the registered location. See Autodesk's [installation reference](https://help.autodesk.com/cloudhelp/ENU/Fusion-360-API/files/UsingSamplesFromGitHub_UM.htm)
   and [Add-Ins controls](https://help.autodesk.com/cloudhelp/ENU/Fusion-Model/files/SLD-MANAGE-SCRIPTS-ADD-INS.htm).
3. Open **Fusion Essentials Settings** in the Design workspace to choose features. Changes take
   effect after **Stop**, then **Run**, in the Add-Ins dialog. MCP remains off until you enable it.

**Update:** Stop the add-in, replace its files with the new download (or pull changes in your clone),
then Run it again. Keep the same folder name and location. Settings are stored separately, on Windows
in `%USERPROFILE%\AppData\Roaming\GTF_Fusion-Essentials\FusionEssentialsSettings.json`; back up that file before upgrading.

**Remove:** Stop the add-in, disable its startup option in the Add-Ins dialog, and remove its registered
entry and installation folder. Remove the server entry from any MCP client you configured. The settings
file is retained; delete it separately if you want to reset preferences before reinstalling.

## Quality-of-life features

1. **Add Tool Holder:** Adds a single-body toolholder to the tool library.
2. **Clean Chamfer:** Takes a set of surfaces that form an existing chamfer and turns them into a single freeform surface with the isocurves aligned to the original surfaces. This is useful for interpolating chamfers with a ball endmill, although the Pencil operation has made it largely obsolete.
3. **Automatically Enable Design History:** Enables design history for a file it detects as newly imported.
4. **Automatically Switch Units:** Switches the units of a newly imported file to the units of the current document.
5. **Ability to Change Settings:** You can enable or disable features or change the default units, and the settings persist between sessions.
6. **Color Holes:** Colors all same-sized holes in a part and tells you what nominal size they might be, based on the defaults in common CAD software.
7. **Update Tools from Libraries:** In the Manufacturing workspace, replaces tools in your document with identical tools from the library they came from.
8. **Setup Sheets:** Captures CAM setups and publishes a setup sheet to the clipboard, an Obsidian vault and optionally PDF (Manufacture tab, *Setup Sheets* panel).
9. **Surface Offset:** Offsets model faces to pre-compensate coatings and asymmetric tolerances.
10. **Auto-Name / Auto-Configure Setups, NC Path Remap, Setup Reveal palette:** CAM setup housekeeping.
11. **Backup Manager:** Archives autosaves with age-tiered retention ("Auto") so recent work is dense and old work is sparse but never gone.
12. **Add-in Manager:** Reload all add-ins in one click, toggle run-on-startup per add-in, and remove add-ins properly (custom-location add-ins are unlinked and their files left alone; ones in Fusion's own add-ins folder go to the Trash).

## The MCP server

Everything about the server - setup, connecting a client, the full tool list, permissions, and
why it is built the way it is - lives in the [MCP Server README](commands/mcpServer/README.md).
It is **off by default**.

Each tool does a single job and assumes nothing about how your shop works, so a repeatable procedure
is something you assemble in your client out of whichever calls it needs. Anything that changes the
model reads the design back afterwards, so the assistant checks each step instead of running one
long script blind.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for contributor Python setup, offline unit tests, Fusion-backed
verification, and the MCP tool-authoring recipe.

## License

Licensed under either of

- Apache License, Version 2.0 ([LICENSE-APACHE](LICENSE-APACHE) or
  http://www.apache.org/licenses/LICENSE-2.0)
- MIT license ([LICENSE-MIT](LICENSE-MIT) or http://opensource.org/licenses/MIT)

at your option.

Files adapted from Autodesk samples keep their original notices, listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Contribution

Unless you explicitly state otherwise, any contribution intentionally submitted for inclusion in the
work by you, as defined in the Apache-2.0 license, shall be dual licensed as above, without any
additional terms or conditions.
