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
            [('Datron M8Cube', 2), ('No machine', 1)]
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
        assert got[datron]['text'] == 'Suggested: Datron - name matches the vendor'
        assert got[datron]['line'] == 'Datron M8Cube: Datron - name matches the vendor'
        json.dumps(got)
        # The page finds the folder by the tree's machine badge id: they must be the same id.
        tree = app_data.library_tree(self.PAIRS, {})
        badges = {n['machine']['id'] for n in tree[0]['children'][0]['children'] if n['machine']}
        assert got[datron]['folders'][0]['id'] in badges

    def test_no_confident_folder_says_so_and_suggests_nothing(self):
        ops = [_op('1', 'A', tool(), machine={'vendor': 'Haas', 'model': 'VF-2', 'description': ''})]
        entry = next(iter(app_data.machine_suggestions(ops, self.PAIRS, {}).values()))
        assert entry['folders'] == []
        assert entry['text'].startswith('No machine folder matches Haas VF-2')
        assert entry['text'].endswith('set match terms in Settings > Tool Sync.')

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
        assert 'use 2 machines' in got['lines'][0] and len(got['lines']) == 3
        assert got['lines'][1].startswith('Datron M8Cube: Datron')
        single = app_data.scope_suggestion(ops[:1], self.PAIRS, {})
        assert (single['mixed'], single['folders']) == (False, ['hub://P3D/Datron'])
        assert app_data.scope_suggestion([_op('9', 'Z', tool())], self.PAIRS, {}) is None

    def test_a_pick_outside_the_suggested_folder_is_noted(self):
        sug = app_data.scope_suggestion([_op('1', 'A', tool(), machine=DATRON)], self.PAIRS, {})
        labels = dict(self.PAIRS)
        inside, outside = self.PAIRS[0][0], self.PAIRS[2][0]
        assert app_data.suggestion_notes(sug, [inside], labels) == []
        notes = app_data.suggestion_notes(sug, [inside, outside, self.PAIRS[4][0]], labels)
        assert len(notes) == 1 and '2 selected' in notes[0] and 'hub/P3D/Kern/Mills.hub' in notes[0]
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
                ({'chosen': '0', 'groups': []}, 'skipped', 'Nothing selected'),
                ({'chosen': '0', 'groups': ['colour']}, 'failed', 'colour'),
                ({'chosen': '0', 'groups': ['presets']}, 'failed', 'clear Presets'),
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
        assert results[0]['status'] == 'failed' and 'also the target' in results[0]['message']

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
        assert app_data.summary([]) == 'Nothing to apply'


# ---------------------------------------------------------------------------------------------
# Setups stacked in browser order; operation-dialog and right-click routes
# ---------------------------------------------------------------------------------------------
KERN_M = {'vendor': 'KERN', 'model': 'Micro HD', 'description': ''}


class TestStackedSetups:
    def test_setups_follow_browser_order_with_their_machine_and_operations(self):
        setup_rows = [{'id': 's2', 'name': 'Op 20', 'machine': KERN_M},
                      {'id': 's1', 'name': 'Op 10', 'machine': DATRON},
                      {'id': 's3', 'name': 'Empty', 'machine': None}]
        ops = [_op('1', 'Face', tool(), setup='Op 10', setup_id='s1', machine=DATRON),
               _op('2', 'Bore', tool(), setup='Op 20', setup_id='s2', machine=KERN_M),
               _op('3', 'Pocket', tool(), setup='Op 10', setup_id='s1', machine=DATRON)]
        setups = app_data.document_facts(ops, (), setup_rows)['setups']
        assert [(s['name'], s['machine'], s['operation_ids']) for s in setups] == [
            ('Op 20', 'KERN Micro HD', ['2']), ('Op 10', 'Datron M8Cube', ['1', '3']),
            ('Empty', 'No machine', [])]

    def test_a_setup_only_the_operations_name_is_still_listed(self):
        ops = [_op('1', 'Face', tool(), setup='Lost', setup_id='s9')]
        setups = app_data.document_facts(ops, (), [{'id': 's1', 'name': 'Op 10', 'machine': None}])
        assert [s['id'] for s in setups['setups']] == ['s1', 's9']


class TestDialogRoute:
    PAIRS = [('hub://P3D/Datron/Fraisa.hub', 'hub/P3D/Datron/Fraisa.hub'),
             ('hub://P3D/Datron/Drills.hub', 'hub/P3D/Datron/Drills.hub'),
             ('hub://P3D/Kern/Mills.hub', 'hub/P3D/Kern/Mills.hub')]
    OPS = [_op('1', 'Face', tool(), machine=DATRON),
           _op('2', 'Bore', tool(), setup='S2', setup_id='s2', machine=KERN_M)]

    def _route(self, mode, ids, remembered=None, source='operation_dialog'):
        facts_out = app_data.document_facts(self.OPS)
        suggestions = app_data.machine_suggestions(self.OPS, self.PAIRS, {})
        tree = app_data.library_tree(self.PAIRS, {})
        pre = {'mode': mode, 'scope': 'selected', 'operation_ids': ids, 'source': source}
        return app_data.dialog_route(pre, facts_out, suggestions, tree, remembered)

    def test_select_assembly_opens_the_review_when_the_one_suggested_library_resolves(self):
        route = self._route('pull', ['2'])
        assert (route['view'], route['auto_plan'], route['library']) == \
            ('review', True, 'hub://P3D/Kern/Mills.hub')
        assert route['title'] == 'Update tool from library'

    def test_a_folder_with_several_libraries_shows_the_picker_first(self):
        route = self._route('pull', ['1'])
        assert (route['view'], route['auto_plan'], route['library']) == ('choose', False, None)
        assert '2 libraries' in route['note']

    def test_the_remembered_default_wins_only_while_it_is_still_in_the_tree(self):
        datron = app_data.machine_key(DATRON)[0]
        route = self._route('pull', ['1'], {datron: 'hub://P3D/Datron/Drills.hub'})
        assert (route['view'], route['library']) == ('review', 'hub://P3D/Datron/Drills.hub')
        gone = self._route('pull', ['1'], {datron: 'hub://P3D/Datron/Deleted.hub'})
        assert gone['library'] is None and gone['view'] == 'choose'

    def test_get_cutting_data_opens_save_preset_for_exactly_one_operation(self):
        route = self._route('preset', ['1'])
        assert (route['view'], route['auto_plan'], route['operation_ids'], route['title']) == \
            ('preset', True, ['1'], 'Save preset')
        two = self._route('preset', ['1', '2'], source='context_menu')
        assert two['view'] == 'choose' and not two['auto_plan'] and '2 operations' in two['note']
        missing = self._route('preset', ['99'])
        assert missing['operation_ids'] == [] and 'no longer in the document' in missing['note']

    def test_the_toolbar_and_push_open_the_main_window(self):
        assert self._route(None, ['1']) is None and self._route('push', ['1']) is None
        facts_out = app_data.document_facts(self.OPS)
        assert app_data.dialog_route(None, facts_out, {}, []) is None

    def test_the_page_states_the_fixed_button_labels_exactly(self):
        assert app_data.DIALOG_BUTTONS == (('Select Assembly...', 'Update tool from library'),
                                           ('Get Cutting Data', 'Save preset'))
        assert ("The two operation-dialog buttons carry Fusion's fixed labels (Select Assembly... "
                "= Update tool from library; Get Cutting Data = Save preset).") in _page()


_PAGE = Path(__file__).parents[2] / 'commands' / 'updateTools' / 'resources' / 'toolsync.html'


def _page():
    return _PAGE.read_text(encoding='utf-8')


def test_the_page_copy_uses_fusion_wording():
    """Every user-visible string on the page: HTML text and attributes, and the script's string
    literals (comments and identifiers are not shown, so they are left out)."""
    import re
    text = re.sub(r'<!--.*?-->|<style>.*?</style>', ' ', _page(), flags=re.S)
    markup, _, script = text.partition('<script>')
    literals = re.findall(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"", script)
    shown = markup + '\n' + '\n'.join(literals)
    for word in (r'\b(un)?tick', r'\bgrab', r"\blet's", r'\bnice\b', r'\bpick (one|the)'):
        assert not re.search(word, shown, re.I), word
    assert not re.search(r'[A-Za-z.)]!(\s|$|\')', shown), 'exclamation mark'
    for trope in ('badge', 'banner', 'box-shadow', 'gradient', 'border-radius: 6', 'border-radius: 8'):
        assert trope not in _page(), trope


# ---------------------------------------------------------------------------------------------
# Clean Unused Tools
# ---------------------------------------------------------------------------------------------
def _doc_tools():
    return [(0, tool(guid='d0')), (1, tool(guid='d1', description='Spare', **{
        'post-process': dict(TOOL['post-process'], number=12)})),
        (2, tool(guid='d2', unit='millimeters', description='6mm Drill',
                 geometry={'DC': 6.0, 'NOF': 2}, **{'post-process': {'number': 3}}))]


class TestClean:
    def test_rows_name_the_tool_number_and_diameter_in_its_own_unit(self):
        rows, state, notes = app_data.clean_view([1, {'index': 2, 'note': 'untick me'}, {'index': 7}],
                                                 _doc_tools(), _svg)
        assert [(r['title'], r['number'], r['diameter'], r['checked']) for r in rows] == [
            ('Spare', 'T12', '0.2500 in', True), ('6mm Drill', 'T3', '6.000 mm', True)]
        assert rows[1]['note'] == 'clear me'
        assert len(notes) == 1 and '7' in notes[0]
        assert json.loads(json.dumps(rows)) == rows and set(state['rows']) == {'c0', 'c1'}

    def test_only_checked_rows_become_targets(self):
        _rows, state, _ = app_data.clean_view([1, 2], _doc_tools())
        targets, results = app_data.clean_writes({'rows': [{'id': 'c0', 'enabled': True},
                                                            {'id': 'c1', 'enabled': False},
                                                            {'id': 'zz', 'enabled': True}]}, state)
        assert [t['index'] for t in targets] == [1]
        assert [(r['status'], r['row']) for r in results] == [('skipped', 'c1'), ('failed', 'zz')]
        with pytest.raises(app_data.PageError):
            app_data.clean_writes({'rows': []}, {'mode': 'dedupe', 'rows': {}})

    def test_a_tool_changed_or_now_used_since_the_preview_is_not_removed(self):
        _rows, state, _ = app_data.clean_view([0, 1, 2], _doc_tools())
        targets, _ = app_data.clean_writes({'rows': [{'id': i, 'enabled': True}
                                                     for i in ('c0', 'c1', 'c2')]}, state)
        now = _doc_tools()
        now[0] = (0, tool(guid='d0', description='edited'))
        keep, refused = app_data.clean_recheck(targets, now, {1: ['Face']})
        assert [t['index'] for t in keep] == [2]
        assert ['changed since' in r['message'] for r in refused] == [True, False]
        assert 'Face' in refused[1]['message']

    def test_every_target_gets_a_result_and_silence_is_a_failure(self):
        targets = [{'row': f'c{i}', 'index': i, 'name': f'T{i}'} for i in range(3)]
        results = app_data.clean_results(targets, [0], [(1, 'in use by Face')])
        assert [(r['status'], r['message']) for r in results] == [
            ('done', 'Removed from the document.'), ('failed', 'in use by Face'),
            ('failed', 'The removal reported no result for this tool.')]


# ---------------------------------------------------------------------------------------------
# Deduplicate Tools
# ---------------------------------------------------------------------------------------------
def _dedupe_rows():
    identical = {'status': 'identical', 'keep': 0,
                 'tools': [{'index': 0, 'uses': ['Face', 'Pocket']}, {'index': 1, 'uses': 1}],
                 'relink': [{'op_name': 'Bore', 'op_id': 9, 'from_index': 1, 'to_index': 0}],
                 'renumber_options': []}
    near = {'id': 'n1', 'status': 'near', 'keep': None,
            'tools': [{'index': 0, 'uses': 2, 'differences': [{'field': 'holder', 'value': 'HSK'}]},
                      {'index': 2, 'uses': 0, 'differences': ['stick-out 1.5 in']}],
            'relink': [], 'renumber_options': [{'index': 2, 'number': 13}]}
    return [identical, near]


class TestDedupe:
    def test_groups_carry_the_kept_tool_relinks_and_differences(self):
        rows, state, notes = app_data.dedupe_view(_dedupe_rows(), _doc_tools(),
                                                  {0: ['Face', 'Pocket'], 1: ['Bore']}, _svg)
        assert notes == [] and [r['id'] for r in rows] == ['d0', 'n1']
        ident, near = rows
        assert ident['keep'] == 0 and [t['uses'] for t in ident['tools']] == [2, 1]
        assert ident['relink'] == [{'op_name': 'Bore', 'op_id': '9', 'from': 'T12 Spare',
                                    'to': 'T78 1/4" 3FL Bull'}]
        assert near['tools'][0]['differences'] == ['holder: HSK']
        assert near['renumber_options'] == [{'index': 2, 'title': 'T3 6mm Drill', 'number': 13}]
        assert state['rows']['d0']['row']['id'] == 'd0'       # the id the engine is handed
        assert json.loads(json.dumps(rows)) == rows

    def test_a_group_naming_fewer_than_two_document_tools_is_dropped_and_noted(self):
        rows, _state, notes = app_data.dedupe_view(
            [{'status': 'identical', 'keep': 0, 'tools': [{'index': 0}, {'index': 42}]}],
            _doc_tools(), {})
        assert rows == [] and len(notes) == 1

    def _state(self):
        return app_data.dedupe_view(_dedupe_rows(), _doc_tools(), {})[1]

    def test_decisions_are_checked_before_the_engine_runs(self):
        decisions, results = app_data.dedupe_decisions({'rows': [
            {'id': 'd0', 'action': 'merge'},                                   # keeps the row's keep
            {'id': 'n1', 'action': 'renumber', 'renumber': {'2': '13'}},       # JSON keys are text
        ]}, self._state(), {78, 12, 3})
        assert results == []
        assert decisions == {'d0': {'action': 'merge', 'keep': 0, 'renumber': {}},
                             'n1': {'action': 'renumber', 'keep': None, 'renumber': {2: 13}}}

    def test_bad_decisions_are_refused_and_named(self):
        for decision, text in (({'action': 'merge', 'keep': 1}, 'not in this group'),
                               ({'action': 'renumber', 'renumber': {'2': '12'}}, 'already in use'),
                               ({'action': 'renumber', 'renumber': {'2': '0'}}, 'positive'),
                               ({'action': 'renumber', 'renumber': {'2': '1.5'}}, 'positive'),
                               ({'action': 'renumber', 'renumber': {}}, 'Enter the new tool number'),
                               ({'action': 'delete'}, 'Unknown action')):
            decisions, results = app_data.dedupe_decisions(
                {'rows': [dict(decision, id='n1')]}, self._state(), {78, 12, 3})
            assert decisions == {} and results[0]['status'] == 'failed', decision
            assert text in results[0]['message'], (decision, results[0]['message'])

    def test_no_resolution_selected_is_a_skip(self):
        decisions, results = app_data.dedupe_decisions(
            {'rows': [{'id': 'n1', 'action': None}]}, self._state(), set())
        assert decisions == {} and results[0]['status'] == 'skipped'

    def test_a_number_taken_by_an_earlier_row_in_the_same_apply_is_refused(self):
        rows = _dedupe_rows()
        rows.append(dict(rows[1], id='n2'))
        state = app_data.dedupe_view(rows, _doc_tools(), {})[1]
        pick = {'action': 'renumber', 'renumber': {'2': '40'}}
        decisions, results = app_data.dedupe_decisions(
            {'rows': [dict(pick, id='n1'), dict(pick, id='n2')]}, state, set())
        assert list(decisions) == ['n1'] and 'already in use' in results[0]['message']

    def test_a_group_whose_tools_changed_since_the_preview_is_refused(self):
        state = self._state()
        now = _doc_tools()
        now[1] = (1, tool(guid='d1', description='edited'))
        decisions = {'d0': {'action': 'merge', 'keep': 0, 'renumber': {}},
                     'n1': {'action': 'merge', 'keep': 0, 'renumber': {}}}
        kept, refused = app_data.dedupe_recheck(decisions, state, now)
        assert list(kept) == ['n1'] and 'T12 Spare' in refused[0]['message']

    def test_engine_results_never_report_success_without_a_status(self):
        out = app_data.engine_results([
            {'row': 'd0', 'ok': True, 'op_name': 'Bore', 'message': 'relinked'},
            {'row': 'd0', 'status': 'failed', 'why': 'feed per tooth cannot be preserved'},
            {'row': 'd0', 'message': 'something happened'}, 'garbage'], ['d0', 'n1'])
        assert [(r['row'], r['status']) for r in out] == [
            ('d0', 'done'), ('d0', 'failed'), ('d0', 'failed'), ('', 'failed'), ('n1', 'failed')]
        assert out[0]['target'] == 'Bore' and 'preserved' in out[1]['message']


# ---------------------------------------------------------------------------------------------
# Save preset
# ---------------------------------------------------------------------------------------------
class TestPreset:
    OP = _op('5', 'Adaptive1', tool(), preset='Slotting', machine=DATRON)

    def test_fields_read_with_fusion_labels_in_the_tool_unit(self):
        assert app_data.preset_field('v_f', True) == ('Cutting feedrate', 'in/min')
        assert app_data.preset_field('preset Slotting / n', False) == ('Spindle speed', 'rpm')
        assert app_data.preset_field('tool_feedPerTooth', False) == ('Feed per tooth', 'mm')
        assert app_data.preset_field('expressions.tool_feedPlunge', True) == \
            ('Plunge feedrate (expression)', '')
        assert app_data.preset_field('mystery', True) == ('mystery', '')

    def test_update_shows_before_and_after_with_units(self):
        view = app_data.preset_view({'mode': 'update', 'target': 'Slotting', 'unchanged': False,
                                     'collision': None, 'diff': [
                                         {'field': 'n', 'before': 9167.32, 'after': 8000.0},
                                         {'field': 'v_f', 'before': 82.506, 'after': 70}]},
                                    self.OP, tool(), _svg)
        assert [(d['label'], d['before'], d['after']) for d in view['diff']] == [
            ('Spindle speed', '9167.32 rpm', '8000 rpm'),
            ('Cutting feedrate', '82.506 in/min', '70 in/min')]
        assert view['can_save'] and view['can_update'] and view['existing'] == ['Slotting']
        assert view['operation']['machine'] == 'Datron M8Cube'
        assert json.loads(json.dumps(view)) == view

    def test_nothing_to_save_when_unchanged_colliding_or_unnamed(self):
        unchanged = app_data.preset_view({'mode': 'update', 'target': 'Slotting', 'unchanged': True},
                                         self.OP, tool())
        assert not unchanged['can_save'] and 'match preset Slotting' in unchanged['note']
        clash = app_data.preset_view({'mode': 'new', 'target': 'Slotting', 'collision': 'Slotting'},
                                     self.OP, tool())
        assert not clash['can_save'] and 'Slotting already exists' in clash['note']
        blank = app_data.preset_view({'mode': 'new', 'target': '  '}, self.OP, tool())
        assert not blank['can_save'] and 'Enter a name' in blank['note']
        with pytest.raises(app_data.PageError):
            app_data.preset_view({'mode': 'replace'}, self.OP, tool())

    def test_requests_default_to_update_and_refuse_an_update_without_a_preset(self):
        assert app_data.preset_request({}, self.OP) == ('Slotting', None)
        assert app_data.preset_request({'preset_action': 'new', 'new_name': ' Finish '}, self.OP) == \
            ('Slotting', 'Finish')
        bare = dict(self.OP, preset='')
        assert app_data.preset_request({}, bare) == ('', '')
        with pytest.raises(app_data.PageError):
            app_data.preset_request({'preset_action': 'update'}, bare)

    def test_apply_must_match_the_previewed_choice(self):
        held = {'mode': 'preset', 'plan': {'mode': 'new', 'target': 'Finish', 'collision': None}}
        assert app_data.preset_check({'action': 'new', 'name': 'Finish '}, held) is held['plan']
        for payload in ({'action': 'update'}, {'action': 'new', 'name': 'Other'},
                        {'action': 'new', 'name': ''}):
            with pytest.raises(app_data.PageError):
                app_data.preset_check(payload, held)
        clash = {'mode': 'preset', 'plan': {'mode': 'new', 'target': 'A', 'collision': 'A'}}
        with pytest.raises(app_data.PageError, match='already exists'):
            app_data.preset_check({'action': 'new', 'name': 'A'}, clash)
        same = {'mode': 'preset', 'plan': {'mode': 'update', 'target': 'S', 'unchanged': True}}
        with pytest.raises(app_data.PageError, match='Nothing to update'):
            app_data.preset_check({'action': 'update'}, same)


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
