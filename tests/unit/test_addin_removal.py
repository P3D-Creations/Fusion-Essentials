# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""What Add-in Manager's Remove does for each kind of add-in (addinManager.removal).

The rule the user set: files are only ever touched when the add-in lives in Fusion's own add-ins
folder (where a list removal cannot stick); an add-in linked from a custom location is unlinked and
its files are left alone. And "touched" means moved to the Trash, never deleted outright.
"""

import importlib.util
import os
import sys
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DIR = os.path.join(REPO_ROOT, 'commands', 'addinManager')
_PKG = 'feaddinmgr'


def _load(name):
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


classify = _load('classify')
removal = _load('removal')

ROOTS = {
    'addins': '/u/Autodesk/Autodesk Fusion 360/API/AddIns',
    'scripts': '/u/Autodesk/Autodesk Fusion 360/API/Scripts',
    'bundles': '/u/Autodesk/ApplicationPlugins',
    'install': '',
}
SELF = '/repo/Fusion-Essentials'
ALWAYS = lambda _p: True  # noqa: E731


def plan(path, kind, exists=ALWAYS):
    return removal.plan_removal('X', path, kind, ROOTS, SELF, exists=exists)


def test_user_added_is_unlinked_and_files_untouched():
    p = plan('/Volumes/share/MyAddin', classify.KIND_USER_ADDED)
    assert p.action == removal.ACTION_UNLINK
    assert p.target == ''
    assert 'left' in p.summary


def test_default_folder_addin_goes_to_trash():
    path = ROOTS['addins'] + '/Thing'
    p = plan(path, classify.KIND_DEFAULT_FOLDER)
    assert p.action == removal.ACTION_TRASH
    assert p.target == path


def test_bundle_trashes_the_whole_bundle_folder():
    path = ROOTS['bundles'] + '/Cool.bundle/Contents/Cool'
    p = plan(path, classify.KIND_BUNDLE)
    assert p.action == removal.ACTION_TRASH
    assert p.target.replace('\\', '/') == ROOTS['bundles'] + '/Cool.bundle'


def test_shipped_addins_are_refused():
    for kind in (classify.KIND_INTERNAL, classify.KIND_SAMPLE):
        assert plan('_INTERNAL_ADDINS_PATH_/x', kind).action == removal.ACTION_REFUSE


def test_self_is_refused_even_if_user_added():
    p = removal.plan_removal('FE', SELF, classify.KIND_USER_ADDED, ROOTS, SELF)
    assert p.action == removal.ACTION_REFUSE


def test_never_trashes_the_scan_root_itself():
    p = plan(ROOTS['addins'], classify.KIND_DEFAULT_FOLDER)
    assert p.action == removal.ACTION_REFUSE


def test_never_trashes_outside_the_scan_roots():
    # Misclassified as default-folder, but the path is elsewhere: refuse rather than move it.
    p = plan('/Users/me/Projects/MyAddin', classify.KIND_DEFAULT_FOLDER)
    assert p.action == removal.ACTION_REFUSE


def test_missing_folder_is_refused_with_reason():
    p = plan(ROOTS['addins'] + '/Gone', classify.KIND_DEFAULT_FOLDER, exists=lambda _p: False)
    assert p.action == removal.ACTION_REFUSE
    assert 'not found' in p.summary


def test_folder_containing_self_is_refused():
    group = ROOTS['addins'] + '/Group'
    p = removal.plan_removal('X', group, classify.KIND_DEFAULT_FOLDER, ROOTS,
                             group + '/Fusion-Essentials', exists=ALWAYS)
    assert p.action == removal.ACTION_REFUSE
    assert 'contains Fusion-Essentials itself' in p.summary


def test_dot_dot_cannot_climb_to_the_scan_root():
    # '<AddIns>/x/..' is the AddIns folder itself: refused as not strictly inside it.
    p = plan(ROOTS['addins'] + '/Thing/..', classify.KIND_DEFAULT_FOLDER)
    assert p.action == removal.ACTION_REFUSE
    assert 'not inside' in p.summary


LINK = ROOTS['addins'] + '/Fusion-Essentials'
CHECKOUT = '/code/Fusion-Essentials'


def _resolve_link(path):
    return CHECKOUT if path == LINK else path


def test_the_checkout_row_of_a_linked_self_is_refused_before_its_link_is_trashed():
    # Python runs this add-in from the link; Fusion also lists the checkout the link points to.
    p = removal.plan_removal('FE', CHECKOUT, classify.KIND_USER_ADDED, ROOTS, LINK, exists=ALWAYS,
                             linked=False, scan_link=LINK, realpath=_resolve_link)
    assert p.action == removal.ACTION_REFUSE
    assert 'is Fusion-Essentials itself' in p.summary


def test_the_link_row_of_self_run_from_its_checkout_is_refused():
    p = removal.plan_removal('FE', LINK, classify.KIND_DEFAULT_FOLDER, ROOTS, CHECKOUT, exists=ALWAYS,
                             islink=lambda q: q == LINK, realpath=_resolve_link)
    assert p.action == removal.ACTION_REFUSE
    assert 'is Fusion-Essentials itself' in p.summary


def test_a_scan_link_to_self_found_for_another_row_is_refused():
    # However the link was found, the target is checked against self before anything moves.
    p = removal.plan_removal('Other', '/code/other', classify.KIND_USER_ADDED, ROOTS, CHECKOUT,
                             exists=ALWAYS, linked=False, scan_link=LINK, realpath=_resolve_link)
    assert p.action == removal.ACTION_REFUSE
    assert 'contains Fusion-Essentials itself' in p.summary


def test_a_real_dev_symlink_to_self_is_never_planned_for_the_trash(tmp_path):
    if not hasattr(os, 'symlink') or os.name == 'nt':
        pytest.skip('needs POSIX symlinks')
    addins = tmp_path / 'AddIns'
    addins.mkdir()
    checkout = tmp_path / 'code' / 'Fusion-Essentials'
    checkout.mkdir(parents=True)
    link = addins / 'Fusion-Essentials'
    link.symlink_to(checkout)
    roots = dict(ROOTS, addins=str(addins))
    scan_link = removal.find_scan_link(str(checkout), roots)
    assert scan_link == str(link)
    p = removal.plan_removal('FE', str(checkout), classify.KIND_USER_ADDED, roots, str(link),
                             linked=False, scan_link=scan_link)
    assert p.action == removal.ACTION_REFUSE
    assert link.is_symlink()


def test_prefix_sibling_is_not_inside():
    # '/AddIns2/x' must not count as inside '/AddIns'.
    p = plan(ROOTS['addins'] + '2/x', classify.KIND_DEFAULT_FOLDER)
    assert p.action == removal.ACTION_REFUSE


def test_move_to_trash_refuses_a_missing_path(tmp_path):
    ok, message = removal.move_to_trash(str(tmp_path / 'nope'))
    assert ok is False
    assert 'does not exist' in message


def test_link_in_addins_folder_trashes_only_the_link():
    link = ROOTS['addins'] + '/Dev'
    p = removal.plan_removal('Dev', link, classify.KIND_DEFAULT_FOLDER, ROOTS, SELF, exists=ALWAYS,
                             islink=lambda q: q == link,
                             realpath=lambda q: '/code/dev-addin' if q == link else q)
    assert p.action == removal.ACTION_TRASH
    assert p.target == link
    assert 'not touched' in p.summary


def test_unlinked_user_path_removes_its_scan_link():
    p = removal.plan_removal('Dev', '/code/dev-addin', classify.KIND_USER_ADDED, ROOTS, SELF,
                             exists=ALWAYS, linked=False, scan_link=ROOTS['addins'] + '/Dev')
    assert p.action == removal.ACTION_TRASH
    assert p.target == ROOTS['addins'] + '/Dev'


def test_unlinked_user_path_without_a_link_is_refused():
    p = removal.plan_removal('Dev', '/code/dev-addin', classify.KIND_USER_ADDED, ROOTS, SELF,
                             linked=False, scan_link='')
    assert p.action == removal.ACTION_REFUSE


def test_find_scan_link():
    listing = {ROOTS['addins']: ['Dev', 'Plain'], ROOTS['scripts']: []}
    links = {ROOTS['addins'] + '/Dev': '/code/dev-addin'}
    found = removal.find_scan_link(
        '/code/dev-addin', ROOTS, listdir=lambda r: listing.get(r, []),
        islink=lambda q: q in links, realpath=lambda q: links.get(q, q))
    assert found == os.path.join(ROOTS['addins'], 'Dev')


def test_move_to_trash_moves_a_symlink_not_its_target(tmp_path, monkeypatch):
    import platform
    if platform.system() != 'Darwin':
        pytest.skip('the ~/.Trash move is macOS only')
    target = tmp_path / 'checkout'
    target.mkdir()
    (target / 'keep.py').write_text('x')
    link = tmp_path / 'link'
    link.symlink_to(target)
    fake_home = tmp_path / 'home'
    (fake_home / '.Trash').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(fake_home))
    ok, _msg = removal.move_to_trash(str(link))
    assert ok
    assert (target / 'keep.py').exists()
    assert (fake_home / '.Trash' / 'link').is_symlink()
