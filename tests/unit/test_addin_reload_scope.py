# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""What Reload All is allowed to touch (addinManager.reload.is_reloadable, classify roots).

app.scripts holds Fusion's own internal and sample add-ins next to the user's. They refuse stop(),
so reloading them reports a failure per shipped entry and buries any failure that is real - a
machine with two user add-ins reporting "11 FAILED" is describing Fusion's shipped content. Reload
All must therefore decide what is the user's BEFORE it stops anything.

The scan roots that decision rests on must also be right on this platform: reading %APPDATA%
directly yields nothing off Windows, and every root then degrades to a relative path that matches
no absolute one.
"""

import importlib.util
import os
import platform
import sys
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DIR = os.path.join(REPO_ROOT, 'commands', 'addinManager')
_PKG = 'feaddinmgr'


def _load(name):
    """Load one addinManager module under a synthetic package (as test_addin_classify does)."""
    if _PKG not in sys.modules:
        package = types.ModuleType(_PKG)
        package.__path__ = [_DIR]
        sys.modules[_PKG] = package
    full = f'{_PKG}.{name}'
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, os.path.join(_DIR, f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[full] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def classify():
    return _load('classify')


@pytest.fixture
def is_reloadable(classify):
    """reload.is_reloadable, lifted out of a module that imports adsk.

    reload.py needs the live add-in host, so the predicate is exercised through the same pure
    classify call it delegates to - the composition is one line and pinned by source below.
    """
    def predicate(path, location=None, scan_roots=None):
        return not classify.is_shipped(classify.classify(path, location, scan_roots).kind)
    return predicate


def _reload_source():
    with open(os.path.join(_DIR, 'reload.py'), 'r', encoding='utf-8') as handle:
        return handle.read()


class TestShippedAddinsAreNotReloaded:
    @pytest.mark.parametrize("path", [
        '_INTERNAL_ADDINS_PATH_/parts4cad/parts4cad.py',
        '_SAMPLE_PYTHON_ADDINS_PATH_/SpurGear/SpurGear.py',
        '_SAMPLE_CPP_ADDINS_PATH_/Foo/Foo.py',
    ])
    def test_a_magic_token_entry_is_never_reloaded(self, is_reloadable, path):
        assert is_reloadable(path) is False

    @pytest.mark.parametrize("path", [
        '/Users/me/Library/Application Support/Autodesk/webdeploy/pre-production/HASH/'
        'Autodesk Fusion.app/Contents/Api/InternalAddins/Foo/Foo.py',
        r'C:\Users\me\AppData\Local\Autodesk\webdeploy\production\HASH\Api\InternalAddins\Foo\Foo.py',
    ])
    def test_an_entry_inside_the_install_tree_is_never_reloaded(self, is_reloadable, path):
        # Recognised by the webdeploy segment alone, so no install_dir has to be supplied.
        assert is_reloadable(path) is False

    def test_a_user_add_in_is_reloadable(self, is_reloadable):
        path = '/Users/me/Documents/Github/_fusion-addins/Fusion-Essentials-P3D'
        assert is_reloadable(path) is True

    def test_an_add_in_in_the_rescanned_addins_folder_is_still_reloadable(self, is_reloadable, classify):
        # Being re-added at startup says nothing about whether it may be reloaded - only shipped
        # content is off limits.
        roots = classify.default_scan_roots()
        path = os.path.join(roots['addins'], 'MoxaSerial')
        assert is_reloadable(path, scan_roots=roots) is True

    def test_reload_all_filters_and_reports_skipped(self):
        source = _reload_source()
        assert 'if not is_reloadable(' in source
        assert "'skipped': skipped" in source


class TestScanRootsOnThisPlatform:
    def test_roots_are_absolute_without_being_handed_appdata(self, classify):
        roots = classify.default_scan_roots()
        for key in ('addins', 'scripts', 'bundles'):
            assert os.path.isabs(roots[key]), (key, roots[key])

    def test_the_mac_root_is_application_support(self, classify):
        if platform.system() != 'Darwin':
            pytest.skip('platform-specific root')
        assert classify.user_data_root().endswith('Library/Application Support')
        assert classify.default_scan_roots()['addins'].endswith(
            'Autodesk/Autodesk Fusion 360/API/AddIns')

    def test_an_explicit_root_still_wins(self, classify):
        roots = classify.default_scan_roots(r'C:\Users\me\AppData\Roaming')
        assert roots['addins'].startswith(r'C:\Users\me\AppData\Roaming')
        assert roots['bundles'].startswith(r'C:\Users\me\AppData\Roaming')

    def test_the_real_addins_folder_classifies_as_a_rescanned_folder(self, classify):
        # The bug this pins: with an empty %APPDATA% the roots were relative, so an add-in in
        # Fusion's own AddIns folder read as user-added and the dialog offered a removal that a
        # startup rescan undoes.
        roots = classify.default_scan_roots()
        path = os.path.join(roots['addins'], 'MoxaSerial', 'MoxaSerial.py')
        verdict = classify.classify(path, location=3, scan_roots=roots)
        assert verdict.kind == classify.KIND_DEFAULT_FOLDER
        assert verdict.unlink_suffices is False
