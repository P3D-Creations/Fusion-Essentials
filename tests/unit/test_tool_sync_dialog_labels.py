# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync's operation-dialog relabel: byte rewrite, state detection, apply/restore, start prompt."""

import importlib.util
import os

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PATH = os.path.join(REPO_ROOT, 'commands', 'updateTools', 'dialog_labels.py')
_spec = importlib.util.spec_from_file_location('fetoolsync_dialog_labels', _PATH)
dl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dl)

# A string table in the shape the CAM dylibs hold: NUL-terminated literals packed back to back.
ORIGINAL_LIB = (b'\x7fhead\x00Select Assembly...\x00Get Cutting Data\x00Powered by CoroPlus%1\x00'
                b'Opens the Sandvik dialog for selecting assembly.\x00tail')


def _app(tmp_path, build='0a1b2c3d'):
    """A fake '<build>/Autodesk Fusion.app/Contents' tree holding the three libraries."""
    root = tmp_path / build / 'Autodesk Fusion.app' / 'Contents'
    folder = root / dl.LIBRARY_FOLDER
    folder.mkdir(parents=True)
    for name in dl.LIBRARIES:
        (folder / name).write_bytes(ORIGINAL_LIB)
    return str(root)


def _read(path):
    with open(path, 'rb') as handle:
        return handle.read()


def test_patch_rewrites_every_whole_string_nul_padded_to_the_same_length():
    data = b'\x00Get Cutting Data\x00mid\x00Get Cutting Data\x00'
    patched, count = dl.patch_bytes(data)
    filler = b'Save Preset' + b'\x00' * (len(b'Get Cutting Data') - len(b'Save Preset'))
    assert count == 2
    assert len(patched) == len(data)
    assert patched == b'\x00' + filler + b'\x00mid\x00' + filler + b'\x00'


def test_patch_leaves_a_literal_that_is_part_of_a_longer_string():
    data = b'\x00Get Cutting Data Now\x00xGet Cutting Data\x00'
    patched, count = dl.patch_bytes(data)
    assert (patched, count) == (data, 0)


def test_patch_refuses_a_replacement_longer_than_its_original():
    assert dl.patch_bytes(b'\x00ab\x00', ((b'ab', b'cd'),)) == (b'\x00cd\x00', 1)
    with pytest.raises(ValueError):
        dl.patch_bytes(b'\x00ab\x00', ((b'ab', b'abc'),))


@pytest.mark.parametrize('data, state', [
    (ORIGINAL_LIB, dl.ORIGINAL),
    (dl.patch_bytes(ORIGINAL_LIB)[0], dl.PATCHED),
    (dl.patch_bytes(ORIGINAL_LIB)[0] + b'\x00Get Cutting Data\x00', dl.MIXED),
    (b'\x00unrelated\x00', dl.MISSING),
])
def test_library_state(data, state):
    assert dl.library_state(data) == state


def test_status_reads_each_library_and_disagreement_is_mixed(tmp_path):
    root = _app(tmp_path)
    assert dl.status(root) == {'state': dl.ORIGINAL,
                               'libraries': {name: dl.ORIGINAL for name in dl.LIBRARIES}}
    os.remove(dl.library_paths(root)[1])
    report = dl.status(root)
    assert report['state'] == dl.MIXED
    assert report['libraries'][dl.LIBRARIES[1]] == dl.MISSING
    assert dl.status(str(tmp_path / 'elsewhere'))['state'] == dl.MISSING


def test_apply_patches_every_library_keeps_the_original_and_a_second_apply_is_a_no_op(tmp_path):
    root = _app(tmp_path)
    signed = []
    report = dl.apply(root, codesign=signed.append)
    paths = dl.library_paths(root)
    assert report['state'] == dl.PATCHED
    assert signed == [p + '.fe-staging' for p in paths]
    for path in paths:
        assert _read(path) == dl.patch_bytes(ORIGINAL_LIB)[0]
        assert _read(path + dl.BACKUP_SUFFIX) == ORIGINAL_LIB
        assert not os.path.exists(path + '.fe-staging')
    signed.clear()
    again = dl.apply(root, codesign=signed.append)
    assert signed == []
    assert all(row['rewritten'] == 0 for row in again['libraries'].values())
    assert all(_read(p + dl.BACKUP_SUFFIX) == ORIGINAL_LIB for p in paths)


def test_apply_over_a_mixed_library_keeps_the_first_original(tmp_path):
    root = _app(tmp_path)
    dl.apply(root, codesign=lambda _path: None)
    first = dl.library_paths(root)[0]
    with open(first, 'ab') as handle:
        handle.write(b'\x00Get Cutting Data\x00')
    dl.apply(root, codesign=lambda _path: None)
    assert _read(first + dl.BACKUP_SUFFIX) == ORIGINAL_LIB
    assert dl.status(root)['state'] == dl.PATCHED


def test_apply_codesign_failure_leaves_the_library_untouched_and_no_staging_file(tmp_path):
    root = _app(tmp_path)

    def refuse(_path):
        raise RuntimeError('codesign failed')

    with pytest.raises(RuntimeError, match='codesign failed'):
        dl.apply(root, codesign=refuse)
    first = dl.library_paths(root)[0]
    assert _read(first) == ORIGINAL_LIB
    assert not os.path.exists(first + '.fe-staging')
    assert dl.status(root)['state'] == dl.ORIGINAL


def test_restore_puts_the_original_back(tmp_path):
    root = _app(tmp_path)
    dl.apply(root, codesign=lambda _path: None)
    report = dl.restore(root)
    assert report['state'] == dl.ORIGINAL
    for path in dl.library_paths(root):
        assert _read(path) == ORIGINAL_LIB
        assert not os.path.exists(path + dl.BACKUP_SUFFIX)


def test_contents_root_and_build_id_from_the_adsk_package_path(tmp_path):
    root = _app(tmp_path, build='f00dcafe')
    adsk_init = os.path.join(root, 'Api', 'Python', 'packages', 'adsk', '__init__.py')
    assert dl.contents_root_from(adsk_init) == root
    assert dl.build_id(root) == 'f00dcafe'
    assert dl.contents_root_from(str(tmp_path / 'Contents' / 'adsk' / '__init__.py')) is None
    assert dl.contents_root_from(str(tmp_path / 'packages' / 'adsk')) is None


ASK = dict(platform='darwin', enabled=True, state=dl.ORIGINAL, build='b2', declined_build='b1')


@pytest.mark.parametrize('change, expected', [
    ({}, True),
    ({'declined_build': None}, True),
    ({'platform': 'win32'}, False),
    ({'enabled': False}, False),
    ({'state': dl.PATCHED}, False),
    ({'state': dl.MIXED}, False),
    ({'state': dl.MISSING}, False),
    ({'declined_build': 'b2'}, False),
    ({'build': '', 'declined_build': None}, False),
])
def test_should_prompt(change, expected):
    assert dl.should_prompt(**{**ASK, **change}) is expected
