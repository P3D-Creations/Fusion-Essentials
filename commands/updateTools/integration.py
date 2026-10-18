# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Buttons in Fusion's NATIVE operation dialog, through the hidden adsk.cam.SandvikIntegration API.

WHAT THE API IS
    Fusion lets one integration (written for Sandvik CoroPlus) show up to five buttons in the Setup
    and Operation dialogs. Before a dialog opens, preIntegrationEvent asks which to show (five
    boolean flags on the args, all False by default); a click fires integrationEvent with an action
    string and the dialog's Setup/Operation. Fusion draws the buttons with ITS OWN fixed Sandvik
    wording - we cannot label them. The family is hidden and not officially supported, so every
    call is guarded: if it is missing, one line is logged and Tool Sync works without the buttons.

WHAT WE CLAIM
    Only for an Operation dialog, two slots. Fusion draws them as "Select Assembly..." and "Get
    Cutting Data", each under "Powered by CoroPlus" - its fixed text, which an add-in cannot change.
    Select Assembly... opens Update Tool from Library (mode pull) for that operation; Get Cutting
    Data opens Save Preset (the operation's cutting values into its tool's preset). We only ever SET our
    two flags to True and never write False, so another add-in on this API keeps the flags it set.
    The palette is modeless and nothing is written until the user selects Apply on the page.

The pure decisions (which flags, which mode) are module functions and are unit-tested.
"""

import adsk.cam

#: The five flags SandvikPreIntegrationEventArgs carries, in the stubs' order.
SLOT_FLAGS = ('showSetMaterial', 'showSelectToolAssembly', 'showEditToolAssembly',
              'showGetToolRecommendation', 'showGetCuttingData')
#: The slots Tool Sync uses, and the Tool Sync mode each click opens (Select Assembly... ->
#: Update Tool from Library, Get Cutting Data -> Save Preset).
CLAIMED_FLAGS = ('showSelectToolAssembly', 'showGetCuttingData')
ACTION_MODES = {'selectAssembly': 'pull', 'getCuttingData': 'preset'}
OPERATION_TYPE = 'adsk::cam::Operation'

_handlers = []          # [(event, handler)] - the callbacks die if these are not referenced
_hooks = {'open': None, 'enabled': None, 'log': None}


def object_type(obj):
    """The runtime type string of an adsk object ('adsk::cam::Operation'), or '' when unreadable."""
    for read in (lambda: obj.objectType, lambda: obj.classType()):
        try:
            value = read()
            if isinstance(value, str) and value:
                return value
        except Exception:
            continue
    return ''


def flags_to_set(context_type, enabled):
    """The flags to switch on for a dialog about to open: ours for an Operation, else none."""
    if not enabled or context_type != OPERATION_TYPE:
        return []
    return list(CLAIMED_FLAGS)


def mode_for(action):
    """'pull' / 'preset' for a click on one of our buttons; None for any other action."""
    return ACTION_MODES.get(str(action or ''))


def operation_preselect(mode, operation_id):
    """The palette preselection a dialog button asks for."""
    return {'mode': mode, 'scope': 'selected', 'operation_ids': [str(operation_id)],
            'source': 'operation_dialog'}


def _log(text):
    log = _hooks['log']
    if log:
        try:
            log(text)
        except Exception:
            pass


def _on_pre_integration(event_args):
    args = adsk.cam.SandvikPreIntegrationEventArgs.cast(event_args)
    enabled = bool(_hooks['enabled']()) if _hooks['enabled'] else False
    for flag in flags_to_set(object_type(args.contextObject), enabled):
        setattr(args, flag, True)


def _on_integration(event_args):
    args = adsk.cam.SandvikIntegrationEventArgs.cast(event_args)
    mode = mode_for(args.action)
    if mode is None:
        return
    context = args.contextObject
    if object_type(context) != OPERATION_TYPE:
        return
    # Reading only: the operation's dialog is still open; the page writes nothing until Apply.
    _hooks['open'](operation_preselect(mode, context.operationId))


def _handler_class(base_name, callback):
    base = getattr(adsk.cam, base_name)

    class _Handler(base):
        def __init__(self):
            super().__init__()

        def notify(self, args):
            try:
                callback(args)
            except Exception as e:
                _log(f'Tool Sync: operation-dialog button failed ({type(e).__name__}: {e})')

    return _Handler


def start(open_palette, enabled, log):
    """Register both handlers. Returns True when the hidden API answered, False (logged) if not.

    open_palette(preselect) opens the Tool Sync page; enabled() reads the setting at each dialog.
    """
    _hooks.update(open=open_palette, enabled=enabled, log=log)
    if _handlers:
        return True
    try:
        integration = adsk.cam.SandvikIntegration.get()
        pairs = ((integration.preIntegrationEvent,
                  _handler_class('SandvikPreIntegrationEventHandler', _on_pre_integration)()),
                 (integration.integrationEvent,
                  _handler_class('SandvikIntegrationEventHandler', _on_integration)()))
        for event, handler in pairs:
            if not event.add(handler):
                raise RuntimeError('event.add returned False')
            _handlers.append((event, handler))
        return True
    except Exception as e:
        _log('Tool Sync: operation-dialog buttons unavailable - the hidden SandvikIntegration API '
             f'did not answer ({type(e).__name__}: {e}); use the right-click entries instead')
        stop()
        return False


def stop():
    """Remove both handlers from their events, then drop the references."""
    while _handlers:
        event, handler = _handlers.pop()
        try:
            event.remove(handler)
        except Exception as e:
            _log(f'Tool Sync: could not remove an operation-dialog handler ({e})')
