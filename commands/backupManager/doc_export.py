# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Export a local .f3d archive of a design, into a tree that mirrors its cloud location.

Touches adsk, so it is not unit-tested; the path-mirroring it relies on is pure and lives in
paths.mirror_export_path (tested). This module is the thin Fusion-side wrapper: walk the document's
data-model location, build the mirror path, run ExportManager, and verify a file actually landed.

WHAT IS AND IS NOT POSSIBLE (verified against this Fusion version)
    - .f3d only. ExportManager has createFusionArchiveExportOptions; there is NO .f3z factory - the
      API cannot write f3z at all. A design with external references still exports as a single .f3d,
      references embedded by Fusion. So the local mirror is one .f3d per document, not an f3z bundle.
    - Export runs on the design of an OPEN document. A document that is not open cannot be exported
      without opening it first; this module exports the document it is handed and does not open
      anything itself.
    - execute() returning true is NOT proof a file was written (observed elsewhere in this repo for
      analogous operations), so the result is only reported success after the file exists on disk
      and is non-empty.

THE FOLDER CHAIN
    A saved document's parentFolder walked up to the project root gives the same names the Data
    Panel shows. An unsaved document has no dataFile and therefore no cloud location - it is
    exported under an 'Unsaved' folder rather than skipped, so a close-time export never silently
    loses a never-saved document.
"""

import os
import traceback

import adsk.core
import adsk.fusion

from ...lib import fusion360utils as futil
from . import paths as _paths

app = adsk.core.Application.get()

#: Folder used for a document that has no cloud location yet (never saved).
_UNSAVED_FOLDER = 'Unsaved'

#: A saved document should never nest deeper than this; the cap stops a pathological parentFolder
#: cycle from looping forever (mirrors _data_common's 64-level guard).
_MAX_FOLDER_DEPTH = 64


class ExportResult:
    """Outcome of one export attempt, reported honestly (never a bare bool)."""

    def __init__(self, ok, path=None, reason='', bytes_written=0):
        self.ok = ok
        self.path = path
        self.reason = reason
        self.bytes_written = bytes_written


def folder_chain_for(document) -> list:
    """Names from the project root down to the document's parent folder, Data-Panel order.

    Returns [_UNSAVED_FOLDER] for a document with no dataFile (never saved). Fully defensive: a
    cloud read here can fail or be slow, and this may run at close time, so any failure degrades to
    the unsaved folder rather than raising.
    """
    try:
        data_file = document.dataFile
    except Exception:
        data_file = None
    if data_file is None:
        return [_UNSAVED_FOLDER]

    chain = []
    try:
        folder = data_file.parentFolder
        depth = 0
        while folder is not None and depth < _MAX_FOLDER_DEPTH:
            chain.append(folder.name)
            if getattr(folder, 'isRoot', False):
                break
            folder = folder.parentFolder
            depth += 1
    except Exception:
        # Partial chain is better than none; fall through with whatever was collected.
        futil.log('Backup export: could not fully resolve folder chain\n' + traceback.format_exc())
    chain.reverse()
    return chain or [_UNSAVED_FOLDER]


def export_document(document, export_root) -> ExportResult:
    """Export one open document to <export_root>/<hub>/<chain>/<name>.f3d, verifying the file landed.

    Returns an ExportResult; a failure carries the reason. Never raises - callers include a
    close-time path where an exception would be disruptive.
    """
    try:
        fusion_doc = adsk.fusion.FusionDocument.cast(document)
        if not fusion_doc:
            return ExportResult(False, reason='not a Fusion design document - nothing to export')
        design = fusion_doc.design
        if not design:
            return ExportResult(False, reason='document has no design product to export')

        hub_name = _safe_hub_name()
        chain = folder_chain_for(document)
        dest = _paths.mirror_export_path(export_root, hub_name, chain, document.name, 'f3d')

        os.makedirs(os.path.dirname(dest), exist_ok=True)

        export_mgr = design.exportManager
        options = export_mgr.createFusionArchiveExportOptions(dest)
        ran = export_mgr.execute(options)

        # execute() returning true is not proof; the file on disk is. Fusion appends .f3d if missing.
        actual = dest if os.path.exists(dest) else dest + '.f3d'
        if not os.path.exists(actual):
            return ExportResult(False, path=dest,
                                reason=f'ExportManager.execute returned {ran} but no file was written')
        size = os.path.getsize(actual)
        if size == 0:
            return ExportResult(False, path=actual, reason='exported file is empty (0 bytes)')
        return ExportResult(True, path=actual, bytes_written=size)
    except Exception:
        futil.log('Backup export failed\n' + traceback.format_exc())
        return ExportResult(False, reason='export raised - see Text Commands log')


def _safe_hub_name() -> str:
    """The active hub's display name, or 'UnknownHub' if it cannot be read."""
    try:
        hub = app.data.activeHub
        if hub and hub.name:
            return hub.name
    except Exception:
        pass
    return 'UnknownHub'
