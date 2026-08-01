"""Taking and restoring configuration snapshots (backupManager.config_snapshot + paths).

These run against a real temporary directory tree - config_snapshot is the module that overwrites
the user's live preferences, so the tests exercise the actual copy/manifest/rollback path rather
than mocks. The behaviours pinned here are the safety-critical ones: a missing source is not an
error, restore recomputes destinations for THIS machine instead of trusting the snapshot's stored
paths, and every overwrite is backed up to a rollback folder first.
"""

import json
import os

import pytest

from backup_loader import load


@pytest.fixture
def paths():
    return load('paths')


@pytest.fixture
def cs():
    return load('config_snapshot')


def write(path, content='data'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(content)
    return path


def make_item(paths, key, category, kind, path, pattern=None, note='n'):
    return paths.SnapshotItem(key, category, kind, path, pattern, note)


class TestExpand:
    def test_absent_source_expands_to_nothing(self, paths, tmp_path):
        item = make_item(paths, 'gone', paths.CAM, paths.KIND_FILE, str(tmp_path / 'nope.xml'))
        assert paths.expand(item) == []

    def test_file_expands_to_itself(self, paths, tmp_path):
        src = write(str(tmp_path / 'a.xml'))
        item = make_item(paths, 'a.xml', paths.PREFERENCES, paths.KIND_FILE, src)
        assert paths.expand(item) == [(src, 'a.xml')]

    def test_glob_matches_only_the_pattern(self, paths, tmp_path):
        d = tmp_path / 'Local'
        write(str(d / 'keep.json'))
        write(str(d / 'skip.txt'))
        item = make_item(paths, 'libs', paths.CAM, paths.KIND_GLOB, str(d), '*.json')
        pairs = paths.expand(item)
        assert pairs == [(str(d / 'keep.json'), os.path.join('libs', 'keep.json'))]

    def test_tree_walks_recursively(self, paths, tmp_path):
        root = tmp_path / 'Posts'
        write(str(root / 'a.cps'))
        write(str(root / 'sub' / 'b.cps'))
        item = make_item(paths, 'posts', paths.CAM, paths.KIND_TREE, str(root))
        rels = sorted(rel for _src, rel in paths.expand(item))
        assert rels == [os.path.join('posts', 'a.cps'), os.path.join('posts', 'sub', 'b.cps')]


class TestTakeSnapshot:
    def test_captures_present_files_and_records_missing_ones(self, paths, cs, tmp_path):
        present = write(str(tmp_path / 'src' / 'here.xml'), 'hello')
        items = [
            make_item(paths, 'here.xml', paths.PREFERENCES, paths.KIND_FILE, present),
            make_item(paths, 'gone.xml', paths.PREFERENCES, paths.KIND_FILE,
                      str(tmp_path / 'src' / 'gone.xml')),
        ]
        result = cs.take_snapshot(items, str(tmp_path / 'snap'), user_id='U1', taken_at='2026')

        assert len(result.captured) == 1
        assert result.captured[0].sha256  # a hash was computed
        assert [k for k, _p in result.missing] == ['gone.xml']
        assert result.failed == []
        # the file physically landed in the snapshot under its key
        assert os.path.exists(os.path.join(str(tmp_path / 'snap'), 'here.xml'))

    def test_manifest_is_written_and_reloadable(self, paths, cs, tmp_path):
        src = write(str(tmp_path / 'src' / 'p.xml'))
        items = [make_item(paths, 'p.xml', paths.PREFERENCES, paths.KIND_FILE, src)]
        cs.take_snapshot(items, str(tmp_path / 'snap'), user_id='U1', taken_at='2026', label='nightly')

        manifest = cs.read_manifest(str(tmp_path / 'snap'))
        assert manifest['label'] == 'nightly'
        assert manifest['user_id'] == 'U1'
        assert manifest['files'][0]['key'] == 'p.xml'

    def test_a_missing_source_is_not_counted_as_a_failure(self, paths, cs, tmp_path):
        """A machine that never opened CAM legitimately has no posts - absence is normal."""
        items = [make_item(paths, 'gone', paths.CAM, paths.KIND_FILE, str(tmp_path / 'x.xml'))]
        result = cs.take_snapshot(items, str(tmp_path / 'snap'), user_id='U1', taken_at='2026')
        assert result.failed == []
        assert result.missing


class TestReadManifest:
    def test_rejects_a_manifest_from_a_different_version(self, cs, tmp_path):
        snap = tmp_path / 'snap'
        os.makedirs(snap)
        with open(snap / cs.MANIFEST_NAME, 'w', encoding='utf-8') as handle:
            json.dump({'manifest_version': 999, 'files': []}, handle)
        with pytest.raises(ValueError, match='manifest_version'):
            cs.read_manifest(str(snap))


class TestPlanAndApplyRestore:
    def _snapshot(self, paths, cs, tmp_path, live_dir):
        """A snapshot of one file whose live destination is under live_dir."""
        live_file = write(str(live_dir / 'NGlobalOptions.xml'), 'ORIGINAL')
        item = make_item(paths, 'NGlobalOptions.xml', paths.PREFERENCES, paths.KIND_FILE, live_file)
        # Take the snapshot from a DIFFERENT source content so we can see restore change the file.
        snap_src = write(str(tmp_path / 'stage' / 'NGlobalOptions.xml'), 'SNAPSHOT')
        stage_item = make_item(paths, 'NGlobalOptions.xml', paths.PREFERENCES, paths.KIND_FILE, snap_src)
        cs.take_snapshot([stage_item], str(tmp_path / 'snap'), user_id='U1', taken_at='2026')
        manifest = cs.read_manifest(str(tmp_path / 'snap'))
        return manifest, [item], live_file

    def test_plan_targets_this_machines_path_not_the_stored_one(self, paths, cs, tmp_path):
        """Restoring must write where THIS machine reads, not the snapshot's original absolute path."""
        live_dir = tmp_path / 'live'
        manifest, live_items, live_file = self._snapshot(paths, cs, tmp_path, live_dir)
        # Corrupt the manifest's stored source path; plan must ignore it and use live_items.
        manifest['files'][0]['source'] = r'C:\SomeOtherAccount\NGlobalOptions.xml'
        actions = cs.plan_restore(manifest, str(tmp_path / 'snap'), live_items)
        assert actions[0].dest == live_file

    def test_plan_detects_identical_content(self, paths, cs, tmp_path):
        live_dir = tmp_path / 'live'
        # Make live content equal to the snapshot content.
        snap_src = write(str(tmp_path / 'stage' / 'f.xml'), 'SAME')
        stage_item = make_item(paths, 'f.xml', paths.PREFERENCES, paths.KIND_FILE, snap_src)
        cs.take_snapshot([stage_item], str(tmp_path / 'snap'), user_id='U1', taken_at='2026')
        manifest = cs.read_manifest(str(tmp_path / 'snap'))

        live_file = write(str(live_dir / 'f.xml'), 'SAME')
        live_item = make_item(paths, 'f.xml', paths.PREFERENCES, paths.KIND_FILE, live_file)
        actions = cs.plan_restore(manifest, str(tmp_path / 'snap'), [live_item])
        assert actions[0].same_content is True

    def test_apply_overwrites_and_backs_up_the_original(self, paths, cs, tmp_path):
        live_dir = tmp_path / 'live'
        manifest, live_items, live_file = self._snapshot(paths, cs, tmp_path, live_dir)
        actions = cs.plan_restore(manifest, str(tmp_path / 'snap'), live_items)

        result = cs.apply_restore(actions, str(tmp_path / 'rollback'))

        # the live file now holds the snapshot content...
        with open(live_file, encoding='utf-8') as handle:
            assert handle.read() == 'SNAPSHOT'
        # ...and the original was preserved in the rollback folder
        rollback = os.path.join(str(tmp_path / 'rollback'), 'NGlobalOptions.xml', 'NGlobalOptions.xml')
        with open(rollback, encoding='utf-8') as handle:
            assert handle.read() == 'ORIGINAL'
        assert len(result.restored) == 1
        assert paths.PREFERENCES in result.restart_required

    def test_apply_skips_identical_files(self, paths, cs, tmp_path):
        snap_src = write(str(tmp_path / 'stage' / 'f.xml'), 'SAME')
        stage_item = make_item(paths, 'f.xml', paths.PREFERENCES, paths.KIND_FILE, snap_src)
        cs.take_snapshot([stage_item], str(tmp_path / 'snap'), user_id='U1', taken_at='2026')
        manifest = cs.read_manifest(str(tmp_path / 'snap'))
        live_file = write(str(tmp_path / 'live' / 'f.xml'), 'SAME')
        live_item = make_item(paths, 'f.xml', paths.PREFERENCES, paths.KIND_FILE, live_file)
        actions = cs.plan_restore(manifest, str(tmp_path / 'snap'), [live_item])

        result = cs.apply_restore(actions, str(tmp_path / 'rollback'))
        assert result.restored == []
        assert len(result.skipped) == 1
        # nothing was written to rollback because nothing was overwritten
        assert not os.path.exists(os.path.join(str(tmp_path / 'rollback'), 'f.xml'))

    def test_restore_can_be_scoped_to_categories(self, paths, cs, tmp_path):
        a = write(str(tmp_path / 'stage' / 'a.xml'), 'A')
        b = write(str(tmp_path / 'stage' / 'b.xml'), 'B')
        items = [
            make_item(paths, 'a.xml', paths.PREFERENCES, paths.KIND_FILE, a),
            make_item(paths, 'b.xml', paths.CAM, paths.KIND_FILE, b),
        ]
        cs.take_snapshot(items, str(tmp_path / 'snap'), user_id='U1', taken_at='2026')
        manifest = cs.read_manifest(str(tmp_path / 'snap'))
        actions = cs.plan_restore(manifest, str(tmp_path / 'snap'), items, categories=[paths.CAM])
        assert [act.key for act in actions] == ['b.xml']


class TestSnapshotItemsMap:
    def test_every_item_has_a_known_category_and_kind(self, paths):
        items = paths.snapshot_items(r'C:\AppData\Roaming', r'C:\AppData\Local', 'U1')
        assert items
        for item in items:
            assert item.category in paths.CATEGORIES
            assert item.kind in (paths.KIND_FILE, paths.KIND_GLOB, paths.KIND_TREE)
            if item.kind == paths.KIND_GLOB:
                assert item.pattern, f'{item.key} is a glob but has no pattern'

    def test_items_can_be_filtered_by_category(self, paths):
        items = paths.snapshot_items(r'C:\AppData\Roaming', r'C:\AppData\Local', 'U1')
        cam_only = paths.items_for_categories(items, [paths.CAM])
        assert cam_only and all(i.category == paths.CAM for i in cam_only)

    def test_layout_category_covers_window_and_palette_geometry(self, paths):
        items = paths.snapshot_items(r'C:\AppData\Roaming', r'C:\AppData\Local', 'U1')
        layout_keys = {i.key for i in items if i.category == paths.LAYOUT}
        assert 'NMachineSpecificOptions.xml' in layout_keys
        assert 'NULastDisplayedLayout.xml' in layout_keys
