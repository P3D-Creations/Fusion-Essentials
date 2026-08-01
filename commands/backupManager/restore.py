# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Put an archived autosave back - after confirming, beyond doubt, which document it belongs to.

The identity work is done by recovery_index (pure, tested). This module is the Fusion-side actions,
plus one pure planning function for the experimental native-recovery path (also tested).

WHY THERE ARE TWO ROUTES, AND WHICH IS THE DEFAULT

  1. IMPORT TO A NEW DOCUMENT (default, fully supported, destroys nothing).
     ImportManager opens the archived .f3d as a brand-new, unsaved document. The user reviews it and
     saves it wherever they want - including opening the real document and using this as the source.
     Nothing existing is touched. This is the route the UI offers first.

  2. NATIVE RECOVERY INJECTION (experimental, opt-in, confirmation-gated).
     Fusion's own crash-recovery flow, on next launch, restores a .backup into the document named by
     its AutoSavedFileList.xml entry - and THAT produces a proper new version of the real lineage,
     which is what the user ultimately wants. This module can STAGE that (copy the blob into
     CrashRecovery and write the manifest entry pointing at the verified SourceFile). It is marked
     experimental because the claim "a hand-authored manifest entry makes Fusion restore into the
     real lineage as a new version" is NOT yet verified live; until it is, the UI must not promise
     it, and staging requires the user to confirm the exact target first.

WHY UPLOAD IS NOT A ROUTE
     Live-verified in this repo: DataFolder.uploadFile into a folder that already holds a same-named
     file FORKS a second lineage (two files, both version 1) rather than adding a version. So
     uploading a recovered .f3d does NOT "restore as the latest version" - it creates a duplicate.
     That is exactly the manual mistake this feature exists to prevent, so upload is deliberately
     absent.

THE CONFIRMATION GATE
     Both routes that touch the real document go through recovery_index.verify_target first, which
     REFUSES on anything short of a lineage-URN match. A name match is never enough - Fusion permits
     duplicate document names. The verdict's per-field evidence is meant to be shown to the user.
"""

import os
import traceback

import adsk.core
import adsk.fusion

from ...lib import fusion360utils as futil
from . import recovery_index

app = adsk.core.Application.get()


class RestoreOutcome:
    """Result of a restore action, reported honestly (never a bare bool)."""

    def __init__(self, ok, document=None, reason='', verdict=None):
        self.ok = ok
        self.document = document
        self.reason = reason
        self.verdict = verdict          # the MatchVerdict, so the caller can show the evidence


def import_to_new_document(archive_path) -> RestoreOutcome:
    """Open an archived autosave as a NEW, unsaved document. The safe default - touches nothing else.

    The archived .backup is a Fusion archive; ImportManager reads it as an f3d. The returned
    document is unsaved and unrelated to any lineage, so the user can inspect it and choose where it
    goes. Never raises.
    """
    try:
        if not os.path.exists(archive_path):
            return RestoreOutcome(False, reason=f'archive not found: {archive_path}')
        import_mgr = app.importManager
        options = import_mgr.createFusionArchiveImportOptions(archive_path)
        document = import_mgr.importToNewDocument(options)
        if document is None:
            return RestoreOutcome(False, reason='ImportManager returned no document')
        return RestoreOutcome(True, document=document,
                              reason='opened the recovered content as a new, unsaved document')
    except Exception:
        futil.log('Backup restore (import to new doc) failed\n' + traceback.format_exc())
        return RestoreOutcome(False, reason='import raised - see Text Commands log')


def confirm_target(sidecar_bytes, target_lineage_urn=None, target_name=None,
                   target_folder_urn=None, target_version=None):
    """Confirm an archive's ._xx identity against an intended target. Returns a MatchVerdict.

    Thin adapter over recovery_index so a caller with the sidecar bytes in hand does not need to
    know the parse/verify split. Refuses (verdict.ok False) unless a lineage URN was supplied and
    matched.
    """
    identity = recovery_index.parse_sidecar(sidecar_bytes)
    return recovery_index.verify_target(
        identity,
        target_lineage_urn=target_lineage_urn,
        target_name=target_name,
        target_folder_urn=target_folder_urn,
        target_version=target_version,
    )


def resolve_target_identity(target_lineage_urn):
    """Look up the live cloud document for a lineage URN, returning (name, folder_urn) or None.

    Used to show the user WHAT they are about to restore onto, in the app's own words, before any
    action. Defensive: a cloud read can fail or be offline, in which case the caller falls back to
    the identity read from the sidecar. Never raises.
    """
    try:
        data_file = app.data.findFileById(target_lineage_urn)
        if data_file is None:
            return None
        folder = data_file.parentFolder
        folder_urn = folder.id if folder is not None else None
        return (data_file.name, folder_urn)
    except Exception:
        futil.log('Backup restore: could not resolve live target identity\n' + traceback.format_exc())
        return None


def plan_recovery_injection(recovery_dir, source_file, archive_path, recovery_id):
    """Compute the files Fusion's native recovery flow would need, WITHOUT writing them (pure).

    Returns a dict describing:
      - blob_dest: where the .backup copy must land inside CrashRecovery
      - manifest_id: the ID_<hex> element name for AutoSavedFileList.xml
      - source_file: the cached-design path the entry must point at (already verified by the caller)

    Kept pure and separate so the exact injection can be reviewed and tested without a Fusion
    session and without writing into Fusion's live recovery folder. Writing it, and the required
    'Fusion must be closed' handling, is the caller's job - and is gated behind the confirmation
    verdict and an explicit experimental opt-in.
    """
    blob_name = f'{recovery_id}.backup'
    return {
        'blob_source': archive_path,
        'blob_dest': os.path.join(recovery_dir, blob_name),
        'manifest_id': f'ID_{recovery_id}',
        'source_file': source_file,
        'recovery_path': os.path.join(recovery_dir, blob_name),
        'experimental': True,
        'note': (
            'EXPERIMENTAL: writes into Fusion CrashRecovery so Fusion restores this on next launch. '
            'Fusion must be CLOSED while these files are written or it will overwrite them on exit. '
            'That a hand-authored manifest entry restores into the real lineage as a new version is '
            'not yet verified - confirm the result before relying on it.'
        ),
    }
