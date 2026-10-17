"""Copy a PNG image to the system clipboard.

Cross-platform:

* **Windows** — uses ``ctypes`` (Win32 API) to place a ``CF_DIB`` bitmap on
  the clipboard, converting PNG→BMP via PowerShell/.NET.  No external
  packages required.
* **macOS** — uses AppleScript (``osascript``) to load the PNG onto the
  clipboard.  No external packages required.

Any failure is swallowed and reported as ``False`` so the rest of the
setup-sheet pipeline continues even when the clipboard is unavailable.
"""

from __future__ import annotations

import os
import sys


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def copy_image_to_clipboard(image_path: str) -> bool:
    """Copy the PNG at *image_path* to the clipboard.

    Returns ``True`` on success, ``False`` on any failure or on an
    unsupported platform.
    """
    if not os.path.isfile(image_path):
        return False

    try:
        if sys.platform.startswith("win"):
            return _copy_windows(image_path)
        if sys.platform == "darwin":
            return _copy_macos(image_path)
    except Exception:
        return False

    # Unsupported platform (e.g. Linux) — no-op.
    return False


# ---------------------------------------------------------------------------
# macOS
# ---------------------------------------------------------------------------

def _copy_macos(image_path: str) -> bool:
    """Place the PNG on the macOS clipboard via AppleScript."""
    import subprocess

    # AppleScript reads the file as a PNG image and sets it as the clipboard
    # contents.  «class PNGf» is the four-char code for PNG data.
    script = (
        'set the clipboard to '
        '(read (POSIX file "%s") as «class PNGf»)' % image_path
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            timeout=10,
        )
    except Exception:
        return False

    return result.returncode == 0


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

def _copy_windows(image_path: str) -> bool:
    """Place the PNG on the Windows clipboard as a CF_DIB bitmap."""
    bmp_data = _png_file_to_dib(image_path)
    if bmp_data is None:
        return False
    return _set_clipboard_dib(bmp_data)


def _png_file_to_dib(path: str) -> bytes | None:
    """Read a PNG via .NET (PowerShell) and return DIB bytes.

    Shells out to PowerShell for PNG→BMP conversion to keep the add-in
    dependency-free, then strips the 14-byte BMP file header so the
    remainder can be handed to the clipboard as ``CF_DIB``.
    """
    import subprocess
    import tempfile

    bmp_path = os.path.join(tempfile.gettempdir(), "setupsheets_clip.bmp")

    # Use .NET from PowerShell to convert PNG→BMP.
    ps_script = (
        f'Add-Type -AssemblyName System.Drawing;'
        f'$img = [System.Drawing.Image]::FromFile("{path}");'
        f'$img.Save("{bmp_path}", [System.Drawing.Imaging.ImageFormat]::Bmp);'
        f'$img.Dispose()'
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            timeout=10,
        )
    except Exception:
        return None

    if not os.path.isfile(bmp_path):
        return None

    with open(bmp_path, "rb") as fh:
        data = fh.read()

    # BMP file = 14-byte file header + DIB (BITMAPINFO + pixels).
    # Clipboard CF_DIB expects everything after the 14-byte file header.
    if len(data) < 14:
        return None
    return data[14:]


def _set_clipboard_dib(dib_bytes: bytes) -> bool:
    """Place *dib_bytes* on the clipboard as CF_DIB (Windows only)."""
    import ctypes

    CF_DIB = 8
    GMEM_MOVEABLE = 0x0002

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    if not user32.OpenClipboard(0):
        return False
    try:
        user32.EmptyClipboard()

        size = len(dib_bytes)
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
        if not h_mem:
            return False

        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            return False

        ctypes.memmove(ptr, dib_bytes, size)
        kernel32.GlobalUnlock(h_mem)

        result = user32.SetClipboardData(CF_DIB, h_mem)
        return bool(result)
    finally:
        user32.CloseClipboard()
