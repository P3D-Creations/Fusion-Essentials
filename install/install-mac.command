#!/bin/bash
# Fusion-Essentials (P3D) installer for macOS. Double-click this file in Finder, or run it in Terminal.
#
# Downloads the latest release from GitHub and installs it into Fusion's add-ins folder as
# Fusion-Essentials-P3D. Running it again updates an existing install (the old copy is kept as
# Fusion-Essentials-P3D.previous). Your settings live elsewhere and are never touched.
# After this, the add-in keeps itself up to date (Settings > Updates).

set -euo pipefail

REPO="P3D-Creations/Fusion-Essentials"
NAME="Fusion-Essentials-P3D"
ASSET_URL="https://github.com/$REPO/releases/latest/download/$NAME.zip"
BRANCH_URL="https://github.com/$REPO/archive/refs/heads/main.zip"
ADDINS="$HOME/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns"
DEST="$ADDINS/$NAME"

say() { printf '\n%s\n' "$*"; }
finish() { say "$1"; read -r -p "Press Return to close." _ || true; exit "${2:-0}"; }

say "Fusion-Essentials (P3D) installer"

if [ -L "$DEST" ] || [ -e "$DEST/.git" ]; then
  finish "$DEST is a developer setup (a symlink or git checkout). Update it with git instead - nothing was changed." 1
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

say "Downloading the latest release..."
if ! curl -fsL "$ASSET_URL" -o "$WORK/addin.zip"; then
  say "No published release was found."
  read -r -p "Install the current development version (main branch) instead? [y/N] " answer
  case "$answer" in
    [yY]*) curl -fsSL "$BRANCH_URL" -o "$WORK/addin.zip" || finish "Download failed - check your internet connection." 1 ;;
    *) finish "Nothing was installed." 0 ;;
  esac
fi

mkdir -p "$WORK/unpacked"
unzip -q "$WORK/addin.zip" -d "$WORK/unpacked" || finish "The download is not a valid zip file." 1

# The add-in root is the folder holding commands/ beside a .manifest.
ROOT=""
while IFS= read -r manifest; do
  dir="$(dirname "$manifest")"
  if [ -d "$dir/commands" ]; then ROOT="$dir"; break; fi
done < <(find "$WORK/unpacked" -maxdepth 3 -name '*.manifest' -not -path '*/__MACOSX/*')
[ -n "$ROOT" ] || finish "The download does not contain the add-in." 1

# Fusion requires the entry .py and .manifest to be named after the add-in's folder.
OLD="$(basename "$(ls "$ROOT"/*.manifest | head -1)" .manifest)"
if [ "$OLD" != "$NAME" ]; then
  mv "$ROOT/$OLD.manifest" "$ROOT/$NAME.manifest"
  [ -f "$ROOT/$OLD.py" ] && mv "$ROOT/$OLD.py" "$ROOT/$NAME.py"
fi

mkdir -p "$ADDINS"
if [ -e "$DEST" ]; then
  rm -rf "$DEST.previous"
  mv "$DEST" "$DEST.previous"
  say "Kept the previous version at: $DEST.previous"
fi
mv "$ROOT" "$DEST"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true

VERSION="$(grep -o '"version"[^,]*' "$DEST/$NAME.manifest" | sed 's/.*:[[:space:]]*"\(.*\)"/\1/')"
finish "Installed Fusion-Essentials ${VERSION:-} to:
  $DEST

Next: start (or restart) Fusion. The add-in runs automatically; if it does not, open
Utilities > Add-Ins > Scripts and Add-Ins, select Fusion-Essentials-P3D, and click Run.
If you also run a development copy of Fusion-Essentials, stop one of them - both cannot run at once."
