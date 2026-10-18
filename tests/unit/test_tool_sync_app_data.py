# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync page data: what the palette shows (facts, tree, review rows) and how its decisions
become writes. Synthetic tools in the shape Tool.toJson() returns; no adsk."""

import copy
import importlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from test_tool_sync_core import TOOL, _lib_tool, _load, tool

app_data = _load('app_data')
machines, sync = _load('machines'), _load('sync')

KERN_URL = 'hub://Shop Hub/Kern/Fraisa.hub'
KERN = machines.rpm_key('hub://Shop Hub/Kern')


def _svg(_tool_json):
    return '<svg id="t"></svg>'


def _op(ref, name, tool_json, preset='Slotting', setup='Setup1', setup_id='s1', machine=None):
    return {'ref': ref, 'name': name, 'tool': tool_json, 'preset': preset, 'setup': setup,
            'setup_id': setup_id, 'machine': machine}


DATRON = {'vendor': 'Datron', 'model': 'M8Cube', 'description': ''}


class TestDocumentFacts:
    def test_machines_are_keyed_by_vendor_and_model_and_none_is_its_own(self):
        ops = [_op('1', 'Face', tool(), machine=DATRON), _op('2', 'Pocket', tool(), machine=DATRON),
               _op('3', 'Bore', None, setup='Setup2', setup_id='s2')]
        facts = app_data.document_facts(ops, selected_ids=['2'])
        assert [(m['label'], m['count']) for m in facts['machines']] == \
            [('Datron M8Cube', 2), ('(no machine)', 1)]
        assert [(s['name'], s['count']) for s in facts['setups']] == [('Setup1', 2), ('Setup2', 1)]
        assert [o['selected'] for o in facts['operations']] == [False, True, False]
        assert facts['operations'][2]['tool'] is None
        assert facts['operations'][0]['tool']['number'] == 78

    def test_a_machine_with_only_a_description_still_gets_a_key(self):
        assert app_data.machine_key({'vendor': '', 'model': '', 'description': 'Mill 2'}) == \
            ('desc|mill 2', 'Mill 2')


class TestChooseOperations:
    OPS = [_op('1', 'A', tool(), machine=DATRON),
           _op('2', 'B', tool(), setup='S2', setup_id='s2'),
           _op('3', 'C', tool(), setup='S2', setup_id='s2', machine=DATRON)]

    def test_document_scope_applies_setup_and_machine_filters(self):
        datron = app_data.machine_key(DATRON)[0]
        rows, _ = app_data.choose_operations(self.OPS, 'document', setup_ids=['s2'])
        assert [r['ref'] for r in rows] == ['2', '3']
        rows, _ = app_data.choose_operations(self.OPS, 'document', machine_keys=[datron])
        assert [r['ref'] for r in rows] == ['1', '3']
        rows, _ = app_data.choose_operations(self.OPS, 'document', ['2'], ['s2'], [datron])
        assert [r['ref'] for r in rows] == ['3']

    def test_selected_scope_keeps_the_given_ids_and_notes_missing_ones(self):
        rows, notes = app_data.choose_operations(self.OPS, 'selected', ['3', '9', '1', '3'])
        assert [r['ref'] for r in rows] == ['3', '1']
        assert len(notes) == 1 and '9' in notes[0]

    def test_unknown_scope_is_refused(self):
        with pytest.raises(app_data.PageError):
            app_data.choose_operations(self.OPS, 'everything')


class TestLibraryTree:
    PAIRS = [
        (KERN_URL, 'hub/Shop Hub/Kern/Fraisa.hub'),
        ('hub://Shop Hub/Kern/Drills/Taps.hub', 'hub/Shop Hub/Kern/Drills/Taps.hub'),
        ('hub://Shop Hub/Loose.hub', 'hub/Shop Hub/Loose.hub'),
        ('toollibraryroot://Local/Mine', 'local/Mine'),
    ]

    def _find(self, nodes, name):
        for n in nodes:
            if n['name'] == name:
                return n
            hit = self._find(n.get('children') or [], name)
            if hit:
                return hit
        return None

    def test_only_the_machine_folder_carries_the_badge_with_its_cap(self):
        tree = app_data.library_tree(self.PAIRS, {KERN: {'default': 24000}})
        assert [r['name'] for r in tree] == ['Hub', 'Local']
        kern = self._find(tree, 'Kern')
        assert kern['machine'] == {'id': 'hub://Shop Hub/Kern', 'name': 'Kern', 'cap': 24000.0}
        assert self._find(tree, 'Shop Hub')['machine'] is None
        assert self._find(tree, 'Drills')['machine'] is None
        assert [c['name'] for c in kern['children']] == ['Fraisa.hub', 'Drills']
        assert self._find(tree, 'Taps.hub')['machine']['name'] == 'Kern'
        assert self._find(tree, 'Loose.hub')['machine'] is None

    def test_a_machine_without_a_cap_reads_none(self):
        tree = app_data.library_tree(self.PAIRS, {})
        assert self._find(tree, 'Kern')['machine']['cap'] is None

    def test_every_library_appears_once_with_its_url(self):
        tree = app_data.library_tree(self.PAIRS, {})

        def leaves(nodes):
            return [x for n in nodes for x in ([n] if n['kind'] == 'library' else leaves(n['children']))]
        assert sorted(l['url'] for l in leaves(tree)) == sorted(u for u, _ in self.PAIRS)

    def test_percent_encoded_folders_read_plainly(self):
        tree = app_data.library_tree([('hub://Shop%20Hub/Kern/A.hub', 'hub/Shop Hub/Kern/A.hub')], {})
        assert self._find(tree, 'Shop Hub') is not None


class TestMachineSuggestions:
    PAIRS = [('hub://P3D/Datron/Fraisa.hub', 'hub/P3D/Datron/Fraisa.hub'),
             ('hub://P3D/Datron/Drills.hub', 'hub/P3D/Datron/Drills.hub'),
             ('hub://P3D/Kern/Mills.hub', 'hub/P3D/Kern/Mills.hub'),
             ('hub://P3D/KIA%20Lathe/Turning.hub', 'hub/P3D/KIA Lathe/Turning.hub'),
             ('hub://P3D/Loose.hub', 'hub/P3D/Loose.hub')]
    KERN_M = {'vendor': 'KERN', 'model': 'Micro HD', 'description': ''}

    def test_folders_are_distinct_machine_folders_with_plain_names(self):
        assert app_data.machine_folders(self.PAIRS) == [
            ('hub://P3D/Datron', 'Datron'), ('hub://P3D/Kern', 'Kern'),
            ('hub://P3D/KIA%20Lathe', 'KIA Lathe')]

    def test_each_machine_gets_its_folder_and_a_line_the_page_shows(self):
        ops = [_op('1', 'A', tool(), machine=DATRON), _op('2', 'B', tool(), machine=DATRON),
               _op('3', 'C', tool(), setup='S2', setup_id='s2'),
               _op('4', 'D', tool(), setup='S3', setup_id='s3', machine=self.KERN_M)]
        got = app_data.machine_suggestions(ops, self.PAIRS, {})
        datron = app_data.machine_key(DATRON)[0]
        assert list(got) == [datron, app_data.machine_key(self.KERN_M)[0]]   # no-machine: no entry
        assert [f['id'] for f in got[datron]['folders']] == ['hub://P3D/Datron']
        assert got[datron]['text'] == 'Suggested for Datron M8Cube: Datron (name matches the vendor)'
        json.dumps(got)
        # The page finds the folder by the tree's machine badge id: they must be the same id.
        tree = app_data.library_tree(self.PAIRS, {})
        badges = {n['machine']['id'] for n in tree[0]['children'][0]['children'] if n['machine']}
        assert got[datron]['folders'][0]['id'] in badges

    def test_no_confident_folder_says_so_and_suggests_nothing(self):
        ops = [_op('1', 'A', tool(), machine={'vendor': 'Haas', 'model': 'VF-2', 'description': ''})]
        entry = next(iter(app_data.machine_suggestions(ops, self.PAIRS, {}).values()))
        assert entry['folders'] == []
        assert entry['text'].startswith('No machine folder matches Haas VF-2 confidently')

    def test_the_settings_override_reaches_the_suggestion(self):
        ops = [_op('1', 'A', tool(), machine={'vendor': 'Haas', 'model': 'VF-2', 'description': ''})]
        settings = {machines.match_key('hub://P3D/Kern'): machines.match_row('Kern')}
        settings[machines.match_key('hub://P3D/Kern')]['default'] = 'vf-2'
        entry = next(iter(app_data.machine_suggestions(ops, self.PAIRS, settings).values()))
        assert [f['id'] for f in entry['folders']] == ['hub://P3D/Kern']
        assert 'your match term "vf-2"' in entry['text']

    def test_setups_on_different_machines_are_each_suggested_and_flagged(self):
        ops = [_op('1', 'A', tool(), machine=DATRON),
               _op('2', 'B', tool(), setup='S2', setup_id='s2', machine=self.KERN_M)]
        got = app_data.scope_suggestion(ops, self.PAIRS, {})
        assert got['mixed'] is True
        assert got['folders'] == ['hub://P3D/Datron', 'hub://P3D/Kern']
        assert '2 different machines' in got['lines'][0] and len(got['lines']) == 3
        single = app_data.scope_suggestion(ops[:1], self.PAIRS, {})
        assert (single['mixed'], single['folders']) == (False, ['hub://P3D/Datron'])
        assert app_data.scope_suggestion([_op('9', 'Z', tool())], self.PAIRS, {}) is None

    def test_a_pick_outside_the_suggested_folder_is_noted(self):
        sug = app_data.scope_suggestion([_op('1', 'A', tool(), machine=DATRON)], self.PAIRS, {})
        labels = dict(self.PAIRS)
        inside, outside = self.PAIRS[0][0], self.PAIRS[2][0]
        assert app_data.suggestion_notes(sug, [inside], labels) == []
        notes = app_data.suggestion_notes(sug, [inside, outside, self.PAIRS[4][0]], labels)
        assert len(notes) == 1 and '2 picked' in notes[0] and 'hub/P3D/Kern/Mills.hub' in notes[0]
        assert 'Fraisa' not in notes[0]
        assert app_data.suggestion_notes(None, [outside], labels) == []


class TestPullPlan:
    def test_rows_carry_cards_flat_changes_and_every_operation_using_the_tool(self):
        scoped = [_op('1', 'Face', tool())]
        everything = scoped + [_op('2', 'Pocket', tool(), preset='Finishing'),
                               _op('3', 'Other', tool(guid='g-other'))]
        lib = [(0, _lib_tool(description='Library name', geometry=dict(TOOL['geometry'], LB=2.0)))]
        rows, state = app_data.pull_plan(scoped, everything, lib, 'product_id', _svg)
        row = rows[0]
        assert row['status'] == 'match' and row['chosen'] == '0'
        assert row['left']['operations'] == ['Face']
        assert row['left']['all_operations'] == ['Face', 'Pocket']
        assert row['left']['svg'] == '<svg id="t"></svg>'
        fields = {(c['group'], c['field']): (c['before'], c['after'])
                  for c in row['candidates'][0]['changes']}
        assert fields[('name', 'description')] == ('1/4" 3FL Bull', 'Library name')
        assert fields[('lbh', 'geometry.LB')] == ('1.5', '2')
        assert json.loads(json.dumps(rows)) == rows        # the page payload is plain JSON
        assert set(state['rows']) == {'p0'}

    def test_a_renderer_failure_is_a_placeholder_not_a_failed_page(self):
        def broken(_tool_json):
            raise RuntimeError('cannot draw')
        rows, _ = app_data.pull_plan([_op('1', 'Face', tool())], [_op('1', 'Face', tool())],
                                     [(0, _lib_tool())], 'product_id', broken)
        assert rows[0]['left']['svg'] == '' and rows[0]['candidates'][0]['svg'] == ''

    def test_unknown_method_is_refused(self):
        with pytest.raises(app_data.PageError):
            app_data.pull_plan([], [], [], 'colour')


class TestPullWrites:
    def _state(self, lib_tool=None):
        scoped = [_op('1', 'Face', tool())]
        everything = scoped + [_op('2', 'Pocket', tool(), preset='Finishing')]
        lib = [(0, lib_tool or _lib_tool(description='Library name',
                                         geometry=dict(TOOL['geometry'], LB=2.0)))]
        return app_data.pull_plan(scoped, everything, lib, 'product_id')[1]

    def test_the_write_is_the_ticked_groups_only(self):
        writes, results = app_data.pull_writes(
            {'replace_in': 'selected', 'rows': [{'id': 'p0', 'chosen': '0', 'groups': ['lbh']}]},
            self._state())
        assert results == []
        assert writes[0]['tool']['geometry']['LB'] == 2.0
        assert writes[0]['tool']['description'] == TOOL['description']
        assert [o['name'] for o in writes[0]['operations']] == ['Face']

    def test_replace_in_all_reaches_every_operation_using_the_tool(self):
        writes, _ = app_data.pull_writes(
            {'replace_in': 'all', 'rows': [{'id': 'p0', 'chosen': '0', 'groups': ['lbh']}]},
            self._state())
        assert [(o['name'], o['preset']) for o in writes[0]['operations']] == \
            [('Face', 'Slotting'), ('Pocket', 'Finishing')]

    def test_none_unticked_unknown_and_refused_never_write(self):
        state = self._state(_lib_tool(unit='millimeters', geometry={'LB': 50.0}))
        for decision, status, text in (
                ({'chosen': 'none', 'groups': ['lbh']}, 'skipped', 'None'),
                ({'chosen': '0', 'groups': []}, 'skipped', 'nothing ticked'),
                ({'chosen': '0', 'groups': ['colour']}, 'failed', 'colour'),
                ({'chosen': '0', 'groups': ['presets']}, 'failed', 'untick Presets'),
                ({'chosen': '7', 'groups': ['lbh']}, 'failed', '7')):
            writes, results = app_data.pull_writes({'rows': [dict(decision, id='p0')]}, state)
            assert writes == [] and results[0]['status'] == status and text in results[0]['message']

    def test_an_unchanged_tool_is_skipped(self):
        state = self._state(_lib_tool())
        writes, results = app_data.pull_writes({'rows': [{'id': 'p0', 'chosen': '0',
                                                           'groups': ['lbh', 'geometry']}]}, state)
        assert writes == [] and results[0]['status'] == 'skipped'

    def test_a_push_plan_cannot_be_applied_as_a_pull(self):
        with pytest.raises(app_data.PageError):
            app_data.pull_writes({'rows': []}, {'mode': 'push', 'rows': {}})


def _entry(ref, name, tool_json, preset='Slotting', rpm_value=8000.0, typed=None):
    return dict(_op(ref, name, tool_json, preset), values={'tool_spindleSpeed': rpm_value},
                expressions=typed or {})


class TestPushSources:
    def test_operation_values_go_into_the_preset_it_uses(self):
        sources = app_data.push_sources([_entry('1', 'Face', tool(), typed={'tool_spindleSpeed': '8000'})],
                                        use_operation_values=True)
        src = sources[0]
        preset = src['tool']['start-values']['presets'][0]
        assert preset['n'] == 8000 and preset['guid'] == 'p-1'
        assert src['presets_refused'] == ''
        assert ('preset Slotting / n', 9167.32, 8000.0) in \
            [(c['field'], c['before'], c['after']) for c in src['preset_changes']]

    def test_two_operations_disagreeing_on_one_preset_refuse_presets(self):
        sources = app_data.push_sources([_entry('1', 'Face', tool(), rpm_value=8000.0),
                                         _entry('2', 'Pocket', tool(), rpm_value=7000.0)], True)
        assert len(sources) == 1 and 'Face' in sources[0]['presets_refused']
        assert 'Pocket' in sources[0]['presets_refused']

    def test_two_operations_agreeing_are_one_source(self):
        sources = app_data.push_sources([_entry('1', 'Face', tool()), _entry('2', 'Pocket', tool())],
                                        True)
        assert len(sources) == 1 and sources[0]['presets_refused'] == ''
        assert [o['name'] for o in sources[0]['operations']] == ['Face', 'Pocket']

    def test_an_operation_without_a_preset_is_noted_not_pushed(self):
        sources = app_data.push_sources([_entry('1', 'Face', tool(), preset='')], True)
        assert sources[0]['preset_changes'] == [] and 'uses no preset' in sources[0]['notes'][0]

    def test_stored_presets_mode_pushes_the_tool_as_it_is(self):
        sources = app_data.push_sources([_entry('1', 'Face', tool())], False)
        assert sources[0]['tool'] == TOOL and sources[0]['preset_changes'] == []


class TestPushWrites:
    def _plan(self, libraries, settings=None, doc=None):
        sources = app_data.push_sources([_entry('1', 'Face', doc or tool(description='Renamed'))],
                                        False)
        return app_data.push_plan(sources, libraries, 'product_id', settings or {}, {}, _svg)

    def test_each_candidate_writes_its_own_groups(self):
        libs = [{'url': KERN_URL, 'tools': [(0, _lib_tool()), (1, _lib_tool(guid='l2'))]}]
        rows, state = self._plan(libs)
        assert [c['ref'] for c in rows[0]['candidates']] == ['0', '1']
        by_url, docs, results = app_data.push_writes({'rows': [{'id': 's0', 'candidates': [
            {'ref': '0', 'enabled': True, 'groups': ['name']},
            {'ref': '1', 'enabled': False, 'groups': ['name']}]}]}, state)
        assert docs == [] and [r['status'] for r in results] == ['skipped']
        assert [(w['index'], w['after']['description']) for w in by_url[KERN_URL]] == [(0, 'Renamed')]

    def test_rpm_clamps_are_on_the_page_and_in_the_write(self):
        libs = [{'url': KERN_URL, 'tools': [(0, _lib_tool())]}]
        rows, state = self._plan(libs, {KERN: {'default': 6000}})
        cand = rows[0]['candidates'][0]
        assert cand['cap'] == 6000 and cand['machine'] == 'Kern'
        assert cand['clamps']['with_presets'][0]['line'].startswith('9167 -> 6000 rpm')
        by_url, _docs, _ = app_data.push_writes({'rows': [{'id': 's0', 'candidates': [
            {'ref': '0', 'enabled': True, 'groups': ['presets']}]}]}, state)
        assert by_url[KERN_URL][0]['after']['start-values']['presets'][0]['n'] == 6000

    def test_one_library_tool_targeted_twice_is_written_once(self):
        lib = {'url': KERN_URL, 'tools': [(0, _lib_tool())]}
        sources = app_data.push_sources([_entry('1', 'A', tool(description='One')),
                                         _entry('2', 'B', tool(guid='g-2', description='Two'))], False)
        _rows, state = app_data.push_plan(sources, [lib], 'product_id', {}, {})
        pick = [{'ref': '0', 'enabled': True, 'groups': ['name']}]
        by_url, _docs, results = app_data.push_writes(
            {'rows': [{'id': 's0', 'candidates': pick}, {'id': 's1', 'candidates': pick}]}, state)
        assert len(by_url[KERN_URL]) == 1
        assert results[0]['status'] == 'failed' and 'also targeted' in results[0]['message']

    def test_document_update_only_when_asked_and_allowed(self):
        sources = app_data.push_sources([_entry('1', 'Face', tool())], True)
        _rows, state = app_data.push_plan(sources, [], 'product_id', {}, {})
        _by_url, docs, _ = app_data.push_writes({'rows': [{'id': 's0', 'update_document': False}]},
                                                state)
        assert docs == []
        _by_url, docs, _ = app_data.push_writes({'rows': [{'id': 's0', 'update_document': True}]},
                                                state)
        assert docs[0]['tool']['start-values']['presets'][0]['n'] == 8000


class TestLibraryWrites:
    def test_only_targets_unchanged_since_the_preview_are_replaced_in_the_fresh_json(self):
        planned = [_lib_tool(), _lib_tool(guid='l2')]
        stored = {'data': copy.deepcopy(planned) + [_lib_tool(guid='added-since')]}
        stored['data'][1]['description'] = 'edited by someone else'
        writes = [{'row': 'a0', 'ref': None, 'url': KERN_URL, 'index': i, 'before': planned[i],
                   'after': dict(planned[i], description=f'new {i}'), 'name': 'x'} for i in (0, 1)]
        merged, indices, refused = app_data.merge_library_writes(stored, writes)
        assert indices == [0] and merged['data'][0]['description'] == 'new 0'
        assert merged['data'][1]['description'] == 'edited by someone else'
        assert merged['data'][2]['guid'] == 'added-since'
        assert refused[0]['status'] == 'failed' and 'changed since the preview' in refused[0]['message']
        assert stored['data'][0]['description'] == TOOL['description']     # input untouched


class TestAudit:
    def test_rows_and_writes_follow_the_ticks(self):
        libs = [{'url': KERN_URL, 'tools': [(0, _lib_tool()), (1, _lib_tool(guid='l2'))]}]
        rows, state = app_data.audit_plan(libs, {KERN: {'default': 6000}}, {KERN_URL: 'hub/Kern/F'})
        assert [r['id'] for r in rows] == ['a0', 'a1'] and rows[0]['library'] == 'hub/Kern/F'
        by_url, results = app_data.audit_writes({'rows': [{'id': 'a0', 'enabled': True},
                                                          {'id': 'a1', 'enabled': False}]}, state)
        assert [w['index'] for w in by_url[KERN_URL]] == [0]
        assert by_url[KERN_URL][0]['after']['start-values']['presets'][0]['n'] == 6000
        assert [r['status'] for r in results] == ['skipped']


class TestFormatting:
    def test_values_read_plainly(self):
        assert app_data.fmt(None) == '(none)' and app_data.fmt(59.379999999999995) == '59.38'
        assert app_data.fmt({'b': 1, 'a': 2}) == '{"a": 2, "b": 1}' and app_data.fmt(True) == 'yes'

    def test_inch_tool_facts_stay_in_inches(self):
        facts = app_data.facts(_load('toolrecord').summarize(tool()))
        assert 'D 0.2500 in' in facts and 'T78' in facts and '3 fl' in facts

    def test_summary_counts_each_outcome(self):
        lines = [app_data.result_line('r', s, '') for s in ('done', 'done', 'failed', 'skipped')]
        assert app_data.summary(lines) == '2 done, 1 failed, 1 skipped'
        assert app_data.summary([]) == 'nothing to do'


_SHEETS_DIR = Path(__file__).parents[2] / 'commands' / 'setupSheets'
_SHEETS_PKG = 'setup_sheets_for_tool_sync'


def _sheets(sub):
    if _SHEETS_PKG not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            _SHEETS_PKG, _SHEETS_DIR / '__init__.py', submodule_search_locations=[str(_SHEETS_DIR)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[_SHEETS_PKG] = mod
        spec.loader.exec_module(mod)
    return importlib.import_module(f'{_SHEETS_PKG}.{sub}')


def test_the_setup_sheet_renderer_draws_a_synced_tool():
    converter, renderer = _sheets('tool_json'), _sheets('tool_renderer')
    rows, _ = app_data.pull_plan([_op('1', 'Face', tool())], [_op('1', 'Face', tool())],
                                 [(0, _lib_tool())], 'product_id',
                                 lambda t: renderer.render_tool_svg(converter.from_tool_json(t),
                                                                    height_px=150))
    assert rows[0]['left']['svg'].lstrip().startswith('<svg')
    assert rows[0]['candidates'][0]['svg'].lstrip().startswith('<svg')
