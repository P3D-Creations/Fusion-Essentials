# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The Settings dialog opens against a real settings file (settings/entry.command_created).

The failure this pins is the whole command, not one icon: every module block stores an ABSOLUTE
img_path, the dialog hands it to Fusion as that tab's resource folder, and Fusion refuses a folder
it cannot find. One refusal raised out of the single try around the tab loop, and the user got
`ui.messageBox('Failed:\\n' + traceback)` instead of any settings at all.

So the real handler is driven here, against a settings file in the shape one is actually found in -
seven module blocks whose img_path names a folder that no longer exists - through a fake Fusion that
enforces the rule that matters: addTabCommandInput REFUSES a resource folder that is not on disk.
The test asserts a tab per module and no message box, and pins that the fake does refuse an
unrepaired path, so a regression here fails rather than passing silently.
"""

import copy
import importlib.util
import json
import os
import sys
import types
from unittest.mock import Mock

import pytest

from conftest import install_mock_adsk

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: The add-in root under a synthetic package name, so the module's relative imports
#: (``from ... import shared_state``, ``from ..genPanels import entry``) resolve to the REAL files
#: without importing commands/__init__.py, which pulls in every command and needs a live Fusion.
_PKG = 'fesettingsdlg'

#: A stored settings file in the shape found on a machine whose add-in folder has moved: valid JSON,
#: every block well formed, and every img_path naming a directory that is not there.
_STALE_ROOT = '/Users/nick/Documents/Github/Fusion Addins/Fusion-Essentials-P3D/commands'
STORED_SETTINGS = {
    "GTF_Fusion-Essentials-P3D_updateDocSettings": {
        "name": "Automatic Import Settings",
        "settings": {
            "option_checkbox": {"type": "checkbox", "label": "Automatically change units",
                                "default": True},
            "units": {"type": "dropdown", "label": "Units",
                      "options": ["in", "mm", "ft", "m", "cm"], "default": "mm"},
        },
        "img_path": f'{_STALE_ROOT}/resources/default/',
    },
    "GTF_Fusion-Essentials-P3D_CleanChamfer": {
        "name": "Clean Chamfer",
        "settings": {
            "option_checkbox": {"type": "checkbox", "label": "Enable", "default": True},
            "permissive": {"type": "checkbox", "label": "Permissive", "default": False},
        },
        "img_path": f'{_STALE_ROOT}/cleanChamfer/resources/',
    },
    "GTF_Fusion-Essentials-P3D_Color_Holes": {
        "name": "Color Holes",
        "settings": {
            "hover_size": {"type": "checkbox", "label": "Show size on hover", "default": True},
            "preview_default": {"type": "checkbox", "label": "Preview", "default": False},
        },
        "img_path": f'{_STALE_ROOT}/colorHoles/resources/',
    },
    "FEATURE_ENABLEMENT": {
        "name": "Settings",
        "settings": {
            "GTF_Fusion-Essentials-P3D_updateDocSettings": {
                "type": "checkbox", "label": "Enable Automatic Import Settings", "default": True},
            "GTF_Fusion-Essentials-P3D_MCP_Server": {
                "type": "checkbox", "label": "Enable MCP Server", "default": False},
        },
        "img_path": f'{_STALE_ROOT}/resources/settings/',
    },
    "GTF_Fusion-Essentials-P3D_Surface_Offset": {
        "name": "Surface Offset",
        "settings": {
            "permissive_default": {"type": "checkbox", "label": "Permissive", "default": False},
        },
        "img_path": f'{_STALE_ROOT}/surfaceOffsetTool/resources/',
    },
    "GTF_Fusion-Essentials-P3D_MCP": {
        "name": "MCP Server",
        "settings": {
            "bind_all_interfaces": {"type": "checkbox", "label": "Bind all interfaces",
                                    "default": False},
            "activity_log_interval": {"type": "dropdown", "label": "Activity log interval",
                                      "options": ["30", "60", "300"], "default": "60"},
            "bearer_token": {"type": "text", "label": "Bearer token", "default": "abc123"},
        },
        "img_path": f'{_STALE_ROOT}/resources/default/',
    },
    "GTF_Fusion-Essentials-P3D_Backup": {
        "name": "Backup Manager",
        "settings": {
            "archive_autosaves": {"type": "checkbox", "label": "Archive autosaves", "default": True},
            "keep_versions": {"type": "dropdown", "label": "Keep versions",
                              "options": ["3", "5", "10"], "default": "5"},
        },
        "img_path": f'{_STALE_ROOT}/resources/default/',
    },
}


# ── the fake Fusion surface the dialog is built against ─────────────────────────────────────────

class FakeResourceFolderRefused(Exception):
    """What Fusion raises for a resource folder it cannot resolve."""


class FakeControl(types.SimpleNamespace):
    """Any input the dialog sets attributes on (tooltip, isFullWidth, ...)."""


class FakeTable(FakeControl):
    def __init__(self, key, columns, ratio):
        super().__init__(id=key, columns=columns, ratio=ratio, cells={})

    def addCommandInput(self, control, row, col):
        self.cells[(row, col)] = control


class FakeChildren:
    def __init__(self):
        self.inputs = []

    def addBoolValueInput(self, key, label, is_check, icon, default):
        self.inputs.append(('bool', key, label, default))
        return FakeControl(id=key)

    def addDropDownCommandInput(self, key, label, style):
        dropdown = FakeDropdown(key, label)
        self.inputs.append(('dropdown', key, label, dropdown))
        return dropdown

    def addStringValueInput(self, key, label, value):
        self.inputs.append(('text', key, label, value))
        return FakeControl(id=key)

    def addTextBoxCommandInput(self, key, label, text, rows, read_only):
        self.inputs.append(('textbox', key, text, rows))
        return FakeControl(id=key)

    def addSeparatorCommandInput(self, key):
        self.inputs.append(('separator', key))
        return FakeControl(id=key)

    def addTableCommandInput(self, key, label, columns, ratio):
        table = FakeTable(key, columns, ratio)
        self.inputs.append(('table', key, table))
        return table


class FakeDropdown:
    def __init__(self, key, label):
        self.id = key
        self.tooltip = ''
        self.listItems = FakeListItems()


class FakeListItems:
    def __init__(self):
        self.items = []

    def add(self, name, selected):
        self.items.append((name, selected))


class FakeTab:
    def __init__(self, tab_id, name, folder):
        self.id = tab_id
        self.name = name
        self.folder = folder
        self.children = FakeChildren()


class FakeInputs:
    """CommandInputs that enforces the one rule the dialog trips over."""

    def __init__(self):
        self.tabs = []

    def addTabCommandInput(self, tab_id, name, folder):
        if not folder or not os.path.isdir(folder):
            raise FakeResourceFolderRefused(f'resource folder not found: {folder!r}')
        tab = FakeTab(tab_id, name, folder)
        self.tabs.append(tab)
        return tab


class FakeArgs:
    def __init__(self, inputs):
        self.command = types.SimpleNamespace(commandInputs=inputs, inputChanged=object(),
                                             destroy=object(),
                                             setDialogInitialSize=lambda w, h: True,
                                             setDialogMinimumSize=lambda w, h: True)


# ── loading the real modules ────────────────────────────────────────────────────────────────────

def _load_module(full_name, path):
    spec = importlib.util.spec_from_file_location(full_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


def _package(name, paths=()):
    module = types.ModuleType(name)
    module.__path__ = list(paths)
    sys.modules[name] = module
    return module


@pytest.fixture
def addin(tmp_path, monkeypatch):
    """The REAL shared_state + settings.entry, wired to a settings file in tmp_path."""
    install_mock_adsk()
    import adsk.core

    # cast() is a pass-through so the handler sees the fake args, not a Mock.
    monkeypatch.setattr(adsk.core, 'CommandCreatedEventArgs',
                        types.SimpleNamespace(cast=lambda args: args), raising=False)
    monkeypatch.setattr(adsk.core, 'DropDownStyles',
                        types.SimpleNamespace(TextListDropDownStyle='textList'), raising=False)

    created = []
    for name in list(sys.modules):
        if name == _PKG or name.startswith(_PKG + '.'):
            del sys.modules[name]

    root = _package(_PKG, [REPO_ROOT])
    futil = types.ModuleType(f'{_PKG}.lib.fusion360utils')
    futil.log = lambda *a, **k: None
    futil.handle_error = lambda *a, **k: None
    futil.add_handler = lambda *a, **k: None
    futil.clear_handlers = lambda *a, **k: None
    lib = _package(f'{_PKG}.lib', [os.path.join(REPO_ROOT, 'lib')])
    lib.fusion360utils = futil
    sys.modules[f'{_PKG}.lib.fusion360utils'] = futil

    config = _load_module(f'{_PKG}.config', os.path.join(REPO_ROOT, 'config.py'))
    root.config = config
    shared_state = _load_module(f'{_PKG}.shared_state', os.path.join(REPO_ROOT, 'shared_state.py'))
    root.shared_state = shared_state

    commands_pkg = _package(f'{_PKG}.commands', [os.path.join(REPO_ROOT, 'commands')])
    gen_pkg = _package(f'{_PKG}.commands.genPanels', [])
    gen_entry = types.ModuleType(f'{_PKG}.commands.genPanels.entry')
    gen_entry.add_command_control = lambda *a, **k: None
    gen_entry.remove_command_control = lambda *a, **k: None
    gen_pkg.entry = gen_entry
    sys.modules[f'{_PKG}.commands.genPanels.entry'] = gen_entry
    commands_pkg.genPanels = gen_pkg

    settings_pkg = _package(f'{_PKG}.commands.settings',
                            [os.path.join(REPO_ROOT, 'commands', 'settings')])
    commands_pkg.settings = settings_pkg
    _load_module(f'{_PKG}.commands.settings.icon_paths',
                 os.path.join(REPO_ROOT, 'commands', 'settings', 'icon_paths.py'))
    entry = _load_module(f'{_PKG}.commands.settings.entry',
                         os.path.join(REPO_ROOT, 'commands', 'settings', 'entry.py'))
    created.append(entry)

    # Never touch the user's real settings file.
    settings_file = tmp_path / 'FusionEssentialsSettings.json'
    settings_file.write_text(json.dumps(copy.deepcopy(STORED_SETTINGS), indent=4))
    monkeypatch.setattr(shared_state, 'SETTINGS_FILE', str(settings_file))

    return types.SimpleNamespace(entry=entry, shared_state=shared_state,
                                 settings_file=settings_file)


def _read(addin):
    return json.loads(addin.settings_file.read_text())


# ── the tests ───────────────────────────────────────────────────────────────────────────────────

class TestTheStoredFileIsTheBrokenShape:
    def test_every_stored_icon_folder_is_missing(self, addin):
        for module_id, block in _read(addin).items():
            assert not os.path.isdir(block['img_path']), module_id

    def test_the_fake_fusion_would_refuse_those_folders(self, addin):
        # Proves the harness can fail: feeding a stored path straight to a tab - no repair - raises
        # exactly where the dialog does.
        inputs = FakeInputs()
        with pytest.raises(FakeResourceFolderRefused):
            for block in _read(addin).values():
                inputs.addTabCommandInput('x', block['name'], block['img_path'])


class TestSelfHeal:
    def test_load_settings_init_repoints_every_stale_icon_path(self, addin):
        for module_id, block in copy.deepcopy(STORED_SETTINGS).items():
            addin.shared_state.load_settings_init(module_id, block['name'], block['settings'], None)

        for module_id, block in _read(addin).items():
            assert os.path.isdir(block['img_path']), (module_id, block['img_path'])

    def test_the_repair_keeps_the_user_values(self, addin):
        before = _read(addin)
        for module_id, block in copy.deepcopy(STORED_SETTINGS).items():
            addin.shared_state.load_settings_init(module_id, block['name'], block['settings'], None)
        after = _read(addin)

        assert set(after) == set(before)
        mcp = after['GTF_Fusion-Essentials-P3D_MCP']['settings']
        assert mcp['bearer_token']['default'] == 'abc123'
        assert mcp['activity_log_interval']['default'] == '60'


#: Pages the stored file produces: the feature page, the shared Design Tools page (Automatic Import
#: Settings + Clean Chamfer + Color Holes + Surface Offset), MCP Server, Backup Manager.
PAGE_COUNT = len(STORED_SETTINGS) - 3
P = 'GTF_Fusion-Essentials-P3D_'


class TestTheDialogOpens:
    def test_command_created_builds_every_tab_without_a_failure_box(self, addin):
        for module_id, block in copy.deepcopy(STORED_SETTINGS).items():
            addin.shared_state.load_settings_init(module_id, block['name'], block['settings'], None)

        inputs = FakeInputs()
        addin.entry.command_created(FakeArgs(inputs))

        assert [tab.id for tab in inputs.tabs][0] == 'page_FEATURE_ENABLEMENT'
        assert len(inputs.tabs) == PAGE_COUNT
        assert not addin.entry.ui.messageBox.called

    def test_design_tools_share_one_page_with_headings_and_dividers(self, addin):
        inputs = FakeInputs()
        addin.entry.command_created(FakeArgs(inputs))
        page = next(tab for tab in inputs.tabs if tab.id == 'page_DESIGN_TOOLS')
        kinds = [item[0] for item in page.children.inputs]
        headings = [item[2] for item in page.children.inputs if item[0] == 'textbox']

        assert headings == ['<b>Automatic Import Settings</b>', '<b>Clean Chamfer</b>',
                            '<b>Color Holes</b>', '<b>Surface Offset</b>']
        assert kinds.count('separator') == 3
        mapped = {module for module, _key in addin.entry._input_map.values()}
        assert {P + 'CleanChamfer', P + 'Color_Holes', P + 'Surface_Offset'} <= mapped

    def test_feature_page_is_two_columns(self, addin):
        inputs = FakeInputs()
        addin.entry.command_created(FakeArgs(inputs))
        page = inputs.tabs[0]
        table = next(item[2] for item in page.children.inputs if item[0] == 'table')

        assert table.columns == 4
        assert {col for _row, col in table.cells} == {0, 1, 2, 3}

    def test_a_change_saves_to_the_right_module_even_with_shared_key_names(self, addin, monkeypatch):
        # Clean Chamfer and Color Holes sit on one page; each change must land in its own module.
        import adsk.core

        class Bool:
            pass
        monkeypatch.setattr(adsk.core, 'BoolValueCommandInput', Bool, raising=False)
        monkeypatch.setattr(adsk.core, 'DropDownCommandInput', type('DD', (), {}), raising=False)
        monkeypatch.setattr(adsk.core, 'StringValueCommandInput', type('SV', (), {}), raising=False)
        monkeypatch.setattr(adsk.core, 'IntegerSpinnerCommandInput', type('IS', (), {}), raising=False)
        inputs = FakeInputs()
        addin.entry.command_created(FakeArgs(inputs))
        input_id = next(i for i, (m, k) in addin.entry._input_map.items()
                        if m == P + 'CleanChamfer' and k == 'permissive')
        changed = Bool()
        changed.id, changed.value = input_id, True
        addin.entry.input_changed_handler(types.SimpleNamespace(input=changed))
        assert _read(addin)[P + 'CleanChamfer']['settings']['permissive']['default'] is True
        assert _read(addin)[P + 'Color_Holes']['settings'].get('permissive') is None

    def test_each_setting_type_becomes_its_input(self, addin):
        for module_id, block in copy.deepcopy(STORED_SETTINGS).items():
            addin.shared_state.load_settings_init(module_id, block['name'], block['settings'], None)

        inputs = FakeInputs()
        addin.entry.command_created(FakeArgs(inputs))
        mcp = next(tab for tab in inputs.tabs if tab.id == 'page_GTF_Fusion-Essentials-P3D_MCP')
        kinds = {kind for kind, *_ in mcp.children.inputs}

        assert kinds == {'bool', 'dropdown', 'text'}
        dropdown = next(item[3] for item in mcp.children.inputs if item[0] == 'dropdown')
        assert ('60', True) in dropdown.listItems.items

    def test_it_opens_even_straight_off_the_stale_file(self, addin):
        # No self-heal first: the repair inside the dialog alone has to carry it, because the tabs
        # are built from whatever is on disk at the moment the command runs.
        inputs = FakeInputs()
        addin.entry.command_created(FakeArgs(inputs))

        assert len(inputs.tabs) == PAGE_COUNT
        assert not addin.entry.ui.messageBox.called

    def test_a_malformed_block_costs_its_own_tab_only(self, addin):
        broken = copy.deepcopy(STORED_SETTINGS)
        broken['GTF_Fusion-Essentials-P3D_Backup']['settings'] = None
        del broken['GTF_Fusion-Essentials-P3D_Color_Holes']['name']
        broken['GTF_Fusion-Essentials-P3D_Surface_Offset']['settings']['permissive_default'] = {}
        addin.settings_file.write_text(json.dumps(broken, indent=4))

        inputs = FakeInputs()
        addin.entry.command_created(FakeArgs(inputs))

        built = {tab.id for tab in inputs.tabs}
        assert 'page_GTF_Fusion-Essentials-P3D_Backup' not in built   # no settings dict -> skipped
        assert 'page_DESIGN_TOOLS' in built          # Color Holes' missing name costs only its heading
        assert len(built) == PAGE_COUNT - 1
        assert not addin.entry.ui.messageBox.called

    def test_a_file_with_no_feature_enablement_block_still_opens(self, addin):
        without = copy.deepcopy(STORED_SETTINGS)
        del without['FEATURE_ENABLEMENT']
        addin.settings_file.write_text(json.dumps(without, indent=4))

        inputs = FakeInputs()
        addin.entry.command_created(FakeArgs(inputs))

        assert len(inputs.tabs) == PAGE_COUNT - 1
        assert not addin.entry.ui.messageBox.called


class TestSectionsFromTheOwningModule:
    def test_a_module_s_sections_give_subheadings_short_labels_and_notes(self, addin):
        module = types.SimpleNamespace(
            SETTINGS_ID=P + 'Backup',
            DEFAULT_SETTINGS={},
            SETTINGS_SECTIONS=[('Retention', [('keep_versions', 'Kept', 'A note.')]),
                               ('Archive', [('archive_autosaves', 'Archive')])])
        addin.entry._modules[:] = [module]
        try:
            inputs = FakeInputs()
            addin.entry.command_created(FakeArgs(inputs))
        finally:
            addin.entry._modules[:] = []
        page = next(tab for tab in inputs.tabs if tab.id == 'page_' + P + 'Backup')
        shown = [(item[0], item[2]) for item in page.children.inputs if item[0] != 'separator']
        assert shown == [('textbox', '<b>Retention</b>'), ('dropdown', 'Kept'), ('textbox', 'A note.'),
                         ('textbox', '<b>Archive</b>'), ('bool', 'Archive')]
        assert not addin.entry.ui.messageBox.called


class TestSettingsReadsAndWrites:
    def test_reading_a_module_that_is_not_in_the_file_is_empty_not_a_raise(self, addin):
        assert addin.shared_state.load_settings('GTF_Fusion-Essentials-P3D_NotThere') == {}

    def test_saving_a_module_that_is_not_in_the_file_creates_it(self, addin):
        addin.shared_state.save_settings('GTF_Fusion-Essentials-P3D_NotThere',
                                         {'k': {'type': 'checkbox', 'label': 'k', 'default': True}})

        block = _read(addin)['GTF_Fusion-Essentials-P3D_NotThere']
        assert block['settings']['k']['default'] is True


class FakeCommandModule:
    """A command module's start/stop pair, either of which can raise."""

    def __init__(self, name, start_error='', stop_error=''):
        self.CMD_ID, self.CMD_NAME = f'X_{name}', name
        self.start_error, self.stop_error = start_error, stop_error
        self.calls = []

    def start(self):
        self.calls.append('start')
        if self.start_error:
            raise RuntimeError(self.start_error)

    def stop(self):
        self.calls.append('stop')
        if self.stop_error:
            raise RuntimeError(self.stop_error)


@pytest.fixture
def lifecycle(addin, monkeypatch):
    """settings.entry with its own UI mock and an empty running list, so no call leaks across tests."""
    monkeypatch.setattr(addin.entry, 'ui', Mock())
    monkeypatch.setattr(addin.entry, 'running_commands', [])
    return addin


class TestStartAndStopEachCommandOnItsOwn:
    def test_a_command_that_fails_to_start_does_not_stop_the_rest(self, lifecycle):
        first, bad, last = (FakeCommandModule('First'), FakeCommandModule('Bad', 'no icon'),
                            FakeCommandModule('Last'))
        failed = lifecycle.entry.start_each([first, bad, last])
        assert failed == [('Bad', 'RuntimeError: no icon')]
        assert bad.calls == ['start', 'stop'] and last.calls == ['start']
        assert lifecycle.entry.running_commands == [first, last]

    def test_a_command_that_fails_to_stop_does_not_leave_the_rest_registered(self, lifecycle):
        bad, last = FakeCommandModule('Bad', stop_error='busy'), FakeCommandModule('Last')
        assert lifecycle.entry.stop_each([bad, last]) == [('Bad', 'RuntimeError: busy')]
        assert last.calls == ['stop']

    def test_start_names_the_command_that_did_not_start(self, lifecycle):
        bad = FakeCommandModule('Bad', 'no icon')
        lifecycle.shared_state.save_settings('FEATURE_ENABLEMENT', {
            bad.CMD_ID: {'type': 'checkbox', 'label': 'Enable Bad', 'default': True}})
        lifecycle.entry.start([bad])
        message = lifecycle.entry.ui.messageBox.call_args[0][0]
        assert '- Bad: RuntimeError: no icon' in message and message.endswith('details.')

    def test_start_reuses_a_definition_a_failed_stop_left_behind(self, lifecycle):
        definitions = lifecycle.entry.ui.commandDefinitions
        definitions.itemById.return_value = Mock(name='left behind')
        definitions.addButtonDefinition.side_effect = RuntimeError('already exists')
        lifecycle.entry.start([])
        definitions.addButtonDefinition.assert_not_called()
        assert not lifecycle.entry.ui.messageBox.called


class TestDialogHandlers:
    def test_closing_the_dialog_releases_its_handlers(self, addin, monkeypatch):
        kept = addin.entry.local_handlers
        monkeypatch.setattr(addin.entry.futil, 'add_handler',
                            lambda event, callback, local_handlers=None, **k: local_handlers.append(callback))
        kept.clear()
        for _opening in range(3):
            addin.entry.command_created(FakeArgs(FakeInputs()))
            assert kept == [addin.entry.input_changed_handler, addin.entry.command_destroy]
            addin.entry.command_destroy(None)
            assert kept == []
