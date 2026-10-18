# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Auto-update: check GitHub for a newer release at startup, and a Check for Updates button.

The network and file work lives in updater.py (pure, tested). This module is the Fusion wiring:
    - the check, download and unpack run on a WORKER thread, so Fusion never waits on the network;
    - the result comes back through a custom event, because only the main thread may show UI or
      log: the worker never calls futil.log or app.log, it hands its messages back with the result;
    - one lock file covers a check and an install, so two checks never stage into one folder;
    - the last-check time is saved only when a check finished, so a failed one is retried;
    - nothing is ever installed without the user's say-so unless they chose "Install automatically";
    - a startup check is quiet when there is nothing to do; the button always reports its result.

The 'mode' setting (Settings > Updates):
    Ask before installing   (default) a newer release is downloaded, then the user is asked.
    Install automatically   it is installed and the user is told once.
    Off                     no startup check; the button still works.
"""

import json
import os
import threading
import time
import traceback

import adsk.core

from ...lib import fusion360utils as futil
from ... import config
from ... import shared_state
from ..genPanels import entry as genPanels
from . import updater

app = adsk.core.Application.get()
ui = app.userInterface

CMD_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_autoUpdate'
CMD_NAME = 'Updates'
CMD_Description = 'Check GitHub for a newer Fusion-Essentials release and install it.'
BUTTON_ID = f'{config.COMPANY_NAME}_{config.ADDIN_NAME}_checkForUpdates'
BUTTON_NAME = 'Check for Updates'
ICON_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', '')

MODE_ASK = 'Ask before installing'
MODE_AUTO = 'Install automatically'
MODE_OFF = 'Off'
DEFAULT_SETTINGS = {
    'mode': {
        'type': 'dropdown',
        'label': 'When a new version is released',
        'options': [MODE_ASK, MODE_AUTO, MODE_OFF],
        'default': MODE_ASK,
    },
}
shared_state.load_settings_init(CMD_ID, CMD_NAME, DEFAULT_SETTINGS, ICON_FOLDER)

#: A startup check runs at most this often; the button ignores it.
CHECK_EVERY_S = 12 * 3600
STATE_FILE = os.path.join(shared_state.get_settings_directory(), 'UpdateState.json')
LOCK_FILE = os.path.join(shared_state.get_settings_directory(), 'UpdateCheck.lock')

#: <addin root> - this file is <root>/commands/autoUpdate/entry.py.
ADDIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_EVENT_ID = f'{CMD_ID}_result'
_custom_event = None
local_handlers = []
#: Handlers of one button click's command; released when that command is destroyed.
_click_handlers = []
#: Messages a worker could not hand back with a result; logged on the next main-thread call.
_pending_logs = []


# --------------------------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------------------------- #
def start():
    global _custom_event
    try:
        app.unregisterCustomEvent(_EVENT_ID)            # reload safety; harmless if absent
    except Exception:
        pass
    _custom_event = app.registerCustomEvent(_EVENT_ID)
    futil.add_handler(_custom_event, _on_result, local_handlers=local_handlers)

    button = ui.commandDefinitions.itemById(BUTTON_ID) or ui.commandDefinitions.addButtonDefinition(
        BUTTON_ID, BUTTON_NAME, CMD_Description, ICON_FOLDER)
    futil.add_handler(button.commandCreated, _button_created, local_handlers=local_handlers)
    genPanels.add_command_control(button, is_promoted=False, cam=True)

    if _mode() != MODE_OFF and _due():
        _check(manual=False)


def stop():
    genPanels.remove_command_control(BUTTON_ID, cam=True)
    button = ui.commandDefinitions.itemById(BUTTON_ID)
    if button:
        button.deleteMe()
    try:
        app.unregisterCustomEvent(_EVENT_ID)
    except Exception:
        pass
    local_handlers.clear()
    _click_handlers.clear()


# --------------------------------------------------------------------------------------------- #
# The check (worker thread: no futil.log, app.log or other adsk call here)
# --------------------------------------------------------------------------------------------- #
def _check(manual):
    _flush_pending_logs()
    threading.Thread(target=_worker, args=(manual,), daemon=True, name='FE-UpdateCheck').start()


def _worker(manual):
    result = {'manual': manual, 'logs': []}
    try:
        with updater.exclusive(LOCK_FILE) as held:
            if held:
                run_check(result, manual)
            else:
                result['kind'] = 'busy'
    except OSError as e:
        result.update(kind='error', error=f'the update lock {LOCK_FILE} could not be taken ({e})')
    try:
        app.fireCustomEvent(_EVENT_ID, json.dumps(result))
    except Exception:
        message = f'{CMD_NAME}: the update check result could not be delivered: {result}'
        print(message)
        _pending_logs.append(message)


def run_check(result, manual, now=time.time):
    """Fill 'result' with one check's outcome; last_check is saved only when the check finished."""
    try:
        local = updater.installed_version(ADDIN_ROOT)
        release = updater.latest_release()
        result['local'] = local
        if release is None:
            result['kind'] = 'none'
        elif not updater.is_newer(release['version'], local):
            result.update(kind='current', version=release['version'])
        else:
            result.update(kind='newer', version=release['version'], page=release['page'],
                          notes=release['notes'][:600])
            blocker = updater.self_update_blocker(ADDIN_ROOT)
            if blocker:
                result['blocker'] = blocker
            elif not manual and updater.load_state(STATE_FILE).get('skipped') == release['version']:
                result['kind'] = 'skipped'
            else:
                updater.stage(updater.http_get(release['zip_url']), ADDIN_ROOT)
                result['staged'] = True
    except Exception as e:
        result.update(kind='error', error=str(e))
        result['logs'].append(f'{CMD_NAME}: check failed\n' + traceback.format_exc())
        return result
    problem = updater.save_state(STATE_FILE, last_check=now())
    if problem:
        result['logs'].append(f'{CMD_NAME}: {problem}')
    return result


def _flush_pending_logs():
    while _pending_logs:
        futil.log(_pending_logs.pop(0), force_console=True)


# --------------------------------------------------------------------------------------------- #
# The result (main thread)
# --------------------------------------------------------------------------------------------- #
def _on_result(args: adsk.core.CustomEventArgs):
    try:
        _flush_pending_logs()
        result = json.loads(args.additionalInfo or '{}')
        for line in result.get('logs') or []:
            futil.log(line)
        manual, kind = result.get('manual', False), result.get('kind')
        title = 'Fusion-Essentials updates'
        local = result.get('local') or 'unknown'

        if kind == 'newer' and result.get('staged'):
            _offer_install(result, title)
            return
        if kind == 'newer':
            message = (f"Fusion-Essentials {result['version']} is available (you have {local}), but "
                       f"it cannot be installed automatically: {result.get('blocker', '')}")
        elif kind == 'current':
            message = f'Fusion-Essentials is up to date ({local}).'
        elif kind == 'none':
            message = 'No Fusion-Essentials releases have been published yet.'
        elif kind == 'skipped':
            message = f"Fusion-Essentials {result.get('version')} was skipped earlier."
        elif kind == 'busy':
            message = 'An update check or install is already running. Try again in a moment.'
        else:
            message = f"Could not check for updates: {result.get('error', 'unknown error')}"

        futil.log(f'{CMD_NAME}: {message}', force_console=manual)
        if manual:
            ui.messageBox(message, title)
    except Exception:
        futil.handle_error(f'{CMD_NAME}._on_result')


def _offer_install(result, title):
    version, local = result['version'], result.get('local') or 'unknown'
    notes = f"\n\nWhat's new:\n{result['notes']}" if result.get('notes') else ''
    if _mode() == MODE_AUTO:
        _install(version, title, announce=True)
        return
    answer = ui.messageBox(
        f'Fusion-Essentials {version} is ready to install (you have {local}).{notes}\n\n'
        'Yes - install now (takes effect when Fusion restarts, or after Reload All Add-ins)\n'
        'No - ask again next time\n'
        'Cancel - skip this version',
        title, adsk.core.MessageBoxButtonTypes.YesNoCancelButtonType,
        adsk.core.MessageBoxIconTypes.InformationIconType)
    if answer == adsk.core.DialogResults.DialogYes:
        _install(version, title, announce=True)
        return
    if answer == adsk.core.DialogResults.DialogCancel:
        _save_state(skipped=version)
    try:
        with updater.exclusive(LOCK_FILE) as held:
            if held:                    # a running check is about to replace the staging anyway
                _discard_staging()
    except OSError:
        futil.log(f'{CMD_NAME}: the staged download was kept; the update lock was unavailable.')


def _install(version, title, announce):
    try:
        with updater.exclusive(LOCK_FILE) as held:
            message = install_message(version, held)
    except OSError as e:
        message = (f'Fusion-Essentials {version} was not installed: the update lock {LOCK_FILE} '
                   f'could not be taken ({e}). Nothing was changed.')
    futil.log(f'{CMD_NAME}: {message}', force_console=True)
    if announce:
        ui.messageBox(message, title)


def install_message(version, held):
    """Swap the staged release in (when the lock is held) and say exactly what happened."""
    if not held:
        return (f'Fusion-Essentials {version} was not installed: an update check is running. '
                'Nothing was changed. Try again in a moment.')
    try:
        previous = updater.swap_in(ADDIN_ROOT)
    except updater.InstallError as e:
        _discard_staging()
        return f'Fusion-Essentials {version} was not installed. {e}'
    except Exception as e:
        _discard_staging()
        return (f'Fusion-Essentials {version} was not installed ({type(e).__name__}: {e}). Check '
                f'the add-in folder {ADDIN_ROOT}.')
    return (f'Fusion-Essentials {version} is installed. Restart Fusion (or click Reload All '
            f'Add-ins) to start using it. The replaced version was kept at {previous}.')


def _discard_staging():
    import shutil
    shutil.rmtree(ADDIN_ROOT.rstrip('/\\') + '.staging', ignore_errors=True)


# --------------------------------------------------------------------------------------------- #
# The button
# --------------------------------------------------------------------------------------------- #
def _button_created(args: adsk.core.CommandCreatedEventArgs):
    # No inputs, so Fusion runs it on the click; the check reports back through the custom event.
    futil.add_handler(args.command.execute, lambda _a: _check(manual=True),
                      local_handlers=_click_handlers)
    futil.add_handler(args.command.destroy, lambda _a: _click_handlers.clear(),
                      local_handlers=_click_handlers)


# --------------------------------------------------------------------------------------------- #
# Settings and state
# --------------------------------------------------------------------------------------------- #
def _mode():
    try:
        return shared_state.load_settings(CMD_ID).get('mode', {}).get('default', MODE_ASK)
    except Exception:
        return MODE_ASK


def _save_state(**changes):
    """Main thread only: write the state file and log a failure."""
    problem = updater.save_state(STATE_FILE, **changes)
    if problem:
        futil.log(f'{CMD_NAME}: {problem}')


def _due():
    return updater.is_due(updater.load_state(STATE_FILE), CHECK_EVERY_S, time.time())
