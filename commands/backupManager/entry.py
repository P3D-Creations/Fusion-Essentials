# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Backup Manager command: snapshot Fusion config, archive autosaves, force-save, export on close.

This module is the Fusion-side wiring only. Every decision it makes is delegated to the pure,
tested modules (paths, config_snapshot, recovery_index, retention, save_policy); every recurring
action runs on the main thread through scheduler.PeriodicScheduler. What lives here is: the command
button + dialog, the settings, the document-event handlers, and the tick that ties them together.

SETTINGS SPLIT (the shared dialog only renders checkbox/dropdown - see settings_store.py)
    Recurring-behaviour toggles live in the shared Settings dialog under a 'Backup Manager' tab.
    The backup FOLDER path lives in this module's own JSON side-file (settings_store) and is edited
    through this command's dialog, because a path would crash the shared dialog.

EVERY HANDLER IS DEFENSIVE
    documentSaving/documentClosing run inside Fusion's own callbacks mid-operation; a raise there
    can destabilise the session (verified live in updateDocSettings). So every handler body is
    wrapped and never raises. The tick likewise logs and continues rather than letting one bad
    document stop the schedule.
"""

import os
import time
import traceback

import adsk.core
import adsk.fusion

from ...lib import fusion360utils as futil
from .. import dialog_size
from ... import config
from ... import shared_state
from ..genPanels import entry as genPanels
from . import paths as _paths
from . import config_snapshot
from . import recovery_index
from . import retention
from . import save_policy
from . import settings_store
from . import doc_export
from . import scheduler as _scheduler

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_backupManager'
CMD_NAME = 'Backup Manager'
CMD_Description = (
    'Back up Fusion preferences and CAM defaults, archive autosave recovery files, force periodic '
    'saves, and export local .f3d copies of your designs.'
)
IS_PROMOTED = True

WORKSPACE_ID = 'FusionSolidEnvironment'
PANEL_ID = config.tools_panel_id
COMMAND_BESIDE_ID = ''

ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

# This module's settings tab (separate from the FEATURE_ENABLEMENT checkbox that gates the module).
SETTINGS_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_Backup'

DEFAULT_SETTINGS = {
    'archive_autosaves': {
        'type': 'checkbox',
        'label': 'Archive autosave/recovery files periodically',
        'default': False,
    },
    'archive_interval_min': {
        'type': 'dropdown',
        'label': 'Autosave archive + watchdog interval (minutes)',
        'options': ['5', '10', '15', '30', '60'],
        'default': '15',
    },
    'keep_versions': {
        'type': 'dropdown',
        'label': 'Archived autosave versions to keep per document',
        # 'auto' is the age-tiered policy tuned by the four 'Auto retention' knobs below; a number
        # is a flat count; 'all' never prunes. See retention.py for what each one decides.
        'options': ['auto', '5', '10', '20', '50', 'all'],
        'default': 'auto',
    },
    'tier_keep_all_days': {
        'type': 'dropdown',
        'label': 'Auto retention: keep every copy for this many days',
        'options': ['1', '3', '7', '14'],
        'default': '3',
    },
    'tier_month_copies': {
        'type': 'dropdown',
        'label': 'Auto retention: copies kept from 3 days to 1 month old',
        'options': ['4', '8', '12', '16'],
        'default': '8',
    },
    'tier_year_copies': {
        'type': 'dropdown',
        'label': 'Auto retention: copies kept from 1 month to 1 year old',
        'options': ['1', '2', '3', '4', '6'],
        'default': '2',
    },
    'tier_forever_copies': {
        'type': 'dropdown',
        'label': 'Auto retention: copies kept forever (over 1 year old)',
        'options': ['1', '2', '4', '8'],
        'default': '4',
    },
    'force_save': {
        'type': 'checkbox',
        'label': 'Force a save when a modified document goes too long unsaved',
        'default': False,
    },
    'force_save_after_min': {
        'type': 'dropdown',
        'label': 'Force save after this many minutes unsaved (0 = off)',
        'options': ['0', '15', '30', '60', '120'],
        'default': '30',
    },
    'export_on_close': {
        'type': 'checkbox',
        'label': 'Export a local .f3d when a document closes (may add a delay on close)',
        'default': False,
    },
    'export_on_save': {
        'type': 'checkbox',
        'label': 'Also export a local .f3d on every save',
        'default': False,
    },
    'snapshot_cam': {
        'type': 'checkbox',
        'label': 'Include CAM defaults in configuration snapshots',
        'default': True,
    },
    'snapshot_layout': {
        'type': 'checkbox',
        'label': 'Include window/palette layout in configuration snapshots',
        'default': True,
    },
}

# How the Settings dialog groups and labels these (commands/settings/layout.plan_sections): short
# labels that fit Fusion's label column, the detail in a note underneath.
SETTINGS_SECTIONS = [
    ('Autosave archive', [
        ('archive_autosaves', 'Archive autosave files'),
        ('archive_interval_min', 'Check every (minutes)'),
    ]),
    ('Retention', [
        ('keep_versions', 'Versions kept per document',
         'Auto keeps recent copies dense and thins older ones by age; the newest 3 copies of a '
         'document always survive. A number keeps that many; "all" never deletes.'),
        ('tier_keep_all_days', 'Auto: keep every copy (days)'),
        ('tier_month_copies', 'Auto: 3 days - 1 month'),
        ('tier_year_copies', 'Auto: 1 month - 1 year'),
        ('tier_forever_copies', 'Auto: older than 1 year'),
    ]),
    ('Forced save', [
        ('force_save', 'Force save when unsaved too long'),
        ('force_save_after_min', 'After (minutes, 0 = off)'),
    ]),
    ('Local .f3d export', [
        ('export_on_close', 'Export when a document closes', 'This can add a short delay on close.'),
        ('export_on_save', 'Export on every save'),
    ]),
    ('Configuration snapshots', [
        ('snapshot_cam', 'Include CAM defaults'),
        ('snapshot_layout', 'Include window/palette layout'),
    ]),
]

shared_state.load_settings_init(SETTINGS_ID, CMD_NAME, DEFAULT_SETTINGS, ICON_FOLDER)

local_handlers = []

# Module state. All access is on the main thread (event handlers + scheduler tick both marshal
# there), so a plain dict needs no lock.
_scheduler_instance = None
#: creationId -> {'last_saved_at', 'last_autosaved_at', 'first_seen_dirty_at'} in monotonic seconds.
_doc_clocks = {}
#: recovery ids already archived this session, so a tick does not re-copy an unchanged autosave.
_archived_ids = set()


# ---------------------------------------------------------------------------
# Settings access
# ---------------------------------------------------------------------------
def _settings() -> dict:
    """Current shared-settings values for this module, defensively (defaults on any read failure)."""
    try:
        return shared_state.load_settings(SETTINGS_ID)
    except Exception:
        return {k: v for k, v in DEFAULT_SETTINGS.items()}


def _flag(settings, key) -> bool:
    try:
        return bool(settings.get(key, {}).get('default', DEFAULT_SETTINGS[key]['default']))
    except Exception:
        return bool(DEFAULT_SETTINGS[key]['default'])


def _choice(settings, key) -> str:
    try:
        return str(settings.get(key, {}).get('default', DEFAULT_SETTINGS[key]['default']))
    except Exception:
        return str(DEFAULT_SETTINGS[key]['default'])


def _tiered_policy(settings):
    """Build the tiered-retention policy from the four settings knobs.

    Each value is handed over raw: retention.normalize_tiered_policy falls back per-knob, so one
    unreadable dropdown cannot silently re-tune the other three.
    """
    return retention.normalize_tiered_policy({
        'keep_all_days': _choice(settings, 'tier_keep_all_days'),
        'month_copies': _choice(settings, 'tier_month_copies'),
        'year_copies': _choice(settings, 'tier_year_copies'),
        'forever_copies': _choice(settings, 'tier_forever_copies'),
    })


def _snapshot_categories(settings) -> list:
    """Which snapshot categories are enabled. Preferences and add-ins are always included."""
    categories = [_paths.PREFERENCES, _paths.ADDINS]
    if _flag(settings, 'snapshot_cam'):
        categories.append(_paths.CAM)
    if _flag(settings, 'snapshot_layout'):
        categories.append(_paths.LAYOUT)
    return categories


def _tick_interval_seconds() -> float:
    """Seconds between scheduler ticks, from the archive interval, or 0 when nothing needs ticking.

    The tick drives both autosave archiving and the force-save watchdog, so it runs whenever EITHER
    is enabled; when both are off it returns 0 and the scheduler idles.
    """
    settings = _settings()
    if not _flag(settings, 'archive_autosaves') and not _flag(settings, 'force_save'):
        return 0.0
    try:
        return max(60.0, float(_choice(settings, 'archive_interval_min')) * 60.0)
    except (TypeError, ValueError):
        return 15 * 60.0


# ---------------------------------------------------------------------------
# Add-in lifecycle
# ---------------------------------------------------------------------------
def start():
    global _scheduler_instance

    # Make sure the side-file and the backup folder exist so the first snapshot has somewhere to go.
    cfg = settings_store.load()
    settings_store.save(cfg)
    _safe_makedirs(cfg.get('backup_location'))

    cmd_def = ui.commandDefinitions.addButtonDefinition(CMD_ID, CMD_NAME, CMD_Description, ICON_FOLDER)
    futil.add_handler(cmd_def.commandCreated, command_created)
    # Backup Manager is workspace-agnostic: place it in Design AND Manufacture.
    genPanels.add_command_control(cmd_def, is_promoted=IS_PROMOTED, cam=True)

    # Document-level handlers (global list; cleared by the add-in's own stop()).
    futil.add_handler(app.documentSaved, _on_document_saved)
    futil.add_handler(app.documentClosing, _on_document_closing)

    # The periodic worker; interval is read fresh each tick so a settings change needs no restart.
    _scheduler_instance = _scheduler.PeriodicScheduler(
        callback=_on_tick, interval_getter=_tick_interval_seconds, name='FE-Backup-Scheduler')
    _scheduler_instance.start()


def stop():
    global _scheduler_instance
    try:
        if _scheduler_instance is not None:
            _scheduler_instance.stop()
            _scheduler_instance = None
    except Exception:
        futil.handle_error(f'{CMD_NAME}.stop.scheduler')

    genPanels.remove_command_control(CMD_ID, cam=True)
    command_definition = ui.commandDefinitions.itemById(CMD_ID)
    if command_definition:
        command_definition.deleteMe()


# ---------------------------------------------------------------------------
# Command dialog
# ---------------------------------------------------------------------------
_INPUT_LOCATION = 'backup_location_display'
_INPUT_CHANGE_LOCATION = 'change_location'
_INPUT_BACKUP_NOW = 'backup_config_now'
_INPUT_ARCHIVE_NOW = 'archive_autosaves_now'
_INPUT_OPEN_FOLDER = 'open_backup_folder'
_INPUT_STATUS = 'status_text'


def command_created(args: adsk.core.CommandCreatedEventArgs):
    try:
        cmd = args.command
        dialog_size.apply(cmd, 560, 560)
        # This dialog only triggers side-effecting buttons; there is nothing to "OK-apply", so the
        # OK button is hidden and each button acts immediately via inputChanged.
        cmd.isOKButtonVisible = False
        futil.add_handler(cmd.inputChanged, command_input_changed, local_handlers=local_handlers)
        futil.add_handler(cmd.destroy, command_destroy, local_handlers=local_handlers)

        cfg = settings_store.load()
        inputs = cmd.commandInputs

        location = inputs.addStringValueInput(_INPUT_LOCATION, 'Backup folder',
                                              cfg.get('backup_location', ''))
        location.isReadOnly = True

        inputs.addBoolValueInput(_INPUT_CHANGE_LOCATION, 'Change backup folder...', False, '', False)
        inputs.addBoolValueInput(_INPUT_OPEN_FOLDER, 'Open backup folder', False, '', False)
        inputs.addBoolValueInput(_INPUT_BACKUP_NOW, 'Back up configuration now', False, '', False)
        inputs.addBoolValueInput(_INPUT_ARCHIVE_NOW, 'Archive autosaves now', False, '', False)

        status = inputs.addTextBoxCommandInput(_INPUT_STATUS, '', _status_summary(cfg), 4, True)
        status.isFullWidth = True
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_created')


def command_input_changed(args: adsk.core.InputChangedEventArgs):
    try:
        changed = args.input
        inputs = args.inputs
        if changed.id == _INPUT_CHANGE_LOCATION and changed.value:
            _pick_backup_folder(inputs)
            changed.value = False
        elif changed.id == _INPUT_OPEN_FOLDER and changed.value:
            _open_backup_folder()
            changed.value = False
        elif changed.id == _INPUT_BACKUP_NOW and changed.value:
            _do_config_backup(inputs)
            changed.value = False
        elif changed.id == _INPUT_ARCHIVE_NOW and changed.value:
            _do_archive_autosaves(inputs)
            changed.value = False
    except Exception:
        futil.handle_error(f'{CMD_NAME}.command_input_changed')


def command_destroy(args: adsk.core.CommandEventArgs):
    global local_handlers
    local_handlers = []


def _pick_backup_folder(inputs):
    dialog = ui.createFolderDialog()
    dialog.title = 'Choose the Backup Manager folder'
    cfg = settings_store.load()
    dialog.initialDirectory = cfg.get('backup_location', '')
    if dialog.showDialog() == adsk.core.DialogResults.DialogOK:
        cfg['backup_location'] = dialog.folder
        settings_store.save(cfg)
        _safe_makedirs(cfg['backup_location'])
        inputs.itemById(_INPUT_LOCATION).value = cfg['backup_location']
        _set_status(inputs, _status_summary(cfg))


def _open_backup_folder():
    cfg = settings_store.load()
    location = cfg.get('backup_location', '')
    if location and os.path.isdir(location):
        # Reveal in the OS file browser without importing subprocess policy here.
        try:
            os.startfile(location)          # noqa: S606 - user-initiated, opens their own folder
        except Exception:
            futil.handle_error(f'{CMD_NAME}._open_backup_folder')


def _do_config_backup(inputs):
    cfg = settings_store.load()
    settings = _settings()
    result = _run_config_snapshot(cfg, settings)
    _set_status(inputs, result)


def _do_archive_autosaves(inputs):
    cfg = settings_store.load()
    settings = _settings()
    result = _archive_autosaves(cfg, settings)
    _set_status(inputs, result)


def _set_status(inputs, text):
    box = inputs.itemById(_INPUT_STATUS)
    if box:
        box.text = text


def _status_summary(cfg) -> str:
    settings = _settings()
    lines = [f'Backup folder: {cfg.get("backup_location", "(not set)")}']
    lines.append('Autosave archiving: '
                 + ('ON, every ' + _choice(settings, 'archive_interval_min') + ' min'
                    if _flag(settings, 'archive_autosaves') else 'OFF'))
    lines.append('Retention: ' + retention.plan_retention(
        [], _choice(settings, 'keep_versions'), policy=_tiered_policy(settings)).reason)
    lines.append('Force save: '
                 + ('after ' + _choice(settings, 'force_save_after_min') + ' min'
                    if _flag(settings, 'force_save') else 'OFF'))
    lines.append('Export .f3d on close: ' + ('ON' if _flag(settings, 'export_on_close') else 'OFF'))
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Actions (run on the main thread: from a button or from the tick)
# ---------------------------------------------------------------------------
def _run_config_snapshot(cfg, settings) -> str:
    """Take one configuration snapshot into a timestamped folder. Returns a status line."""
    try:
        user_id = _safe_user_id()
        appdata = os.environ.get('APPDATA', '')
        localappdata = os.environ.get('LOCALAPPDATA', '')
        items = _paths.snapshot_items(appdata, localappdata, user_id)
        items = _paths.items_for_categories(items, _snapshot_categories(settings))

        stamp = _timestamp()
        dest = os.path.join(cfg['backup_location'], 'config', stamp)
        result = config_snapshot.take_snapshot(
            items, dest, user_id=user_id, taken_at=stamp,
            fusion_version=_safe_version(), label='manual')
        msg = (f'Configuration snapshot written: {len(result.captured)} file(s), '
               f'{len(result.missing)} not present')
        if result.failed:
            msg += f', {len(result.failed)} FAILED (see log)'
        futil.log(f'{CMD_NAME}: {msg} -> {dest}', force_console=True)
        return msg + f'\n{dest}'
    except Exception:
        futil.handle_error(f'{CMD_NAME}._run_config_snapshot')
        return 'Configuration snapshot failed - see Text Commands log'


def _archive_autosaves(cfg, settings) -> str:
    """Copy new autosave recovery files into the backup folder and prune per the retention policy.

    Each archived .backup is stored with a copy of its identity sidecar so a later restore can prove
    which document it belongs to. Returns a status line.
    """
    try:
        user_id = _safe_user_id()
        localappdata = os.environ.get('LOCALAPPDATA', '')
        manifest_path = _paths.recovery_manifest_path(localappdata, user_id)
        if not os.path.exists(manifest_path):
            return 'No crash-recovery manifest found - nothing to archive yet'

        with open(manifest_path, 'rb') as handle:
            entries = recovery_index.parse_manifest(handle.read())

        archive_root = os.path.join(cfg['backup_location'], 'autosaves')
        _safe_makedirs(archive_root)

        copied = 0
        for entry in entries:
            if entry.recovery_id in _archived_ids:
                continue
            if _archive_one(entry, archive_root):
                copied += 1
                _archived_ids.add(entry.recovery_id)

        pruned = _prune_autosaves(archive_root, settings)
        msg = f'Archived {copied} new autosave(s)'
        if pruned:
            msg += f', pruned {pruned} old version(s)'
        futil.log(f'{CMD_NAME}: {msg}', force_console=True)
        return msg
    except Exception:
        futil.handle_error(f'{CMD_NAME}._archive_autosaves')
        return 'Autosave archiving failed - see Text Commands log'


def _archive_one(entry, archive_root) -> bool:
    """Copy one recovery blob plus its sidecar into archive_root/<lineage-or-id>/<stamp>/. """
    import shutil
    try:
        if not entry.recovery_path or not os.path.exists(entry.recovery_path):
            return False
        identity = _identity_for_source(entry.source_file)
        group = recovery_index.lineage_of(identity.lineage_urn) if identity else None
        group = group or entry.recovery_id
        stamp = _stamp_from(entry) or _timestamp()
        dest_dir = os.path.join(archive_root, _paths.sanitize_component(group), stamp)
        _safe_makedirs(dest_dir)
        shutil.copy2(entry.recovery_path, os.path.join(dest_dir, f'{entry.recovery_id}.f3d'))
        # Store the identity beside the blob so a restore never has to trust the live cache.
        sidecar = _paths.sidecar_path(entry.source_file)
        if os.path.exists(sidecar):
            shutil.copy2(sidecar, os.path.join(dest_dir, 'identity._xx'))
        _write_archive_meta(dest_dir, entry, identity)
        return True
    except Exception:
        futil.log(f'{CMD_NAME}: failed to archive {entry.recovery_id}\n' + traceback.format_exc())
        return False


def _prune_autosaves(archive_root, settings) -> int:
    """Apply the retention policy across archived autosaves; delete what the plan names. Count pruned.

    Every delete is logged with the plan's reason for it BEFORE the delete happens, so a prune that
    later turns out to be wrong can be read back off the log rather than guessed at. Nothing outside
    plan.prune is ever touched.
    """
    import shutil
    try:
        entries = _scan_archived(archive_root)
        plan = retention.plan_retention(
            entries, _choice(settings, 'keep_versions'), policy=_tiered_policy(settings))
        if not plan.prune:
            return 0

        reasons = {d.archive_path: d.reason for d in plan.decisions}
        futil.log(f'{CMD_NAME}: prune policy - {plan.reason}', force_console=True)
        removed = 0
        for archived in plan.prune:
            folder = os.path.dirname(archived.archive_path)
            why = reasons.get(archived.archive_path, 'no reason recorded')
            futil.log(f'{CMD_NAME}: pruning {archived.document_name!r} {folder} - {why}',
                      force_console=True)
            try:
                shutil.rmtree(folder)
                removed += 1
            except Exception:
                futil.log(f'{CMD_NAME}: could not prune {folder}\n' + traceback.format_exc())
        return removed
    except Exception:
        futil.log(f'{CMD_NAME}: prune failed\n' + traceback.format_exc())
        return 0


def _run_force_save(settings):
    """The force-save watchdog: save documents that have gone too long modified. Main thread only."""
    if not _flag(settings, 'force_save'):
        return
    threshold = _choice(settings, 'force_save_after_min')
    now = time.monotonic()
    busy, detail = _fusion_busy()
    try:
        documents = app.documents
    except Exception:
        return
    for i in range(documents.count):
        doc = documents.item(i)
        state = _observe_document(doc, now)
        if state is None:
            continue
        decision = save_policy.decide(state, now, threshold, fusion_busy=busy, busy_detail=detail)
        if decision.action == save_policy.ACTION_SAVE:
            _force_save_document(doc, state)
        elif decision.action in (save_policy.ACTION_DEFER, save_policy.ACTION_REFUSE):
            futil.log(f'{CMD_NAME}: {decision.reason}')


def _force_save_document(doc, state):
    """Save one document and verify the modified flag actually cleared."""
    try:
        before = _safe(lambda: doc.isModified, True)
        returned = doc.save('Forced save by Backup Manager (document went too long unsaved)')
        after = _safe(lambda: doc.isModified, True)
        ok, message = save_policy.verify_saved(before, after, returned)
        futil.log(f'{CMD_NAME}: force save of {state.name!r} - {message}', force_console=True)
        if ok:
            key = state.key
            clock = _doc_clocks.setdefault(key, {})
            clock['last_saved_at'] = time.monotonic()
            clock['first_seen_dirty_at'] = None
    except Exception:
        futil.log(f'{CMD_NAME}: force save raised for {state.name!r}\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# The tick
# ---------------------------------------------------------------------------
def _on_tick():
    """Runs on the main thread every interval: archive autosaves, then run the save watchdog."""
    settings = _settings()
    cfg = settings_store.load()
    if _flag(settings, 'archive_autosaves'):
        _archive_autosaves(cfg, settings)
    _run_force_save(settings)


# ---------------------------------------------------------------------------
# Document events
# ---------------------------------------------------------------------------
def _on_document_saved(eventArgs: adsk.core.DocumentEventArgs):
    """Record the save time for the watchdog, and optionally export a local .f3d."""
    try:
        doc = eventArgs.document
        if doc is None:
            return
        key = _safe(lambda: doc.creationId, None)
        if key:
            clock = _doc_clocks.setdefault(key, {})
            clock['last_saved_at'] = time.monotonic()
            clock['first_seen_dirty_at'] = None
        settings = _settings()
        if _flag(settings, 'export_on_save'):
            _export_document(doc, settings)
    except Exception:
        futil.log(f'{CMD_NAME}: _on_document_saved guarded\n' + traceback.format_exc())


def _on_document_closing(eventArgs: adsk.core.DocumentEventArgs):
    """Export a local .f3d on close, if enabled. Runs synchronously inside Fusion's close callback."""
    try:
        settings = _settings()
        if not _flag(settings, 'export_on_close'):
            return
        doc = eventArgs.document
        if doc is None:
            return
        _export_document(doc, settings)
    except Exception:
        futil.log(f'{CMD_NAME}: _on_document_closing guarded\n' + traceback.format_exc())


def _export_document(doc, settings):
    cfg = settings_store.load()
    root = settings_store.export_location(cfg)
    result = doc_export.export_document(doc, root)
    if result.ok:
        futil.log(f'{CMD_NAME}: exported {result.path} ({result.bytes_written} bytes)',
                  force_console=True)
    else:
        futil.log(f'{CMD_NAME}: export skipped/failed - {result.reason}')


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _observe_document(doc, now):
    """Build a save_policy.DocumentState for one open document, or None if it should be ignored."""
    try:
        if doc.objectType != 'adsk::fusion::FusionDocument':
            return None
        key = _safe(lambda: doc.creationId, None)
        if not key:
            return None
        is_modified = _safe(lambda: doc.isModified, False)
        is_saved = _safe(lambda: doc.isSaved, False)
        clock = _doc_clocks.setdefault(key, {})
        if is_modified and clock.get('first_seen_dirty_at') is None:
            clock['first_seen_dirty_at'] = now
        if not is_modified:
            clock['first_seen_dirty_at'] = None
        return save_policy.DocumentState(
            key=key,
            name=_safe(lambda: doc.name, '(unknown)'),
            is_modified=is_modified,
            is_saved=is_saved,
            last_saved_at=clock.get('last_saved_at'),
            last_autosaved_at=clock.get('last_autosaved_at'),
            first_seen_dirty_at=clock.get('first_seen_dirty_at'),
        )
    except Exception:
        return None


def _fusion_busy():
    """(is_busy, detail): whether a command/dialog is currently active, from ui.activeCommand.

    A non-empty activeCommand that is not the neutral idle 'SelectCommand' means the user is inside
    a command - saving then would be unsafe, so the watchdog defers.
    """
    try:
        active = ui.activeCommand
    except Exception:
        return False, ''
    if active and active not in ('SelectCommand', ''):
        return True, f'command {active!r} active'
    return False, ''


def _identity_for_source(source_file):
    sidecar = _paths.sidecar_path(source_file) if source_file else ''
    if sidecar and os.path.exists(sidecar):
        try:
            with open(sidecar, 'rb') as handle:
                return recovery_index.parse_sidecar(handle.read())
        except Exception:
            return None
    return None


def _scan_archived(archive_root):
    """Read archived autosaves back into retention.ArchivedAutosave records for pruning."""
    import json
    records = []
    if not os.path.isdir(archive_root):
        return records
    for group in os.listdir(archive_root):
        group_dir = os.path.join(archive_root, group)
        if not os.path.isdir(group_dir):
            continue
        for stamp in os.listdir(group_dir):
            stamp_dir = os.path.join(group_dir, stamp)
            meta_path = os.path.join(stamp_dir, 'archive_meta.json')
            blob = _first_f3d(stamp_dir)
            if not blob:
                continue
            lineage, name, saved_time, version = None, group, None, None
            if os.path.exists(meta_path):
                try:
                    with open(meta_path, encoding='utf-8') as handle:
                        meta = json.load(handle)
                    lineage = meta.get('lineage_urn')
                    name = meta.get('document_name') or group
                    saved_time = recovery_index.parse_saved_time(meta.get('saved_time'))
                    version = meta.get('version_number')
                except Exception:
                    pass
            records.append(retention.ArchivedAutosave(
                archive_path=blob, lineage_urn=lineage, document_name=name,
                saved_time=saved_time, version_number=version,
                size_bytes=_safe(lambda: os.path.getsize(blob), 0)))
    return records


def _write_archive_meta(dest_dir, entry, identity):
    import json
    meta = {
        'recovery_id': entry.recovery_id,
        'document_name': entry.name,
        'saved_time': entry.saved_time.strftime('%Y%m%dT%H%M%S') if entry.saved_time else '',
        'source_file': entry.source_file,
        'lineage_urn': identity.lineage_urn if identity else None,
        'version_urn': identity.version_urn if identity else None,
        'parent_folder_urn': identity.parent_folder_urn if identity else None,
        'project_name': identity.project_name if identity else None,
        'version_number': identity.file_version if identity else None,
    }
    try:
        with open(os.path.join(dest_dir, 'archive_meta.json'), 'w', encoding='utf-8') as handle:
            json.dump(meta, handle, indent=2)
    except Exception:
        futil.log(f'{CMD_NAME}: could not write archive meta\n' + traceback.format_exc())


def _first_f3d(folder):
    try:
        for name in sorted(os.listdir(folder)):
            if name.lower().endswith('.f3d'):
                return os.path.join(folder, name)
    except OSError:
        pass
    return None


def _stamp_from(entry):
    return entry.saved_time.strftime('%Y%m%dT%H%M%S') if entry.saved_time else None


def _timestamp():
    # Fusion forbids Date.now() in some contexts, but this is plain CPython in the add-in process.
    return time.strftime('%Y%m%dT%H%M%S', time.localtime())


def _safe_user_id():
    try:
        return app.userId or 'UnknownUser'
    except Exception:
        return 'UnknownUser'


def _safe_version():
    try:
        return app.version or ''
    except Exception:
        return ''


def _safe_makedirs(path):
    if not path:
        return
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        futil.log(f'{CMD_NAME}: could not create folder {path}\n' + traceback.format_exc())


def _safe(getter, default):
    try:
        value = getter()
        return value if value is not None else default
    except Exception:
        return default
