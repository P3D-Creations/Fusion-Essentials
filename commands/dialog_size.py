# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Give a command dialog a first-open size wide enough to show its content.

Fusion opens every add-in dialog at one narrow default width and truncates labels that do not fit.
Each module passes the size its own content needs. Fusion remembers a size the user drags to, so this
only decides the FIRST open (and a floor below which the dialog cannot be squeezed). Sizing is
cosmetic, so a failure is logged and never interrupts the command.
"""

from ..lib import fusion360utils as futil


def apply(cmd, width, height, min_width=None, min_height=None):
    """Set the dialog's initial size and minimum size (minimum defaults to ~75% of the initial)."""
    try:
        cmd.setDialogInitialSize(int(width), int(height))
        cmd.setDialogMinimumSize(int(min_width or width * 0.75), int(min_height or min(height, 300)))
    except Exception as e:
        futil.log(f'dialog_size: could not size the dialog ({e})')
