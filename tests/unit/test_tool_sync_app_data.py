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

from test_tool_sync_core import PRESET, TOOL, _lib_tool, _load, tool

app_data = _load('app_data')
machines, sync = _load('machines'), _load('sync')
document_tools, presets = _load('document_tools'), _load('presets')
matching = _load('matching')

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
        assert notes == ['1 selected operation is no longer in the document. Select Refresh.']
        _rows, notes = app_data.choose_operations(self.OPS, 'selected', ['8', '9'])
        assert notes == ['2 selected operations are no longer in the document. Select Refresh.']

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
        assert [r['name'] for r in tree] == ['Hub Libraries', 'Local']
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
        assert got[datron]['text'] == \
            'Suggested folder: Datron (folder name matches the machine vendor).'
        assert got[datron]['line'] == \
            'Datron M8Cube: Datron (folder name matches the machine vendor).'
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
        assert 'the machine contains the match term "vf-2"' in entry['text']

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
        assert len(notes) == 1 and '2 selected' in notes[0] and 'hub/P3D/Kern/Mills' in notes[0]
        assert '.hub' not in notes[0] and 'Fraisa' not in notes[0]
        assert app_data.suggestion_notes(None, [outside], labels) == []


class TestPullPlan:
    def test_rows_carry_cards_flat_changes_and_every_operation_using_the_tool(self):
        scoped = [_op('1', 'Face', tool())]
        everything = scoped + [_op('2', 'Pocket', tool(), preset='Finishing'),
                               _op('3', 'Other', tool(guid='g-other'))]
        lib = [(0, _lib_tool(description='Library name', geometry=dict(TOOL['geometry'], LB=2.0)))]
        thumbs = app_data.Thumbs(_svg)
        rows, state = app_data.pull_plan(scoped, everything, lib, 'product_id', thumbs)
        row = rows[0]
        assert row['status'] == 'match' and row['chosen'] == '0'
        assert row['left']['operations'] == ['Face']
        assert row['left']['all_operations'] == ['Face', 'Pocket']
        # Cards carry a key; the one drawing both cards share crosses to the page once.
        assert thumbs.svgs == {row['left']['svg']: '<svg id="t"></svg>'}
        assert row['candidates'][0]['svg'] == row['left']['svg']
        fields = {(c['group'], c['key']): (c['field'], c['before'], c['after'])
                  for c in row['candidates'][0]['changes']}
        assert fields[('name', 'description')] == ('Description', '1/4" 3FL Bull', 'Library name')
        assert fields[('lbh', 'geometry.LB')] == ('Length below holder', '1.5 in', '2 in')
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
                ({'chosen': '0', 'groups': []}, 'skipped', 'No fields are selected.'),
                ({'chosen': '0', 'groups': ['colour']}, 'failed', 'colour'),
                ({'chosen': '0', 'groups': ['presets']}, 'failed', 'Clear Presets.'),
                ({'chosen': '7', 'groups': ['lbh']}, 'failed', 'Select Preview again.')):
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

    def test_a_full_width_stepover_is_pushed_as_no_stepover_without_a_note(self):
        entry = _entry('1', 'Face', tool())
        entry['values'].update(tool_stepover=0.635, tool_stepdown=0.127)    # 1/4 in and 0.05 in
        (src,) = app_data.push_sources([entry], True)
        (preset,) = src['tool']['start-values']['presets']
        assert 'stepover' not in preset and preset['use-stepover'] is False
        assert preset['stepdown'] == pytest.approx(0.05) and preset['use-stepdown'] is True
        assert src['notes'] == []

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
        assert cand['clamps']['with_presets'][0]['line'] == \
            'Spindle speed 9167 -> 6000 rpm, Cutting feedrate 82.506 -> 54.0001 in/min'
        assert cand['clamps']['with_presets'][0]['expressions'][0][0] == 'Surface speed (expression)'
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
        assert (results[0]['status'], results[0]['message']) == (
            'failed', 'Another document tool also updates this library tool. Clear one of them '
                      'and try again.')

    def test_result_targets_name_the_library_by_its_display_path_never_its_url(self):
        lib = {'url': KERN_URL, 'tools': [(0, _lib_tool())]}
        sources = app_data.push_sources([_entry('1', 'A', tool(description='One'))], False)
        _rows, state = app_data.push_plan(sources, [lib], 'product_id', {},
                                          {KERN_URL: 'hub/Shop Hub/Kern/Fraisa'})
        by_url, _docs, results = app_data.push_writes({'rows': [{'id': 's0', 'candidates': [
            {'ref': '0', 'enabled': False, 'groups': ['name']}]}]}, state)
        assert results[0]['target'] == '1/4" 3FL Bull in hub/Shop Hub/Kern/Fraisa'
        _rows, state = app_data.push_plan(sources, [lib], 'product_id', {}, {})
        by_url, _docs, _results = app_data.push_writes({'rows': [{'id': 's0', 'candidates': [
            {'ref': '0', 'enabled': True, 'groups': ['name']}]}]}, state)
        assert by_url[KERN_URL][0]['target'] == '1/4" 3FL Bull in Shop Hub/Kern/Fraisa'
        assert 'hub://' not in app_data.library_label({}, 'hub://Shop%20Hub/Kern/F.hub')
        # A hub library's '.hub' extension is dropped wherever the name is shown.
        assert not app_data.library_label({}, 'hub://Shop%20Hub/Kern/F.hub').endswith('.hub')

    def test_document_update_only_when_asked_and_once_per_tool(self):
        sources = app_data.push_sources([_entry('1', 'Face', tool()), _entry('2', 'Pocket', tool())],
                                        True)
        _rows, state = app_data.push_plan(sources, [], 'product_id', {}, {})
        _by_url, docs, _ = app_data.push_writes({'rows': [{'id': 's0', 'update_document': False}]},
                                                state)
        assert docs == []
        _by_url, docs, _ = app_data.push_writes({'rows': [{'id': 's0', 'update_document': True}]},
                                                state)
        (doc,) = docs                                   # two operations, one tool: one write
        assert doc['tool']['start-values']['presets'][0]['n'] == 8000
        assert doc['before'] == tool() and [o['name'] for o in doc['operations']] == ['Face', 'Pocket']

    def test_a_negative_or_unknown_candidate_ref_is_refused(self):
        libs = [{'url': KERN_URL, 'tools': [(0, _lib_tool()), (1, _lib_tool(guid='l2'))]}]
        _rows, state = self._plan(libs)
        for ref in ('-1', '2', 'x'):
            by_url, _docs, results = app_data.push_writes({'rows': [{'id': 's0', 'candidates': [
                {'ref': ref, 'enabled': True, 'groups': ['name']}]}]}, state)
            assert by_url == {} and results[0]['status'] == 'failed', ref
            assert 'not in the preview' in results[0]['message']

    def test_a_hub_target_carries_the_replace_note_on_push_and_audit(self):
        cloud = 'cloud://Kern/Mills'
        libs = [{'url': KERN_URL, 'tools': [(0, _lib_tool())]}, {'url': cloud, 'tools': [(0, _lib_tool())]}]
        note = lambda url: 'saved by replacing it' if url.startswith('hub://') else ''  # noqa: E731
        sources = app_data.push_sources([_entry('1', 'Face', tool(description='Renamed'))], False)
        rows, _ = app_data.push_plan(sources, libs, 'product_id', {}, {}, None, note)
        # The hub replace note is a page-level fact in 'replace_note', never a per-card warning.
        assert [c['notes'] for c in rows[0]['candidates']] == [[], []]
        assert [c['replace_note'] for c in rows[0]['candidates']] == ['Saved by replacing it.', '']
        audit, _ = app_data.audit_plan(libs, {KERN: {'default': 6000}}, {}, None, note)
        assert [r['notes'] for r in audit] == [[]]
        assert [r['replace_note'] for r in audit] == ['Saved by replacing it.']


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


class TestMatchSignals:
    def test_summary_names_matched_then_differing_attributes(self):
        reasons = [matching._reason('geometry_equal', '+'),
                   matching._reason('product_id_differs', '-', a='X1', b='X2'),
                   matching._reason('vendor_different', '-', a='A', b='B')]
        assert app_data.match_summary(reasons) == 'Matched on geometry; Product ID, vendor differ'

    def test_one_differing_attribute_reads_differs(self):
        reasons = [matching._reason('geometry_equal', '+'),
                   matching._reason('product_id_differs', '-', a='X1', b='X2')]
        assert app_data.match_summary(reasons) == 'Matched on geometry; Product ID differs'

    def test_summary_is_blank_when_nothing_was_matched_on(self):
        assert app_data.match_summary([matching._reason('vendor_different', '-', a='A', b='B')]) == ''

    def test_signals_lead_with_the_summary_and_drop_every_same_line(self):
        ranked = {'tier': 'likely', 'score': 80, 'reasons': [
            matching._reason('product_id_equal', '+', value='X1'),
            matching._reason('vendor_equal', '+', a='D', b='D'),
            matching._reason('geometry_equal', '+'),
            matching._reason('name_differs', '~', a='A', b='B')]}
        sig = app_data.rank_view(ranked)['signals']
        assert sig[0] == 'Matched on Product ID, vendor, geometry.'
        assert not any('Same' in s for s in sig)
        assert any(s.startswith('Description differs') for s in sig)


class TestFormatting:
    def test_values_read_plainly(self):
        assert app_data.fmt(None) == 'None' and app_data.fmt(59.379999999999995) == '59.38'
        assert app_data.fmt(True) == 'Yes' and app_data.fmt(False) == 'No'
        assert '{' not in app_data.fmt({'b': 1, 'a': 2})

    def test_inch_tool_facts_stay_in_inches(self):
        # facts() is a two-column [label, value] table, not a comma list; the page renders it so.
        # Presets carry the names as a list so the page can stack them one per line.
        facts = app_data.facts(_load('toolrecord').summarize(tool()))
        assert facts == [['Type', 'Bull nose end mill'], ['Diameter', '0.25 in'],
                         ['Flute length', '0.375 in'], ['Length below holder', '1.5 in'],
                         ['Overall length', '4 in'], ['Corner radius', '0.01 in'], ['Flutes', '3'],
                         ['Number', 'T78'], ['Product ID', 'AC-3156'], ['Vendor', 'ACME'],
                         ['Holder', 'HSK40E-SF.25'], ['Presets', ['Slotting']]]
        one = app_data.facts({'unit': 'millimeters', 'diameter_mm': 6.0, 'flutes': 1})
        assert one == [['Diameter', '6 mm'], ['Flutes', '1']]

    def test_presets_are_a_list_so_the_page_stacks_them(self):
        two = tool(**{'start-values': {'presets': [PRESET, dict(PRESET, name='Finish', guid='p-9')]}})
        facts = app_data.facts(_load('toolrecord').summarize(two))
        assert ['Presets', ['Slotting', 'Finish']] in facts

    def test_summary_counts_each_outcome(self):
        lines = [app_data.result_line('r', s, '') for s in ('done', 'done', 'failed', 'skipped')]
        assert app_data.summary(lines) == '2 updated, 1 failed, 1 skipped'
        assert app_data.summary([]) == 'Nothing was applied'


class TestLabels:
    """One label table per kind: preset fields (PRESET_FIELDS) and change-table fields."""

    def test_every_preset_key_the_engine_can_emit_has_a_fusion_label(self):
        plan_ = _load('plan')
        keys = (set(document_tools.PRESET_NUMBER_KEYS) | set(document_tools.PRESET_TEXT_KEYS)
                | set(presets.DIFF_KEYS) | set(plan_._PRESET_VALUE_KEYS.values())
                | set(plan_._PRESET_TEXT_KEYS.values()))
        assert keys <= set(app_data.PRESET_FIELDS), keys - set(app_data.PRESET_FIELDS)
        for param in list(plan_._PRESET_VALUE_KEYS) + list(plan_._PRESET_TEXT_KEYS):
            label, _unit = app_data.preset_field(param, False)
            assert label in {v[0] for v in app_data.PRESET_FIELDS.values()}, param
        assert app_data.PRESET_FIELDS['v_c'][1] == 'ft/min'
        assert presets.units(tool())['v_c'] == 'ft/min'
        assert not hasattr(presets, 'KEY_LABELS')

    def test_every_field_a_default_group_can_change_reads_as_a_fusion_label(self):
        groups = sorted({g for gs in sync.DEFAULT_GROUPS.values() for g in gs} | {'number'})
        geometry = {k: 1.0 for k in _load('toolrecord').LENGTH_KEYS}
        geometry.update({k: 7.0 for k in ('NOF', 'TA', 'SIG', 'NT')})
        everything = tool(geometry=geometry, shaft=[{'d': 1}], BMC='carbide', GRADE='K10',
                          **{'product-link': 'x', 'post-process': {
                              'number': 5, 'length-offset': 5, 'diameter-offset': 5,
                              'comment': 'c'}})
        target = tool(type='flat end mill', description='Other', vendor='Other', **{'product-id': 'B',
                      'post-process': {'number': 1}, 'holder': {'description': 'Other'}},
                      **{'start-values': {'presets': [dict(PRESET, n=1.0, expressions={
                          'tool_feedPlunge': 'tool_feedCutting*.4'})]}})
        _out, changes = sync.apply(target, everything, groups)
        rows = app_data.change_rows(changes, inch=True)
        raw = {c['field'] for c in changes}
        assert {'type', 'shaft', 'BMC', 'GRADE', 'comment', 'number', 'geometry.DC'} <= raw
        known = (set(app_data.GEOMETRY_LABELS.values()) | set(app_data.TOOL_FIELDS.values())
                 | {v[0] for v in app_data.PRESET_FIELDS.values()})
        known |= {f'{label} (expression)' for label in known}
        for row in rows:
            assert row['field'].split(': ')[-1] in known, row
        by_key = {r['key']: r for r in rows}
        assert (by_key['geometry.DC']['field'], by_key['geometry.DC']['after']) == \
            ('Diameter', '1 in')
        assert (by_key['geometry.SIG']['field'], by_key['geometry.SIG']['after']) == \
            ('Tip angle', '7 deg')
        assert by_key['shaft']['after'] == 'Changed' and by_key['product-id']['field'] == 'Product ID'
        assert by_key['preset Slotting / n']['field'] == 'Slotting: Spindle speed'
        assert by_key['preset Slotting / n']['after'] == '9167.32 rpm'
        assert by_key['preset Slotting / expression tool_feedPlunge']['field'] == \
            'Slotting: Plunge feedrate (expression)'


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
        assert route['title'] == 'Update Tool from Library'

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
            ('preset', True, ['1'], 'Save Preset')
        two = self._route('preset', ['1', '2'], source='context_menu')
        assert two['view'] == 'choose' and not two['auto_plan'] and '2 operations' in two['note']
        missing = self._route('preset', ['99'])
        assert missing['operation_ids'] == [] and 'no longer in the document' in missing['note']

    def test_the_toolbar_and_push_open_the_main_window(self):
        assert self._route(None, ['1']) is None and self._route('push', ['1']) is None
        facts_out = app_data.document_facts(self.OPS)
        assert app_data.dialog_route(None, facts_out, {}, []) is None

    def test_the_page_states_the_fixed_button_labels_exactly(self):
        assert app_data.DIALOG_BUTTONS == (('Select Assembly...', 'Update Tool from Library'),
                                           ('Get Cutting Data', 'Save Preset'))
        entry_py = (_PAGE.parents[1] / 'entry.py').read_text(encoding='utf-8')
        for button, view in app_data.DIALOG_BUTTONS:
            assert f'{button} opens' in entry_py and view in entry_py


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
    # One term per concept: the tabs, the Copy legend, length below holder, spindle speed.
    for retired in (r'>Pull<', r'>Push<', r'Audit RPM', r'>Sync<', r"'Sync'", r'stick-out',
                    r'RPM limit', r'Push to libraries'):
        assert not re.search(retired, shown), retired
    assert "'Save and Update Library'" in script and '>Save to Document Only<' in markup
    assert all(ord(c) < 128 for c in _page())


def test_the_operation_rows_carry_striping_and_a_hover_state():
    """The operations list separates adjacent rows: alternate rows take the 'alt' stripe (a
    theme --var tint, not a hard-coded colour) and every row has a hover state. renderOpsList
    hangs the stripe class off the row index."""
    page = _page()
    markup, _, script = page.partition('<script>')
    style = page[page.index('<style>'):page.index('</style>')]
    assert '.op.alt { background: var(--head); }' in style
    assert '.op:hover { background: var(--sel); }' in style
    # No hard-coded colour sneaks into the stripe or hover rules.
    import re
    for rule in re.findall(r'\.op[^\n{]*\{[^}]*\}', style):
        assert not re.search(r'#[0-9a-fA-F]{3,6}', rule), rule
    # The row renderer adds the stripe to every other operation row.
    assert "const alt = i % 2 ? ' alt' : '';" in script
    assert "'op' + alt" in script


def test_hub_library_names_never_end_in_the_hub_extension():
    """A hub library's '.hub' file extension is dropped wherever a name is shown - the data layer
    (library_label, short_label, short_path) drops it, case-insensitively, so every consumer is
    clean. Cloud and local names keep their own text."""
    labels = {'hub://P3D/Datron/Fraisa.hub': 'hub/P3D/Datron/Fraisa.hub'}
    for url in ('hub://P3D/Datron/Fraisa.hub', 'hub://Shop%20Hub/Kern/Mills.HUB',
                'hub://P3D/Loose.hub'):
        assert not app_data.library_label(labels, url).casefold().endswith('.hub'), url
        assert not app_data.library_label({}, url).casefold().endswith('.hub'), url
        assert not app_data.short_label({}, url).casefold().endswith('.hub'), url
        assert not app_data.short_path(url).casefold().endswith('.hub'), url
    # The folder path and the library name survive; only the extension goes.
    assert app_data.library_label(labels, 'hub://P3D/Datron/Fraisa.hub') == 'hub/P3D/Datron/Fraisa'
    assert app_data.short_path('hub://P3D/Datron/Fraisa.HUB') == 'Datron/Fraisa'
    # A local library named with a literal '.hub' word is left untouched (not a hub url).
    assert app_data.library_label({}, 'local://My.hub Tools') == 'My.hub Tools'


# ---------------------------------------------------------------------------------------------
# Clean Unused Tools
# ---------------------------------------------------------------------------------------------
def _doc_tools():
    return [(0, tool(guid='d0')), (1, tool(guid='d1', description='Spare', **{
        'post-process': dict(TOOL['post-process'], number=12)})),
        (2, tool(guid='d2', unit='millimeters', description='6mm Drill',
                 geometry={'DC': 6.0, 'NOF': 2}, **{'post-process': {'number': 3}}))]


def _clean_plan(usage):
    """The engine's rows piped into the adapter: document_tools.plan_clean -> clean_view."""
    tools = _doc_tools()
    return app_data.clean_view(document_tools.plan_clean(tools, usage), tools, _svg)


class TestClean:
    def test_unused_rows_are_checked_and_unknown_usage_rows_disabled_with_the_reason(self):
        rows, _state, notes = _clean_plan({0: ['Face'], 1: []})          # d2's usage unreadable
        assert [(r['guid'], r['title'], r['number'], r['diameter'], r['checked'], r['disabled'])
                for r in rows] == [('d1', 'Spare', 'T12', '0.25 in', True, False),
                                   ('d2', '6mm Drill', 'T3', '6 mm', False, True)]
        assert rows[0]['note'] == '' and \
            rows[1]['note'] == ('Which operations use this tool could not be read, so it is not '
                                'removed.')
        assert notes == [] and json.loads(json.dumps(rows)) == rows

    def test_a_row_the_preview_disabled_is_refused_whatever_the_page_sends(self):
        _rows, state, _ = _clean_plan({0: ['Face'], 1: []})
        targets, results = app_data.clean_writes({'rows': [{'id': 'c0', 'enabled': True},
                                                            {'id': 'c1', 'enabled': True},
                                                            {'id': 'zz', 'enabled': True}]}, state)
        assert [t['guid'] for t in targets] == ['d1']
        assert [(r['row'], r['status']) for r in results] == [('c1', 'failed'), ('zz', 'failed')]
        assert 'could not be read' in results[0]['message']
        with pytest.raises(app_data.PageError):
            app_data.clean_writes({'rows': []}, {'mode': 'dedupe', 'rows': {}})

    def test_recheck_finds_the_tool_by_guid_and_refuses_changed_used_or_unreadable(self):
        _rows, state, _ = _clean_plan({0: [], 1: [], 2: []})
        targets, _ = app_data.clean_writes({'rows': [{'id': i, 'enabled': True}
                                                     for i in ('c0', 'c1', 'c2')]}, state)
        now = [(i, t) for i, (_old, t) in enumerate(reversed(_doc_tools()))]   # d2, d1, d0
        now[2] = (2, tool(guid='d0', description='edited'))
        keep, refused = app_data.clean_recheck(targets, now, {0: [], 1: ['Face'], 2: []})
        assert [(t['guid'], t['index']) for t in keep] == [('d2', 0)]       # its index moved
        assert ['changed since' in r['message'] for r in refused] == [True, False]
        assert 'Face' in refused[1]['message']
        keep, refused = app_data.clean_recheck(targets[2:], now, {})         # usage unreadable now
        assert keep == [] and 'could not be read' in refused[0]['message']

    def test_results_read_the_engine_dicts_by_guid_and_report_lost_tools(self):
        targets = [{'row': f'c{n}', 'guid': g, 'name': g, 'index': n}
                   for n, g in enumerate(('d1', 'd2', 'd3'))]
        removed = [{'index': 1, 'guid': 'd1', 'name': 'Spare'}]
        failed = [{'index': 2, 'guid': 'd2', 'name': 'Drill',
                   'why': 'Used by 1 operation: Face. Not removed.'},
                  {'index': 0, 'guid': 'd0', 'name': 'Bull', 'lost': True,
                   'why': 'This tool was not checked for removal but is no longer in the document.'}]
        out = app_data.clean_results(targets, removed, failed)
        assert [(r['row'], r['status'], r['message']) for r in out] == [
            ('c0', 'done', 'Removed from the document.'),
            ('c1', 'failed', 'Used by 1 operation: Face. Not removed.'),
            ('c2', 'failed', 'Fusion reported no result for this tool. Select Preview to read the '
                             'document tools again.'),
            ('', 'failed', 'This tool was not checked for removal but is no longer in the '
                           'document.')]


# ---------------------------------------------------------------------------------------------
# Deduplicate Tools
# ---------------------------------------------------------------------------------------------
def _dupes():
    """d0 / d1: one cutter in one assembly (identical; T78 and T12). d2: the same cutter with a
    longer stick-out (near), T78 like d0."""
    return [(0, tool(guid='d0')),
            (1, tool(guid='d1', **{'post-process': dict(TOOL['post-process'], number=12)})),
            (2, tool(guid='d2', geometry=dict(TOOL['geometry'], LB=3.0)))]


USAGE = {0: ['Face', 'Pocket'], 1: ['Contour'], 2: ['Bore']}


def _dedupe_plan(usage=None, extra=None):
    """find_duplicates -> plan_dedupe -> dedupe_view: (engine rows, (page, state, notes))."""
    tools = _dupes()
    rows = document_tools.plan_dedupe(document_tools.find_duplicates(tools),
                                      USAGE if usage is None else usage,
                                      app_data.numbers_in_use(tools))
    rows += [dict(rows[-1], key=k) for k in extra or ()]
    return rows, app_data.dedupe_view(rows, tools, _svg)


class TestDedupe:
    def test_engine_rows_reach_the_page_named_by_guid(self):
        _rows, (page, _state, notes) = _dedupe_plan()
        assert notes == [] and [(r['id'], r['status']) for r in page] == [
            ('dup-0-0', 'identical'), ('near-0', 'near')]
        ident, near = page
        assert (ident['keep'], ident['enabled']) == ('d0', True)
        assert [(t['guid'], t['uses']) for t in ident['tools']] == [('d0', 2), ('d1', 1)]
        assert ident['relink'] == [{'op_name': 'Contour', 'from': 'T12 1/4" 3FL Bull',
                                    'to': 'T78 1/4" 3FL Bull'}]
        assert '1 operation of T12 1/4" 3FL Bull will post as T78.' in ident['notes']
        assert [t['guid'] for t in near['tools']] == ['d0', 'd2']
        assert near['tools'][1]['differences'][0] == 'Length below holder 76.2 mm vs 38.1 mm.'
        assert near['notes'][-1] == 'The same cutter with a different length below holder.'
        assert [(o['guid'], o['number']) for o in near['renumber_options']] == [('d0', 1), ('d2', 2)]
        assert json.loads(json.dumps(page)) == page

    def test_decisions_are_what_resolve_dedupe_reads(self):
        rows, (_page, state, _n) = _dedupe_plan()
        decisions, results = app_data.dedupe_decisions({'rows': [
            {'id': 'dup-0-0', 'action': 'merge', 'keep': 'd1'},            # not the engine's keeper
            {'id': 'near-0', 'action': 'renumber', 'renumber': {'d2': '40'}}]}, state, {78, 12})
        assert results == []
        out = document_tools.resolve_dedupe(rows, decisions)
        assert out['merges'] == [{'row': 'dup-0-0', 'kind': 'identical', 'keep_guid': 'd1',
                                  'remove_guids': ['d0']}]
        assert out['renumbers'] == [{'row': 'near-0', 'guid': 'd2', 'number': 40}]
        assert out['errors'] == [] and out['skipped'] == []
        decisions, _ = app_data.dedupe_decisions(
            {'rows': [{'id': 'near-0', 'action': 'merge', 'keep': 'd2'}]}, state, set())
        assert document_tools.resolve_dedupe(rows[1:], decisions)['merges'] == [
            {'row': 'near-0', 'kind': 'near', 'keep_guid': 'd2', 'remove_guids': ['d0']}]

    def test_bad_decisions_are_refused_and_named(self):
        _rows, (_page, state, _n) = _dedupe_plan()
        for row_id, decision, text in (
                ('near-0', {'action': 'merge', 'keep': 'zz'}, 'not in this group'),
                ('near-0', {'action': 'renumber', 'renumber': {'d2': '12'}}, 'already in use'),
                ('near-0', {'action': 'renumber', 'renumber': {'d2': '0'}}, 'greater than 0'),
                ('near-0', {'action': 'renumber', 'renumber': {'d2': '1.5'}}, 'greater than 0'),
                ('near-0', {'action': 'renumber', 'renumber': {}}, 'Enter the new tool number'),
                ('near-0', {'action': 'renumber', 'renumber': {'d0': '50', 'd2': '51'}},
                 'one tool at a time'),
                ('near-0', {'action': 'renumber', 'renumber': {'zz': '50'}}, 'not in this group'),
                ('dup-0-0', {'action': 'renumber', 'renumber': {'d1': '50'}}, 'not renumbered'),
                ('near-0', {'action': 'delete'}, 'Unknown action')):
            decisions, results = app_data.dedupe_decisions(
                {'rows': [dict(decision, id=row_id)]}, state, {78, 12, 3})
            assert decisions == {} and results[0]['status'] == 'failed', decision
            assert text in results[0]['message'], (decision, results[0]['message'])

    def test_an_identical_group_with_unknown_usage_is_shown_disabled_and_not_merged(self):
        _rows, (page, state, _n) = _dedupe_plan({0: ['Face'], 2: []})       # d1 unreadable
        assert page[0]['enabled'] is False
        decisions, results = app_data.dedupe_decisions(
            {'rows': [{'id': 'dup-0-0', 'action': 'merge'}]}, state, set())
        assert decisions == {} and 'could not be read' in results[0]['message']

    def test_no_resolution_selected_is_a_skip(self):
        _rows, (_page, state, _n) = _dedupe_plan()
        decisions, results = app_data.dedupe_decisions(
            {'rows': [{'id': 'near-0', 'action': None}]}, state, set())
        assert decisions == {} and results[0]['status'] == 'skipped'

    def test_a_number_taken_by_an_earlier_row_in_the_same_apply_is_refused(self):
        _rows, (_page, state, _n) = _dedupe_plan(extra=['near-9'])
        pick = {'action': 'renumber', 'renumber': {'d2': '40'}}
        decisions, results = app_data.dedupe_decisions(
            {'rows': [dict(pick, id='near-0'), dict(pick, id='near-9')]}, state, set())
        assert list(decisions) == ['near-0'] and 'already in use' in results[0]['message']

    def test_a_group_whose_tools_changed_since_the_preview_is_refused(self):
        _rows, (_page, state, _n) = _dedupe_plan()
        now = _dupes()
        now[1] = (1, tool(guid='d1', description='edited'))
        decisions = {'dup-0-0': {'keep_guid': 'd0'}, 'near-0': {'action': 'merge', 'keep_guid': 'd0'}}
        kept, refused = app_data.dedupe_recheck(decisions, state, now)
        assert list(kept) == ['near-0'] and 'T12 1/4" 3FL Bull' in refused[0]['message']

    def test_a_report_that_says_nothing_or_is_unreadable_is_a_failure(self):
        _rows, (_page, state, _n) = _dedupe_plan()
        out = app_data.dedupe_results({'merges': [], 'renumbers': []}, state, ['dup-0-0'])
        assert [(r['row'], r['status']) for r in out] == [('dup-0-0', 'failed')]
        out = app_data.dedupe_results('garbage', state, ['near-0'])
        assert out[0]['status'] == 'failed' and 'cannot read' in out[0]['message']
        assert 'garbage' not in out[0]['message']


# ---------------------------------------------------------------------------------------------
# Tidy Tools: Clean Unused Tools and Deduplicate Tools under one preview and one Apply
# ---------------------------------------------------------------------------------------------
def _tidy_plan():
    """clean_view and dedupe_view wrapped as their planners return them, combined by tidy_reply:
    (reply, state)."""
    clean_page, clean_state, clean_notes = _clean_plan({0: ['Face'], 1: []})     # d2 usage unknown
    clean = ({'rows': clean_page, 'notes': clean_notes, 'tool_count': len(_doc_tools())}, clean_state)
    _rows, (d_page, d_state, d_notes) = _dedupe_plan()
    dedupe = ({'rows': d_page, 'notes': d_notes, 'tool_count': len(_dupes()),
               'numbers_in_use': sorted(app_data.numbers_in_use(_dupes()))}, d_state)
    return app_data.tidy_reply(clean, dedupe)


class TestTidy:
    def test_tidy_reply_merges_both_lists_and_keeps_each_state_addressable(self):
        reply, state = _tidy_plan()
        kinds = [r['kind'] for r in reply['rows']]
        # Clean rows come first, then dedupe rows; every id is unique across the two sections.
        assert kinds == ['clean', 'clean', 'dedupe', 'dedupe']
        ids = [r['id'] for r in reply['rows']]
        assert len(ids) == len(set(ids))
        assert [r['id'] for r in reply['rows'] if r['kind'] == 'dedupe'] == ['dd-dup-0-0', 'dd-near-0']
        assert state['mode'] == 'tidy' and reply['tool_count'] == 3
        assert reply['numbers_in_use'] == [12, 78]
        # Each engine's own state is kept apart, the dedupe state rekeyed to the prefixed ids.
        assert set(state['dedupe']['rows']) == {'dd-dup-0-0', 'dd-near-0'}
        assert json.loads(json.dumps(reply)) == reply

    def test_one_apply_drives_both_sections_through_the_merged_state(self):
        reply, state = _tidy_plan()
        # The clean section's checked rows remove through clean_writes.
        clean_rows = [{'id': r['id'], 'enabled': r['checked']}
                      for r in reply['rows'] if r['kind'] == 'clean']
        targets, _results = app_data.clean_writes({'rows': clean_rows}, state['clean'])
        assert [t['name'] for t in targets] == ['Spare']
        # The dedupe section resolves against the SAME merged state by its prefixed id; a stale
        # (unprefixed) id would be refused, which proves the prefix is carried end to end.
        decisions, results = app_data.dedupe_decisions(
            {'rows': [{'id': 'dd-dup-0-0', 'action': 'merge', 'keep': 'd1'}]},
            state['dedupe'], {12, 78})
        assert results == [] and list(decisions) == ['dd-dup-0-0']
        _d, stale = app_data.dedupe_decisions(
            {'rows': [{'id': 'dup-0-0', 'action': 'merge', 'keep': 'd1'}]}, state['dedupe'], {12, 78})
        assert stale and stale[0]['status'] == 'failed'

    def _page_scenario(self, steps):
        op = _op('1', 'Face', tool(), machine=DATRON)
        facts_out = app_data.document_facts([op], ['1'],
                                            [{'id': 's1', 'name': 'Setup1', 'machine': DATRON}])
        reply, _state = _tidy_plan()
        plan_reply = dict({'ok': True, 'plan_id': 1, 'mode': 'tidy', 'svgs': {}}, **reply)
        init = {'ok': True, 'document': {'name': 'Doc', 'has_cam': True}, 'facts': facts_out,
                'suggestions': app_data.machine_suggestions([op], [], {}),
                'libraries': {'tree': [], 'count': 0, 'notes': []},
                'settings': {'method': 'product_id',
                             'methods': [{'key': 'product_id', 'label': 'Product ID'}],
                             'groups': [], 'default_groups': sync.DEFAULT_GROUPS, 'columns': []},
                'dialog_buttons': [], 'engine': [],
                'preselect': {'mode': 'tidy', 'scope': 'selected', 'operation_ids': [],
                              'source': 'context_menu'}, 'route': None}
        apply_reply = {'ok': True, 'summary': '1 removed, 1 merged', 'results': []}
        return {'steps': steps, 'replies': {'init': [init], 'plan': [plan_reply],
                                            'apply': [apply_reply]}}

    def test_the_preview_shows_both_lists_and_one_apply_drives_both(self, tmp_path):
        scenario = self._page_scenario([['click', 'btn-plan'], ['snap'],
                                        ['click', 'btn-apply'], ['snap']])
        shown, applied = _run_page(tmp_path, scenario)
        assert len(shown['plans']) == 1 and shown['plans'][0]['mode'] == 'tidy'
        text = shown['review']['text']
        # Both sections are labelled and populated under one preview.
        assert 'Unused tools' in text and 'Duplicate tools' in text
        assert 'Spare' in text               # an unused tool row
        assert 'Identical tools' in text and 'Similar tools' in text   # the two duplicate groups
        # One Apply sends both sections' rows, the dedupe ids prefixed.
        sent = applied['applies'][0]
        assert {'plan_id', 'clean', 'dedupe'} <= set(sent) and 'rows' not in sent
        assert [r['id'] for r in sent['clean']['rows']] == ['c0', 'c1']
        assert [r['id'] for r in sent['dedupe']['rows']] == ['dd-dup-0-0', 'dd-near-0']


# ---------------------------------------------------------------------------------------------
# Save preset
# ---------------------------------------------------------------------------------------------
class TestPreset:
    OP = _op('5', 'Adaptive1', tool(), preset='Slotting', machine=DATRON)

    def _view(self, requested, tool_json=None, preset='Slotting', values=None, new_name=None,
              typed=None):
        tool_json = tool_json or tool()
        result = presets.plan_preset_save(tool_json, preset, values or {}, typed or {},
                                          new_name=new_name)
        return result, app_data.preset_view(result, self.OP, tool_json, _svg, requested)

    def test_fields_read_with_fusion_labels_in_the_tool_unit(self, capsys):
        assert app_data.preset_field('v_f', True) == ('Cutting feedrate', 'in/min')
        assert app_data.preset_field('preset Slotting / n', False) == ('Spindle speed', 'rpm')
        assert app_data.preset_field('tool_feedPerTooth', False) == ('Feed per tooth', 'mm')
        assert app_data.preset_field('tool_feedRetract', False) == ('Retract feedrate', 'mm/min')
        assert app_data.preset_field('expressions.tool_feedPlunge', True) == \
            ('Plunge feedrate (expression)', '')
        assert "'expressions.tool_feedPlunge'" not in capsys.readouterr().out
        assert app_data.preset_field('tool_mystery', True) == ('Cutting value', '')
        assert "no label for the field 'tool_mystery'" in capsys.readouterr().out

    def test_an_update_shows_every_field_flagged_with_whether_it_changes(self):
        _result, view = self._view('update', values={'tool_spindleSpeed': 8000.0})
        assert (view['mode'], view['target'], view['can_save']) == ('update', 'Slotting', True)
        assert view['diff'][0] == {'key': 'n', 'label': 'Spindle speed', 'before': '9167 rpm',
                                   'after': '8000 rpm', 'changed': True}
        flags = {d['key']: d['changed'] for d in view['diff']}
        assert flags['v_f'] is False and all(d['label'] for d in view['diff'])
        assert view['compared'] == 'Slotting'
        _result, new = self._view('new', values={'tool_spindleSpeed': 8000.0}, new_name='Fin')
        assert new['compared'] == 'Slotting'
        _result, bare = self._view('new', preset='', values={'tool_spindleSpeed': 8000.0},
                                   new_name='Fin')
        assert bare['compared'] == ''
        assert view['operation']['machine'] == 'Datron M8Cube' and view['existing'] == ['Slotting']
        assert json.loads(json.dumps(view)) == view

    def test_a_new_preset_can_be_saved_whatever_the_spacing_typed(self):
        result, view = self._view('new', values={'tool_feedCutting': 900.0},
                                  new_name='Bore  finish')
        assert (view['mode'], view['target'], view['can_save'], view['collision']) == \
            ('new', 'Bore finish', True, None)
        held = {'mode': 'preset', 'plan': result, 'action': 'new'}
        assert app_data.preset_check({'action': 'new', 'name': ' Bore   finish '}, held) is result
        with pytest.raises(app_data.PageError, match='changed since the preview'):
            app_data.preset_check({'action': 'new', 'name': 'Other'}, held)
        with pytest.raises(app_data.PageError, match='choice changed'):
            app_data.preset_check({'action': 'update'}, held)

    def test_a_new_name_that_exists_is_a_collision_never_an_overwrite(self):
        result, view = self._view('new', new_name='slotting')
        assert view['collision'] == 'Slotting' and not view['can_save']
        assert view['note'] == 'A preset named Slotting already exists on this tool.'
        with pytest.raises(app_data.PageError, match='already exists'):
            app_data.preset_check({'action': 'new', 'name': 'slotting'},
                                  {'mode': 'preset', 'plan': result, 'action': 'new'})

    def test_engine_errors_and_notes_reach_the_page(self):
        two = tool(**{'start-values': {'presets': [PRESET, dict(PRESET, guid='p-2')]}})
        result, view = self._view('update', tool_json=two)
        assert not view['can_save'] and view['note'] == view['error']
        assert view['error'].startswith('The tool has 2 presets named') and view['error'][-1] == '.'
        with pytest.raises(app_data.PageError, match='2 presets named'):
            app_data.preset_check({'action': 'update'}, {'mode': 'preset', 'plan': result,
                                                         'action': 'update'})
        _result, view = self._view('new', preset='Ghost', new_name='Mine')
        assert view['can_save'] and view['note'] == "The operation's preset Ghost is not on its tool."

    def test_nothing_to_save_when_unchanged_or_unnamed(self):
        result, view = self._view('update', values={'tool_spindleSpeed': 9167.32},
                                  typed=PRESET['expressions'])
        assert not view['can_save'] and 'match preset Slotting' in view['note']
        with pytest.raises(app_data.PageError, match='Nothing to update'):
            app_data.preset_check({'action': 'update'}, {'mode': 'preset', 'plan': result,
                                                         'action': 'update'})
        blank = app_data.preset_view(app_data.blank_preset_plan(), self.OP, tool(), None, 'new')
        assert not blank['can_save'] and blank['note'] == 'Enter a name for the new preset.'
        with pytest.raises(app_data.PageError):
            app_data.preset_view({'mode': None}, self.OP, tool())

    def test_the_use_boxes_start_as_the_preset_has_them_and_a_new_preset_saves_what_it_uses(
            self):
        using = dict(PRESET, **{'use-stepdown': True, 'use-stepover': False})
        assert app_data.preset_fields({}, using) == {
            'use_stepdown': True, 'stepdown': True, 'use_stepover': False, 'stepover': True,
            'ramp_angle': True}
        assert app_data.preset_fields({})['use_stepdown'] is False
        update = app_data.preset_fields({'fields': {'stepdown': False, 'stepover': False}}, using)
        assert (update['stepdown'], update['stepover']) == (False, True)
        new = app_data.preset_fields({'fields': {'stepdown': False}}, using, new=True)
        assert new['stepdown'] is True
        for bad in ({'coolant': False}, {'stepover': 'no'}, ['stepover']):
            with pytest.raises(app_data.PageError, match='Unknown preset fields'):
                app_data.preset_fields({'fields': bad})

    def test_the_saved_cutting_values_follow_the_choice_and_an_apply_must_match_it(self):
        stored = dict(PRESET, stepdown=0.05, stepover=0.02, **{'use-stepdown': True,
                                                               'use-stepover': True})
        tool_json = tool(**{'start-values': {'presets': [stored]}})
        values = {'tool_stepdown': 0.254, 'tool_stepover': 0.127, 'tool_feedCutting': 800.0}
        choice = app_data.preset_fields({'fields': {'stepover': False}}, stored)
        update = presets.plan_preset_save(tool_json, 'Slotting', values, {},
                                          include={f for f, on in choice.items() if on})
        assert (update['preset']['stepdown'], update['preset']['stepover']) == \
            (pytest.approx(0.1), 0.02)
        held = {'mode': 'preset', 'plan': update, 'action': 'update', 'fields': choice}
        for sent in (choice, {'stepover': False}, {}):
            assert app_data.preset_check({'action': 'update', 'fields': sent}, held) is update
        with pytest.raises(app_data.PageError, match='cutting values to save changed'):
            app_data.preset_check({'action': 'update', 'fields': {'stepover': True}}, held)
        with pytest.raises(app_data.PageError, match='cutting values to save changed'):
            app_data.preset_check({'action': 'update', 'fields': {'use_stepdown': False}}, held)

    def test_requests_default_to_update_and_refuse_an_update_without_a_preset(self):
        assert app_data.preset_request({}, self.OP) == ('Slotting', None)
        assert app_data.preset_request({'preset_action': 'new', 'new_name': ' Finish '}, self.OP) == \
            ('Slotting', 'Finish')
        bare = dict(self.OP, preset='')
        assert app_data.preset_request({}, bare) == ('', '')
        with pytest.raises(app_data.PageError):
            app_data.preset_request({'preset_action': 'update'}, bare)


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
    thumbs = app_data.Thumbs(lambda t: renderer.render_tool_svg(converter.from_tool_json(t),
                                                                height_px=150))
    rows, _ = app_data.pull_plan([_op('1', 'Face', tool())], [_op('1', 'Face', tool())],
                                 [(0, _lib_tool())], 'product_id', thumbs)
    assert thumbs.svgs[rows[0]['left']['svg']].lstrip().startswith('<svg')
    assert thumbs.svgs[rows[0]['candidates'][0]['svg']].lstrip().startswith('<svg')


# ---------------------------------------------------------------------------------------------
# The page script itself, run in Node.js on a minimal DOM: Save Preset's buttons, libraries, fields
# ---------------------------------------------------------------------------------------------
_PAGE_HARNESS = r"""
const fs = require('fs'), vm = require('vm');
const [pagePath, scenarioPath] = process.argv.slice(2);
const html = fs.readFileSync(pagePath, 'utf8');
const [markup, rest] = html.split('<script>');
const script = rest.split('</script>')[0];
const scenario = JSON.parse(fs.readFileSync(scenarioPath, 'utf8'));
class Txt { constructor(t) { this.text = String(t); this.parentNode = null; } get textContent() { return this.text; } }
class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.listeners = {}; this.text = '';
    this.className = ''; this.style = {}; this.dataset = {}; this.parentNode = null; this.disabled = false;
    this.checked = false; this.value = '';
  }
  get classList() {
    const el = this, set = () => new Set(el.className.split(/\s+/).filter(Boolean)), put = s => { el.className = [...s].join(' '); };
    return {add: (...c) => { const s = set(); c.forEach(x => s.add(x)); put(s); },
      remove: (...c) => { const s = set(); c.forEach(x => s.delete(x)); put(s); },
      contains: c => set().has(c),
      toggle: (c, on) => { const s = set(), want = on === undefined ? !s.has(c) : !!on; if (want) s.add(c); else s.delete(c); put(s); return want; }};
  }
  appendChild(k) { if (k.parentNode) k.parentNode.removeChild(k); k.parentNode = this; this.children.push(k); return k; }
  removeChild(k) { this.children.splice(this.children.indexOf(k), 1); k.parentNode = null; return k; }
  get firstChild() { return this.children[0] || null; }
  set textContent(t) { this.children = []; this.text = String(t); }
  get textContent() { return this.text + this.children.map(c => c.textContent).join(''); }
  set innerHTML(_t) { this.children = []; this.text = ''; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'id') this.id = String(v); }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  fire(t, extra) { (this.listeners[t] || []).forEach(f => f(Object.assign({target: this}, extra))); }
  scrollIntoView() {}
  all(pred, out = []) { if (pred(this)) out.push(this); this.children.forEach(c => c instanceof El && c.all(pred, out)); return out; }
}
const body = new El('body');
for (const m of markup.matchAll(/<(\w+)([^>]*)>/g)) {
  const id = /\sid="([^"]+)"/.exec(m[2]);
  if (!id) continue;
  const el = body.appendChild(new El(m[1]));
  el.id = id[1];
  const cls = /\sclass="([^"]*)"/.exec(m[2]);
  el.className = cls ? cls[1] : '';
  el.text = markup.slice(m.index + m[0].length).split('<')[0].trim();
}
const sent = [], timers = new Map();
let timerId = 0;
const ctx = {
  document: {createElement: t => new El(t), createTextNode: t => new Txt(t), querySelectorAll: () => [],
    getElementById: id => body.all(e => e.id === id)[0] || null, activeElement: null},
  localStorage: {getItem: () => null, setItem: () => {}},
  // Short timers wait for a 'flush' step; the long reply wait never fires.
  setTimeout: (f, ms) => { timerId += 1; if (ms < 1000) timers.set(timerId, f); return timerId; },
  clearTimeout: id => { timers.delete(id); }, console: console,
  __scenario: scenario, __sent: sent, __immediate: setImmediate,
  __flush: () => { const due = [...timers.values()]; timers.clear(); due.forEach(f => f()); },
  __done: o => { process.stdout.write(JSON.stringify(o)); },
};
ctx.window = ctx;
ctx.adsk = {fusionSendData: (action, text) => {
  const req = JSON.parse(text);
  sent.push([action, req, ctx.document.getElementById('msg').textContent]);
  const queue = scenario.replies[action];
  const reply = queue.length > 1 ? queue.shift() : queue[0];
  return Promise.resolve(JSON.stringify(Object.assign({}, reply, {rid: req.rid})));
}};
vm.createContext(ctx);
// Each step acts on an element by id; 'snap' records what the page shows and has sent so far.
vm.runInContext(script + `
;(async () => {
  const settle = async () => { for (let i = 0; i < 30; i++) await new Promise(r => __immediate(r)); };
  const button = id => { const b = $(id); return {text: b.textContent, hidden: b.classList.contains('hidden'),
    default: b.classList.contains('default'), disabled: b.disabled}; };
  const within = (el, cls) => { for (let n = el.parentNode; n; n = n.parentNode) if (n.classList && n.classList.contains(cls)) return true; return false; };
  // The preset's change table rows only (its table is '.changes.diff'); the facts table is also TRs.
  const rows = () => $('preset').all(e => e.tagName === 'TR' && within(e, 'diff') && e.children[0] && e.children[0].tagName === 'TD')
    .map(tr => [tr.children[0].textContent, tr.classList.contains('muted')]);
  const hasClass = (el, cls) => !!el.classList && el.classList.contains(cls);
  // The number of stacked lines in each facts table's Presets cell (a comma string would be 0).
  const presetRows = root => root.all(e => e.tagName === 'TR' && e.children[0] && e.children[0].textContent === 'Presets')
    .map(tr => tr.children[1].all(x => x.tagName === 'DIV').length);
  const review = () => { const r = $('review-rows'); return {
    text: r.textContent,
    factTables: r.all(e => e.tagName === 'TABLE' && hasClass(e, 'facts')).length,
    capped: r.all(e => e.tagName === 'DIV' && hasClass(e, 'cand') && hasClass(e, 'capped')).length,
    cards: r.all(e => e.tagName === 'DIV' && hasClass(e, 'cand')).length,
    libs: r.all(e => hasClass(e, 'cand-lib')).map(e => e.textContent),
    libTitles: r.all(e => hasClass(e, 'cand-lib')).map(e => e.attrs.title),
    tips: r.all(e => hasClass(e, 'tip')).map(e => e.attrs.title),
    showMore: r.all(e => e.tagName === 'BUTTON' && /^Show (more|fewer)/.test(e.textContent)).map(e => e.textContent),
    presetRows: presetRows(r),
    footnotes: r.children.filter(e => e.tagName === 'DIV' && hasClass(e, 'muted') && hasClass(e, 'small') && hasClass(e, 'line')).map(e => e.textContent),
    warns: r.all(e => hasClass(e, 'warn')).map(e => e.textContent)}; };
  const snap = () => ({
    plans: __sent.filter(s => s[0] === 'plan').map(s => s[1]), applies: __sent.filter(s => s[0] === 'apply').map(s => s[1]),
    apply: button('btn-apply'), saveDoc: button('btn-save-doc'), next: button('btn-push-next'), rows: rows(),
    text: $('preset').textContent, toggle: $('btn-preset-fields') ? $('btn-preset-fields').textContent : '',
    fields: $('preset').all(e => (e.id || '').startsWith('preset-field-')).map(e => [e.id.slice(13), e.checked, e.parentNode.textContent, e.disabled]),
    nameFocused: !!document.activeElement && document.activeElement === $('preset-name'),
    presetFactLines: presetRows($('preset')),
    review: review(), msg: $('msg').textContent, shownWhenSent: __sent.map(s => s[2])});
  const out = [];
  await settle();
  for (const [what, id, arg] of __scenario.steps) {
    const el = id ? $(id) : null;
    if (what === 'snap') out.push(snap());
    else if (what === 'click') { if (!el.disabled) el.fire('click'); }
    else if (what === 'press') {
      // A mouse press as a browser orders it: mousedown, the focused field's blur, then click.
      if (el.disabled) continue;
      el.fire('mousedown');
      const was = document.activeElement;
      if (was) { document.activeElement = null; was.fire('blur'); }
      await settle();
      if (!el.disabled) el.fire('click');
    }
    else if (what === 'check') { el.checked = arg; el.fire('change'); }
    else if (what === 'focus') document.activeElement = el;
    else if (what === 'type') { el.value += arg; el.fire('input'); }
    else if (what === 'key') el.fire('keydown', {key: arg});
    else if (what === 'blur') { document.activeElement = null; el.fire('blur'); }
    else if (what === 'flush') __flush();
    await settle();
  }
  __done(out);
})().catch(e => __done({error: String((e && e.stack) || e)}));
`, ctx);
"""


def _run_page(tmp_path, scenario):
    """The page's snapshots ([{'plans', 'applies', 'apply', 'rows', 'fields', ...}], one per
    'snap' step) for a scenario of canned replies and steps; skipped without Node.js."""
    import shutil
    import subprocess
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is not installed, so the page script is not run.')
    harness, data = tmp_path / 'harness.js', tmp_path / 'scenario.json'
    harness.write_text(_PAGE_HARNESS, encoding='utf-8')
    data.write_text(json.dumps(scenario), encoding='utf-8')
    run = subprocess.run([node, str(harness), str(_PAGE), str(data)], capture_output=True,
                         text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    observed = json.loads(run.stdout)
    assert 'error' not in observed, observed.get('error')
    return observed


class TestSavePresetPage:
    PAIRS = TestDialogRoute.PAIRS
    OP = _op('1', 'Face', tool(), machine=DATRON)

    VALUES = {'tool_spindleSpeed': 8000.0, 'tool_stepdown': 0.254, 'tool_stepover': 0.127,
              'tool_rampAngle': 2.0}

    def _reply(self, result, op, requested, choice=None):
        view = app_data.preset_view(result, op, tool(), None, requested)
        view['fields'] = app_data.preset_fields_view(choice or app_data.preset_fields({}),
                                                     self.VALUES, tool())
        view['library'] = {'rows': [{'library': 'hub/P3D/Datron/Fraisa.hub', 'title': '6mm 3FL',
                                     'status': 'update', 'text': 'Presets: 1 change.',
                                     'notes': []}]} if view['can_save'] else None
        return view, {'ok': True, 'plan_id': 1, 'mode': 'preset', 'rows': [], 'notes': [],
                      'preset': view, 'svgs': {}}

    def _scenario(self, steps, op=None, apply_next=False, named=None, choices=()):
        op = op or self.OP
        facts_out = app_data.document_facts([op], ['1'], [{'id': 's1', 'name': 'Setup1',
                                                            'machine': DATRON}])
        suggestions = app_data.machine_suggestions([op], self.PAIRS, {})
        tree = app_data.library_tree(self.PAIRS, {})
        preselect = {'mode': 'preset', 'scope': 'selected', 'operation_ids': ['1'],
                     'source': 'context_menu'}
        init = {'ok': True, 'document': {'name': 'Doc', 'has_cam': True}, 'facts': facts_out,
                'suggestions': suggestions,
                'libraries': {'tree': tree, 'count': len(self.PAIRS), 'notes': []},
                'settings': {'method': 'auto', 'methods': [{'key': 'auto', 'label': 'Automatic'}],
                             'groups': [], 'default_groups': sync.DEFAULT_GROUPS, 'columns': []},
                'dialog_buttons': [], 'engine': [], 'preselect': preselect,
                'route': app_data.dialog_route(preselect, facts_out, suggestions, tree)}
        if op.get('preset'):
            result = presets.plan_preset_save(tool(), op['preset'], self.VALUES, {})
            view, plan_reply = self._reply(result, op, 'update')
        else:
            view, plan_reply = self._reply(app_data.blank_preset_plan(), op, 'new')
        plans = [plan_reply] + ([self._reply(named, op, 'new')[1]] if named else [])
        if choices:
            requested = 'update' if op.get('preset') else 'new'
            plans = [self._reply(result if op.get('preset') else app_data.blank_preset_plan(),
                                 op, requested, c)[1] for c in choices]
        apply_reply = {'ok': True, 'summary': '1 updated',
                       'results': [app_data.result_line('preset', 'done', 'Preset updated.')]}
        if apply_next:
            apply_reply['next'] = {'mode': 'push', 'operation_ids': ['1']}
        return view, {'steps': steps, 'replies': {'init': [init], 'plan': plans,
                                                  'apply': [apply_reply]}}

    @pytest.mark.parametrize('click, one_shot', [('btn-apply', True), ('btn-save-doc', False)])
    def test_save_and_update_library_is_the_default_beside_save_to_document_only(
            self, tmp_path, click, one_shot):
        _view, scenario = self._scenario([['snap'], ['click', click], ['snap']],
                                         apply_next=not one_shot)
        opened, applied = _run_page(tmp_path, scenario)
        assert sorted(opened['plans'][0]['libraries']) == ['hub://P3D/Datron/Drills.hub',
                                                           'hub://P3D/Datron/Fraisa.hub']
        assert opened['apply'] == {'text': 'Save and Update Library', 'hidden': False,
                                   'default': True, 'disabled': False}
        assert opened['saveDoc'] == {'text': 'Save to Document Only', 'hidden': False,
                                     'default': False, 'disabled': False}
        assert '6mm 3FL hub/P3D/Datron/Fraisa.hub: Presets: 1 change.' in opened['text']
        (sent,) = applied['applies']
        assert (sent['update_library'], sent['action']) == (one_shot, 'update')
        assert sorted(sent['libraries']) == (sorted(opened['plans'][0]['libraries'])
                                             if one_shot else [])
        assert applied['next']['hidden'] is one_shot

    def test_the_differences_list_the_changed_fields_until_all_fields_is_selected(self, tmp_path):
        view, scenario = self._scenario([['snap'], ['click', 'btn-preset-fields'], ['snap']])
        changed_only, every = _run_page(tmp_path, scenario)
        changed = [d['label'] for d in view['diff'] if d['changed']]
        assert 0 < len(changed) < len(view['diff'])
        assert changed_only['rows'] == [[label, False] for label in changed]
        assert (changed_only['toggle'], every['toggle']) == ('All Fields', 'Differences Only')
        assert every['rows'] == [[d['label'], not d['changed']] for d in view['diff']]

    USING = dict(PRESET, **{'use-stepdown': True, 'use-stepover': False})

    def test_the_boxes_start_from_the_preset_and_a_save_box_shows_under_its_use_box(
            self, tmp_path):
        sent = [{}, {'use_stepdown': True, 'stepdown': True, 'use_stepover': True,
                     'stepover': True, 'ramp_angle': True}]
        sent.append(dict(sent[1], use_stepdown=False, stepdown=False))
        choices = [app_data.preset_fields({'fields': s}, self.USING) for s in sent]
        _view, scenario = self._scenario([
            ['snap'], ['check', 'preset-field-use_stepover', True], ['snap'], ['flush'],
            ['check', 'preset-field-stepdown', False], ['check', 'preset-field-use_stepdown', False],
            ['snap'], ['flush'], ['click', 'btn-apply'], ['snap']], choices=choices)
        opened, shown, hidden, applied = _run_page(tmp_path, scenario)
        assert 'fields' not in opened['plans'][0]
        assert opened['fields'] == [['use_stepdown', True, 'Use stepdown', False],
                                    ['stepdown', True, 'Save stepdown (0.1 in)', False],
                                    ['use_stepover', False, 'Use stepover', False],
                                    ['ramp_angle', True, 'Save ramp angle (2 deg)', False]]
        assert ['stepover', True, 'Save stepover (0.05 in)', False] in shown['fields']
        assert len(shown['plans']) == 1 and shown['apply']['disabled']
        assert [k for k, *_ in hidden['fields']] == ['use_stepdown', 'use_stepover', 'stepover',
                                                     'ramp_angle']
        assert [p['fields'] for p in applied['plans'][1:]] == sent[1:]
        assert choices[2]['stepdown'] is True                # shown again, it is checked
        assert [a['fields'] for a in applied['applies']] == [choices[2]]

    def test_a_new_preset_saves_the_value_of_every_use_box_checked(self, tmp_path):
        on = dict(app_data.preset_fields({}, None, True), use_stepdown=True)
        _view, scenario = self._scenario([
            ['check', 'preset-field-use_stepdown', True], ['snap'], ['flush'], ['snap']],
            op=dict(self.OP, preset=''), choices=[app_data.preset_fields({}, None, True), on])
        checked, previewed = _run_page(tmp_path, scenario)
        assert checked['fields'][:2] == [
            ['use_stepdown', True, 'Use stepdown', False],
            ['stepdown', True, "Save stepdown (0.1 in) A new preset takes the operation's value.",
             True]]
        assert previewed['plans'][1]['fields'] == on

    def test_typing_a_name_previews_it_only_on_enter_or_when_the_field_is_left(self, tmp_path):
        _view, scenario = self._scenario([
            ['focus', 'preset-name'], ['type', 'preset-name', 'F'], ['type', 'preset-name', 'i'],
            ['type', 'preset-name', 'n'], ['flush'], ['snap'], ['key', 'preset-name', 'Enter'],
            ['snap'],
            ['type', 'preset-name', 'e'], ['blur', 'preset-name'], ['snap'],
            ['blur', 'preset-name'], ['snap']], op=dict(self.OP, preset=''))
        typed, entered, left, again = _run_page(tmp_path, scenario)
        assert len(typed['plans']) == 1 and typed['nameFocused']
        assert [p.get('new_name') for p in entered['plans']] == [None, 'Fin']
        assert entered['nameFocused']
        assert [p.get('new_name') for p in left['plans']] == [None, 'Fin', 'Fine']
        assert len(again['plans']) == 3

    @pytest.mark.parametrize('button, one_shot, refused', [
        ('btn-apply', True, False), ('btn-save-doc', False, False), ('btn-apply', True, True)])
    def test_one_press_on_save_previews_a_typed_name_then_saves(self, tmp_path, button, one_shot,
                                                                 refused):
        named = presets.plan_preset_save(tool(), '', self.VALUES, {}, new_name='Fin')
        if refused:
            named = dict(named, error='The tool has 2 presets named Fin.')
        _view, scenario = self._scenario([
            ['focus', 'preset-name'], ['type', 'preset-name', 'F'], ['type', 'preset-name', 'i'],
            ['type', 'preset-name', 'n'], ['snap'], ['press', button], ['snap']],
            op=dict(self.OP, preset=''), named=named)
        typed, pressed = _run_page(tmp_path, scenario)
        busy = ('Saving the preset and updating the libraries...' if one_shot
                else 'Saving the preset...')
        assert not (typed['apply'] if one_shot else typed['saveDoc'])['disabled']
        assert [p.get('new_name') for p in pressed['plans']] == [None, 'Fin']
        if refused:
            assert pressed['applies'] == [] and pressed['msg'] == 'The tool has 2 presets named Fin.'
            return
        (sent,) = pressed['applies']
        assert (sent['name'], sent['action'], sent['update_library']) == ('Fin', 'new', one_shot)
        assert pressed['shownWhenSent'][-2:] == [busy, busy]

    def test_the_tool_facts_stack_presets_one_per_line(self, tmp_path):
        _view, scenario = self._scenario([['snap']])
        (opened,) = _run_page(tmp_path, scenario)
        assert opened['presetFactLines'] == [1]   # one preset, its own line, not a comma cell

    def test_a_failed_save_leaves_the_view_editable_to_retry(self, tmp_path):
        # A Save that wrote nothing must not grey the view out: the owner has to change a field
        # and try again. Only a write that reports a 'done' row locks the inputs.
        _view, scenario = self._scenario([['snap'], ['click', 'btn-save-doc'], ['snap']])
        scenario['replies']['apply'] = [{'ok': True, 'summary': '1 failed', 'results': [
            app_data.result_line('preset', 'failed',
                                 'The new document tool does not read back as written.')]}]
        before, after = _run_page(tmp_path, scenario)
        assert before['saveDoc']['disabled'] is False
        assert after['saveDoc']['disabled'] is False
        assert '1 failed' in after['msg']
        assert all(not field[3] for field in after['fields'])


class TestPushReviewPage:
    PAIRS = TestDialogRoute.PAIRS           # Datron and Kern hub libraries
    OP = _op('1', 'Face', tool(description='Renamed'), machine=DATRON)
    HUB_NOTE = 'This hub library is saved by replacing it.'

    def _scenario(self, steps, libs=None, source=None, method='product_id', labels=None):
        facts_out = app_data.document_facts([self.OP], ['1'],
                                            [{'id': 's1', 'name': 'Setup1', 'machine': DATRON}])
        suggestions = app_data.machine_suggestions([self.OP], self.PAIRS, {})
        tree = app_data.library_tree(self.PAIRS, {})
        labels = labels if labels is not None else {url: disp for url, disp in self.PAIRS}
        lib_url = self.PAIRS[0][0]
        note = lambda url: self.HUB_NOTE if url.startswith('hub://') else ''  # noqa: E731
        thumbs = app_data.Thumbs(_svg)
        sources = app_data.push_sources([_entry('1', 'Face', source or tool(description='Renamed'))],
                                        False)
        rows, _ = app_data.push_plan(sources,
                                     libs or [{'url': lib_url, 'tools': [(0, _lib_tool())]}],
                                     method, {}, labels, thumbs, note)
        plan_reply = {'ok': True, 'plan_id': 1, 'mode': 'push', 'rows': rows, 'notes': [],
                      'svgs': thumbs.svgs}
        preselect = {'mode': 'push', 'scope': 'selected', 'operation_ids': ['1'],
                     'source': 'context_menu'}
        init = {'ok': True, 'document': {'name': 'Doc', 'has_cam': True}, 'facts': facts_out,
                'suggestions': suggestions,
                'libraries': {'tree': tree, 'count': len(self.PAIRS), 'notes': []},
                'settings': {'method': 'product_id',
                             'methods': [{'key': 'product_id', 'label': 'Product ID'}],
                             'groups': [], 'default_groups': sync.DEFAULT_GROUPS, 'columns': []},
                'dialog_buttons': [], 'engine': [], 'preselect': preselect, 'route': None}
        apply_reply = {'ok': True, 'summary': '1 updated', 'results': []}
        return rows, {'steps': steps, 'replies': {'init': [init], 'plan': [plan_reply],
                                                   'apply': [apply_reply]}}

    def test_a_calm_dense_card_table_facts_a_named_library_one_page_level_note(self, tmp_path):
        rows, scenario = self._scenario([['click', 'btn-plan'], ['snap']])
        (shown,) = _run_page(tmp_path, scenario)
        assert len(shown['plans']) == 1, 'the push preview never reached the page'
        r = shown['review']
        # Height-capped card that scrolls on its own.
        assert r['capped'] == 1
        # Facts are a two-column table (the left card and the candidate), never a comma list.
        assert r['factTables'] == 2
        # The library is named by its folders and name only: no 'hub/' word, no active-hub name.
        assert r['libs'] == ['Library: Datron/Fraisa']
        assert 'hub://' not in r['text'] and 'P3D' not in r['text']
        # The full folder path stays on hover, without the '.hub' extension.
        assert r['libTitles'] == ['hub/P3D/Datron/Fraisa']
        # The match summary is not shown openly; it waits behind the '?' (its title/aria-label).
        assert 'Matched on' not in r['text']
        assert any(t.startswith('Matched on Product ID') for t in r['tips'])
        # The hub replace note is stated once for the page, muted, not per-card yellow.
        assert r['footnotes'] == [self.HUB_NOTE]
        assert self.HUB_NOTE not in r['warns']
        assert rows[0]['candidates'][0]['replace_note'] == self.HUB_NOTE
        # No 'Same ...' statement survives anywhere on the card.
        assert 'Same ' not in r['text']

    # Two libraries matched separately; the stronger match must sort ahead of the weaker one.
    # A blank product id with a differing description scores a 'possible' - a real, weaker match.
    STRONG = {'url': 'hub://P3D/Datron/Strong.hub', 'tools': [(0, _lib_tool(guid='strong'))]}
    MID = {'url': 'hub://P3D/Datron/Mid.hub',
           'tools': [(0, _lib_tool(guid='mid', description='Mid bull', **{'product-id': ''}))]}
    WEAK = {'url': 'hub://P3D/Datron/Weak.hub',
            'tools': [(0, _lib_tool(guid='weak', description='Weak bull', **{'product-id': ''}))]}

    def test_candidates_are_ranked_best_first_across_libraries(self):
        sources = app_data.push_sources([_entry('1', 'Face', tool())], False)
        rows, _ = app_data.push_plan(sources, [self.WEAK, self.STRONG], 'auto', {}, {})
        assert [c['rank']['tier'] for c in rows[0]['candidates']] == ['certain', 'possible']

    def test_tied_candidates_keep_a_stable_order_and_ref_still_points_at_its_row(self):
        a = {'url': 'hub://P3D/A/One.hub', 'tools': [(0, _lib_tool(guid='a'))]}
        b = {'url': 'hub://P3D/B/Two.hub', 'tools': [(0, _lib_tool(guid='b'))]}
        sources = app_data.push_sources([_entry('1', 'Face', tool())], False)
        rows, state = app_data.push_plan(sources, [a, b], 'auto', {}, {})
        urls = [state['rows']['s0']['candidates'][int(c['ref'])]['url']
                for c in rows[0]['candidates']]
        assert urls == ['hub://P3D/A/One.hub', 'hub://P3D/B/Two.hub']

    def test_only_the_best_shows_until_show_more_and_apply_writes_the_enabled(self, tmp_path):
        labels = {url: disp for url, disp in self.PAIRS}
        for lib in (self.STRONG, self.MID, self.WEAK):
            labels[lib['url']] = 'hub/P3D/Datron/' + lib['url'].rsplit('/', 1)[1]
        _rows, scenario = self._scenario(
            [['click', 'btn-plan'], ['snap'],
             ['click', 'push-more-s0'], ['snap'],
             ['check', 'cand-s0-1', True], ['snap'],
             ['click', 'push-more-s0'], ['snap'],
             ['click', 'btn-apply'], ['snap']],
            libs=[self.STRONG, self.MID, self.WEAK], source=tool(), method='auto', labels=labels)
        start, expanded, enabled, collapsed, applied = _run_page(tmp_path, scenario)
        assert start['review']['cards'] == 1 and start['review']['showMore'] == ['Show more (2)']
        assert expanded['review']['cards'] == 3 and expanded['review']['showMore'] == ['Show fewer']
        assert enabled['review']['cards'] == 3
        # Show fewer collapses the rest, but the candidate the viewer enabled stays visible.
        assert collapsed['review']['cards'] == 2
        assert collapsed['review']['showMore'] == ['Show more (1)']
        # Apply writes every enabled candidate, collapsed or not; the hidden one is left out.
        sent = {c['ref']: c['enabled'] for c in applied['applies'][0]['rows'][0]['candidates']}
        assert sent == {'0': True, '1': True, '2': False}

    def test_presets_render_one_per_line_on_the_card(self, tmp_path):
        lib = _lib_tool(**{'start-values': {'presets': [PRESET,
                                                        dict(PRESET, name='Finish', guid='p-9')]}})
        _rows, scenario = self._scenario([['click', 'btn-plan'], ['snap']],
                                         libs=[{'url': self.PAIRS[0][0], 'tools': [(0, lib)]}])
        (shown,) = _run_page(tmp_path, scenario)
        # The document tool has one preset, the candidate two: each name on its own line, never a
        # comma-joined cell.
        assert shown['review']['presetRows'] == [1, 2]


class TestReplaceScopePlanWrites:
    def _ops(self):
        return [_op('1', 'Face', tool()), _op('2', 'Pocket', tool()),
                _op('3', 'Bore', tool(guid='other', **{'product-id': 'ZZ'}), preset=''),
                _op('4', 'Chamfer', None, preset='')]

    def test_scope_targets_the_source_tool_and_skips_the_rest_with_a_reason(self):
        targets, skipped = app_data.replace_scope(self._ops(), 'g-1')
        assert [r['ref'] for r in targets] == ['1', '2']
        assert [(s['op']['ref'], s['reason']) for s in skipped] == \
            [('3', 'uses a different tool'), ('4', 'no tool')]

    def test_the_plan_ranks_candidates_and_preselects_the_closest_preset(self):
        targets, skipped = app_data.replace_scope(self._ops(), 'g-1')
        lib = [(0, _lib_tool(description='Replacement'))]
        view, state = app_data.replace_plan(targets[0]['tool'], targets, skipped, lib, [], 'auto',
                                            _svg)
        # Replace never auto-selects a replacement: the user picks the tool deliberately.
        assert view['mode'] == 'replace' and view['chosen'] is None
        assert [t['name'] for t in view['targets']] == ['Face', 'Pocket']
        assert [(s['name'], s['reason']) for s in view['skipped']] == \
            [('Bore', 'uses a different tool'), ('Chamfer', 'no tool')]
        assert view['reference_preset'] == 'Slotting'
        cand = view['candidates'][0]
        assert cand['ref'] == 'L0' and cand['preset_best'] == 0
        assert cand['presets'][0]['name'] == 'Slotting'
        assert state['candidates']['L0']['json'] == lib[0][1]

    def test_other_document_tools_are_offered_with_a_distinct_ref_namespace(self):
        other = [(2, tool(guid='doc2', description='Spare'))]
        view, state = app_data.replace_plan(tool(), [_op('1', 'Face', tool())], [], [], other,
                                            'auto', _svg)
        refs = [c['ref'] for c in view['candidates']]
        assert 'D2' in refs and all(not r.startswith('L') for r in refs)
        assert state['candidates']['D2']['json']['description'] == 'Spare'

    def test_apply_payload_carries_the_chosen_tool_the_source_and_the_preset(self):
        lib = [(0, _lib_tool(description='Replacement'))]
        view, state = app_data.replace_plan(tool(), [_op('1', 'Face', tool())], [], lib, [], 'auto',
                                            _svg)
        writes, results = app_data.replace_writes({'chosen': 'L0', 'preset': 0}, state)
        assert results == []
        (w,) = writes
        assert w['tool'] == lib[0][1] and w['before'] == tool()
        assert w['preset'] == state['candidates']['L0']['presets'][0]
        assert [o['name'] for o in w['operations']] == ['Face']

    def test_no_replacement_selected_is_a_skip_and_a_bad_preset_index_is_refused(self):
        lib = [(0, _lib_tool())]
        _view, state = app_data.replace_plan(tool(), [_op('1', 'Face', tool())], [], lib, [], 'auto',
                                             _svg)
        writes, results = app_data.replace_writes({'chosen': 'none', 'preset': None}, state)
        assert writes == [] and results[0]['status'] == 'skipped'
        writes, results = app_data.replace_writes({'chosen': 'L0', 'preset': 9}, state)
        assert writes == [] and results[0]['status'] == 'failed'


class TestReplacePage:
    PAIRS = TestDialogRoute.PAIRS
    OPS = [_op('1', 'Face', tool(), machine=DATRON), _op('2', 'Pocket', tool(), machine=DATRON)]

    def _scenario(self, steps):
        facts_out = app_data.document_facts(self.OPS, ['1', '2'],
                                            [{'id': 's1', 'name': 'Setup1', 'machine': DATRON}])
        suggestions = app_data.machine_suggestions(self.OPS, self.PAIRS, {})
        tree = app_data.library_tree(self.PAIRS, {})
        thumbs = app_data.Thumbs(_svg)
        lib = [(0, _lib_tool(description='Replacement'))]
        view, _state = app_data.replace_plan(tool(), self.OPS, [], lib, [], 'auto', thumbs)
        plan_reply = {'ok': True, 'plan_id': 1, 'mode': 'replace', 'rows': [], 'notes': [],
                      'replace': view, 'svgs': thumbs.svgs, 'suggestion': None}
        preselect = {'mode': 'replace', 'scope': 'selected', 'operation_ids': ['1', '2'],
                     'source': 'context_menu'}
        init = {'ok': True, 'document': {'name': 'Doc', 'has_cam': True}, 'facts': facts_out,
                'suggestions': suggestions,
                'libraries': {'tree': tree, 'count': len(self.PAIRS), 'notes': []},
                'settings': {'method': 'auto', 'methods': [{'key': 'auto', 'label': 'Automatic'}],
                             'groups': [], 'default_groups': sync.DEFAULT_GROUPS, 'columns': []},
                'dialog_buttons': [], 'engine': [], 'preselect': preselect, 'route': None}
        apply_reply = {'ok': True, 'summary': '2 updated',
                       'results': [app_data.result_line('r0', 'done', 'Tool replaced.', 'L0', n)
                                   for n in ('Face', 'Pocket')]}
        return view, {'steps': steps, 'replies': {'init': [init], 'plan': [plan_reply],
                                                   'apply': [apply_reply]}}

    def test_preview_sends_the_scope_and_apply_carries_the_chosen_tool_and_closest_preset(
            self, tmp_path):
        view, scenario = self._scenario([['click', 'btn-plan'], ['snap'],
                                         ['check', 'replace-cand-L0', True], ['snap'],
                                         ['click', 'btn-apply'], ['snap']])
        shown, picked, applied = _run_page(tmp_path, scenario)
        # The plan request carries the Replace scope and its operations.
        (plan,) = shown['plans']
        assert (plan['mode'], plan['scope']) == ('replace', 'selected')
        assert sorted(plan['operation_ids']) == ['1', '2']
        # The page renders the source being replaced, the scope's operations and a candidate card;
        # nothing is auto-selected, so the top candidate shows but is not picked yet.
        r = shown['review']
        assert r['cards'] >= 1
        assert 'Replacing: ' in r['text'] and 'Used by: ' in r['text']
        # Once the tool is picked, its preset dropdown shows with the closest preset marked.
        assert 'Preset: ' in picked['review']['text'] and 'closest' in picked['review']['text']
        # Apply carries the chosen replacement and its preselected closest preset (index 0).
        best = view['candidates'][0]['preset_best']
        (sent,) = applied['applies']
        assert {k: sent[k] for k in ('mode', 'chosen', 'preset')} == \
            {'mode': 'replace', 'chosen': 'L0', 'preset': best}


def _lib_input_id(url):
    """The id the page gives a single-select library tree radio (toolsync.html libInputId)."""
    import re
    return 'lib-' + re.sub(r'[^a-zA-Z0-9]', '_', url)


class TestHistoryPage:
    """Library history: pick one library, Preview lists its saved versions (newest first), pick a
    version, confirm, Restore. The plan reply is app_data.history_view under the plan envelope, and
    the apply payload names the chosen backup file."""

    # A single shallow hub library so its radio renders under the folder opened at init.
    URL = 'hub://P3D/Fraisa.hub'
    PAIRS = [(URL, 'hub/P3D/Fraisa.hub')]
    ENTRIES = [{'file': 'b2.json', 'url': URL, 'timestamp': 1700003600, 'tool_count': 5},
               {'file': 'b1.json', 'url': URL, 'timestamp': 1700000000, 'tool_count': 3}]

    def _scenario(self, steps, entries=None):
        entries = self.ENTRIES if entries is None else entries
        labels = dict(self.PAIRS)
        facts_out = app_data.document_facts([])
        tree = app_data.library_tree(self.PAIRS, {})
        preselect = {'mode': 'history', 'scope': 'selected', 'operation_ids': [],
                     'source': 'context_menu'}
        init = {'ok': True, 'document': {'name': 'Doc', 'has_cam': True}, 'facts': facts_out,
                'suggestions': {},
                'libraries': {'tree': tree, 'count': len(self.PAIRS), 'notes': []},
                'settings': {'method': 'auto', 'methods': [{'key': 'auto', 'label': 'Automatic'}],
                             'groups': [], 'default_groups': sync.DEFAULT_GROUPS, 'columns': []},
                'dialog_buttons': [], 'engine': [], 'preselect': preselect, 'route': None}
        view = app_data.history_view(entries, self.URL, labels)
        plan_reply = dict({'ok': True, 'plan_id': 1, 'mode': 'history', 'suggestion': None,
                           'svgs': {}}, **view)
        apply_reply = {'ok': True, 'summary': '1 updated', 'results': [app_data.result_line(
            'history', 'done', 'Library restored from the backup.', None, 'hub/P3D/Fraisa')]}
        return view, {'steps': steps, 'replies': {'init': [init], 'plan': [plan_reply],
                                                   'apply': [apply_reply]}}

    def test_selecting_a_library_and_preview_sends_mode_and_library_and_lists_the_backups(
            self, tmp_path):
        view, scenario = self._scenario([['check', _lib_input_id(self.URL), True],
                                         ['click', 'btn-plan'], ['snap']])
        (shown,) = _run_page(tmp_path, scenario)
        # The plan request carries only the mode and the chosen library url.
        (plan,) = shown['plans']
        assert (plan['mode'], plan['library']) == ('history', self.URL)
        # Each backup is a row with its tool count; newest first, from the reply's 'backups'.
        assert [b['tools'] for b in view['backups']] == ['5 tools', '3 tools']
        assert '5 tools' in shown['review']['text'] and '3 tools' in shown['review']['text']
        # Nothing chosen yet: the restore is labelled and disabled until a version is confirmed.
        assert shown['apply']['text'] == 'Restore selected version'
        assert shown['apply']['disabled'] is True

    def test_choosing_a_version_and_confirming_restores_that_backup_file(self, tmp_path):
        _view, scenario = self._scenario([
            ['check', _lib_input_id(self.URL), True], ['click', 'btn-plan'],
            ['check', 'history-ver-1', True], ['check', 'history-confirm', True], ['snap'],
            ['click', 'btn-apply'], ['snap']])
        confirmed, applied = _run_page(tmp_path, scenario)
        # Confirming the chosen version enables the restore.
        assert confirmed['apply']['disabled'] is False
        # Apply names the chosen backup file (the second row, 'b1.json'), not the newest by default.
        assert applied['applies'] == [{'plan_id': 1, 'mode': 'history', 'file': 'b1.json',
                                       'rid': applied['applies'][0]['rid']}]

    def test_a_library_with_no_backups_shows_the_empty_state(self, tmp_path):
        _view, scenario = self._scenario([['check', _lib_input_id(self.URL), True],
                                          ['click', 'btn-plan'], ['snap']], entries=[])
        (shown,) = _run_page(tmp_path, scenario)
        assert 'No saved versions for this library yet.' in shown['review']['text']
        assert shown['apply']['disabled'] is True


class TestMirrorView:
    """app_data.mirror_view: one row per hub -> cloud pair, display names with the .hub dropped,
    a sentence from the hub/cloud read, and a note for each malformed config line."""

    def test_a_row_per_pair_with_display_names_and_the_hub_and_cloud_read(self):
        pairs = [('hub://P3D/Fraisa.hub', 'cloud://Fraisa Mirror.tools')]
        statuses = [{'hub_ok': True, 'hub_why': '', 'hub_tools': 4, 'cloud_present': True}]
        view = app_data.mirror_view(pairs, statuses, [], {})
        assert view['mode'] == 'mirror' and view['notes'] == []
        (row,) = view['rows']
        # The hub's '.hub' extension is dropped; the cloud copy keeps its own name.
        assert (row['id'], row['hub'], row['cloud']) == ('m0', 'P3D/Fraisa', 'Fraisa Mirror.tools')
        assert row['hub_ok'] is True
        assert '4 tools' in row['status'] and 'overwritten' in row['status']

    def test_an_unreadable_hub_is_flagged_and_a_malformed_line_becomes_a_note(self):
        statuses = [{'hub_ok': False, 'hub_why': 'The library could not be read.',
                     'hub_tools': None, 'cloud_present': None}]
        view = app_data.mirror_view([('hub://P3D/Gone.hub', 'cloud://X.tools')], statuses,
                                    ['left is not a hub url'], {})
        assert view['rows'][0]['hub_ok'] is False
        assert 'could not be read' in view['rows'][0]['status']
        assert view['notes'] == ['Left is not a hub url.']       # sentence(): capital + period

    def test_no_pairs_and_no_problems_says_none_are_configured(self):
        view = app_data.mirror_view([], [], [], {})
        assert view['rows'] == []
        assert 'No hub to cloud mirrors are set in Settings > Tool Sync.' in view['notes'][0]


class TestMirrorPage:
    """Sync mirrors: land on the mirror tab, Preview lists the configured hub -> cloud pairs (each
    with its hub read), Sync runs them and shows one result line per pair. The plan reply is
    app_data.mirror_view under the plan envelope; the apply payload names only the mode."""

    HUB = 'hub://P3D/Fraisa.hub'
    CLOUD = 'cloud://Fraisa Mirror.tools'
    PAIRS = [(HUB, CLOUD)]
    STATUSES = [{'hub_ok': True, 'hub_why': '', 'hub_tools': 4, 'cloud_present': True}]

    def _scenario(self, steps, pairs=None, statuses=None, problems=()):
        pairs = self.PAIRS if pairs is None else pairs
        statuses = self.STATUSES if statuses is None else statuses
        labels = {}
        facts_out = app_data.document_facts([])
        tree = app_data.library_tree([], {})
        preselect = {'mode': 'mirror', 'scope': 'selected', 'operation_ids': [],
                     'source': 'context_menu'}
        init = {'ok': True, 'document': {'name': 'Doc', 'has_cam': False}, 'facts': facts_out,
                'suggestions': {},
                'libraries': {'tree': tree, 'count': 0, 'notes': []},
                'settings': {'method': 'auto', 'methods': [{'key': 'auto', 'label': 'Automatic'}],
                             'groups': [], 'default_groups': sync.DEFAULT_GROUPS, 'columns': []},
                'dialog_buttons': [], 'engine': [], 'preselect': preselect, 'route': None}
        view = app_data.mirror_view(pairs, statuses, list(problems), labels)
        plan_reply = dict({'ok': True, 'plan_id': 1, 'mode': 'mirror', 'suggestion': None,
                           'svgs': {}}, **view)
        results = [app_data.result_line(f'm{i}', 'done', 'Cloud mirror updated from the hub.', None,
                                        f'{app_data.library_label(labels, h)} -> '
                                        f'{app_data.library_label(labels, c)}')
                   for i, (h, c) in enumerate(pairs)]
        apply_reply = {'ok': True, 'summary': f'{len(pairs)} updated', 'results': results}
        return view, {'steps': steps, 'replies': {'init': [init], 'plan': [plan_reply],
                                                   'apply': [apply_reply]}}

    def test_preview_lists_the_pairs_and_sync_runs_them_with_one_result_line_each(self, tmp_path):
        _view, scenario = self._scenario([['click', 'btn-plan'], ['snap'],
                                          ['click', 'btn-apply'], ['snap']])
        shown, applied = _run_page(tmp_path, scenario)
        # Preview sends only the mode; the review lists the hub -> cloud pair and the hub read.
        (plan,) = shown['plans']
        assert plan['mode'] == 'mirror' and 'library' not in plan
        assert 'P3D/Fraisa' in shown['review']['text']
        assert 'Fraisa Mirror.tools' in shown['review']['text'] and '4 tools' in shown['review']['text']
        assert shown['apply']['text'] == 'Sync mirrors' and shown['apply']['disabled'] is False
        # Apply sends the mode alone; the per-pair result line shows in the review.
        assert applied['applies'] == [{'plan_id': 1, 'mode': 'mirror',
                                       'rid': applied['applies'][0]['rid']}]
        assert 'Cloud mirror updated from the hub.' in applied['review']['text']

    def test_no_configured_mirrors_shows_the_empty_state_and_sync_is_disabled(self, tmp_path):
        _view, scenario = self._scenario([['click', 'btn-plan'], ['snap']], pairs=[], statuses=[])
        (shown,) = _run_page(tmp_path, scenario)
        assert 'No hub to cloud mirrors are configured.' in shown['review']['text']
        assert shown['apply']['disabled'] is True
