# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync's operation-dialog buttons (hidden SandvikIntegration API): which slots are claimed,
what a click opens, and that the handlers are added and removed. adsk is conftest's mock."""

from types import SimpleNamespace

import pytest

from test_tool_sync_core import _load

integration = _load('integration')
OPERATION = SimpleNamespace(objectType='adsk::cam::Operation', operationId=42)
SETUP = SimpleNamespace(objectType='adsk::cam::Setup', operationId=7)


@pytest.fixture
def api(monkeypatch):
    """The hidden API's classes on the mock adsk.cam, with events that record add/remove."""
    cam = integration.adsk.cam
    events = {'pre': SimpleNamespace(added=[], removed=[]), 'click': SimpleNamespace(added=[], removed=[])}
    for ev in events.values():
        ev.add = lambda h, ev=ev: ev.added.append(h) or True
        ev.remove = lambda h, ev=ev: ev.removed.append(h) or True
    monkeypatch.setattr(cam, 'SandvikIntegration', SimpleNamespace(get=lambda: SimpleNamespace(
        preIntegrationEvent=events['pre'], integrationEvent=events['click'])), raising=False)
    monkeypatch.setattr(cam, 'SandvikPreIntegrationEventHandler', object, raising=False)
    monkeypatch.setattr(cam, 'SandvikIntegrationEventHandler', object, raising=False)
    monkeypatch.setattr(cam, 'SandvikPreIntegrationEventArgs', SimpleNamespace(cast=lambda a: a),
                        raising=False)
    monkeypatch.setattr(cam, 'SandvikIntegrationEventArgs', SimpleNamespace(cast=lambda a: a),
                        raising=False)
    yield events
    integration.stop()


class TestSlotDecision:
    def test_an_operation_dialog_gets_exactly_our_two_slots(self):
        assert integration.flags_to_set('adsk::cam::Operation', True) == \
            ['showSelectToolAssembly', 'showGetCuttingData']

    def test_a_setup_dialog_or_the_setting_off_gets_none(self):
        assert integration.flags_to_set('adsk::cam::Setup', True) == []
        assert integration.flags_to_set('adsk::cam::Operation', False) == []
        assert integration.flags_to_set('', True) == []

    def test_only_our_two_actions_open_the_page(self):
        assert integration.mode_for('selectAssembly') == 'pull'
        assert integration.mode_for('getCuttingData') == 'preset'
        for other in ('editAssembly', 'getToolRecommendation', 'setMaterial', None):
            assert integration.mode_for(other) is None

    def test_object_type_falls_back_to_class_type(self):
        def broken():
            raise RuntimeError('no objectType')
        obj = SimpleNamespace(classType=lambda: 'adsk::cam::Operation')
        assert integration.object_type(obj) == 'adsk::cam::Operation'
        assert integration.object_type(SimpleNamespace(classType=broken)) == ''


class TestHandlers:
    def test_pre_handler_sets_only_the_claimed_flags_and_never_writes_false(self, api):
        integration.start(lambda p: None, lambda: True, lambda t: None)
        args = SimpleNamespace(contextObject=OPERATION, showSetMaterial='left alone')
        integration._on_pre_integration(args)
        assert args.showSelectToolAssembly is True and args.showGetCuttingData is True
        assert args.showSetMaterial == 'left alone' and not hasattr(args, 'showEditToolAssembly')
        setup_args = SimpleNamespace(contextObject=SETUP)
        integration._on_pre_integration(setup_args)
        assert vars(setup_args) == {'contextObject': SETUP}

    def test_the_setting_off_claims_nothing(self, api):
        integration.start(lambda p: None, lambda: False, lambda t: None)
        args = SimpleNamespace(contextObject=OPERATION)
        integration._on_pre_integration(args)
        assert vars(args) == {'contextObject': OPERATION}

    def test_a_click_opens_the_page_for_that_operation_and_others_are_ignored(self, api):
        opened = []
        integration.start(opened.append, lambda: True, lambda t: None)
        integration._on_integration(SimpleNamespace(action='selectAssembly', contextObject=OPERATION))
        integration._on_integration(SimpleNamespace(action='getCuttingData', contextObject=OPERATION))
        integration._on_integration(SimpleNamespace(action='editAssembly', contextObject=OPERATION))
        integration._on_integration(SimpleNamespace(action='selectAssembly', contextObject=SETUP))
        assert [(p['mode'], p['operation_ids'], p['source']) for p in opened] == \
            [('pull', ['42'], 'operation_dialog'), ('preset', ['42'], 'operation_dialog')]

    def test_start_adds_both_handlers_and_stop_removes_them(self, api):
        assert integration.start(lambda p: None, lambda: True, lambda t: None) is True
        added = api['pre'].added + api['click'].added
        assert len(added) == 2
        integration.stop()
        assert api['pre'].removed == api['pre'].added and api['click'].removed == api['click'].added
        assert integration._handlers == []

    def test_a_missing_api_is_logged_once_and_never_raises(self, api, monkeypatch):
        def missing():
            raise AttributeError('SandvikIntegration')
        monkeypatch.setattr(integration.adsk.cam, 'SandvikIntegration', SimpleNamespace(get=missing))
        logged = []
        assert integration.start(lambda p: None, lambda: True, logged.append) is False
        assert len(logged) == 1 and 'right-click' in logged[0]
        assert integration._handlers == []
