# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The pure library-backups store: encode a url to a folder, write/list/read backups, prune by
retention. No adsk; backups.py has no relative imports, so it loads straight from its file."""

import importlib.util
import os

import pytest

_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                     'commands', 'updateTools', 'backups.py')
_spec = importlib.util.spec_from_file_location('fe_backups_under_test', _PATH)
backups = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backups)

DAY = 86400.0


def lib_json(n):
    return {'data': [{'guid': f'g{i}', 'description': f'Tool {i}'} for i in range(n)]}


def test_a_backup_is_listed_with_its_metadata_and_reads_back_byte_for_byte(tmp_path):
    base = str(tmp_path)
    content = lib_json(3)
    entry = backups.write_backup(base, 'cloud://Shop.tools', content, now=1000.0)
    assert entry['tool_count'] == 3 and entry['url'] == 'cloud://Shop.tools'
    (listed,) = backups.list_backups(base, 'cloud://Shop.tools')
    assert (listed['file'], listed['tool_count'], listed['timestamp']) == (entry['file'], 3, 1000.0)
    assert backups.read_backup(base, 'cloud://Shop.tools', listed['file']) == content


def test_two_different_libraries_never_share_a_folder(tmp_path):
    base = str(tmp_path)
    backups.write_backup(base, 'cloud://A.tools', lib_json(1), now=1.0)
    backups.write_backup(base, 'cloud://B.tools', lib_json(2), now=2.0)
    assert backups.url_key('cloud://A.tools') != backups.url_key('cloud://B.tools')
    assert [e['tool_count'] for e in backups.list_backups(base, 'cloud://A.tools')] == [1]
    assert [e['tool_count'] for e in backups.list_backups(base, 'cloud://B.tools')] == [2]


def test_a_urls_encoding_and_trailing_slash_do_not_change_its_folder(tmp_path):
    assert backups.url_key('hub://H/FE%20Test.hub') == backups.url_key('hub://H/FE Test.hub/')
    base = str(tmp_path)
    backups.write_backup(base, 'hub://H/FE%20Test.hub', lib_json(4), now=1.0)
    # The decoded, slash-trailed spelling finds the same backup.
    assert [e['tool_count'] for e in backups.list_backups(base, 'hub://H/FE Test.hub/')] == [4]


def test_newest_backup_is_listed_first(tmp_path):
    base = str(tmp_path)
    for t in (10.0, 30.0, 20.0):
        backups.write_backup(base, 'cloud://A.tools', lib_json(int(t)), now=t)
    assert [e['timestamp'] for e in backups.list_backups(base, 'cloud://A.tools')] == \
        [30.0, 20.0, 10.0]


def test_retention_keeps_the_recent_count_and_everything_within_the_day_window(tmp_path):
    base = str(tmp_path)
    url = 'cloud://A.tools'
    # keep_recent=1 protects only the newest; keep_days=5 keeps 6d and 7d (within 5 days of 8d),
    # and drops the 0d version that is both past the count and older than the window.
    stamps = {}
    for t in (0.0, 6 * DAY, 7 * DAY, 8 * DAY):
        stamps[t] = backups.write_backup(base, url, lib_json(1), now=t,
                                         keep_recent=1, keep_days=5)['file']
    kept = {e['file'] for e in backups.list_backups(base, url)}
    assert kept == {stamps[8 * DAY], stamps[7 * DAY], stamps[6 * DAY]}
    directory = backups.url_dir(base, url)
    assert not os.path.exists(os.path.join(directory, stamps[0.0]))


def test_the_day_window_keeps_a_version_exactly_at_the_cutoff(tmp_path):
    base = str(tmp_path)
    url = 'cloud://A.tools'
    final = 100 * DAY
    cutoff = final - 5 * DAY
    below = backups.write_backup(base, url, lib_json(1), now=cutoff - 1,
                                 keep_recent=1, keep_days=5)['file']
    edge = backups.write_backup(base, url, lib_json(1), now=cutoff,
                                keep_recent=1, keep_days=5)['file']
    newest = backups.write_backup(base, url, lib_json(1), now=final,
                                  keep_recent=1, keep_days=5)['file']
    kept = {e['file'] for e in backups.list_backups(base, url)}
    # timestamp >= cutoff is kept; a strict > would drop the edge version.
    assert kept == {newest, edge} and below not in kept


def test_a_missing_folder_lists_as_empty(tmp_path):
    assert backups.list_backups(str(tmp_path), 'cloud://Never.tools') == []


@pytest.mark.parametrize('name', ['../escape.json', 'sub/evil.json', 'a.meta.json', 'a.txt'])
def test_read_backup_refuses_a_name_that_is_not_a_plain_backup_file(tmp_path, name):
    with pytest.raises(ValueError):
        backups.read_backup(str(tmp_path), 'cloud://A.tools', name)
