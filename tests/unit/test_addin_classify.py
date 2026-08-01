"""Classifying Scripts-and-Add-Ins entries (addinManager.classify).

The behaviour that matters: the classifier must tell the truth about whether removing an entry
sticks. A user-added path unlinks cleanly; a default-folder or bundle add-in gets re-added at
startup, so the UI must not offer a clean removal for it. And the path governs the verdict, not
Fusion's unreliable 'location' field.
"""

import os
import sys

import pytest

# addinManager.classify is pure (no adsk), but it lives in a package that Fusion imports with
# relative imports. Load it under a synthetic package the same way backup_loader does.
import importlib.util
import types

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DIR = os.path.join(REPO_ROOT, 'commands', 'addinManager')
_PKG = 'feaddinmgr'


@pytest.fixture
def classify():
    if _PKG not in sys.modules:
        package = types.ModuleType(_PKG)
        package.__path__ = [_DIR]
        sys.modules[_PKG] = package
    full = f'{_PKG}.classify'
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, os.path.join(_DIR, 'classify.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[full] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def roots(classify):
    return classify.default_scan_roots(r'C:\Users\me\AppData\Roaming',
                                       r'C:\Users\me\AppData\Local\Autodesk\webdeploy\pre\HASH')


class TestClassify:
    def test_user_added_path_is_a_clean_permanent_removal(self, classify, roots):
        v = classify.classify('N:/Projects/MyTool/MyTool.py', location=6, scan_roots=roots)
        assert v.kind == classify.KIND_USER_ADDED
        assert v.purgeable and v.unlink_suffices
        assert 'Permanent' in v.purge_meaning

    def test_default_addins_folder_is_rescanned_so_unlink_does_not_stick(self, classify, roots):
        path = 'C:/Users/me/AppData/Roaming/Autodesk/Autodesk Fusion 360/API/AddIns/Foo/Foo.py'
        v = classify.classify(path, location=3, scan_roots=roots)
        assert v.kind == classify.KIND_DEFAULT_FOLDER
        assert v.purgeable and not v.unlink_suffices
        assert 're-adds it at startup' in v.purge_meaning

    def test_application_plugins_bundle_is_rescanned(self, classify, roots):
        path = 'C:/Users/me/AppData/Roaming/Autodesk/ApplicationPlugins/HarveyTool.bundle/Contents/HarveyTool.py'
        v = classify.classify(path, location=1, scan_roots=roots)
        assert v.kind == classify.KIND_BUNDLE
        assert not v.unlink_suffices

    def test_bundle_recognised_by_suffix_even_without_a_matching_root(self, classify):
        v = classify.classify('D:/whatever/Thing.bundle/Contents/Thing.py')
        assert v.kind == classify.KIND_BUNDLE

    def test_internal_magic_token_is_not_removable(self, classify, roots):
        v = classify.classify('_INTERNAL_ADDINS_PATH_/parts4cad/parts4cad.py', scan_roots=roots)
        assert v.kind == classify.KIND_INTERNAL
        assert not v.purgeable

    def test_sample_magic_token_is_not_removable(self, classify, roots):
        v = classify.classify('_SAMPLE_PYTHON_ADDINS_PATH_/SpurGear/SpurGear.py', scan_roots=roots)
        assert v.kind == classify.KIND_SAMPLE
        assert not v.purgeable

    def test_install_tree_path_is_internal(self, classify, roots):
        path = 'C:/Users/me/AppData/Local/Autodesk/webdeploy/pre/HASH/Api/InternalAddins/x/x.py'
        assert classify.classify(path, scan_roots=roots).kind == classify.KIND_INTERNAL

    def test_path_wins_over_a_misleading_location_hint(self, classify, roots):
        """Observed live: an arbitrary N:\\ path recorded as location 3. The path must decide."""
        v = classify.classify('N:/Projects/SyncAgent/agent.py', location=3,
                              scan_roots=roots)
        assert v.kind == classify.KIND_USER_ADDED
        assert v.unlink_suffices

    def test_forward_and_back_slashes_classify_the_same(self, classify, roots):
        back = r'C:\Users\me\AppData\Roaming\Autodesk\Autodesk Fusion 360\API\AddIns\Foo\Foo.py'
        fwd = back.replace('\\', '/')
        assert classify.classify(back, scan_roots=roots).kind == \
            classify.classify(fwd, scan_roots=roots).kind == classify.KIND_DEFAULT_FOLDER

    def test_unc_user_path_survives_normalisation(self, classify, roots):
        v = classify.classify(r'\\FILESERVER\Share\Addins\Foo\Foo.py', scan_roots=roots)
        assert v.kind == classify.KIND_USER_ADDED


class TestDuplicateGroups:
    def test_finds_names_that_appear_more_than_once(self, classify):
        entries = [
            {'name': 'Fusion-Essentials', 'kind': classify.KIND_USER_ADDED},
            {'name': 'Fusion-Essentials', 'kind': classify.KIND_USER_ADDED},
            {'name': 'Solo', 'kind': classify.KIND_USER_ADDED},
        ]
        dup = classify.is_duplicate_group(entries)
        assert ('Fusion-Essentials', classify.KIND_USER_ADDED) in dup
        assert len(dup[('Fusion-Essentials', classify.KIND_USER_ADDED)]) == 2
        assert ('Solo', classify.KIND_USER_ADDED) not in dup

    def test_no_duplicates_returns_empty(self, classify):
        entries = [{'name': 'A', 'kind': 'x'}, {'name': 'B', 'kind': 'x'}]
        assert classify.is_duplicate_group(entries) == {}
