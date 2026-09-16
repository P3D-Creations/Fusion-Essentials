"""Repairing a stored icon-folder path (settings.icon_paths).

The behaviour that matters: img_path is stored ABSOLUTE, so once the add-in folder is renamed or
moved it names a folder that is not there. The Settings dialog hands that path to Fusion as a tab's
resource folder, and a path that does not resolve is what breaks the dialog. So the repair splits on
the 'commands' path SEGMENT - a split on a literal 'commands\\' is a no-op on posix and hands the
stale path straight back - and it never returns a folder it has not confirmed exists.
"""

import os

import pytest

# settings.icon_paths is pure (no adsk), but it lives in a package Fusion imports with relative
# imports. Load it under a synthetic package, the same way test_addin_classify does.
import importlib.util
import sys
import types

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DIR = os.path.join(REPO_ROOT, 'commands', 'settings')
_PKG = 'fesettings'


@pytest.fixture
def icon_paths():
    if _PKG not in sys.modules:
        package = types.ModuleType(_PKG)
        package.__path__ = [_DIR]
        sys.modules[_PKG] = package
    full = f'{_PKG}.icon_paths'
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, os.path.join(_DIR, 'icon_paths.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[full] = module
    spec.loader.exec_module(module)
    return module


def _tree(root, *segments):
    """Create <root>/<segments...> and return it, so 'exists' probes hit a real folder."""
    path = os.path.join(str(root), *segments)
    os.makedirs(path, exist_ok=True)
    return path


def test_rebases_a_posix_path_after_a_move(icon_paths, tmp_path):
    # The exact shape on this machine: the add-in folder is renamed ('Fusion Addins' ->
    # '_fusion-addins') while every stored img_path still names the folder it was written with.
    addin_root = str(tmp_path / 'new')
    wanted = _tree(addin_root, 'commands', 'resources', 'default')
    stored = '/Users/nick/Documents/Github/Fusion Addins/FE/commands/resources/default/'

    repaired = icon_paths.repair_icon_path(stored, addin_root, fallback='FALLBACK')

    assert repaired.rstrip(os.sep) == wanted


def test_rebases_a_windows_path_too(icon_paths, tmp_path):
    addin_root = str(tmp_path / 'new')
    wanted = _tree(addin_root, 'commands', 'cleanChamfer', 'resources')
    stored = r'C:\Users\me\AppData\Roaming\FE\commands\cleanChamfer\resources' + '\\'

    repaired = icon_paths.repair_icon_path(stored, addin_root, fallback='FALLBACK')

    assert repaired.rstrip(os.sep) == wanted


def test_falls_back_when_the_rebased_folder_is_not_there_either(icon_paths, tmp_path):
    # A module whose resource folder was deleted/renamed: the dialog must still get a real folder,
    # because an unresolvable resource folder is what makes Fusion refuse the tab.
    addin_root = str(tmp_path / 'new')
    _tree(addin_root, 'commands')
    stored = '/gone/FE/commands/noSuchCommand/resources/'

    assert icon_paths.repair_icon_path(stored, addin_root, fallback='FALLBACK') == 'FALLBACK'


def test_keeps_a_stored_path_that_still_resolves(icon_paths, tmp_path):
    # Nothing moved: the stored path wins, unchanged, even though it has no 'commands' segment.
    stored = _tree(tmp_path, 'someIcons')

    assert icon_paths.repair_icon_path(stored, str(tmp_path / 'new'), fallback='FALLBACK') == stored


def test_empty_or_missing_img_path_falls_back(icon_paths, tmp_path):
    assert icon_paths.repair_icon_path('', str(tmp_path), fallback='FALLBACK') == 'FALLBACK'


def test_splits_on_the_last_commands_segment(icon_paths):
    # The add-in itself may live under a folder called 'commands'; the LAST one is the split point.
    tail = icon_paths.tail_after_commands('/a/commands/FE/commands/resources/settings/')

    assert tail == ['resources', 'settings']


def test_a_commands_substring_is_not_a_split_point(icon_paths):
    # 'mycommandsdir' is not the 'commands' segment - splitting on the bare word would cut here.
    assert icon_paths.tail_after_commands('/a/mycommandsdir/resources/') == []
