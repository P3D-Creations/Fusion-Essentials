# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync's document-library functions: clean unused tools, merge duplicates (keeping every
operation's cutting values), and save an operation's values as a preset.

The pure modules (document_tools, presets) take synthetic tool JSON. The Fusion side (library) runs
against small doubles built on the shared CAM fakes: an operation whose cutting parameters RESET when
its tool changes (the behaviour relink_preserving must undo), and a document tool library whose
remove() can be made to lie.
"""

import copy
import importlib
import json
import math
import os
import re
import sys
import types
import uuid
from urllib.parse import quote, unquote

import pytest

from conftest import FakeCAMParameter, FakeCAMParameters, FakeOperation, FakeTool

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ROOT = 'fetoolsyncdoc'
_LOG = []


def _package(name, path):
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__path__ = [path] if path else []
        sys.modules[name] = module
    return sys.modules[name]


def _load(name):
    """commands/updateTools/<name> as <root>.commands.updateTools.<name>, so library.py's
    `from ...lib import fusion360utils` resolves (to a stub that records log lines)."""
    _package(_ROOT, REPO_ROOT)
    _package(f'{_ROOT}.commands', os.path.join(REPO_ROOT, 'commands'))
    _package(f'{_ROOT}.commands.updateTools', os.path.join(REPO_ROOT, 'commands', 'updateTools'))
    _package(f'{_ROOT}.lib', '')
    utils = _package(f'{_ROOT}.lib.fusion360utils', '')
    utils.log = lambda text, **_kw: _LOG.append(text)
    return importlib.import_module(f'{_ROOT}.commands.updateTools.{name}')


document_tools, presets, library, toolrecord, app_data, plan = (
    _load(n) for n in ('document_tools', 'presets', 'library', 'toolrecord', 'app_data', 'plan'))

# A synthetic 6 mm flat end mill in the shape Tool.toJson() returns, and its exact inch twin.
PRESET = {'name': 'Slotting', 'guid': 'p-1', 'n': 9000.0, 'v_c': 170.0, 'v_f': 1200.0,
          'v_f_plunge': 360.0, 'f_z': 0.044, 'expressions': {'tool_surfaceSpeed': '170 m/min'}}
TOOL = {
    'guid': 'g-1', 'type': 'flat end mill', 'unit': 'millimeters', 'description': '6mm 3FL',
    'vendor': 'ACME', 'product-id': 'AC-600',
    'geometry': {'DC': 6.0, 'NOF': 3, 'RE': 0.0, 'LCF': 12.0, 'OAL': 57.0, 'LB': 20.0,
                 'SFDM': 6.0, 'tip-diameter': 0, 'assemblyGaugeLength': 79.38},
    'holder': {'description': 'HSK40-ER16', 'guid': 'h-1', 'unit': 'millimeters',
               'gaugeLength': 60.0},
    'post-process': {'number': 5, 'length-offset': 5, 'diameter-offset': 5, 'comment': ''},
    'start-values': {'presets': [PRESET]},
}


def tool(guid='g-1', number=5, **changes):
    t = copy.deepcopy(TOOL)
    t['guid'] = guid
    t['post-process'].update({'number': number, 'length-offset': number,
                              'diameter-offset': number})
    for k, v in changes.items():
        t[k] = v
    return t


def geo(**changes):
    return dict(TOOL['geometry'], **changes)


def inch_twin(guid='g-in'):
    t = tool(guid=guid, unit='inches', vendor=' acme', **{'product-id': 'ac 600'})
    t['geometry'] = {k: (v / 25.4 if k in toolrecord.LENGTH_KEYS else v)
                     for k, v in TOOL['geometry'].items()}
    t['start-values'] = {'presets': [dict(PRESET, guid='p-in', v_c=170.0 / 0.3048,
                                          v_f=1200.0 / 25.4, v_f_plunge=360.0 / 25.4,
                                          f_z=0.044 / 25.4,
                                          expressions={'tool_surfaceSpeed': '557.7 fpm'})]}
    return t


# ---------------------------------------------------------------------------------------------
# Function 1: clean
# ---------------------------------------------------------------------------------------------
class TestPlanClean:
    def test_only_unused_tools_are_listed_and_a_used_tool_never_is(self):
        tools = [(0, tool('a')), (1, tool('b')), (2, tool('c'))]
        rows = document_tools.plan_clean(tools, {0: ['Face'], 1: [], 2: ['Pocket', 'Drill']})
        assert [(r['index'], r['guid'], r['status'], r['enabled']) for r in rows] == \
            [(1, 'b', 'unused', True)]

    def test_unreadable_usage_is_unknown_and_disabled_never_unused(self):
        rows = document_tools.plan_clean([(0, tool('a')), (1, tool('b'))], {0: []})
        assert [(r['index'], r['status'], r['enabled']) for r in rows] == \
            [(0, 'unused', True), (1, 'unknown', False)]
        assert 'could not be read' in rows[1]['why']

    def test_removal_runs_from_the_highest_index_down(self):
        assert document_tools.removal_order([1, 4, 2, 4]) == [4, 2, 1]

    def test_verify_removal_names_survivors_and_lost_tools(self):
        check = document_tools.verify_removal(['a', 'b', 'c', 'd'], ['a', 'c'], ['b', 'd'], ['a'])
        assert check == {'removed': ['b', 'd'], 'still_there': [], 'lost': []}
        check = document_tools.verify_removal(['a', 'b', 'c'], ['b'], ['b'], ['a'])
        assert check['still_there'] == ['b'] and check['lost'] == ['a', 'c']


# ---------------------------------------------------------------------------------------------
# Function 2: identical vs near
# ---------------------------------------------------------------------------------------------
class TestClassification:
    def test_an_inch_copy_with_respelled_vendor_and_id_is_identical(self):
        assert document_tools.compare(tool(), inch_twin())['relation'] == 'identical'

    def test_float_noise_and_save_filled_fields_are_not_differences(self):
        noisy = tool('n', geometry=geo(DC=6.0000000000001, **{'tip-diameter': 6.0,
                                                               'shoulder-diameter': 6.0,
                                                               'assemblyGaugeLength': 79.379999}))
        assert document_tools.compare(tool(), noisy)['relation'] == 'identical'

    def test_a_blank_product_id_is_not_compared_but_a_different_one_splits(self):
        blank = tool('b', **{'product-id': '  ', 'vendor': ''})
        assert document_tools.compare(tool(), blank)['relation'] == 'identical'
        other = tool('o', **{'product-id': 'AC-601'})
        result = document_tools.compare(tool(), other)
        assert result['relation'] == 'different'
        assert result['reasons'] == ['Product ID AC-600 vs AC-601']

    def test_a_cutter_geometry_difference_is_a_different_tool(self):
        assert document_tools.compare(tool(), tool('x', geometry=geo(RE=0.5)))['relation'] == \
            'different'
        assert document_tools.compare(tool(), tool('x', type='ball end mill'))['relation'] == \
            'different'

    def test_a_different_tool_number_is_still_identical(self):
        assert document_tools.compare(tool(number=5), tool('x', number=12))['relation'] == \
            'identical'

    @pytest.mark.parametrize('changes, field', [
        ({'holder': {'description': 'HSK40-ER32', 'guid': 'h-2'}}, 'holder'),
        ({'geometry': geo(LB=25.0)}, 'LB'),
        ({'start-values': {'presets': [dict(PRESET, v_f=1300.0)]}}, 'presets'),
        ({'start-values': {'presets': [PRESET, dict(PRESET, name='Finish')]}}, 'presets'),
    ])
    def test_the_same_cutter_in_another_assembly_is_near(self, changes, field):
        result = document_tools.compare(tool(), tool('x', **changes))
        assert result['relation'] == 'near' and result['differences'] == [field]

    def test_holder_matches_by_description_or_guid(self):
        same_desc = tool('x', holder={'description': ' hsk40-er16', 'guid': 'other'})
        same_guid = tool('y', holder={'description': 'renamed', 'guid': 'h-1'})
        for other in (same_desc, same_guid):
            assert document_tools.compare(tool(), other)['relation'] == 'identical'

    def test_lb_tolerance_is_a_hundredth_of_a_millimetre(self):
        assert document_tools.compare(tool(), tool('x', geometry=geo(LB=20.009)))['relation'] == \
            'identical'
        assert document_tools.compare(tool(), tool('x', geometry=geo(LB=20.02)))['relation'] == \
            'near'

    def test_a_preset_value_reports_which_key_differs(self):
        other = tool('x', **{'start-values': {'presets': [dict(PRESET, f_z=0.05)]}})
        assert document_tools.compare(tool(), other)['reasons'] == [
            'preset Slotting: Feed per tooth']


class TestFindDuplicates:
    def test_identical_and_near_members_form_one_group_with_classes(self):
        tools = [(0, tool('a')), (1, tool('b', number=7)), (2, tool('c', geometry=geo(LB=30.0))),
                 (3, tool('d', geometry=geo(DC=8.0)))]
        groups = document_tools.find_duplicates(tools)
        assert len(groups) == 1
        assert groups[0]['members'] == [0, 1, 2] and groups[0]['classes'] == [[0, 1], [2]]
        assert groups[0]['kind'] == 'near'

    def test_no_chain_through_a_blank_product_id(self):
        tools = [(0, tool('a')), (1, tool('b', **{'product-id': ''})),
                 (2, tool('c', **{'product-id': 'ZZ-9'}))]
        groups = document_tools.find_duplicates(tools)
        assert [g['members'] for g in groups] == [[0, 1]]

    def test_unique_tools_make_no_group(self):
        assert document_tools.find_duplicates([(0, tool('a')), (1, tool('b', geometry=geo(
            DC=3.0)))]) == []


class TestPlanDedupe:
    def _rows(self, tools, usage, numbers=()):
        return document_tools.plan_dedupe(document_tools.find_duplicates(tools), usage, numbers)

    def test_the_tool_more_operations_use_is_kept_and_the_others_relinked(self):
        rows = self._rows([(0, tool('a', number=5)), (1, tool('b', number=7))],
                          {0: ['Face'], 1: ['Pocket', 'Contour']})
        (row,) = rows
        assert row['kind'] == 'identical' and row['enabled']
        assert row['keep']['guid'] == 'b' and [m['guid'] for m in row['replace']] == ['a']
        assert [(r['operation'], r['from_guid'], r['to_guid']) for r in row['relink']] == \
            [('Face', 'a', 'b')]
        assert '1 operation of T5 6mm 3FL will post as T7.' in row['notes']

    def test_a_tie_goes_to_the_lower_number_then_the_lower_index(self):
        rows = self._rows([(0, tool('a', number=9)), (1, tool('b', number=4))],
                          {0: ['x'], 1: ['y']})
        assert rows[0]['keep']['guid'] == 'b'
        rows = self._rows([(0, tool('a', number=4)), (1, tool('b', number=4))], {0: [], 1: []})
        assert rows[0]['keep']['guid'] == 'a'

    def test_unknown_usage_disables_the_merge(self):
        rows = self._rows([(0, tool('a')), (1, tool('b'))], {0: []})
        assert rows[0]['enabled'] is False and rows[0]['notes'][-1] == (
            'Which operations use T5 6mm 3FL could not be read, so the tools are not merged.')

    def test_near_group_offers_merge_and_renumber_and_selects_nothing(self):
        tools = [(0, tool('a', number=5)), (1, tool('b', number=5, geometry=geo(LB=35.0)))]
        (row,) = self._rows(tools, {0: ['Rough'], 1: ['Finish']}, numbers=[1, 2, 3, 4, 5, 7])
        assert row['kind'] == 'near' and row['enabled'] is False and row['choice'] is None
        assert [m['differs'] for m in row['members']] == [['LB'], ['LB']]
        merges = [r for r in row['resolutions'] if r['action'] == 'merge']
        renumbers = [r for r in row['resolutions'] if r['action'] == 'renumber']
        assert [r['keep_guid'] for r in merges] == ['a', 'b']
        assert [(r['guid'], r['number']) for r in renumbers] == [('a', 6), ('b', 8)]

    def test_renumber_is_not_offered_for_a_tool_no_operation_uses(self):
        tools = [(0, tool('a', number=5)), (1, tool('b', number=5, geometry=geo(LB=35.0))),
                 (2, tool('c', number=5, geometry=geo(LB=40.0)))]
        (row,) = self._rows(tools, {0: ['Rough'], 1: []}, numbers=[1, 2, 3, 4, 5])
        renumbers = [(r['guid'], r['number']) for r in row['resolutions']
                     if r['action'] == 'renumber']
        assert renumbers == [('a', 6), ('c', 7)]          # c: usage unknown, the engine decides
        assert row['notes'][-1] == 'T5 6mm 3FL is not offered for renumbering: no operation uses it.'
        page, _state, _notes = app_data.dedupe_view([row], tools)
        assert [o['guid'] for o in page[0]['renumber_options']] == ['a', 'c']

    def test_identical_pairs_inside_a_near_group_merge_first_and_the_keeper_joins_the_near_row(self):
        tools = [(0, tool('a')), (1, tool('b')), (2, tool('c', number=9, holder={
            'description': 'Shrink 6', 'guid': 'h-9'}))]
        rows = self._rows(tools, {0: [], 1: ['Op'], 2: ['Op2']})
        assert [r['kind'] for r in rows] == ['identical', 'near']
        assert rows[0]['keep']['guid'] == 'b'
        assert [m['guid'] for m in rows[1]['members']] == ['b', 'c']
        assert not [r for r in rows[1]['resolutions'] if r['action'] == 'renumber']

    def test_a_fusion_clone_is_collapsed_into_its_original_even_with_more_uses(self):
        # Live: selecting a preset cloned 'a' to a brace-guid entry and moved the operation there,
        # leaving the original with 0 uses - 'more operations wins' alone would keep the clone.
        clone = tool('{c94afbd9-1111-4222-8333-444455556666}')
        rows = self._rows([(0, tool('a')), (1, clone)], {0: [], 1: ['Bore1 (2)']})
        (row,) = rows
        assert row['enabled'] and row['keep']['guid'] == 'a' and not row['keep']['clone']
        assert row['replace'][0]['clone'] is True and row['replace'][0]['clone_of'] == [0]
        assert [(r['operation'], r['to_guid']) for r in row['relink']] == [('Bore1 (2)', 'a')]
        assert any('is a copy Fusion made of' in n for n in row['notes'])

    def test_a_brace_guid_is_a_clone_only_of_an_entry_with_the_same_json(self):
        brace = '{c94afbd9-1111-4222-8333-444455556666}'
        assert document_tools.is_brace_guid(brace) and not document_tools.is_brace_guid('g-1')
        assert document_tools.clones_in([0, 1], {0: tool('a'), 1: tool(brace)}) == {1: [0]}
        assert document_tools.clones_in([0, 1], {0: tool('a', number=7), 1: tool(brace)}) == {}

    def test_next_free_number(self):
        assert document_tools.next_free_number([1, 2, 4]) == 3
        assert document_tools.next_free_number([]) == 1


class TestResolveDedupe:
    def _rows(self):
        tools = [(0, tool('a')), (1, tool('b')), (2, tool('c', geometry=geo(LB=40.0)))]
        return document_tools.plan_dedupe(document_tools.find_duplicates(tools),
                                          {0: ['x'], 1: [], 2: []}, [5])

    def test_identical_follows_the_plan_and_near_needs_a_decision(self):
        out = document_tools.resolve_dedupe(self._rows(), {})
        assert out['merges'] == [{'row': 'dup-0-0', 'kind': 'identical', 'keep_guid': 'a',
                                  'remove_guids': ['b']}]
        assert out['skipped'] == ['near-0'] and out['errors'] == []

    def test_user_decisions_override_and_bad_ones_are_errors(self):
        decisions = {'dup-0-0': {'keep_guid': 'b'}, 'near-0': {'action': 'renumber', 'guid': 'c',
                                                               'number': 11}}
        out = document_tools.resolve_dedupe(self._rows(), decisions)
        assert out['merges'][0]['keep_guid'] == 'b' and out['merges'][0]['remove_guids'] == ['a']
        assert out['renumbers'] == [{'row': 'near-0', 'guid': 'c', 'number': 11}]
        out = document_tools.resolve_dedupe(self._rows(), {
            'dup-0-0': {'enabled': False}, 'near-0': {'action': 'merge', 'keep_guid': 'zz'}})
        assert out['skipped'] == ['dup-0-0'] and 'not in this group' in out['errors'][0]['why']
        assert 'zz' not in out['errors'][0]['why']

    def test_check_merge_refuses_a_pair_that_drifted(self):
        assert document_tools.check_merge('identical', tool(), tool('b')) == ''
        assert 'no longer identical' in document_tools.check_merge(
            'identical', tool(), tool('b', geometry=geo(LB=30.0)))
        assert document_tools.check_merge('near', tool(), tool('b', geometry=geo(LB=30.0))) == ''
        assert 'same cutter' in document_tools.check_merge('near', tool(), tool('b', geometry=geo(
            DC=2.0)))

    def test_renumbered_sets_number_and_both_offsets(self):
        out = document_tools.renumbered(tool(), 14)
        assert out['post-process'] == {'number': 14, 'length-offset': 14, 'diameter-offset': 14,
                                       'comment': ''}
        assert TOOL['post-process']['number'] == 5


class TestRestoreLogic:
    def test_to_restore_lists_moved_values_and_expressions(self):
        values, expressions = {'a': 1.0, 'b': 2.0, 'c': 'flood'}, {'a': '1', 'b': '2', 'c': "'flood'"}
        assert document_tools.to_restore(values, expressions, dict(values), dict(expressions)) == []
        assert document_tools.to_restore(values, expressions, {'a': 1.0, 'b': 3.0, 'c': 'mist'},
                                         dict(expressions, a='0.5*2')) == ['a', 'b', 'c']

    def test_mismatches_use_a_tight_relative_tolerance(self):
        assert document_tools.cutting_mismatches({'f': 1500.0}, {'f': 1500.0 * (1 + 1e-12)}) == []
        assert document_tools.cutting_mismatches({'f': 1500.0}, {'f': 1500.001}) == \
            [{'param': 'f', 'before': 1500.0, 'after': 1500.001}]
        assert document_tools.cutting_mismatches({'f': 1.0}, {})[0]['after'] == '(missing)'


# ---------------------------------------------------------------------------------------------
# Function 3: save preset from an operation
# ---------------------------------------------------------------------------------------------
def _by_key(plan_):
    return {r['key']: r for r in plan_['diff']}


class TestPresetSave:
    @pytest.mark.parametrize('share, notes, stepover', [
        ('0.3', [], 1.8),
        ('1', ['Stepover equals the tool diameter and is not saved.'], None)])
    def test_a_new_preset_saved_from_an_operation_reads_back_as_written(self, from_json, share,
                                                                        notes, stepover):
        cam, shelf = _world([tool('a')], [])
        knobs = _cutting_knobs() + [_Knob('tool_stepover', f'tool_diameter * {share}'),
                                    _Knob('tool_feedRetract', '350')]
        op = _Job('Face', 1, knobs, shelf, tool_=shelf.tools[0], resets=_RESETS)
        shelf.ops.append(op)
        values, expressions = library.operation_cutting_values(op)
        doc_json = json.loads(op.tool.toJson())
        plan_ = presets.plan_preset_save(doc_json, 'Slotting', values, expressions,
                                         new_name='Bore finish')
        assert plan_['notes'] == notes
        ok, why, _detail = library.write_operation_tool(
            cam, op, presets.apply_preset_save(doc_json, plan_), preset_name='Bore finish')
        assert ok and 'shows preset Slotting' in why
        saved = toolrecord.presets(shelf.tools[0].data)[1]
        assert saved['name'] == 'Bore finish' and saved['guid'] == plan_['preset']['guid']
        assert (saved['stepdown'], saved['use-stepdown']) == (pytest.approx(2.0), True)
        assert (saved.get('stepover'), saved['use-stepover']) == (
            pytest.approx(stepover) if stepover else None, stepover is not None)

    def test_the_diff_lists_only_fields_with_a_label(self, capsys):
        base = dict(PRESET, description='', material={'category': 'all'},
                    expressions={'tool_surfaceSpeed': '170 m/min', 'tool_mystery': '1'},
                    **{'use-stepdown': False, 'use-stepover': False})
        doc = tool(**{'start-values': {'presets': [base]}})
        new = presets.plan_preset_save(doc, 'Slotting', {'tool_feedCutting': 900.0}, {},
                                       new_name='Finish')
        assert {r['key'] for r in new['diff']} == {'n', 'v_c', 'v_f', 'v_f_plunge', 'f_z',
                                                   'expressions.tool_surfaceSpeed'}
        update = presets.plan_preset_save(doc, 'Slotting', {'tool_feedCutting': 900.0}, {})
        assert 'expressions.tool_surfaceSpeed' in {r['key'] for r in update['diff']}
        assert not [r for r in update['diff'] if 'mystery' in r['key']]
        assert 'no label' not in capsys.readouterr().out

    def test_update_lists_each_changed_key_in_the_tools_units(self):
        p = presets.plan_preset_save(tool(), 'Slotting', {'tool_spindleSpeed': 10000.0,
                                                          'tool_feedCutting': 1500.0}, {})
        assert p['mode'] == 'update' and p['name'] == 'Slotting' and p['error'] == ''
        rows = _by_key(p)
        assert (rows['n']['before_text'], rows['n']['after_text']) == ('9000 rpm', '10000 rpm')
        assert (rows['v_f']['before_text'], rows['v_f']['after_text']) == ('1200 mm/min',
                                                                           '1500 mm/min')
        assert rows['v_c']['before_text'] == '170 m/min' and not rows['v_c']['changed']
        assert rows['expressions.tool_surfaceSpeed']['after'] is None   # no typed value sent
        assert p['unchanged'] is False and p['preset']['guid'] == 'p-1'

    def test_values_equal_to_the_preset_are_unchanged(self):
        values = {'tool_spindleSpeed': 9000.0, 'tool_feedCutting': 1200.0}
        p = presets.plan_preset_save(tool(), 'Slotting', values,
                                     {'tool_surfaceSpeed': '170 m/min'})
        assert p['unchanged'] is True

    def test_inch_tool_units(self):
        p = presets.plan_preset_save(inch_twin(), 'Slotting', {'tool_feedPerTooth': 0.0127}, {})
        assert p['units'] == {'n': 'rpm', 'v_c': 'ft/min', 'feed': 'in/min', 'length': 'in'}
        rows = _by_key(p)
        assert rows['f_z']['after_text'] == '0.005 in' and rows['v_f']['unit'] == 'in/min'
        assert rows['v_c']['before_text'].endswith(' ft/min')
        assert (rows['v_f']['label'], rows['f_z']['label']) == ('Cutting feedrate', 'Feed per tooth')
        assert rows['expressions.tool_surfaceSpeed']['label'] == 'Surface speed (expression)'

    def test_ramp_angle_is_degrees_as_the_operation_reads_it(self):
        # Live: tool_rampAngle reads expression '2.', value 2.0 - degrees, no conversion.
        p = presets.plan_preset_save(tool(), 'Slotting', {'tool_rampAngle': 2.0}, {})
        row = _by_key(p)['ramp-angle']
        assert (row['after'], row['after_text'], row['unit']) == (2.0, '2 deg', 'deg')

    def test_a_new_name_adds_a_preset_with_an_id_of_its_own(self):
        p = presets.plan_preset_save(tool(), 'Slotting', {'tool_feedCutting': 900.0}, {},
                                     new_name='  Finishing ')
        assert p['mode'] == 'new' and p['name'] == 'Finishing' and p['target'] is None
        assert str(uuid.UUID(p['preset']['guid'])) == p['preset']['guid'] != PRESET['guid']
        out = presets.apply_preset_save(tool(), p)
        assert [(x['name'], x['guid']) for x in toolrecord.presets(out)] == [
            ('Slotting', 'p-1'), ('Finishing', p['preset']['guid'])]

    def test_a_new_preset_differs_only_where_it_leaves_the_operations_preset(self):
        typed = {'tool_surfaceSpeed': '170 m/min'}
        p = presets.plan_preset_save(tool(), 'Slotting', {'tool_feedCutting': 900.0}, typed,
                                     new_name='Finishing')
        changed = {r['key']: (r['before'], r['after']) for r in p['diff'] if r['changed']}
        assert changed == {'v_f': (1200.0, 900.0)}
        assert _by_key(p)['n']['before'] == 9000.0 and not _by_key(p)['n']['changed']
        bare = presets.plan_preset_save(tool(), '', {'tool_feedCutting': 900.0}, {},
                                        new_name='Finishing')
        assert [(r['before'], r['changed']) for r in bare['diff']] == [(None, True)]

    def test_an_expression_the_preset_lacks_is_a_change_only_with_its_value(self):
        bare = tool(**{'start-values': {'presets': [dict(PRESET, expressions={
            'tool_surfaceSpeed': '170 m/min'})]}})
        typed = {'tool_spindleSpeed': '9000.', 'tool_feedCutting': '1500.',
                 'tool_surfaceSpeed': '180 m/min'}
        values = {'tool_spindleSpeed': 9000.0, 'tool_feedCutting': 1500.0}
        flags = {r['key']: r['changed'] for r in presets.plan_preset_save(
            bare, 'Slotting', values, typed, new_name='Finish')['diff']}
        assert (flags['n'], flags['expressions.tool_spindleSpeed']) == (False, False)
        assert (flags['v_f'], flags['expressions.tool_feedCutting']) == (True, True)
        assert flags['expressions.tool_surfaceSpeed'] is True     # both stored, they differ
        same = presets.plan_preset_save(bare, 'Slotting', dict(values, tool_feedCutting=1200.0),
                                        dict(typed, tool_feedCutting='1200.',
                                             tool_surfaceSpeed='170 m/min'))
        assert same['unchanged'] is True

    def test_naming_an_existing_preset_updates_it_whatever_the_case(self):
        p = presets.plan_preset_save(tool(), 'Slotting', {}, {}, new_name='SLOTTING')
        assert p['mode'] == 'update' and p['name'] == 'Slotting' and p['notes'] == []

    def test_naming_another_existing_preset_says_it_overwrites_it(self):
        t = tool(**{'start-values': {'presets': [PRESET, dict(PRESET, name='Finish', guid='p-2')]}})
        p = presets.plan_preset_save(t, 'Slotting', {'tool_feedCutting': 800.0}, {},
                                     new_name='finish')
        assert p['mode'] == 'update' and p['preset']['guid'] == 'p-2'
        assert p['notes'] == ["Preset Finish is overwritten, not the operation's preset Slotting."]
        out = presets.apply_preset_save(t, p)
        by_name = {x['name']: x for x in toolrecord.presets(out)}
        assert by_name['Finish']['v_f'] == 800.0 and by_name['Slotting']['v_f'] == 1200.0

    def test_an_operation_without_a_preset_needs_a_name(self):
        p = presets.plan_preset_save(tool(), '', {'tool_feedCutting': 800.0}, {})
        assert p['mode'] is None and 'Select Save as new preset and enter a name.' in p['error']
        with pytest.raises(ValueError):
            presets.apply_preset_save(tool(), p)
        p = presets.plan_preset_save(tool(), '', {'tool_feedCutting': 800.0}, {}, new_name='Mine')
        assert p['mode'] == 'new' and p['preset']['v_f'] == 800.0

    def test_two_presets_sharing_the_name_are_refused(self):
        t = tool(**{'start-values': {'presets': [PRESET, dict(PRESET, guid='p-2')]}})
        p = presets.plan_preset_save(t, 'Slotting', {}, {})
        assert '2 presets named' in p['error']

    def test_apply_update_keeps_the_preset_id_and_refuses_another_tool(self):
        p = presets.plan_preset_save(tool(), 'Slotting', {'tool_spindleSpeed': 7000.0}, {})
        out = presets.apply_preset_save(tool(), p)
        (written,) = toolrecord.presets(out)
        assert written['guid'] == 'p-1' and written['n'] == 7000.0
        assert TOOL['start-values']['presets'][0]['n'] == 9000.0
        with pytest.raises(ValueError, match='made for another tool'):
            presets.apply_preset_save(tool('other'), p)

    def test_rename_collision_and_free_name(self):
        names = ['Slotting', 'Finish 2']
        assert presets.rename_collision(' slotting', names) == 'Slotting'
        assert presets.rename_collision('Roughing', names) is None
        assert presets.rename_collision('  ', names) is None
        assert presets.free_name('Slotting', names) == 'Slotting 2'
        assert presets.free_name('Finish', names) == 'Finish'


# ---------------------------------------------------------------------------------------------
# The Fusion side, on doubles built from the shared CAM fakes
# ---------------------------------------------------------------------------------------------
_FORMULA = re.compile(r'^(tool_\w+)\s*\*\s*([\d.]+)$')


def _evaluate(expression, siblings=None):
    text = re.sub(r'\s*deg$', '', str(expression).strip())
    if text.startswith("'"):
        return text.strip("'")
    formula = _FORMULA.match(text)
    if formula:
        return siblings.itemByName(formula.group(1)).value.value * float(formula.group(2))
    return float(text.split()[0])


class _Knob(FakeCAMParameter):
    """A cutting parameter whose value always follows its expression - a literal ('38000.') or a
    formula on another parameter ('tool_feedCutting*.3', re-evaluated on every read, as live).
    stuck=True drops writes silently (Fusion answering success without a change), raises=True
    makes a write throw; visible=False hides it from the dialog (as tool_rampAngle is)."""
    def __init__(self, name, expression, stuck=False, raises=False, visible=True):
        self.siblings = None
        super().__init__(name, expression=expression, visible=visible)
        self.stuck, self.raises = stuck, raises

    @property
    def value(self):
        return types.SimpleNamespace(value=_evaluate(self._expression, self.siblings))

    @value.setter
    def value(self, _ignored):
        pass                                  # the value is always the expression's

    @FakeCAMParameter.expression.setter
    def expression(self, value):
        if self.raises:
            raise RuntimeError('parameter is read-only')
        if not self.stuck:
            self._expression = value

    def reset(self, expression):
        self._expression = expression


#: ToolPreset parameter -> (preset JSON key, kind). MEASURED: tool_spindleSpeed '30000' and
#: tool_feedCutting '4000 mm/min' read back as n 30000 and v_f 4000 with no 'expressions' entry,
#: and tool_stepdown / tool_stepover exist only while use-stepdown / use-stepover is on. The
#: other parameters are paired with their keys by name (ASSUMED).
_PRESET_PARAMS = {
    'tool_spindleSpeed': ('n', 'rpm'), 'tool_rampSpindleSpeed': ('n_ramp', 'rpm'),
    'tool_surfaceSpeed': ('v_c', 'speed'), 'tool_feedCutting': ('v_f', 'feed'),
    'tool_feedPerTooth': ('f_z', 'length'), 'tool_feedEntry': ('v_f_leadIn', 'feed'),
    'tool_feedExit': ('v_f_leadOut', 'feed'), 'tool_feedTransition': ('v_f_transition', 'feed'),
    'tool_feedRamp': ('v_f_ramp', 'feed'), 'tool_feedPlunge': ('v_f_plunge', 'feed'),
    'tool_feedPerRevolution': ('f_n', 'length'), 'tool_coolant': ('tool-coolant', 'text'),
    'tool_rampAngle': ('ramp-angle', 'deg'), 'tool_stepdown': ('stepdown', 'length'),
    'tool_stepover': ('stepover', 'length')}
_UNITS = {'feed': {'': 1.0, 'mm/min': 1.0, 'in/min': 25.4}, 'length': {'mm': 1.0, 'in': 25.4}}


def _preset_value(expression, kind, inch):
    """A preset parameter expression as the entry JSON stores it, in the tool's unit. A bare feed
    is mm/min (measured); an expression this fake cannot read raises, as Fusion refuses one."""
    text = str(expression).strip()
    if kind == 'text':
        if len(text) < 2 or text[0] != "'" or text[-1] != "'":
            raise RuntimeError(f'3 : invalid expression {text!r}')
        return text[1:-1]
    number, _, unit = text.partition(' ')
    value = float(number)
    if kind in _UNITS:
        if unit not in _UNITS[kind]:
            raise RuntimeError(f'3 : invalid expression {text!r}')
        mm = value * _UNITS[kind][unit]
        return mm / 25.4 if inch else mm
    if unit:
        raise RuntimeError(f'3 : invalid expression {text!r}')
    return value


class _PresetParameter:
    """One ToolPreset parameter: writing .expression stores its value under the preset's JSON
    key (dropping the key's typed 'expressions' entry); a name in the cutter's `stuck` set
    drops the write silently (INJECTED)."""
    def __init__(self, preset, name):
        self._preset, self.name = preset, name

    @property
    def expression(self):
        if self.name in self._preset.typed:
            return self._preset.typed[self.name]
        key, kind = _PRESET_PARAMS[self.name]
        value = self._preset.data.get(key)
        inch = toolrecord.unit_factor(self._preset.cutter.data) != 1.0
        unit = {'feed': ' in/min' if inch else ' mm/min', 'length': ' in' if inch else ' mm'}
        return f"'{value}'" if kind == 'text' else f'{value}{unit.get(kind, "")}'

    @expression.setter
    def expression(self, text):
        if self.name in self._preset.cutter.stuck:
            return
        key, kind = _PRESET_PARAMS[self.name]
        data = self._preset.data
        data[key] = _preset_value(text, kind, toolrecord.unit_factor(self._preset.cutter.data)
                                  != 1.0)
        self._preset.typed[self.name] = text
        typed = data.get('expressions')
        if isinstance(typed, dict):
            typed.pop(self.name, None)
            if not typed:
                data.pop('expressions')


class _ToolPreset:
    """A ToolPreset over its cutter's staged copy of one preset; id is the preset's guid."""
    def __init__(self, data, cutter):
        self.data, self.cutter, self.typed = data, cutter, {}
        self.parameters = types.SimpleNamespace(itemByName=self._parameter)

    @property
    def name(self):
        return self.data.get('name', '')

    @name.setter
    def name(self, value):
        self.data['name'] = value

    @property
    def id(self):
        return self.data.get('guid', '')

    def _parameter(self, name):
        if name not in _PRESET_PARAMS:
            return None
        key = _PRESET_PARAMS[name][0]
        if key in ('stepdown', 'stepover') and not self.data.get(f'use-{key}'):
            return None
        return _PresetParameter(self, name)


#: A preset ToolPresets.add() makes (ASSUMED defaults; MEASURED: it has no tool_stepdown or
#: tool_stepover parameter, and Fusion gives it a guid on update).
_ADDED_PRESET = {'name': '', 'description': '', 'use-stepdown': False, 'use-stepover': False,
                 'material': {'category': 'all', 'query': '', 'use-hardness': False}}


class _ToolPresets:
    """Tool.presets of a document tool: edits stay on these objects until the library's
    update(tool, ...) copies them into the entry's JSON."""
    def __init__(self, cutter):
        self._cutter = cutter
        self._items = [_ToolPreset(copy.deepcopy(p), cutter) for p in toolrecord.presets(cutter.data)]

    @property
    def count(self):
        return len(self._items)

    def item(self, i):
        return self._items[i]

    def itemsByName(self, name):
        return [p for p in self._items if p.name == name]

    def add(self):
        self._items.append(_ToolPreset(copy.deepcopy(_ADDED_PRESET), self._cutter))
        return self._items[-1]

    def remove(self, i):
        del self._items[i]
        return True


class _Cutter(FakeTool):
    def __init__(self, data):
        super().__init__(description=data.get('description', ''))
        self.data = data
        self.stuck = set()

    @property
    def data(self):
        return self._data

    @data.setter
    def data(self, value):
        self._data, self._presets = value, None

    @property
    def presets(self):
        if self._presets is None:
            self._presets = _ToolPresets(self)
        return self._presets

    @presets.setter
    def presets(self, _ignored):
        pass                                  # FakeTool's constructor; presets read from data

    def commit_presets(self, guid_seed):
        """update(tool, ...): the staged presets become the entry's. A new (id-less) preset gets a
        guid, the ramp angle Fusion files unasked (FUSION_RAMP_ANGLE), and the first preset's
        stepdown / stepover with its use-* flag when the first preset uses it (MEASURED: Fusion may
        copy the first preset's stepdown onto a new preset, with use-stepdown on)."""
        staged = self.presets
        first = staged._items[0].data if staged._items else {}
        for k, preset in enumerate(staged._items):
            if preset.data.get('guid'):
                continue
            preset.data['guid'] = '7a1e0000-0000-4000-8000-%012d' % (guid_seed * 100 + k)
            preset.data.setdefault('ramp-angle', FUSION_RAMP_ANGLE)
            for key in ('stepdown', 'stepover'):
                if key not in preset.data and first.get(f'use-{key}'):
                    preset.data[key], preset.data[f'use-{key}'] = first[key], True
        self._data = dict(self._data, **{'start-values': dict(
            self._data.get('start-values') or {},
            presets=[copy.deepcopy(p.data) for p in staged._items])})

    def toJson(self):
        return json.dumps(self.data)


class _TransientTool:
    """What live op.tool answers: a TRANSIENT copy - toJson() reads without the entry's
    expressions.tool_description, presets raise (measured)."""
    def __init__(self, held):
        self._held = held

    def toJson(self):
        data = json.loads(self._held.toJson())
        if isinstance(data.get('expressions'), dict):
            data['expressions'].pop('tool_description', None)
        return json.dumps(data)

    @property
    def presets(self):
        raise RuntimeError('3 : Invalid transient tool.')


def _filed(data, index):
    """The entry Fusion files from tool JSON (measured): a fresh brace guid, never the JSON's, and
    each preset's v_c, f_n, f_z and v_f_transition re-derived from n, v_f, DC and NOF. The
    v_f_transition formula is this fake's stand-in (= v_f); only that it moves is measured.
    Per preset (measured): an id-less one gets an id, v_f_retract is dropped, and a stepdown /
    stepover turns its use-stepdown / use-stepover on."""
    out = dict(copy.deepcopy(data), guid='{6450749b-bcb3-402f-86cb-%012d}' % index)
    geometry = out.get('geometry') or {}
    per_unit = 12.0 if toolrecord.unit_factor(out) != 1.0 else 1000.0
    for k, preset in enumerate(toolrecord.presets(out)):
        preset.setdefault('guid', '3251e6c8-0000-4000-8000-%012d' % (index * 100 + k))
        preset.pop('v_f_retract', None)
        for key in ('stepdown', 'stepover'):
            if key in preset:
                preset[f'use-{key}'] = True
        n, v_f = preset.get('n'), preset.get('v_f')
        if not n or v_f is None:
            continue
        preset.update(f_n=v_f / n, v_f_transition=v_f)
        if geometry.get('NOF'):
            preset['f_z'] = v_f / (n * geometry['NOF'])
        if geometry.get('DC'):
            preset['v_c'] = math.pi * geometry['DC'] * n / per_unit
    return out


class _Job(FakeOperation):
    """An operation whose literal cutting parameters reset to `resets` whenever its tool changes
    (live: Fusion selects a preset of the new tool and writes its literals; formulas keep their
    text and re-evaluate). `tool` reads back a transient tool; `_tool` is the library object."""
    def __init__(self, name, op_id, knobs, shelf, tool_=None, preset='Slotting', resets=None):
        self._tool, self._shelf, self._resets, self._preset = None, shelf, resets or {}, None
        super().__init__(name, parameters=FakeCAMParameters(knobs), tool=tool_)
        for knob in knobs:
            knob.siblings = self.parameters
        self.operationId = op_id
        self._preset = types.SimpleNamespace(name=preset) if preset else None

    @property
    def tool(self):
        return _TransientTool(self._tool) if self._tool is not None else None

    @property
    def toolPreset(self):
        return self._preset

    @toolPreset.setter
    def toolPreset(self, value):
        """Live: assigning the preset already shown is a no-op; any other preset makes Fusion
        CLONE the tool (brace guid) and move the operation onto the clone."""
        if value is not None and self._tool is not None and (
                self._preset is None or value.name != self._preset.name):
            clone = _Cutter(dict(copy.deepcopy(self._tool.data),
                                 guid='{c94afbd9-0000-4000-8000-%012d}' % len(self._shelf.tools)))
            self._shelf.tools.append(clone)
            self._tool = clone
        self._preset = value

    @tool.setter
    def tool(self, value):
        shelf = self._shelf
        entry = value is not None and shelf is not None and value in shelf.tools
        if (value is not None and not entry and self._tool is not None and shelf is not None
                and value.data == self._tool.data):
            return                    # measured: JSON identical to the tool in use files nothing
        linked = value
        if value is not None and shelf is not None and not entry:
            value.data = _filed(value.data, len(shelf.tools))
            shelf.tools.append(value)
            shelf.transient_links += 1
            if shelf.dialog_open and self in shelf.ops:
                linked = shelf.tools[0]
        changed = self._tool is not None and linked is not self._tool
        self._tool = linked
        if changed:
            # Fusion auto-selects a preset of the new tool (its first here) and writes its literals.
            first = toolrecord.presets(linked.data)[:1]
            self._preset = types.SimpleNamespace(name=first[0]['name']) if first else None
            if not (entry and shelf.link_keeps_values):
                for name, expression in self._resets.items():
                    self.parameters.itemByName(name).reset(expression)


class _CopyingJob(_Job):
    """Fusion filing a COPY of the tool it is given instead of linking that document tool."""
    @_Job.tool.setter
    def tool(self, value):
        if self._tool is not None:
            value = _Cutter(copy.deepcopy(value.data))
        _Job.tool.fset(self, value)


#: The filing behaviour every write path runs through (measured).
JOBS = (_Job,)


class _DetachedJob(_Job):
    """INJECTED fault: given a document tool other than the first, the operation is left on a
    copy of it that is not in the document tool library."""
    @_Job.tool.setter
    def tool(self, value):
        _Job.tool.fset(self, value)
        if (self._shelf is not None and self in self._shelf.ops
                and value is not self._shelf.tools[0]):
            self._tool = _Cutter(copy.deepcopy(self._tool.data))


class _MislinkJob(_Job):
    """INJECTED fault: the owner's report on an existing entry - given any document tool but its
    own (`home`), the operation lands on the first document tool."""
    home = None

    @_Job.tool.setter
    def tool(self, value):
        if self._shelf is not None and self in self._shelf.ops and value is not self.home:
            value = self._shelf.tools[0]
        _Job.tool.fset(self, value)


class _OpVector:
    """What live operationsByTool answers: an OperationVector - len() / [i] / iteration, and NO
    .count or .item() (measured on the Vacuum Chuck document)."""
    def __init__(self, ops):
        self._ops = list(ops)

    def __len__(self):
        return len(self._ops)

    def __getitem__(self, i):
        return self._ops[i]


class _OpCollection:
    """The collection shape (.count / .item(i)) - accepted too."""
    def __init__(self, ops):
        self._ops = list(ops)

    @property
    def count(self):
        return len(self._ops)

    def item(self, i):
        return self._ops[i]


#: The ramp angle DocumentToolLibrary.add files in a preset written without one (deg).
FUSION_RAMP_ANGLE = 2.0


class _ToolShelf:
    """The document tool library: count/item/add/remove/operationsByTool/update/updateTool.

    update / updateTool behave as MEASURED live (fact 5): handed a Tool that is not the library's
    own object (a createFromJson one) they raise "Unknown tool id" AND leave a stray brace-guid
    tool. Handed the library's own tool, update commits its staged preset edits (MEASURED: count,
    index and guid stay). add(tool) files the tool at the END keeping its guid (MEASURED); its
    presets are re-derived as filing through op.tool does (ASSUMED), and a preset without a ramp
    angle gets FUSION_RAMP_ANGLE (MEASURED). Every update call is recorded
    in update_calls. Knobs: dialog_open - an operation given a TRANSIENT tool lands on document
    tool 0 (the owner's report; an existing entry links correctly); link_keeps_values - an
    operation given an existing entry keeps its cutting values (measured once, on a copy of its
    own tool; off, it takes the new tool's preset literals as on a tool change); sort_on_add - a
    key function add() keeps the library sorted by, so a new entry lands in sort order, NOT at the
    end (MEASURED: DocumentToolLibrary.add files in the library's own sort order; update() does NOT
    re-sort and moves no operation - measured); INJECTED faults: add_drift (a preset key the added
    entry reads moved, in each preset holding it), add_refuses, update_noop, slide_on_update (an
    operation update() slides onto a different tool, to drive the in-place honesty check)."""
    def __init__(self, tools, shape=_OpVector):
        self.tools = [_Cutter(t) for t in tools]
        self.ops = []
        self.removed = []
        self.remove_noop = False
        self.remove_also = None
        self.unreadable = set()
        self.shape = shape
        self.update_calls = []
        self.added = []
        self.dialog_open = False
        self.link_keeps_values = False
        self.transient_links = 0
        self.add_drift = None
        self.add_refuses = False
        self.update_noop = False
        self.sort_on_add = None
        self.slide_on_update = None

    def add(self, tool_):
        self.added.append(tool_)
        if self.add_refuses:
            return False
        data = _filed(tool_.data, len(self.tools))
        data['guid'] = tool_.data.get('guid', '')
        for preset in toolrecord.presets(data):
            preset.setdefault('ramp-angle', FUSION_RAMP_ANGLE)
            if self.add_drift in preset:
                preset[self.add_drift] += 100.0
        tool_.data = data
        self.tools.append(tool_)
        if self.sort_on_add is not None:
            self.tools.sort(key=lambda t: self.sort_on_add(t.data))
        return True

    @property
    def count(self):
        return len(self.tools)

    def item(self, i):
        return self.tools[i]

    def remove(self, i):
        self.removed.append(i)
        if self.remove_noop:
            return True
        guid = self.tools[i].data['guid']
        del self.tools[i]
        if self.remove_also:
            self.tools = [t for t in self.tools if t.data['guid'] != self.remove_also]
        return guid is not None

    def operationsByTool(self, tool_):
        if tool_ not in self.tools:
            raise RuntimeError('the tool is not in the document')
        if tool_.data['guid'] in self.unreadable:
            raise RuntimeError('operationsByTool failed')
        return self.shape([op for op in self.ops if op._tool is tool_])

    def _refuse_foreign(self, tool_):
        self.tools.append(_Cutter(dict(copy.deepcopy(tool_.data),
                                       guid='{c94afbd9-5555-4000-8000-%012d}' % len(self.tools))))
        raise RuntimeError('3 : Unknown tool id')

    def update(self, tool_, update_feed_and_speed):
        self.update_calls.append(('update', update_feed_and_speed))
        if tool_ not in self.tools:
            self._refuse_foreign(tool_)
        if not self.update_noop:
            tool_.commit_presets(len(self.update_calls))
        if self.slide_on_update is not None:      # INJECTED: update slides an op onto another tool
            cur = self.slide_on_update._tool
            self.slide_on_update._tool = next((t for t in self.tools if t is not cur), cur)
        return True

    def updateTool(self, tool_):
        self.update_calls.append(('updateTool',))
        if tool_ not in self.tools:
            self._refuse_foreign(tool_)
        return True


def _cutting_knobs(spindle='12000', feed='1500', coolant="'flood'", **flags):
    return [_Knob('tool_spindleSpeed', spindle, **flags.get('tool_spindleSpeed', {})),
            _Knob('tool_feedCutting', feed, **flags.get('tool_feedCutting', {})),
            _Knob('tool_feedPlunge', 'tool_feedCutting*.3', **flags.get('tool_feedPlunge', {})),
            _Knob('tool_stepdown', '0.2', **flags.get('tool_stepdown', {})),
            _Knob('tool_coolant', coolant, **flags.get('tool_coolant', {})),
            _Knob('tool_diameter', '0.6')]


#: The literals of the new tool's preset Fusion writes on a tool change; the plunge formula keeps
#: its text and re-evaluates against the new cutting feed.
_RESETS = {'tool_spindleSpeed': '8000', 'tool_feedCutting': '900', 'tool_stepdown': '0.1',
           'tool_coolant': "'mist'"}


def _world(tools, users, job=_Job):
    """A shelf of tools and one operation (of class job) per (name, tool index) in users."""
    shelf = _ToolShelf(tools)
    for n, (name, index) in enumerate(users):
        shelf.ops.append(job(name, 100 + n, _cutting_knobs(), shelf, tool_=shelf.tools[index],
                             resets=_RESETS))
    return types.SimpleNamespace(documentToolLibrary=shelf), shelf


@pytest.fixture
def from_json(monkeypatch):
    """Tool.createFromJson on the fake; the list it returns records every call."""
    made = []

    def create(text):
        made.append(text)
        return _Cutter(json.loads(text))
    monkeypatch.setattr(library.adsk.cam, 'Tool', types.SimpleNamespace(createFromJson=create))
    return made


def _auto_first(*names):
    """Presets in the order Fusion would auto-select them (the fake picks the first)."""
    return {'start-values': {'presets': [dict(PRESET, name=n, guid=f'p-{n}') for n in names]}}


class TestUsageAndRemoval:
    def test_usage_leaves_out_a_tool_it_cannot_read_and_logs_it(self):
        cam, shelf = _world([tool('a'), tool('b'), tool('c')], [('Face', 0)])
        shelf.unreadable.add('c')
        _LOG.clear()
        usage = library.document_tool_usage(cam)
        assert usage == {0: ['Face'], 1: []}
        assert 'document tool 2' in _LOG[0]
        rows = document_tools.plan_clean(library.read_document_tools(cam), usage)
        assert [(r['guid'], r['status']) for r in rows] == [('b', 'unused'), ('c', 'unknown')]

    def test_removal_goes_highest_first_and_is_verified_by_guid(self):
        cam, shelf = _world([tool('a'), tool('b'), tool('c'), tool('d')], [('Face', 0)])
        removed, failed = library.remove_document_tools(cam, [1, 3])
        assert shelf.removed == [3, 1] and failed == []
        assert sorted(r['guid'] for r in removed) == ['b', 'd']
        assert [t.data['guid'] for t in shelf.tools] == ['a', 'c']

    def test_a_used_tool_is_refused_and_nothing_else_happens(self):
        cam, shelf = _world([tool('a'), tool('b')], [('Face', 0)])
        removed, failed = library.remove_document_tools(cam, [0])
        assert removed == [] and shelf.removed == []
        assert failed[0]['why'] == 'Used by 1 operation: Face. Not removed.'

    def test_a_remove_that_reports_success_but_changes_nothing_is_a_failure(self):
        cam, shelf = _world([tool('a'), tool('b')], [])
        shelf.remove_noop = True
        removed, failed = library.remove_document_tools(cam, [1])
        assert removed == []
        assert failed[0]['guid'] == 'b' and 'still in the document' in failed[0]['why']

    def test_a_tool_that_vanishes_without_being_asked_for_is_reported_lost(self):
        cam, shelf = _world([tool('a'), tool('b'), tool('c')], [('Face', 0)])
        shelf.remove_also = 'a'
        removed, failed = library.remove_document_tools(cam, [2])
        assert [r['guid'] for r in removed] == ['c']
        assert failed[0]['guid'] == 'a' and failed[0]['lost'] is True

    def test_an_index_outside_the_library_is_refused(self):
        cam, _shelf = _world([tool('a')], [])
        removed, failed = library.remove_document_tools(cam, [4])
        assert removed == [] and failed[0]['why'] == (
            'The tool is no longer in the document tool library. Select Preview again.')


class TestRelinkPreserving:
    def test_values_fusion_resets_on_a_tool_change_are_written_back(self):
        cam, shelf = _world([tool('a'), tool('b')], [('Face', 0)])
        op = shelf.ops[0]
        before = library.capture_cutting(op)
        assert before == {'tool_spindleSpeed': '12000', 'tool_feedCutting': '1500',
                          'tool_feedPlunge': 'tool_feedCutting*.3', 'tool_stepdown': '0.2',
                          'tool_coolant': "'flood'"}
        ok, why, restored = library.relink_preserving(op, 1, 'Slotting', cam=cam)
        assert ok and why == ''
        assert op._tool is shelf.tools[1] and op.toolPreset.name == 'Slotting'
        assert library.capture_cutting(op) == before          # literals written back exactly
        assert library.operation_cutting_values(op)[0] == {
            'tool_spindleSpeed': 12000.0, 'tool_feedCutting': 1500.0, 'tool_feedPlunge': 450.0,
            'tool_stepdown': 0.2, 'tool_coolant': 'flood'}
        assert {r['param']: (r['reset_to'], r['after']) for r in restored} == {
            'tool_spindleSpeed': (8000.0, 12000.0), 'tool_feedCutting': (900.0, 1500.0),
            'tool_feedPlunge': (270.0, 450.0), 'tool_stepdown': (0.1, 0.2),
            'tool_coolant': ('mist', 'flood')}

    def test_a_parameter_that_will_not_take_its_value_back_fails_by_name(self):
        shelf = _ToolShelf([tool('a'), tool('b')])
        op = _Job('Face', 7, _cutting_knobs(**{'tool_feedCutting': {'stuck': True}}), shelf,
                  tool_=shelf.tools[0], resets=_RESETS)
        shelf.ops.append(op)
        ok, why, _restored = library.relink_preserving(
            op, 1, 'Slotting', cam=types.SimpleNamespace(documentToolLibrary=shelf))
        assert not ok
        assert 'Cutting feedrate was 1500, now 900' in why
        assert 'Spindle speed' not in why

    def test_a_write_that_raises_is_named_with_the_error(self):
        shelf = _ToolShelf([tool('a'), tool('b')])
        op = _Job('Face', 7, _cutting_knobs(**{'tool_coolant': {'raises': True}}), shelf,
                  tool_=shelf.tools[0], resets=_RESETS)
        shelf.ops.append(op)
        ok, why, _ = library.relink_preserving(op, 1, '', cam=types.SimpleNamespace(
            documentToolLibrary=shelf))
        assert not ok and 'Coolant was flood, now mist' in why and 'read-only' in why

    def test_a_tool_without_the_preset_keeps_the_values_and_says_which_preset_shows(self):
        cam, shelf = _world([tool('a'), tool('b', **{'start-values': {'presets': []}})],
                            [('Face', 0)])
        ok, why, _ = library.relink_preserving(shelf.ops[0], 1, 'Slotting', cam=cam)
        assert ok and 'Cutting values kept. The operation shows preset None, not Slotting.' in why

    def test_fusion_adding_a_copy_instead_of_linking_is_a_failure(self):
        shelf = _ToolShelf([tool('a'), tool('b')])
        op = _CopyingJob('Face', 7, _cutting_knobs(), shelf, tool_=shelf.tools[0])
        shelf.ops.append(op)
        ok, why, _ = library.relink_preserving(op, 1, 'Slotting', cam=types.SimpleNamespace(
            documentToolLibrary=shelf))
        assert not ok and 'added a document tool instead of using the existing one' in why

    def test_the_fake_clones_like_fusion_when_another_preset_is_assigned(self):
        # The premise every no-clone test below stands on (measured live on 'Bore1 (2)').
        cam, shelf = _world([tool('a', **_auto_first('Aluminum Full Cut', 'Slotting'))],
                            [('Face', 0)])
        op = shelf.ops[0]
        op.toolPreset = types.SimpleNamespace(name='Slotting')       # the one shown: no-op
        assert len(shelf.tools) == 1
        op.toolPreset = types.SimpleNamespace(name='Aluminum Full Cut')
        assert len(shelf.tools) == 2 and document_tools.is_brace_guid(op._tool.data['guid'])
        with pytest.raises(RuntimeError, match='transient'):
            op.tool.presets

    def test_no_preset_is_assigned_so_fusion_never_clones(self):
        cam, shelf = _world([tool('a'), tool('b', **_auto_first('Aluminum Full Cut', 'Slotting'))],
                            [('Face', 0)])
        op = shelf.ops[0]
        ok, why, _ = library.relink_preserving(op, 1, 'Slotting', cam=cam)
        assert ok
        assert why == ('Cutting values kept. The operation shows preset Aluminum Full Cut, not '
                       'Slotting. Select Slotting in the operation to use it.')
        assert len(shelf.tools) == 2 and op._tool is shelf.tools[1]      # no clone
        assert op.toolPreset.name == 'Aluminum Full Cut'
        assert library.operation_cutting_values(op)[0] == {
            'tool_spindleSpeed': 12000.0, 'tool_feedCutting': 1500.0, 'tool_feedPlunge': 450.0,
            'tool_stepdown': 0.2, 'tool_coolant': 'flood'}

    def test_the_json_path_adds_one_tool_under_its_guid_and_links_it(self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        op = shelf.ops[0]
        ok, why, _ = library.relink_preserving(op, tool('a', number=8), 'Slotting', cam=cam)
        assert ok and why == ''
        assert len(shelf.tools) == 2 and op._tool is shelf.tools[1]
        assert [t.data['guid'] for t in shelf.tools] == ['a', 'a'] and shelf.transient_links == 0
        assert library.operation_cutting_values(op)[0]['tool_feedCutting'] == 1500.0

    def test_a_json_relink_that_files_a_clone_too_is_a_failure(self, from_json):
        shelf = _ToolShelf([tool('a')])

        class _CloningJob(_Job):
            @_Job.tool.setter
            def tool(self, value):
                _Job.tool.fset(self, value)
                if len(self._shelf.tools) > 1:          # the relink, not the construction
                    self._shelf.tools.append(_Cutter(dict(
                        value.data, guid='{c94afbd9-0000-4000-8000-000000000009}')))
        op = _CloningJob('Face', 7, _cutting_knobs(), shelf, tool_=shelf.tools[0])
        shelf.ops.append(op)
        ok, why, _ = library.relink_preserving(op, tool('a', number=8), '', cam=types.SimpleNamespace(
            documentToolLibrary=shelf))
        assert not ok and why.startswith('Fusion added a document tool instead of using the '
                                         'existing one.')
        assert 'was put back on T5 6mm 3FL.' in why and op._tool is shelf.tools[0]

    def test_relink_operation_keeps_values_and_never_clones(self, from_json, monkeypatch):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        monkeypatch.setattr(library, 'get_cam', lambda: cam)
        op = shelf.ops[0]
        ok, why = library.relink_operation(op, tool('a', number=8, **_auto_first('Alu', 'Slotting')),
                                           'Slotting')
        assert ok and 'shows preset Alu, not Slotting' in why
        assert len(shelf.tools) == 2
        assert library.operation_cutting_values(op)[0]['tool_spindleSpeed'] == 12000.0

    def test_a_bad_index_is_refused_before_anything_changes(self):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        ok, why, restored = library.relink_preserving(shelf.ops[0], 3, 'Slotting', cam=cam)
        assert not ok and 'no longer in the document' in why and restored == []
        assert shelf.ops[0]._tool is shelf.tools[0]


class TestApplyDedupe:
    def test_identical_copy_is_relinked_with_values_kept_then_removed(self):
        cam, shelf = _world([tool('a', number=5), tool('b', number=7)],
                            [('Face', 0), ('Pocket', 1), ('Contour', 1)])
        rows = document_tools.plan_dedupe(document_tools.find_duplicates(
            library.read_document_tools(cam)), library.document_tool_usage(cam), [5, 7])
        report = library.apply_dedupe(cam, rows, {})
        assert report['ok'], report
        (merge,) = report['merges']
        assert merge['keep_guid'] == 'b' and [r['guid'] for r in merge['removed']] == ['a']
        assert [(o['operation'], o['ok']) for o in merge['operations']] == [('Face', True)]
        assert [t.data['guid'] for t in shelf.tools] == ['b']
        face = shelf.ops[0]
        assert face._tool is shelf.tools[0]
        assert library.operation_cutting_values(face)[0]['tool_feedCutting'] == 1500.0

    def test_a_fusion_clone_is_collapsed_back_into_the_original(self):
        cam, shelf = _world([tool('a', **_auto_first('Aluminum Full Cut', 'Slotting'))],
                            [('Bore1 (2)', 0)])
        op = shelf.ops[0]
        op._preset = types.SimpleNamespace(name='Aluminum Full Cut')
        op.toolPreset = types.SimpleNamespace(name='Slotting')        # Fusion clones here
        assert len(shelf.tools) == 2 and op._tool is shelf.tools[1]
        rows = document_tools.plan_dedupe(document_tools.find_duplicates(
            library.read_document_tools(cam)), library.document_tool_usage(cam), [])
        report = library.apply_dedupe(cam, rows, {})
        assert report['ok'], report
        assert [t.data['guid'] for t in shelf.tools] == ['a'] and op._tool is shelf.tools[0]
        assert library.operation_cutting_values(op)[0]['tool_feedCutting'] == 1500.0
        assert 'shows preset Aluminum Full Cut, not Slotting' in \
            report['merges'][0]['operations'][0]['why']

    def test_a_failed_relink_keeps_the_copy_and_reports_it(self):
        shelf = _ToolShelf([tool('a'), tool('b')])
        stuck = _Job('Face', 1, _cutting_knobs(**{'tool_spindleSpeed': {'stuck': True}}), shelf,
                     tool_=shelf.tools[0], resets=_RESETS)
        shelf.ops += [stuck, _Job('Pocket', 2, _cutting_knobs(), shelf, tool_=shelf.tools[1])]
        cam = types.SimpleNamespace(documentToolLibrary=shelf)
        rows = document_tools.plan_dedupe(document_tools.find_duplicates(
            library.read_document_tools(cam)), library.document_tool_usage(cam), [])
        report = library.apply_dedupe(cam, rows, {rows[0]['key']: {'keep_guid': 'b'}})
        assert not report['ok']
        (merge,) = report['merges']
        assert merge['removed'] == [] and [t.data['guid'] for t in shelf.tools] == ['a', 'b']
        assert 'Spindle speed was 12000, now 8000' in merge['operations'][0]['why']
        assert 'not every operation' in merge['failed'][0]['why']

    def test_a_pair_that_drifted_since_the_plan_is_refused(self):
        cam, shelf = _world([tool('a'), tool('b')], [('Face', 0)])
        rows = document_tools.plan_dedupe(document_tools.find_duplicates(
            library.read_document_tools(cam)), library.document_tool_usage(cam), [])
        shelf.tools[1].data = tool('b', geometry=geo(LB=33.0))
        report = library.apply_dedupe(cam, rows, {})
        assert not report['ok'] and 'no longer identical' in report['merges'][0]['failed'][0]['why']
        assert len(shelf.tools) == 2


class TestResultShapes:
    """operationsByTool answers a SWIG vector live (no .count / .item); collections stay accepted."""
    @pytest.mark.parametrize('shape', [_OpVector, _OpCollection])
    def test_usage_reads_both_shapes(self, shape):
        cam, shelf = _world([tool('a'), tool('b')], [('Face', 0), ('Pocket', 0)])
        shelf.shape = shape
        assert library.document_tool_usage(cam) == {0: ['Face', 'Pocket'], 1: []}

    @pytest.mark.parametrize('shape', [_OpVector, _OpCollection])
    def test_removal_refuses_a_used_tool_in_both_shapes(self, shape):
        cam, shelf = _world([tool('a'), tool('b')], [('Face', 0)])
        shelf.shape = shape
        removed, failed = library.remove_document_tools(cam, [0, 1])
        assert [r['guid'] for r in removed] == ['b']
        assert failed[0]['why'] == 'Used by 1 operation: Face. Not removed.'

    def test_as_list(self):
        ops = ['x', 'y']
        assert library.as_list(_OpVector(ops)) == ops
        assert library.as_list(_OpCollection(ops)) == ops
        assert library.as_list(iter(ops)) == ops
        assert library.as_list(None) == []


class _StrayJob(_Job):
    """INJECTED fault: Fusion files an unused brace-guid copy beside the tool it links (the shape
    of the stray a refused update leaves - fact 5)."""
    @_Job.tool.setter
    def tool(self, value):
        _Job.tool.fset(self, value)
        if self._shelf is not None and self in self._shelf.ops:
            self._shelf.tools.append(_Cutter(dict(
                copy.deepcopy(value.data), description='stray',
                guid='{c94afbd9-7777-4000-8000-%012d}' % len(self._shelf.tools))))


class TestWriteDocumentTool:
    def test_a_tool_written_identical_to_the_one_in_use_changes_nothing_and_is_ok(self,
                                                                                 from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)])
        ok, why, detail = library.relink_group(cam, shelf.ops, tool('a'), 'a')
        assert ok, why
        assert from_json == [] and len(shelf.tools) == 1 and shelf.removed == []
        assert [r['ok'] for r in detail['operations']] == [True, True]
        assert detail['notes'] == ['The document tool already reads as written. Nothing was '
                                   'changed.']

    def test_an_identical_write_is_not_skipped_when_an_operation_is_on_another_entry(
            self, from_json):
        cam, shelf = _world([tool('a'), tool('b')], [('Face', 0), ('Pocket', 1)])
        ok, why, detail = library.relink_group(cam, shelf.ops, tool('a'), 'a')
        assert ok, why
        assert len(from_json) == 1 and shelf.removed == [0] and detail['new_index'] == 1
        assert [t.data['guid'] for t in shelf.tools] == ['b', 'a']
        assert all(op._tool is shelf.tools[1] for op in shelf.ops)

    def test_operations_sharing_a_tool_move_when_the_re_read_differs_only_where_fusion_derives(
            self, from_json):
        named = {'tool_description': "'6mm 3FL'"}
        cam, shelf = _world([tool('a', expressions=named)],
                            [('Face', 0), ('Pocket', 0), ('Drill', 0)])
        stale = dict(PRESET, n=8000.0, v_c=999.0, f_z=0.5, f_n=0.5, v_f_transition=5100.0)
        written = tool('a', expressions=named, **{'start-values': {'presets': [stale]}})
        ok, why, detail = library.relink_group(cam, shelf.ops, written, 'a')
        assert ok, why
        (filed,) = shelf.tools                          # one entry before, one after
        assert shelf.removed == [0] and detail['removed_old'] and detail['new_index'] == 0
        assert all(op._tool is filed for op in shelf.ops)
        (preset,) = toolrecord.presets(filed.data)      # the re-read is not what was written
        assert (preset['n'], preset['v_f']) == (8000.0, 1200.0)
        assert preset['v_c'] != 999.0 and preset['f_z'] != 0.5 and preset['f_n'] != 0.5
        assert preset['v_f_transition'] != 5100.0
        assert json.loads(shelf.ops[0].tool.toJson())['expressions'] == {}
        assert filed.data['guid'] == 'a'                # DocumentToolLibrary.add keeps it

    @pytest.mark.parametrize('key', ['n', 'v_f'])
    def test_an_added_tool_whose_spindle_speed_or_feed_moved_is_removed_and_nothing_moves(
            self, from_json, key):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0), ('Drill', 0)])
        shelf.add_drift = key
        ok, why, detail = library.relink_group(cam, shelf.ops, tool('a', number=12), 'a')
        assert not ok and why == 'The new document tool does not read back as written.'
        assert [(r['ok'], r['why']) for r in detail['operations']] == [(False, why)] * 3
        assert len(shelf.added) == 1 and shelf.removed == [1]
        assert [t.data['post-process']['number'] for t in shelf.tools] == [5]
        assert all(op._tool is shelf.tools[0] for op in shelf.ops)

    @pytest.mark.parametrize('key, same', [('v_c', True), ('f_z', True), ('f_n', True),
                                           ('v_f_transition', True), ('n', False),
                                           ('v_f', False), ('v_f_leadIn', False)])
    def test_same_tool_sets_aside_only_what_fusion_re_derives(self, key, same):
        a = tool('a', expressions={'tool_description': "'x'", 'tool_bodyLength': '20 mm'},
                 **{'start-values': {'presets': [dict(PRESET, name='Second'), PRESET]}})
        b = copy.deepcopy(a)
        b['start-values']['presets'][1][key] = 7.0
        del b['expressions']['tool_description']
        b['expressions']['tool_feedCutting'] = '3740 mmpm'    # the active preset's, on op.tool
        assert library.same_tool(a, b) is same
        del b['expressions']['tool_bodyLength']
        assert library.same_tool(a, b) is False

    def test_the_fake_update_refuses_a_created_tool_and_leaves_a_stray_as_measured(self, from_json):
        cam, shelf = _world([tool('a')], [])
        with pytest.raises(RuntimeError, match='Unknown tool id'):
            shelf.update(library.adsk.cam.Tool.createFromJson(json.dumps(tool('a'))), False)
        assert len(shelf.tools) == 2 and document_tools.is_brace_guid(shelf.tools[1].data['guid'])

    @pytest.mark.parametrize('job', JOBS)
    def test_every_operation_moves_onto_one_new_tool_and_update_is_never_called(self, from_json,
                                                                                 job):
        cam, shelf = _world([tool('a', number=5)], [('Face', 0), ('Pocket', 0), ('Drill', 0)], job)
        ok, why, detail = library.renumber_document_tool(cam, 0, 12)
        assert ok, why
        assert detail['path'] == 'relink' and detail['removed_old'] is True
        assert shelf.update_calls == [] and len(from_json) == 1    # one createFromJson, not one per op
        assert len(shelf.added) == 1 and shelf.transient_links == 0
        assert len(shelf.tools) == 1 and all(op._tool is shelf.tools[0] for op in shelf.ops)
        assert shelf.tools[0].data['post-process']['number'] == 12
        assert [library.operation_cutting_values(op)[0]['tool_spindleSpeed']
                for op in shelf.ops] == [12000.0] * 3
        assert detail['notes'] == ['The replaced document tool was removed.']
        ok, why, _detail = library.renumber_document_tool(cam, 0, 14)     # nothing left to clash
        assert ok, why
        assert len(shelf.tools) == 1 and shelf.tools[0].data['post-process']['number'] == 14

    @pytest.mark.parametrize('job', JOBS)
    def test_a_replaced_tool_that_will_not_go_fails_the_write_and_says_so(self, from_json, job):
        cam, shelf = _world([tool('a', number=5)], [('Face', 0), ('Pocket', 0)], job)
        shelf.remove_noop = True
        ok, why, detail = library.renumber_document_tool(cam, 0, 12)
        assert not ok and why == (library._KEPT + ' It is still in the document after the removal.')
        assert all(r['ok'] for r in detail['operations']) and detail['removed_old'] is False
        assert len(shelf.tools) == 2 and all(op._tool is shelf.tools[1] for op in shelf.ops)

    def test_a_replaced_tool_whose_usage_cannot_be_read_is_kept_and_the_write_fails(self,
                                                                                   from_json):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        before = json.loads(shelf.ops[0].tool.toJson())
        shelf.unreadable.add('a')
        ok, why, detail = library.replace_tool(cam, shelf.ops, tool('lib', description='Library'),
                                               before)
        assert not ok and why.startswith(library._KEPT + ' Which operations use it could not be '
                                         'read (RuntimeError: operationsByTool failed).')
        assert detail['operations'][0]['ok'] and len(shelf.tools) == 2

    def test_a_duplicated_id_resolves_to_the_entry_the_operation_uses(self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)])
        face, pocket = shelf.ops
        ok, why, detail = library.replace_tool(cam, [face], tool('a', description='Library'),
                                               json.loads(face.tool.toJson()))
        assert ok, why
        assert [t.data['guid'] for t in shelf.tools] == ['a', 'a']        # Pocket keeps entry 0
        assert library.operation_tool_index(cam, face) == (1, '')
        assert library.operation_tool_index(cam, pocket) == (0, '')
        assert library._index_of(shelf, 'a') == (None, library._SHARED_ID)
        ok, why, _detail = library.write_operation_tool(cam, face, tool('a', description='Saved'))
        assert ok, why
        assert face._tool.data['description'] == 'Saved' and pocket._tool is shelf.tools[0]
        assert [t.data['description'] for t in shelf.tools] == ['6mm 3FL', 'Saved']

    def test_an_operation_left_on_a_tool_outside_the_library_fails_and_the_old_tool_stays(
            self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)], _DetachedJob)
        ok, why, detail = library.replace_tool(cam, shelf.ops, tool('a', description='Library'),
                                               json.loads(shelf.ops[0].tool.toJson()))
        assert not ok and why.startswith(
            'Face: The operation does not use the new document tool after the change. The '
            'operation was moved to a tool that is not in the document tool library during the '
            'write and was put back on T5 6mm 3FL.')
        assert [r['ok'] for r in detail['operations']] == [False, False]
        assert len(shelf.tools) == 1 and all(op._tool is shelf.tools[0] for op in shelf.ops)
        assert detail['new_index'] is None and shelf.removed == [1]
        assert 'The replaced document tool was kept, as the write did not complete.' in \
            detail['notes']

    def test_a_failed_write_still_removes_the_unused_stray_it_left_and_says_so(self, from_json):
        shelf = _ToolShelf([tool('a', number=5)])
        shelf.ops.append(_StrayJob('Face', 1, _cutting_knobs(), shelf, tool_=shelf.tools[0],
                                   resets=_RESETS))
        ok, why, detail = library.renumber_document_tool(
            types.SimpleNamespace(documentToolLibrary=shelf), 0, 12)
        assert not ok and 'Fusion added a document tool instead of using the existing one.' in why
        assert 'was put back on T5 6mm 3FL.' in why and shelf.ops[0]._tool is shelf.tools[0]
        assert detail['strays_removed'] == ['stray', 'stray']        # the move and the put-back
        assert [t.data['description'] for t in shelf.tools] == ['6mm 3FL']
        assert 'Removed 2 unused document tools Fusion added during the update: stray, stray.' \
            in detail['notes']
        assert 'The replaced document tool was kept, as the write did not complete.' in detail['notes']

    def test_the_new_tool_keeps_the_written_guid_and_stays(self, from_json):
        shelf = _ToolShelf([tool('a', number=5)])
        shelf.ops.append(_Job('Face', 1, _cutting_knobs(), shelf, tool_=shelf.tools[0],
                              resets=_RESETS))
        ok, why, detail = library.renumber_document_tool(
            types.SimpleNamespace(documentToolLibrary=shelf), 0, 12)
        assert ok, why
        assert len(shelf.tools) == 1 and shelf.ops[0]._tool is shelf.tools[0]
        assert shelf.tools[0].data['guid'] == 'a' and shelf.transient_links == 0
        assert detail['strays_removed'] == [] and detail['notes'] == [
            'The replaced document tool was removed.']

    def test_feeds_that_cannot_be_restored_fail_by_name_and_the_rest_are_left(self, from_json):
        shelf = _ToolShelf([tool('a')])
        stuck = _Job('Face', 1, _cutting_knobs(**{'tool_feedCutting': {'stuck': True}}), shelf,
                     tool_=shelf.tools[0], resets=_RESETS)
        other = _Job('Pocket', 2, _cutting_knobs(), shelf, tool_=shelf.tools[0], resets=_RESETS)
        shelf.ops += [stuck, other]
        ok, why, detail = library.renumber_document_tool(
            types.SimpleNamespace(documentToolLibrary=shelf), 0, 12)
        assert not ok and 'Cutting feedrate was 1500, now 900' in why
        assert [r['ok'] for r in detail['operations']] == [False, False]
        assert 'Not changed' in detail['operations'][1]['why']
        assert other._tool is shelf.tools[0] and detail['removed_old'] is False

    def test_an_unused_tool_is_refused_and_unchanged(self, from_json):
        cam, shelf = _world([tool('a', number=5)], [])
        ok, why, _detail = library.renumber_document_tool(cam, 0, 12)
        assert not ok and 'No operation uses this document tool' in why
        assert shelf.tools[0].data['post-process']['number'] == 5 and from_json == []

    @pytest.mark.parametrize('job', JOBS)
    def test_a_saved_preset_is_written_into_the_operations_document_tool(self, from_json, job):
        cam, shelf = _world([tool('x'), tool('a')], [('Face', 1)], job)
        op = shelf.ops[0]
        values, expressions = library.operation_cutting_values(op)
        plan_ = presets.plan_preset_save(json.loads(op.tool.toJson()), op.toolPreset.name,
                                         values, expressions)
        new_json = presets.apply_preset_save(json.loads(op.tool.toJson()), plan_)
        ok, why, detail = library.write_operation_tool(cam, op, new_json)
        assert ok, why
        assert detail['path'] == 'relink' and shelf.update_calls == [] and len(shelf.tools) == 2
        (written,) = toolrecord.presets(op._tool.data)
        assert written['n'] == 12000.0 and written['v_f'] == 1500.0 and written['guid'] == 'p-1'
        assert shelf.tools[0].data == tool('x')

    def test_saving_a_new_preset_adds_it_in_place_and_keeps_the_operations_preset(self, from_json):
        cam, shelf = _shop([stored_tool('a')], [('Face', 0)])   # flat knobs: no stepdown to block
        op = shelf.ops[0]
        values, expressions = library.operation_cutting_values(op)
        doc_json = json.loads(op.tool.toJson())
        plan_ = presets.plan_preset_save(doc_json, 'Slotting', values, expressions,
                                         new_name='Bore finish')
        ok, why, detail = library.write_operation_tool(
            cam, op, presets.apply_preset_save(doc_json, plan_), preset_name=plan_['name'])
        # A new preset is added in place (no tool rebuilt); the select of it is reverted here
        # because the fake clones, so the operation keeps showing its own preset.
        assert ok and detail['path'] == 'preset' and from_json == []
        assert shelf.update_calls == [('update', False)]
        assert why == ('Cutting values kept. The operation shows preset Slotting, not Bore '
                       'finish. Select Bore finish in the operation to use it.')
        assert len(shelf.tools) == 1 and op.toolPreset.name == 'Slotting'
        assert [p['name'] for p in toolrecord.presets(shelf.tools[0].data)] == ['Slotting',
                                                                                'Bore finish']

    def test_an_operation_without_a_tool_is_refused(self):
        cam, shelf = _world([tool('a')], [])
        bare = _Job('Probe', 9, _cutting_knobs(), shelf)
        ok, why, _ = library.write_operation_tool(cam, bare, tool('a'))
        assert not ok and why == 'Operation Probe has no tool.'


#: A preset as the document stores one (every key a live entry carries; stepdown off).
_STORED = dict(PRESET, description='', material={'category': 'all', 'query': '',
                                                 'use-hardness': False},
               **{'use-stepdown': False, 'use-stepover': False, 'tool-coolant': 'mist'})


def stored_tool(guid='a', base=None, **preset_changes):
    """A tool with one stored preset (_STORED, or base's first) carrying preset_changes."""
    out = copy.deepcopy(base) if base is not None else tool(guid)
    first = toolrecord.presets(out)[0] if base is not None else _STORED
    out['guid'] = guid
    out['start-values'] = {'presets': [dict(first, **preset_changes)]}
    return out


def _flat_knobs(feed='1500', **extra):
    """An operation without stepdown / stepover (a bore, a drill)."""
    return [_Knob('tool_spindleSpeed', '12000'), _Knob('tool_feedCutting', feed),
            _Knob('tool_feedPlunge', 'tool_feedCutting*.3'), _Knob('tool_coolant', "'flood'"),
            _Knob('tool_diameter', '0.6')] + [_Knob(k, v) for k, v in extra.items()]


_FLAT_RESETS = {k: v for k, v in _RESETS.items() if k != 'tool_stepdown'}


def _shop(tools, users, knobs=_flat_knobs, job=_Job):
    shelf = _ToolShelf(tools)
    for n, (name, index) in enumerate(users):
        shelf.ops.append(job(name, 100 + n, knobs(), shelf, tool_=shelf.tools[index],
                             resets=_FLAT_RESETS if knobs is _flat_knobs else _RESETS))
    return types.SimpleNamespace(documentToolLibrary=shelf), shelf


def _save_preset(cam, op, new_name=None, include=None):
    """Save Preset as entry._apply_preset runs it: plan, apply, write_operation_tool."""
    values, expressions = library.operation_cutting_values(op)
    doc_json = json.loads(op.tool.toJson())
    plan_ = presets.plan_preset_save(doc_json, op.toolPreset.name, values, expressions,
                                     new_name=new_name, include=include)
    return plan_, library.write_operation_tool(cam, op, presets.apply_preset_save(doc_json, plan_),
                                               preset_name=plan_['name'])


class TestSavePresetInPlace:
    def test_an_existing_preset_is_updated_in_place_and_no_operation_moves(self, from_json):
        cam, shelf = _shop([stored_tool('x'), stored_tool('a')], [('Bore', 1), ('Pocket', 1)])
        bore, pocket = shelf.ops
        pocket.parameters.itemByName('tool_feedCutting').reset('700')
        _plan, (ok, why, detail) = _save_preset(cam, bore)
        assert (ok, why, detail['path']) == (True, '', 'preset')
        assert shelf.update_calls == [('update', False)] and from_json == []
        assert len(shelf.tools) == 2 and shelf.removed == [] and shelf.added == []
        assert bore._tool is shelf.tools[1] and pocket._tool is shelf.tools[1]
        (saved,) = toolrecord.presets(shelf.tools[1].data)
        assert (saved['guid'], saved['n'], saved['v_f'], saved['v_f_plunge'],
                saved['tool-coolant']) == ('p-1', 12000.0, 1500.0, 450.0, 'flood')
        assert shelf.tools[1].data['guid'] == 'a' and shelf.tools[0].data == stored_tool('x')
        assert library.operation_cutting_values(pocket)[0]['tool_feedCutting'] == 700.0
        assert [r['restored'] for r in detail['operations']] == [[], []]

    def test_a_new_preset_without_stepdown_is_added_in_place(self, from_json):
        cam, shelf = _shop([stored_tool('a')], [('Bore', 0)])
        plan_, (ok, why, detail) = _save_preset(cam, shelf.ops[0], new_name='Bore finish')
        assert ok and detail['path'] == 'preset' and from_json == []
        assert shelf.update_calls == [('update', False)] and len(shelf.tools) == 1
        assert why.startswith('Cutting values kept. The operation shows preset Slotting')
        assert detail['notes'] == ['Ramp angle 2 deg on preset Bore finish was set by Fusion.']
        old, new = toolrecord.presets(shelf.tools[0].data)
        assert old == _STORED and (new['name'], new['n'], new['v_f']) == ('Bore finish', 12000.0,
                                                                          1500.0)
        assert (new['use-stepdown'], 'stepdown' in new, new['ramp-angle']) == (False, False, 2.0)
        assert new['guid'] and new['guid'] != plan_['preset']['guid']     # Fusion assigns it
        assert shelf.ops[0]._tool is shelf.tools[0]

    def test_an_inch_tool_gets_inch_feeds(self, from_json):
        cam, shelf = _shop([stored_tool('a', base=inch_twin('a'), **{
            'use-stepdown': False, 'use-stepover': False, 'description': '',
            'material': _STORED['material']})], [('Bore', 0)])
        _plan, (ok, why, detail) = _save_preset(cam, shelf.ops[0])
        assert ok and detail['path'] == 'preset', (why, detail['notes'])
        (saved,) = toolrecord.presets(shelf.tools[0].data)
        assert saved['v_f'] == pytest.approx(1500.0 / 25.4)

    def test_a_stepdown_is_written_in_place_on_a_preset_that_uses_it(self, from_json):
        cam, shelf = _shop([stored_tool('a', stepdown=1.0, **{'use-stepdown': True})],
                           [('Pocket', 0)], knobs=_cutting_knobs)
        _plan, (ok, why, detail) = _save_preset(cam, shelf.ops[0])
        assert ok and detail['path'] == 'preset', (why, detail['notes'])
        assert toolrecord.presets(shelf.tools[0].data)[0]['stepdown'] == pytest.approx(2.0)

    def test_a_stepdown_update_on_a_preset_that_does_not_use_it_replaces_the_tool(self, from_json):
        cam, shelf = _shop([stored_tool('a')], [('Pocket', 0)], knobs=_cutting_knobs)
        _plan, (ok, why, detail) = _save_preset(cam, shelf.ops[0])
        assert ok, why
        assert detail['path'] == 'relink' and shelf.update_calls == [] and len(from_json) == 1
        assert detail['notes'][0] == (
            'The document tool was replaced, as the preset could not be written in place '
            '(Maximum stepdown cannot be set while the preset does not use it).')
        assert len(shelf.tools) == 1 and shelf.ops[0]._tool is shelf.tools[0]
        assert toolrecord.presets(shelf.tools[0].data)[-1]['stepdown'] == pytest.approx(2.0)

    def test_a_new_preset_with_a_stepdown_fusion_copies_tolerates_and_reports_it(self, from_json):
        # The fresh preset has no stepdown parameter (use-stepdown off), so Fusion fills its own
        # (the first preset's, with use-stepdown on); the write keeps it in place and reports it.
        cam, shelf = _shop([stored_tool('a', stepdown=1.5, **{'use-stepdown': True})],
                           [('Pocket', 0)], knobs=_cutting_knobs)
        _plan, (ok, why, detail) = _save_preset(cam, shelf.ops[0], new_name='Bore finish')
        assert ok and detail['path'] == 'preset' and from_json == []
        assert shelf.update_calls == [('update', False)] and len(shelf.tools) == 1
        new = toolrecord.presets(shelf.tools[0].data)[-1]
        assert (new['name'], new['stepdown'], new['use-stepdown']) == ('Bore finish', 1.5, True)
        assert 'Maximum stepdown 1.5 mm on preset Bore finish was set by Fusion.' in detail['notes']

    def test_the_in_place_write_keeps_the_operation_on_its_tool_and_lists_it(self, from_json):
        # update() keeps the library order and the operation on its tool (measured live): the save
        # lands on item(index), the operation still uses it, and the census is not empty.
        cam, shelf = _shop([stored_tool('x'), stored_tool('a')], [('Bore', 1), ('Pocket', 1)])
        bore, pocket = shelf.ops
        _plan, (ok, why, detail) = _save_preset(cam, bore, new_name='WP New')
        assert ok and detail['path'] == 'preset', (why, detail['notes'])
        assert shelf.removed == [] and len(shelf.tools) == 2
        assert bore._tool is shelf.tools[1] and pocket._tool is shelf.tools[1]
        assert 'WP New' in [p['name'] for p in toolrecord.presets(shelf.tools[1].data)]
        assert {r['operation'] for r in detail['operations']} == {'Bore', 'Pocket'}  # census full
        assert all(r['ok'] for r in detail['operations'])

    def test_the_census_fails_the_write_when_an_operation_slides_off_the_tool(self, from_json):
        # INJECTED (update does NOT move operations live - this is a guard, not a measurement): if
        # Fusion ever slid the operation onto another tool, the census fails the write instead of
        # reporting a silent success, and does not try to put it back.
        cam, shelf = _shop([stored_tool('g-6'), stored_tool('g-3')], [('Bore', 0)])
        bore = shelf.ops[0]
        shelf.slide_on_update = bore          # the in-place update slides Bore onto the g-3 tool
        _plan, (ok, why, detail) = _save_preset(cam, bore, new_name='WP New 6mm')
        assert not ok and detail['path'] == 'preset'
        assert 'Bore no longer use the saved tool' in why
        assert detail['operations'][0] == {'operation': 'Bore', 'ok': False,
                                           'why': 'The operation no longer uses the saved tool.',
                                           'restored': []}
        assert bore._tool.data['guid'] == 'g-3'      # left where it slid; no put-back attempted

    def test_a_parameter_that_does_not_land_is_undone_and_the_tool_replaced(self, from_json):
        cam, shelf = _shop([stored_tool('a')], [('Bore', 0)])
        shelf.tools[0].stuck = {'tool_feedCutting'}
        _plan, (ok, why, detail) = _save_preset(cam, shelf.ops[0])
        assert ok, why
        assert shelf.update_calls == [('update', False)] * 2 and detail['path'] == 'relink'
        assert detail['notes'][0] == (
            'The document tool was replaced, as the preset could not be written in place (it '
            'read back differently: preset Slotting: Cutting feedrate).')
        (saved,) = toolrecord.presets(shelf.tools[0].data)
        assert (saved['n'], saved['v_f']) == (12000.0, 1500.0)

    def test_a_write_that_cannot_be_undone_fails_and_says_so(self, from_json, monkeypatch):
        cam, shelf = _shop([stored_tool('a')], [('Bore', 0)])
        shelf.tools[0].stuck = {'tool_feedCutting'}
        real = shelf.update
        monkeypatch.setattr(shelf, 'update', lambda t, f: (real(t, f), setattr(
            shelf, 'update_noop', True))[0])
        _plan, (ok, why, detail) = _save_preset(cam, shelf.ops[0])
        assert not ok and detail['path'] == 'preset' and from_json == []
        assert why == ('The preset was written in place but it read back differently: preset '
                       'Slotting: Cutting feedrate, and it could not be put back. Select Refresh '
                       'and check the document tool.')

    def test_a_tool_that_already_reads_as_written_writes_nothing(self, from_json):
        cam, shelf = _shop([stored_tool('a')], [('Bore', 0)])
        ok, why, detail = library.write_operation_tool(cam, shelf.ops[0], stored_tool('a'))
        assert ok and detail['notes'] == ['The document tool already reads as written. Nothing '
                                          'was changed.']
        assert shelf.update_calls == [] and from_json == []

    @pytest.mark.parametrize('old, new, reason', [
        ([_STORED], [_STORED, dict(_STORED, name='B', guid='p-2', n=1.0)], ''),
        ([_STORED, dict(_STORED, name='B', guid='p-2')], [_STORED], 'a preset was removed'),
        ([_STORED, dict(_STORED, name='B', guid='p-2')],
         [dict(_STORED, n=1.0), dict(_STORED, name='B', guid='p-2', n=1.0)],
         'more than one preset changed'),
        ([_STORED], [dict(_STORED, material={'category': 'aluminum'})], 'Material changed')])
    def test_only_one_preset_the_parameters_carry_is_written_in_place(self, old, new, reason):
        edit, why = library._in_place_plan(tool(**{'start-values': {'presets': old}}),
                                           tool(**{'start-values': {'presets': new}}))
        assert why == reason and (edit is None) == bool(reason)
        edit, why = library._in_place_plan(tool(), tool(description='other'))
        assert (edit, why) == (None, 'more than a preset changed')


def _ramped_knobs():
    """A pocket's cutting parameters with a stepover and the hidden tool_rampAngle."""
    return _cutting_knobs() + [_Knob('tool_stepover', '0.18'),
                               _Knob('tool_rampAngle', '2.', visible=False)]


#: Every Save Preset box checked.
_ALL = set(plan.PRESET_CHOICES)


class TestSavePresetChoice:
    def test_a_new_preset_with_every_box_cleared_takes_fusions_ramp_angle_and_says_so(
            self, from_json):
        cam, shelf = _shop([stored_tool('a')], [('Pocket', 0)], knobs=_ramped_knobs)
        plan_, (ok, why, detail) = _save_preset(cam, shelf.ops[0], 'Bore finish', include=set())
        planned = plan_['preset']
        assert not {'ramp-angle', 'stepdown', 'stepover'} & set(planned)
        assert (planned['use-stepdown'], planned['use-stepover']) == (False, False)
        assert plan_['notes'] == ['Ramp angle is not saved. Fusion sets its own on the new preset.']
        assert ok and detail['path'] == 'preset' and shelf.update_calls == [('update', False)], why
        assert detail['notes'][-1] == 'Ramp angle 2 deg on preset Bore finish was set by Fusion.'
        filed = toolrecord.presets(shelf.tools[0].data)[-1]
        assert (filed['name'], filed['ramp-angle'], filed['use-stepdown']) == (
            'Bore finish', FUSION_RAMP_ANGLE, False)
        assert 'stepdown' not in filed and shelf.ops[0]._tool is shelf.tools[0]

    def test_a_new_preset_with_a_stepover_the_fresh_preset_cannot_hold_relinks_to_keep_it(
            self, from_json):
        # The first preset uses no stepover, so Fusion would copy none onto the fresh preset; the
        # in-place verify fails and the caller relinks, which keeps the operation's own stepover.
        cam, shelf = _shop([stored_tool('a')], [('Pocket', 0)], knobs=_ramped_knobs)
        _plan, (ok, why, detail) = _save_preset(cam, shelf.ops[0], 'Finish',
                                                include=_ALL - {'use_stepdown'})
        assert ok and detail['path'] == 'relink' and len(from_json) == 1
        filed = toolrecord.presets(shelf.tools[0].data)[-1]
        assert (filed['name'], filed['use-stepover']) == ('Finish', True)
        assert filed['stepover'] == pytest.approx(1.8) and 'stepdown' not in filed

    def test_a_new_preset_saving_only_the_ramp_angle_is_written_in_place(self, from_json):
        cam, shelf = _shop([stored_tool('a')], [('Pocket', 0)], knobs=_ramped_knobs)
        _plan, (ok, why, detail) = _save_preset(cam, shelf.ops[0], 'Finish', include={'ramp_angle'})
        assert ok and detail['path'] == 'preset' and from_json == []
        filed = toolrecord.presets(shelf.tools[0].data)[-1]
        assert (filed['name'], filed['ramp-angle']) == ('Finish', 2.0)      # written, not filled
        assert ('stepdown' in filed, 'stepover' in filed) == (False, False)
        assert not any('Ramp angle' in n for n in detail['notes'])

    def test_an_update_without_the_ramp_angle_keeps_the_stored_one(self, from_json):
        cam, shelf = _shop([stored_tool('a', **{'ramp-angle': 5.0})], [('Pocket', 0)],
                           knobs=lambda: _flat_knobs() + [_Knob('tool_rampAngle', '2.')])
        plan_, (ok, why, detail) = _save_preset(cam, shelf.ops[0], include={'stepdown',
                                                                             'stepover'})
        assert plan_['preset']['ramp-angle'] == 5.0
        assert ok and detail['path'] == 'preset', (why, detail['notes'])
        (saved,) = toolrecord.presets(shelf.tools[0].data)
        assert (saved['ramp-angle'], saved['n']) == (5.0, 12000.0)

    @pytest.mark.parametrize('angles, planned', [
        ([_Knob('plungeAngle', '3deg'), _Knob('tool_rampAngle', '2.', visible=False)], 3.0),
        ([_Knob('rampAngle', '4.'), _Knob('tool_rampAngle', '2.', visible=False)], 4.0),
        ([_Knob('plungeAngle', '3deg', visible=False), _Knob('tool_rampAngle', '2.')], 2.0)])
    def test_the_ramp_angle_is_the_one_the_dialog_shows(self, angles, planned):
        cam, shelf = _shop([stored_tool('a')], [('Bore', 0)],
                           knobs=lambda: _flat_knobs() + copy.deepcopy(angles))
        values, expressions = library.operation_cutting_values(shelf.ops[0])
        doc_json = json.loads(shelf.ops[0].tool.toJson())
        plan_ = presets.plan_preset_save(doc_json, 'Slotting', values, expressions)
        assert plan_['preset']['ramp-angle'] == planned
        boxes = app_data.preset_fields_view(app_data.preset_fields({}), values, doc_json)
        assert boxes[-1]['label'] + ' (' + boxes[-1]['value'] + ')' == \
            f'Save ramp angle ({planned:g} deg)'

    def test_a_bores_plunge_angle_survives_the_new_preset_save(self, from_json):
        # The in-place save keeps the operation on its tool; the guarded select of the new preset
        # clones in the fake and is reverted, and the bore's visible plunge angle is put back.
        shelf = _ToolShelf([stored_tool('a')])
        bore = _Job('Bore', 100, _flat_knobs(plungeAngle='3deg') + [
            _Knob('tool_rampAngle', '2.', visible=False)], shelf, tool_=shelf.tools[0],
            resets=dict(_FLAT_RESETS, plungeAngle='2deg'))
        shelf.ops.append(bore)
        cam = types.SimpleNamespace(documentToolLibrary=shelf)
        _plan, (ok, why, detail) = _save_preset(cam, bore, 'Bore finish')
        assert ok and detail['path'] == 'preset', why
        assert len(shelf.tools) == 1 and bore._tool is shelf.tools[0]
        assert bore.parameters.itemByName('plungeAngle').expression == '3deg'
        assert [r['operation'] for r in detail['operations']] == ['Bore']


class TestRelinkByAddingTheTool:
    def test_the_tool_is_added_under_its_guid_and_linked_without_a_restore(self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0), ('Drill', 0)])
        shelf.link_keeps_values = True
        ok, why, detail = library.replace_tool(cam, shelf.ops, tool('a', description='Library'),
                                               json.loads(shelf.ops[0].tool.toJson()))
        assert ok, why
        assert len(shelf.added) == 1 and shelf.transient_links == 0 and shelf.removed == [0]
        assert [t.data['guid'] for t in shelf.tools] == ['a']
        assert all(op._tool is shelf.tools[0] for op in shelf.ops)
        assert [r['restored'] for r in detail['operations']] == [[], [], []]

    def test_an_add_fusion_refuses_changes_nothing(self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        shelf.add_refuses = True
        ok, why, detail = library.replace_tool(cam, shelf.ops, tool('a', description='Library'),
                                               json.loads(shelf.ops[0].tool.toJson()))
        assert (ok, why) == (False, 'Fusion did not add the new document tool.')
        assert len(shelf.tools) == 1 and shelf.ops[0]._tool is shelf.tools[0]
        assert detail['operations'][0]['ok'] is False


def _by_dc(data):
    """The library's sort key the fake uses for sort_on_add: the cutter diameter."""
    return (data.get('geometry') or {}).get('DC', 0.0)


class TestAddInSortOrder:
    """DocumentToolLibrary.add files the new entry in the library's own sort order, so count-1 is
    a pre-existing tool (measured on the Vacuum Chuck document); the relink must find the added
    entry by identity and re-read the replaced entry's index after the add shifted it."""
    def test_relink_locates_the_added_entry_and_retires_the_shifted_old_one(self, from_json):
        cam, shelf = _shop([tool('g-8', number=1, description='8mm', geometry=geo(DC=8.0)),
                            tool('g-6', number=2, description='6mm', geometry=geo(DC=6.0))],
                           [('Bore', 1)])
        shelf.sort_on_add = _by_dc          # the new 6 mm sorts to the front, not to count-1
        ok, why, detail = library.renumber_document_tool(cam, 1, 12)
        assert ok, why
        assert len(shelf.tools) == 2 and shelf.transient_links == 0
        bore = shelf.ops[0]
        assert bore._tool.data['description'] == '6mm'                 # found by identity
        assert bore._tool.data['post-process']['number'] == 12
        assert sorted(t.data['description'] for t in shelf.tools) == ['6mm', '8mm']
        assert [t.data['post-process']['number'] for t in shelf.tools if t is bore._tool] == [12]
        assert detail['removed_old'] is True   # the replaced 6 mm (shifted by the add) was retired
        assert library.operation_cutting_values(bore)[0]['tool_spindleSpeed'] == 12000.0

    def test_add_entry_refuses_when_two_entries_read_as_the_written_tool(self, from_json):
        shelf = _ToolShelf([tool('dup')])               # one unattached entry
        index, why = library._add_entry(shelf, tool('dup'))   # adds a second identical entry
        assert index is None
        assert why == '2 new document tools read back as the one that was written.'


#: 8 mm at index 0, the 6 mm tool Bore1 uses at index 2 - the owner's document.
def _bore_world(job=_Job, knobs=_cutting_knobs):
    eight = tool('g-8', number=1, description='8mm', geometry=geo(DC=8.0))
    return _shop([eight, tool('g-3', number=2, description='3mm', geometry=geo(DC=3.0)),
                  stored_tool('g-6')], [('Bore1', 2)], knobs=knobs, job=job)


class TestDialogOpen:
    def test_the_fake_links_a_transient_tool_to_the_first_document_tool(self, from_json):
        cam, shelf = _bore_world()
        shelf.dialog_open = True
        bore = shelf.ops[0]
        bore.tool = library.adsk.cam.Tool.createFromJson(json.dumps(stored_tool('g-6', n=1.0)))
        assert bore._tool is shelf.tools[0] and len(shelf.tools) == 4

    @pytest.mark.parametrize('new_name, knobs, path', [(None, _flat_knobs, 'preset'),
                                                       ('Bore finish', _cutting_knobs, 'relink')])
    def test_save_preset_keeps_the_operation_on_its_tool(self, from_json, new_name, knobs, path):
        cam, shelf = _bore_world(knobs=knobs)
        shelf.dialog_open = True
        bore = shelf.ops[0]
        _plan, (ok, why, detail) = _save_preset(cam, bore, new_name=new_name)
        assert ok and detail['path'] == path, why
        assert shelf.transient_links == 0 and bore._tool.data['geometry']['DC'] == 6.0
        assert [t.data['description'] for t in shelf.tools] == ['8mm', '3mm', '6mm 3FL']
        assert library.operation_cutting_values(bore)[0]['tool_spindleSpeed'] == 12000.0

    def test_an_operation_that_lands_on_another_tool_is_put_back_and_said(self, from_json):
        cam, shelf = _bore_world(_MislinkJob)
        bore = shelf.ops[0]
        bore.home = shelf.tools[2]
        ok, why, detail = library.replace_tool(cam, [bore], stored_tool('g-6', description='Lib'),
                                               json.loads(bore.tool.toJson()))
        assert not ok and why == (
            'Bore1: The operation does not use the new document tool after the change. The '
            'operation was moved to T1 8mm during the write and was put back on T5 6mm 3FL.')
        assert bore._tool is shelf.tools[2] and len(shelf.tools) == 3
        assert library.operation_cutting_values(bore)[0]['tool_spindleSpeed'] == 12000.0
        assert detail['notes'] == ['The replaced document tool was kept, as the write did not '
                                   'complete.']

    def test_an_operation_that_cannot_be_put_back_is_never_called_kept(self, from_json):
        cam, shelf = _bore_world(_MislinkJob)
        bore = shelf.ops[0]
        ok, why, detail = library.replace_tool(cam, [bore], stored_tool('g-6', description='Lib'),
                                               json.loads(bore.tool.toJson()))
        assert not ok and why.endswith('The operation was moved to T1 8mm during the write and '
                                       'could not be put back; it now uses T1 8mm.')
        assert bore._tool is shelf.tools[0]
        assert not any('kept' in note for note in detail['notes'])


class TestPullAndPushDocument:
    def _before(self, shelf):
        return json.loads(shelf.ops[0].tool.toJson())

    @pytest.mark.parametrize('job', JOBS)
    def test_operations_sharing_a_tool_get_one_new_tool_and_the_old_one_goes(self, from_json, job):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)], job)
        ok, why, detail = library.replace_tool(cam, shelf.ops, tool('a', description='Library'),
                                               self._before(shelf))
        assert ok, why
        assert len(from_json) == 1 and len(shelf.tools) == 1
        assert all(op._tool is shelf.tools[0] for op in shelf.ops)
        assert shelf.tools[0].data['description'] == 'Library'
        assert detail['notes'] == ['The replaced document tool was removed.']

    @pytest.mark.parametrize('job', JOBS)
    def test_the_old_tool_is_kept_while_another_operation_uses_it(self, from_json, job):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)], job)
        ok, why, detail = library.replace_tool(cam, shelf.ops[:1], tool('a', description='Library'),
                                               self._before(shelf))
        assert ok, why
        assert len(shelf.tools) == 2 and shelf.ops[1]._tool is shelf.tools[0]
        assert detail['notes'] == ['The replaced document tool was kept: 1 other operation uses it.']

    def test_a_tool_edited_after_the_preview_is_refused_and_nothing_changes(self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        before = self._before(shelf)
        shelf.tools[0].data = tool('a', description='edited after the preview')
        for write in (library.replace_tool, library.write_planned_tool):
            ok, why, _ = write(cam, shelf.ops, tool('a', description='Library'), before)
            assert (ok, why) == (False, library.TOOL_CHANGED)
        assert from_json == [] and len(shelf.tools) == 1

    @pytest.mark.parametrize('job', JOBS)
    def test_push_writes_the_document_tool_once_for_all_its_operations(self, from_json, job):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)], job)
        edited = tool('a', **{'start-values': {'presets': [dict(PRESET, v_f=1500.0)]}})
        ok, why, _ = library.write_planned_tool(cam, shelf.ops, edited, self._before(shelf))
        assert ok, why
        assert len(from_json) == 1 and len(shelf.tools) == 1
        assert toolrecord.presets(shelf.tools[0].data)[0]['v_f'] == 1500.0

    def test_the_tool_json_fallback_links_the_entry_it_filed_not_the_last_one(self, monkeypatch):
        def refuse(_text):
            raise RuntimeError('createFromJson refused')
        monkeypatch.setattr(library.adsk.cam, 'Tool', types.SimpleNamespace(createFromJson=refuse))

        class _JsonJob(_Job):
            def _file(self, text):        # INJECTED: Fusion files the imported tool FIRST
                self._shelf.tools.insert(0, _Cutter(dict(json.loads(text), guid='filed')))
            toolJson = property(None, _file)
        shelf = _ToolShelf([tool('a'), tool('z', description='last')])
        op = _JsonJob('Face', 1, _cutting_knobs(), shelf, tool_=shelf.tools[0], resets=_RESETS)
        shelf.ops.append(op)
        cam = types.SimpleNamespace(documentToolLibrary=shelf)
        monkeypatch.setattr(library, 'get_cam', lambda: cam)
        ok, why, _ = library.relink_preserving(op, tool('a', number=8), 'Slotting', cam=cam)
        assert ok, why
        assert op._tool is shelf.tools[0] and op._tool.data['guid'] == 'filed'


# ---------------------------------------------------------------------------------------------
# Saving a library: hub libraries are replaced (delete + import), cloud / local updated
# ---------------------------------------------------------------------------------------------
class _Address:
    def __init__(self, text):
        self.text = text

    def toString(self):
        return self.text


class _StoredLibrary:
    def __init__(self, data):
        self.data = data

    def toJson(self):
        return json.dumps(self.data)


class _Libraries:
    """ToolLibraries as measured live: updateToolLibrary answers True on a hub url and changes
    nothing; deleteAsset + importToolLibrary(lib, parent folder, name) re-create a hub library at
    the same url. Every delete / import is recorded in calls.
    ASSUMED, not measured (live check 1): a url names one library whether its spaces are spelled
    ' ' or '%20', the name importToolLibrary takes is literal (a '%' in it is a '%' in the name),
    and the url it returns is %-encoded.
    MEASURED (Insider build): toolLibraryAtURL on a url with no library raises "Invalid library
    locator" and never answers None, and the error then STICKS: CAMManager.get() - the module's
    tool_libraries() - raises it again until a call on an already-held ToolLibraries succeeds.
    childAssetURLs reflects a delete at once; delete_lag models a slower hub (polls it stays
    listed)."""
    LOCATOR = '1 : Invalid library locator.'

    def __init__(self, store):
        self.store = {unquote(url): copy.deepcopy(data) for url, data in store.items()}
        self.calls = []
        self.import_failures = 0          # how many imports raise before one succeeds
        self.import_corrupts = False      # the first import lands different content
        self.delete_refuses = False
        self.drop = ()                    # INJECTED: preset keys a cloud / local save loses
        self.fill = False                 # a save fills tip-diameter from DC and a timestamp
        self.raise_on_missing = True           # measured; False is the None-answering variant
        self.sticky = None                     # the error a fresh tool_libraries() raises
        self.delete_lag = 0                    # INJECTED: listings that still show a delete
        self.lagging = {}
        self.unreadable_after_delete = False   # INJECTED: a deleted url then fails to read
        self.listing_raises = False            # INJECTED: childAssetURLs fails
        self.refuse_delete_of = set()          # INJECTED: deleteAsset answers False for these
        self.land_as = None                    # INJECTED: the next import lands under this name
        self.unreadable = set()

    def fresh(self):
        """What tool_libraries() answers: this object, or the sticky error (measured)."""
        if self.sticky:
            raise RuntimeError(self.sticky)
        return self

    def toolLibraryAtURL(self, address):
        url = unquote(address.toString())
        if url in self.unreadable:
            self.sticky = 'the library could not be opened'
            raise RuntimeError(self.sticky)
        data = self.store.get(url)
        if data is None and self.raise_on_missing:
            self.sticky = self.LOCATOR
            raise RuntimeError(self.LOCATOR)
        self.sticky = None
        return _StoredLibrary(copy.deepcopy(data)) if data is not None else None

    def childAssetURLs(self, folder):
        if self.listing_raises:
            raise RuntimeError('the folder could not be listed')
        self.sticky = None
        parent = unquote(folder.toString()).rstrip('/')
        shown = [url for url in self.store if url.rpartition('/')[0] == parent]
        for url, polls in list(self.lagging.items()):
            if url.rpartition('/')[0] == parent:
                shown.append(url)
                self.lagging[url] = polls - 1
                if polls <= 1:
                    del self.lagging[url]
        return [_Address(url) for url in shown]

    def updateToolLibrary(self, address, lib):
        url = address.toString()
        self.calls.append(('update', url))
        if not url.startswith('hub://'):
            data = json.loads(lib.text)
            for t in data['data']:
                for p in toolrecord.presets(t):
                    for key in self.drop:
                        p.pop(key, None)
                if self.fill:
                    t['geometry']['tip-diameter'] = t['geometry']['DC']
                    t['last_modified'] = 1760800000
            self.store[unquote(url)] = data
        return True

    def deleteAsset(self, address):
        url = address.toString()
        self.calls.append(('delete', url))
        if self.delete_refuses or unquote(url) in self.refuse_delete_of:
            return False
        self.sticky = None
        gone = self.store.pop(unquote(url), None) is not None
        if gone and self.unreadable_after_delete:
            self.unreadable.add(unquote(url))
        if gone and self.delete_lag:
            self.lagging[unquote(url)] = self.delete_lag
        return gone

    def importToolLibrary(self, lib, folder, name):
        self.calls.append(('import', folder.toString(), name))
        if self.import_failures:
            self.import_failures -= 1
            raise RuntimeError('import failed')
        self.sticky = None
        name, self.land_as = self.land_as or name, None
        url = f"{folder.toString()}/{quote(name, safe='')}.hub"
        self.unreadable.discard(unquote(url))
        data = json.loads(lib.text)
        if self.import_corrupts:
            self.import_corrupts = False
            data = {'data': data['data'][:1]}
        self.store[unquote(url)] = data
        return _Address(url)


HUB = 'hub://P3D Creations/zDev/FE Test Datron.hub'
HUB_ENCODED = 'hub://P3D%20Creations/zDev/FE%20Test%20Datron.hub'
OLD = {'data': [tool('a'), tool('b')]}
NEW = {'data': [tool('a'), tool('b', **{'start-values': {'presets': [dict(PRESET, v_f=3333.0)]}})]}


@pytest.fixture
def libraries(monkeypatch, tmp_path):
    fake = _Libraries({HUB: OLD, 'cloud://Scratch.tools': OLD})
    fake.backup_dir = str(tmp_path)
    monkeypatch.setattr(library, '_backup_data_dir', lambda: fake.backup_dir)
    monkeypatch.setattr(library, 'tool_libraries', fake.fresh)
    now = [0.0]
    monkeypatch.setattr(library, '_clock', lambda: now[0])
    monkeypatch.setattr(library, '_sleep', lambda s: now.__setitem__(0, now[0] + s))
    fake.waited = now
    monkeypatch.setattr(library.adsk.core, 'URL', types.SimpleNamespace(create=_Address))
    monkeypatch.setattr(library.adsk.cam, 'ToolLibrary', types.SimpleNamespace(
        createFromJson=lambda text: types.SimpleNamespace(text=text)))
    return fake


class TestSaveLibrary:
    def test_hub_location_is_the_parent_folder_and_the_plain_name_without_hub(self):
        assert library.hub_location(HUB) == ('hub://P3D Creations/zDev', 'FE Test Datron')
        assert library.hub_location(HUB_ENCODED) == ('hub://P3D%20Creations/zDev', 'FE Test Datron')
        assert library.same_url(HUB, HUB_ENCODED + '/') and not library.same_url(HUB, 'hub://x')
        assert library.write_note(HUB) == library.HUB_REPLACE_NOTE
        assert library.write_note('cloud://Scratch.tools') == ''

    def test_cloud_and_local_libraries_are_updated_in_place(self, libraries):
        assert library.save_library('cloud://Scratch.tools', NEW, [1]) == (True, '')
        assert libraries.calls == [('update', 'cloud://Scratch.tools')]
        assert libraries.store['cloud://Scratch.tools'] == NEW

    def test_a_save_that_loses_a_preset_value_is_a_failure(self, libraries):
        libraries.drop = ('v_f_plunge',)
        ok, why = library.save_library('cloud://Scratch.tools', NEW, [1])
        assert not ok and why == '6mm 3FL reads back differently from what was written.'

    def test_fields_a_save_fills_in_are_not_differences(self, libraries):
        libraries.fill = True
        assert library.save_library('cloud://Scratch.tools', NEW, [1]) == (True, '')

    @pytest.mark.parametrize('url', [HUB, HUB_ENCODED])
    def test_a_hub_library_is_deleted_and_re_imported_at_the_same_url(self, libraries, url):
        assert library.save_library(url, NEW, [1]) == (True, '')
        assert libraries.calls == [('delete', url),
                                   ('import', url.rpartition('/')[0], 'FE Test Datron')]
        assert libraries.store[HUB] == NEW and len(libraries.store) == 2

    def test_a_raise_after_the_delete_still_restores_the_snapshot(self, libraries, monkeypatch):
        real, calls = library._verify_saved, []

        def verify(*args):
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError('verify blew up')
            return real(*args)
        monkeypatch.setattr(library, '_verify_saved', verify)
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and '(RuntimeError: verify blew up)' in why and 'was restored' in why
        assert libraries.store[HUB] == OLD

    def test_a_failed_import_restores_the_snapshot_and_says_so(self, libraries):
        libraries.import_failures = 1
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and 'import failed' in why and 'was restored' in why
        assert [c[0] for c in libraries.calls] == ['delete', 'import', 'import']
        assert libraries.store[HUB] == OLD

    def test_a_write_that_lands_wrong_is_replaced_by_the_snapshot(self, libraries):
        libraries.import_corrupts = True
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and 'holds 1 tools after the write; 2 were expected' in why
        assert 'was restored' in why
        assert [c[0] for c in libraries.calls] == ['delete', 'import', 'delete', 'import']
        assert libraries.store[HUB] == OLD

    def test_a_library_deleted_and_not_restored_is_said_in_so_many_words(self, libraries):
        libraries.import_failures = 2
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and 'was deleted and is not in the hub' in why and 'could not be restored' in why
        assert app_data.library_label({}, HUB) in why and 'hub://' not in why
        assert HUB not in libraries.store

    def test_an_offline_hub_write_is_refused_before_any_network_call(self, libraries, monkeypatch):
        monkeypatch.setattr(library, '_is_offline', lambda: True)
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and 'Fusion is offline' in why and 'Nothing was changed.' in why
        assert libraries.calls == [] and libraries.store[HUB] == OLD

    def test_a_refused_delete_changes_nothing(self, libraries):
        libraries.delete_refuses = True
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and 'Nothing was changed.' in why and 'Fusion did not delete the library.' in why
        assert libraries.calls == [('delete', HUB)] and libraries.store[HUB] == OLD
        # A delete that did not take is not polled: offline, the 20 s wait only froze the UI.
        assert libraries.waited[0] == 0.0

    def test_a_library_imported_under_another_name_is_removed_and_the_snapshot_restored(
            self, libraries):
        landed = 'hub://P3D Creations/zDev/FE Test Datron (1).hub'
        libraries.land_as = 'FE Test Datron (1)'
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and why.startswith(
            'The hub library could not be written. Fusion imported the library as '
            f'{app_data.library_label({}, landed)}, not {app_data.library_label({}, HUB)}. '
            f'{app_data.library_label({}, landed)} was removed.')
        assert 'was restored' in why
        assert libraries.store == {HUB: OLD, 'cloud://Scratch.tools': OLD}

    def test_a_misplaced_import_that_cannot_be_removed_is_named(self, libraries):
        landed = 'hub://P3D Creations/zDev/FE Test Datron (1).hub'
        libraries.land_as = 'FE Test Datron (1)'
        libraries.refuse_delete_of = {landed}
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and (f'It could not be removed and is still at '
                           f'{app_data.library_label({}, landed)}.') in why
        assert libraries.store[HUB] == OLD and libraries.store[landed] == NEW

    @pytest.mark.parametrize('raises', [True, False])
    def test_a_missing_library_reads_as_absent_whether_fusion_raises_or_answers_none(
            self, libraries, raises):
        libraries.raise_on_missing = raises
        assert library.read_library('hub://P3D Creations/zDev/Gone.hub')[1:] == (
            None, library.ABSENT)
        assert libraries.sticky is None                  # the listing on the held libs cleared it

    def test_the_sticky_locator_error_does_not_stop_a_replace(self, libraries):
        # Measured: after the read of the deleted url raises, a fresh tool_libraries() raises too;
        # every call of the replace goes through the one held object.
        assert library.save_library(HUB, NEW, [1]) == (True, '')
        assert libraries.store[HUB] == NEW
        assert [c[0] for c in libraries.calls] == ['delete', 'import']

    @pytest.mark.parametrize('lands_elsewhere', [False, True])
    def test_the_hub_replace_never_obtains_a_second_tool_libraries(self, libraries, monkeypatch,
                                                                    lands_elsewhere):
        libraries.land_as = 'FE Test Datron (1)' if lands_elsewhere else None
        libraries.sticky = libraries.LOCATOR          # left by an earlier failed read
        monkeypatch.setattr(library, 'tool_libraries',
                            lambda: pytest.fail('a fresh ToolLibraries was obtained'))
        ok, why = library._save_hub_library(libraries, HUB, NEW, [1])
        assert (ok, libraries.store[HUB]) == ((False, OLD) if lands_elsewhere else (True, NEW))
        assert library.read_library(HUB, libraries)[2] == ''

    def test_a_delete_the_hub_lists_for_a_while_is_waited_for(self, libraries):
        libraries.delete_lag = 6
        assert library.save_library(HUB, NEW, [1]) == (True, '')
        assert libraries.waited[0] == 6 * library.POLL_S and libraries.store[HUB] == NEW

    def test_a_delete_still_listed_after_the_wait_applies_nothing(self, libraries):
        libraries.delete_lag = 1000
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and 'still listed 20 s after Fusion deleted it' in why
        assert 'The write was not applied.' in why
        assert [c[0] for c in libraries.calls] == ['delete']
        assert libraries.waited[0] >= library.DELETE_WAIT_S

    def test_a_delete_that_cannot_be_confirmed_puts_the_snapshot_back(self, libraries):
        libraries.unreadable_after_delete = True
        libraries.listing_raises = True
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and 'Whether the library was deleted could not be read' in why
        assert 'The new content was not imported.' in why and 'It was restored' in why
        assert [c[0] for c in libraries.calls] == ['delete', 'import']
        assert libraries.store[HUB] == OLD

    def test_a_restore_onto_an_unlisted_folder_is_still_imported(self, libraries, monkeypatch):
        libraries.import_failures = 1
        real = libraries.importToolLibrary

        def import_then_unlist(*args):
            try:
                return real(*args)
            finally:
                libraries.listing_raises = True
        monkeypatch.setattr(libraries, 'importToolLibrary', import_then_unlist)
        ok, why = library.save_library(HUB, NEW, [1])
        assert not ok and 'It was restored' in why
        assert [c[0] for c in libraries.calls] == ['delete', 'import', 'import']
        assert libraries.store[HUB] == OLD

    def test_an_unreadable_hub_library_is_never_deleted(self, libraries):
        ok, why = library.save_library('hub://P3D Creations/zDev/Missing.hub', NEW, [1])
        assert not ok and 'could not be read before it was replaced' in why
        assert libraries.calls == []


class TestLibraryBackups:
    """save_library backs up the PRE-change content before every write; a restore writes a chosen
    backup back through save_library and is itself backed up; a failed/missing backup never blocks."""

    def _read(self, libraries, url, entry):
        return library.backups.read_backup(libraries.backup_dir, url, entry['file'])

    def test_a_cloud_write_backs_up_the_content_it_replaces(self, libraries):
        assert library.save_library('cloud://Scratch.tools', NEW, [1]) == (True, '')
        (entry,) = library.list_library_backups('cloud://Scratch.tools')
        assert entry['tool_count'] == 2
        assert self._read(libraries, 'cloud://Scratch.tools', entry) == OLD   # pre-change, not NEW

    def test_a_hub_write_backs_up_the_content_it_replaces(self, libraries):
        assert library.save_library(HUB, NEW, [1]) == (True, '')
        (entry,) = library.list_library_backups(HUB)
        assert self._read(libraries, HUB, entry) == OLD

    def test_a_restore_writes_the_backup_back_and_backs_up_what_it_replaced(self, libraries):
        assert library.save_library('cloud://Scratch.tools', NEW, [1]) == (True, '')
        (old_backup,) = library.list_library_backups('cloud://Scratch.tools')
        assert library.restore_library('cloud://Scratch.tools', old_backup['file']) == (True, '')
        assert libraries.store['cloud://Scratch.tools'] == OLD
        entries = library.list_library_backups('cloud://Scratch.tools')
        assert len(entries) == 2                      # the restore backed up the NEW it replaced
        contents = [self._read(libraries, 'cloud://Scratch.tools', e) for e in entries]
        assert OLD in contents and NEW in contents

    def test_a_backup_failure_does_not_block_the_write(self, libraries, monkeypatch):
        def boom(*_a, **_k):
            raise RuntimeError('disk full')
        monkeypatch.setattr(library.backups, 'write_backup', boom)
        assert library.save_library('cloud://Scratch.tools', NEW, [1]) == (True, '')
        assert libraries.store['cloud://Scratch.tools'] == NEW

    def test_no_backup_directory_does_not_block_the_write(self, libraries, monkeypatch):
        monkeypatch.setattr(library, '_backup_data_dir', lambda: None)
        assert library.save_library(HUB, NEW, [1]) == (True, '')
        assert libraries.store[HUB] == NEW and library.list_library_backups(HUB) == []


class TestMirror:
    """Hub -> cloud library mirror: parse the config, sync one way (the hub is the master), back
    up the cloud copy before it is overwritten, and never touch the cloud when the hub cannot be
    read. The engine (library.mirror_* / sync_*) runs against the _Libraries fake."""

    CLOUD = 'cloud://Scratch.tools'

    def test_parse_mirror_pairs_keeps_good_lines_and_reports_each_malformed_one(self):
        text = ('\n'
                f'{HUB} => {self.CLOUD}\n'
                '   \n'                                      # blank: skipped
                'hub://H/A.hub => cloud://B.tools\n'
                'hub://H/C.hub cloud://D.tools\n'            # no separator
                'cloud://wrong.tools => cloud://E.tools\n'   # left is not a hub url
                'hub://H/F.hub => local://G.tools\n')        # right is not a cloud url
        pairs, problems = library.parse_mirror_pairs(text)
        assert pairs == [(HUB, self.CLOUD), ('hub://H/A.hub', 'cloud://B.tools')]
        assert len(problems) == 3
        assert "has no '=>'" in problems[0]
        assert "'cloud://wrong.tools' is not a hub://" in problems[1]
        assert "'local://G.tools' is not a cloud://" in problems[2]

    def test_mirror_pairs_reads_the_setting_text_and_an_empty_setting_is_no_pairs(self):
        settings = {app_data.MIRROR_KEY: {'type': 'text', 'default': f'{HUB} => {self.CLOUD}'}}
        assert library.mirror_pairs(settings) == ([(HUB, self.CLOUD)], [])
        assert library.mirror_pairs({}) == ([], [])

    def test_sync_mirror_copies_the_hub_onto_the_cloud_and_backs_the_cloud_up_first(self, libraries):
        libraries.store[HUB] = NEW                        # the hub master differs from the cloud
        assert library.sync_mirror(HUB, self.CLOUD) == (True, '')
        assert libraries.store[self.CLOUD] == NEW         # the cloud ends with the hub's content
        assert libraries.calls == [('update', self.CLOUD)]  # written in place; the hub is untouched
        assert libraries.store[HUB] == NEW                # the hub is never written
        (entry,) = library.list_library_backups(self.CLOUD)   # the cloud's pre-change was saved
        assert library.backups.read_backup(libraries.backup_dir, self.CLOUD, entry['file']) == OLD

    def test_sync_mirror_refuses_and_leaves_the_cloud_untouched_when_the_hub_is_missing(
            self, libraries):
        ok, why = library.sync_mirror('hub://P3D Creations/zDev/Missing.hub', self.CLOUD)
        assert not ok and 'could not be read' in why and 'was not changed' in why
        assert libraries.store[self.CLOUD] == OLD and libraries.calls == []
        assert library.list_library_backups(self.CLOUD) == []

    def test_sync_mirror_refuses_when_offline_and_touches_nothing(self, libraries, monkeypatch):
        monkeypatch.setattr(library, '_is_offline', lambda: True)
        ok, why = library.sync_mirror(HUB, self.CLOUD)
        # The refusal is sync_mirror's own (before any read), named for the mirror - not
        # save_library's later 'Cloud libraries cannot be updated' catch.
        assert not ok and 'cannot be mirrored' in why and 'Nothing was changed.' in why
        assert libraries.calls == [] and libraries.store[self.CLOUD] == OLD

    def test_sync_mirror_refuses_a_non_hub_source_or_a_non_cloud_target(self, libraries):
        ok, why = library.sync_mirror(self.CLOUD, self.CLOUD)
        assert not ok and 'is not a hub library' in why
        ok, why = library.sync_mirror(HUB, 'local://x.tools')
        assert not ok and 'is not a cloud library' in why
        assert libraries.calls == []

    def test_sync_all_mirrors_returns_one_result_per_pair_with_a_mix_of_ok_and_failed(
            self, libraries):
        libraries.store[HUB] = NEW
        missing = 'hub://P3D Creations/zDev/Missing.hub'
        settings = {app_data.MIRROR_KEY: {'default':
                    f'{HUB} => {self.CLOUD}\n{missing} => cloud://Other.tools'}}
        results = library.sync_all_mirrors(settings)
        assert [(r['hub'], r['cloud'], r['ok']) for r in results] == [
            (HUB, self.CLOUD, True), (missing, 'cloud://Other.tools', False)]
        assert libraries.store[self.CLOUD] == NEW          # the ok pair wrote the hub's content
        assert 'cloud://Other.tools' not in libraries.store  # the failed pair touched no cloud

    def test_mirror_status_reports_the_hub_read_and_whether_the_cloud_copy_exists(self, libraries):
        status = library.mirror_status(HUB, self.CLOUD)
        assert status['hub_ok'] and status['hub_tools'] == 2 and status['cloud_present'] is True
        gone = library.mirror_status('hub://P3D Creations/zDev/Missing.hub', 'cloud://Gone.tools')
        assert gone['hub_ok'] is False and 'No library is at this address.' in gone['hub_why']
        assert gone['cloud_present'] is False


# ---------------------------------------------------------------------------------------------
# Each engine piped into its page adapter on the fakes, as entry.py wires them
# ---------------------------------------------------------------------------------------------
class TestEnginesThroughTheirAdapters:
    def _clean(self, cam, enable_all=True):
        doc_tools = library.read_document_tools(cam)
        rows = document_tools.plan_clean(doc_tools, library.document_tool_usage(cam))
        page, state, _notes = app_data.clean_view(rows, doc_tools)
        targets, results = app_data.clean_writes(
            {'rows': [{'id': r['id'], 'enabled': enable_all} for r in page]}, state)
        targets, refused = app_data.clean_recheck(targets, library.read_document_tools(cam),
                                                  library.document_tool_usage(cam))
        removed, failed = library.remove_document_tools(cam, [t['index'] for t in targets])
        return page, results + refused + app_data.clean_results(targets, removed, failed)

    def test_clean_reports_a_removal_as_done_and_never_removes_an_unknown_tool(self):
        cam, shelf = _world([tool('a'), tool('b'), tool('c')], [('Face', 0)])
        shelf.unreadable.add('c')
        page, results = self._clean(cam)
        assert [(r['guid'], r['checked'], r['disabled']) for r in page] == [
            ('b', True, False), ('c', False, True)]
        assert [(r['row'], r['status']) for r in results] == [('c1', 'failed'), ('c0', 'done')]
        assert [t.data['guid'] for t in shelf.tools] == ['a', 'c']

    def test_clean_reports_a_removal_fusion_did_not_make_as_failed(self):
        cam, shelf = _world([tool('a'), tool('b')], [('Face', 0)])
        shelf.remove_noop = True
        _page, results = self._clean(cam)
        assert [(r['row'], r['status']) for r in results] == [('c0', 'failed')]
        assert results[0]['message'] == 'The tool is still in the document after the removal.'

    @pytest.mark.parametrize('job', JOBS)
    def test_dedupe_merges_into_the_kept_tool_chosen_and_renumbers(self, from_json, job):
        cam, shelf = _world([tool('a', number=5), tool('b', number=7),
                             tool('c', number=7, geometry=geo(LB=35.0))],
                            [('Face', 0), ('Pocket', 1), ('Contour', 1), ('Bore', 2)], job)
        doc_tools = library.read_document_tools(cam)
        numbers = app_data.numbers_in_use(doc_tools)
        rows = document_tools.plan_dedupe(document_tools.find_duplicates(doc_tools),
                                          library.document_tool_usage(cam), numbers)
        page, state, notes = app_data.dedupe_view(rows, doc_tools)
        assert notes == [] and [(r['id'], r['keep']) for r in page] == [('dup-0-0', 'b'),
                                                                        ('near-0', None)]
        decisions, refused = app_data.dedupe_decisions({'rows': [
            {'id': 'dup-0-0', 'action': 'merge', 'keep': 'a'},
            {'id': 'near-0', 'action': 'renumber', 'renumber': {'c': '9'}}]}, state, numbers)
        decisions, stale = app_data.dedupe_recheck(decisions, state,
                                                   library.read_document_tools(cam))
        assert refused == [] and stale == []
        report = library.apply_dedupe(cam, [state['rows'][k]['row'] for k in decisions], decisions)
        lines = app_data.dedupe_results(report, state, list(decisions))
        assert report['ok'], report
        assert [(line['status'], line['message']) for line in lines] == [
            ('done', 'Moved to T5 6mm 3FL.'), ('done', 'Moved to T5 6mm 3FL.'),
            ('done', 'Removed from the document.'),
            ('done', 'Renumbered to T9. The replaced document tool was removed.')]
        assert [t.data['post-process']['number'] for t in shelf.tools] == [5, 9]   # b, old c gone
        assert [op._tool.data['guid'] for op in shelf.ops[:3]] == ['a', 'a', 'a']
        assert shelf.ops[3]._tool is shelf.tools[1]

    def test_save_as_new_preset_is_applicable_and_lands_on_the_document_tool(self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        op = shelf.ops[0]
        doc_json = json.loads(op.tool.toJson())
        values, expressions = library.operation_cutting_values(op)
        result = presets.plan_preset_save(doc_json, 'Slotting', values, expressions,
                                          new_name='Bore finish')
        op_row = {'ref': '100', 'name': 'Face', 'preset': 'Slotting', 'machine': None}
        view = app_data.preset_view(result, op_row, doc_json, None, 'new')
        assert view['can_save'] and view['target'] == 'Bore finish'
        held = app_data.preset_check({'action': 'new', 'name': 'Bore finish'},
                                     {'mode': 'preset', 'plan': result, 'action': 'new'})
        ok, why, _detail = library.write_operation_tool(
            cam, op, presets.apply_preset_save(doc_json, held), preset_name=result['name'])
        assert ok, why
        assert [p['name'] for p in toolrecord.presets(shelf.tools[0].data)] == ['Slotting',
                                                                                'Bore finish']

    def test_a_push_row_for_a_hub_library_carries_the_replace_note(self):
        sources = app_data.push_sources([{'ref': '1', 'name': 'Face', 'preset': 'Slotting',
                                          'tool': tool('a', description='New')}], False)
        rows, _ = app_data.push_plan(sources, [{'url': HUB, 'tools': [(0, tool('lib'))]}],
                                     'product_id', {}, {}, None, library.write_note)
        # The hub replace note is a page-level fact in 'replace_note', not a per-card warning.
        assert rows[0]['candidates'][0]['notes'] == []
        assert rows[0]['candidates'][0]['replace_note'] == library.HUB_REPLACE_NOTE


# ---------------------------------------------------------------------------------------------
# entry.py: the wiring, the apply record, the palette handler and the reply
# ---------------------------------------------------------------------------------------------
def _load_entry():
    """entry.py on the mock adsk, with config / shared_state stubbed (no settings file is read)."""
    config = _package(f'{_ROOT}.config', '')
    config.COMPANY_NAME, config.ADDIN_NAME, config.cam_panel_id = 'FE', 'Test', 'FEPanel'
    state = _package(f'{_ROOT}.shared_state', '')
    state.load_settings_init = lambda *_a, **_k: None
    state.load_settings = lambda *_a: {}
    utils = sys.modules[f'{_ROOT}.lib.fusion360utils']
    utils.add_handler = lambda _event, fn, local_handlers=None: (
        local_handlers.append(fn) if local_handlers is not None else None)
    utils.handle_error = lambda *_a, **_k: None
    return _load('entry')


entry = _load_entry()


class TestEntry:
    def test_every_engine_function_a_view_needs_is_found(self):
        assert entry._engine_status() == []
        assert entry._engine(entry.library, 'apply_dedupe', 'Deduplicate Tools') is \
            library.apply_dedupe

    def test_history_plan_lists_backups_and_apply_restores_the_chosen_one(self, monkeypatch):
        entries = [{'file': 'b2.json', 'url': 'cloud://L.tools', 'timestamp': 2000.0,
                    'tool_count': 3},
                   {'file': 'b1.json', 'url': 'cloud://L.tools', 'timestamp': 1000.0,
                    'tool_count': 1}]
        monkeypatch.setattr(library, 'list_library_backups', lambda url: entries)
        view, state = entry._plan_history({'library': 'cloud://L.tools'}, {}, {}, 'product_id', None)
        assert [r['file'] for r in view['backups']] == ['b2.json', 'b1.json']
        assert (view['backups'][0]['tools'], view['backups'][1]['tools']) == ('3 tools', '1 tool')
        calls = []
        monkeypatch.setattr(library, 'restore_library',
                            lambda url, f: (calls.append((url, f)), (True, ''))[1])
        results = []
        entry._apply_history({'file': 'b1.json'}, state, results)
        assert calls == [('cloud://L.tools', 'b1.json')]
        assert (results[0]['status'], results[0]['row']) == ('done', 'history')
        with pytest.raises(app_data.PageError, match='no longer in the preview'):
            entry._apply_history({'file': 'gone.json'}, state, results)

    def test_history_plan_refuses_without_a_library(self):
        with pytest.raises(app_data.PageError, match='Select a library'):
            entry._plan_history({}, {}, {}, 'product_id', None)

    def test_an_apply_that_raises_midway_keeps_the_rows_already_written(self, monkeypatch):
        monkeypatch.setattr(library, 'document_identity', lambda: 'doc')
        monkeypatch.setitem(entry._session, 'plan_id', 7)
        monkeypatch.setitem(entry._session, 'state', {'mode': 'clean'})
        monkeypatch.setitem(entry._session, 'document', 'doc')

        def half(_data, _state, results):
            entry._begin_write()
            results.append(app_data.result_line('c0', 'done', 'Removed from the document.'))
            raise RuntimeError('boom')
        monkeypatch.setitem(entry._APPLIERS, 'clean', half)
        reply = entry._on_apply({'plan_id': 7})
        assert reply['ok'] and [r['status'] for r in reply['results']] == ['done', 'failed']
        assert 'RuntimeError: boom' in reply['results'][1]['message']
        assert entry._session['state'] is None

    def test_a_refusal_before_any_write_keeps_the_preview_applicable(self, monkeypatch):
        monkeypatch.setattr(library, 'document_identity', lambda: 'doc')
        monkeypatch.setattr(library, 'get_cam', lambda: None)
        state = {'mode': 'dedupe', 'rows': {}}
        monkeypatch.setitem(entry._session, 'plan_id', 7)
        monkeypatch.setitem(entry._session, 'state', state)
        monkeypatch.setitem(entry._session, 'document', 'doc')
        for _attempt in range(2):            # the second Apply is refused the same way
            with pytest.raises(app_data.PageError, match='no Manufacture setups'):
                entry._on_apply({'plan_id': 7, 'rows': []})
            assert entry._session['state'] is state

    def _wire(self, monkeypatch, cam, shelf):
        monkeypatch.setattr(library, 'get_cam', lambda: cam)
        monkeypatch.setattr(entry, '_operations_by_id',
                            lambda: {str(op.operationId): op for op in shelf.ops})
        monkeypatch.setitem(entry._session, 'state', {'mode': 'pull'})

    @staticmethod
    def _write(shelf, tool_json, ops=None):
        ops = shelf.ops if ops is None else ops
        return {'row': 'r0', 'ref': '0', 'tool': tool_json,
                'before': json.loads(ops[0].tool.toJson()),
                'operations': [{'id': str(op.operationId), 'name': op.name} for op in ops]}

    @staticmethod
    def _lines(results):
        return [(r['status'], r['target'], r['message']) for r in results]

    @pytest.mark.parametrize('job', JOBS)
    def test_a_pull_reports_each_operation_with_the_group_notes_on_the_first(
            self, monkeypatch, from_json, job):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)], job)
        self._wire(monkeypatch, cam, shelf)
        results = []
        entry._relink([self._write(shelf, tool('a', description='Library'))], results)
        assert self._lines(results) == [
            ('done', 'Face', 'Tool replaced. The replaced document tool was removed.'),
            ('done', 'Pocket', 'Tool replaced.')]
        assert entry._session['state'] is None and len(shelf.tools) == 1

    def test_a_replace_relinks_each_operation_sets_the_preset_and_reports_it(
            self, monkeypatch, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)])
        self._wire(monkeypatch, cam, shelf)
        source = json.loads(shelf.ops[0].tool.toJson())
        state = {'mode': 'replace', 'source': {'guid': 'a', 'json': source},
                 'targets': [{'id': str(op.operationId), 'name': op.name} for op in shelf.ops],
                 'candidates': {'L0': {'json': tool('b', description='Replacement'),
                                       'presets': [{'name': 'Fast', 'n': 8000.0, 'v_f': 900.0}]}}}
        monkeypatch.setitem(entry._session, 'state', state)
        results = []
        entry._apply_replace({'chosen': 'L0', 'preset': 0}, state, results)
        assert self._lines(results) == [
            ('done', 'Face', 'Tool replaced. The replaced document tool was removed.'),
            ('done', 'Pocket', 'Tool replaced.')]
        assert [t.data['guid'] for t in shelf.tools] == ['b']
        for op in shelf.ops:
            assert op.parameters.itemByName('tool_spindleSpeed').value.value == 8000.0

    @pytest.mark.parametrize('job', JOBS)
    def test_a_pull_whose_old_tool_stays_adds_a_failed_line_for_the_tool(
            self, monkeypatch, from_json, job):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)], job)
        shelf.remove_noop = True
        self._wire(monkeypatch, cam, shelf)
        results = []
        entry._relink([self._write(shelf, tool('a', description='Library'))], results)
        assert self._lines(results) == [
            ('done', 'Face', 'Tool replaced.'), ('done', 'Pocket', 'Tool replaced.'),
            ('failed', '6mm 3FL', library._KEPT + ' It is still in the document after the '
                                                   'removal.')]

    def test_a_pull_where_an_operation_stays_off_the_new_tool_fails_that_row(
            self, monkeypatch, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)], _DetachedJob)
        self._wire(monkeypatch, cam, shelf)
        results = []
        entry._relink([self._write(shelf, tool('a', description='Library'))], results)
        assert self._lines(results) == [
            ('failed', 'Face', 'The operation does not use the new document tool after the '
                               'change. The operation was moved to a tool that is not in the '
                               'document tool library during the write and was put back on T5 '
                               '6mm 3FL. The replaced document tool was kept, as the write did '
                               'not complete.'),
            ('failed', 'Pocket', 'Not changed: an earlier operation of this tool could not be '
                                 'updated.')]

    def test_a_pull_that_raises_after_the_first_operation_says_which_moved(
            self, monkeypatch, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)])
        self._wire(monkeypatch, cam, shelf)

        def first_then_raise(cam_, ops, tool_json, _before):
            library.relink_preserving(ops[0], tool_json, '', cam=cam_)
            raise RuntimeError('lost the session')
        monkeypatch.setattr(library, 'replace_tool', first_then_raise)
        results = []
        entry._relink([self._write(shelf, tool('a', description='Library'))], results)
        stopped = ('The update stopped (RuntimeError: lost the session). See the Text Commands '
                   'window.')
        assert self._lines(results) == [
            ('failed', 'Face', f'Moved to the new document tool, but not verified. {stopped}'),
            ('failed', 'Pocket', f'Not changed. {stopped}')]

    @pytest.mark.parametrize('job', JOBS)
    def test_push_also_saving_the_document_tool_reports_one_line(self, monkeypatch, from_json,
                                                                 job):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)], job)
        self._wire(monkeypatch, cam, shelf)
        edited = tool('a', **{'start-values': {'presets': [dict(PRESET, v_f=1500.0)]}})
        results = []
        entry._update_document_tools([self._write(shelf, edited)], results)
        assert self._lines(results) == [
            ('done', '6mm 3FL', 'Document tool preset updated. The replaced document tool was '
                                'removed.')]
        assert len(shelf.tools) == 1 and all(op._tool is shelf.tools[0] for op in shelf.ops)

    def test_a_push_document_write_that_raises_names_the_moved_operations(
            self, monkeypatch, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)])
        self._wire(monkeypatch, cam, shelf)

        def first_then_raise(cam_, ops, tool_json, _before):
            library.relink_preserving(ops[0], tool_json, '', cam=cam_)
            raise RuntimeError('lost the session')
        monkeypatch.setattr(library, 'write_planned_tool', first_then_raise)
        results = []
        entry._update_document_tools([self._write(shelf, tool('a', description='E'))], results)
        ((status, _target, message),) = self._lines(results)
        assert status == 'failed' and message.startswith(
            'Face: Moved to the new document tool, but not verified.')
        assert 'Pocket: Not changed.' in message

    def test_a_clean_that_raises_midway_reports_what_was_removed(self, monkeypatch):
        cam, shelf = _world([tool('a'), tool('b'), tool('c')], [('Face', 0)])
        monkeypatch.setattr(library, 'get_cam', lambda: cam)
        reply, state = entry._plan_clean({}, {}, {}, 'auto', None)

        def half_remove(_cam, indices):
            shelf.remove(max(indices))
            raise RuntimeError('remove stopped')
        monkeypatch.setattr(library, 'remove_document_tools', half_remove)
        monkeypatch.setitem(entry._session, 'state', state)
        results = []
        entry._apply_clean({'rows': [{'id': r['id'], 'enabled': True} for r in reply['rows']]},
                           state, results)
        assert self._lines(results) == [
            ('failed', '6mm 3FL', 'Not removed: the removal stopped (RuntimeError: remove '
                                  'stopped). See the Text Commands window.'),
            ('done', '6mm 3FL', 'Removed from the document.')]
        assert [t.data['guid'] for t in shelf.tools] == ['a', 'b']
        assert entry._session['state'] is None

    def test_a_palette_left_by_an_earlier_load_gets_a_handler_once(self, monkeypatch):
        palette = types.SimpleNamespace(incomingFromHTML=object(), isVisible=False,
                                        sendInfoToHTML=lambda *_a: None)
        monkeypatch.setattr(entry.ui.palettes, 'itemById', lambda _id: palette)
        monkeypatch.setattr(entry, '_palette_handlers', [])
        entry._open_palette(None)
        entry._open_palette(None)
        assert entry._palette_handlers == [entry._from_palette] and palette.isVisible

    def test_each_reply_is_sent_once_as_return_data(self, monkeypatch):
        sent = []
        palette = types.SimpleNamespace(sendInfoToHTML=lambda *a: sent.append(a))
        monkeypatch.setattr(entry.ui.palettes, 'itemById', lambda _id: palette)
        args = types.SimpleNamespace(action='bogus', data='{"rid": 3}', returnData=None)
        entry._from_palette(args)
        assert json.loads(args.returnData)['rid'] == 3 and sent == []

    def test_a_method_row_stored_before_automatic_moves_to_it_once(self):
        legacy = ['Product ID', 'Description', 'Geometry', 'Tool number', 'Library ID']
        stored = {'match_method': {'type': 'dropdown', 'options': legacy, 'default': 'Product ID'}}
        assert entry._current_wording(stored)
        assert stored['match_method']['default'] == 'Automatic'
        assert stored['match_method']['options'][0] == 'Automatic'
        chosen = {'match_method': {'type': 'dropdown', 'options': legacy, 'default': 'Geometry'}}
        entry._current_wording(chosen)
        assert chosen['match_method']['default'] == 'Geometry'
        current = {'match_method': {'options': stored['match_method']['options'],
                                    'default': 'Product ID'}}
        assert not entry._current_wording(current) and current['match_method']['default'] == 'Product ID'

    def test_a_pull_from_an_excluded_library_is_refused_before_any_read(self, monkeypatch):
        url = 'hub://Shop/Archive/Old.hub'
        monkeypatch.setattr(entry, '_library_pairs', [(url, 'hub/Shop/Archive/Old.hub')])
        monkeypatch.setattr(entry, '_scoped_ops', lambda _d: pytest.fail('operations were read'))
        settings = {'excluded_libraries': {'default': 'Archive'}}
        with pytest.raises(app_data.PageError, match='excluded from matching'):
            entry._plan_pull({'library': url}, settings, dict(entry._library_pairs), 'auto', None)

    def test_start_does_not_walk_the_libraries(self, monkeypatch):
        walks = []
        monkeypatch.setattr(library, 'list_libraries', lambda *_a: walks.append(1) or ([], []))
        monkeypatch.setattr(entry.integration, 'start', lambda *_a: True)
        entry.start()
        assert walks == []


# ---------------------------------------------------------------------------------------------
# Save and Update Library: the preset saved to the document tool, then into the library tools
# ---------------------------------------------------------------------------------------------
SHOP = 'cloud://Shop/Datron.tools'
ARCHIVE = 'cloud://Shop/Archive/Old.tools'


class TestSaveAndUpdateLibrary:
    @pytest.fixture
    def rig(self, monkeypatch, from_json, libraries):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        libraries.store = {SHOP: {'data': [tool('lib')]}, ARCHIVE: {'data': [tool('old')]}}
        calls = []
        real_doc, real_lib = library.write_operation_tool, library.save_library
        monkeypatch.setattr(library, 'write_operation_tool',
                            lambda *a, **k: calls.append('document') or real_doc(*a, **k))
        monkeypatch.setattr(library, 'save_library',
                            lambda *a: calls.append(('library', a[0])) or real_lib(*a))
        monkeypatch.setattr(library, 'get_cam', lambda: cam)
        monkeypatch.setattr(library, 'document_identity', lambda: 'doc')
        monkeypatch.setattr(entry, '_operations_by_id',
                            lambda: {str(op.operationId): op for op in shelf.ops})
        monkeypatch.setattr(entry, '_library_pairs', [(SHOP, 'cloud/Shop/Datron'),
                                                      (ARCHIVE, 'cloud/Shop/Archive/Old')])
        monkeypatch.setattr(entry, '_settings',
                            lambda: {'excluded_libraries': {'default': 'Archive'}})
        monkeypatch.setitem(entry._session, 'state', None)
        monkeypatch.setitem(entry._session, 'libraries', None)
        reads, real_read = [], library.load_library
        monkeypatch.setattr(library, 'load_library',
                            lambda url, *a: reads.append(url) or real_read(url, *a))
        return types.SimpleNamespace(shelf=shelf, store=libraries.store, calls=calls, reads=reads)

    @staticmethod
    def _plan(libs=(SHOP, ARCHIVE)):
        return entry._on_plan({'mode': 'preset', 'operation_ids': ['100'], 'method': 'auto',
                               'preset_action': 'update', 'libraries': list(libs)})

    @staticmethod
    def _apply(reply, update, libs=(SHOP, ARCHIVE)):
        return entry._on_apply({'plan_id': reply['plan_id'], 'action': 'update',
                                'update_library': update, 'libraries': list(libs)})

    @staticmethod
    def _slotting(tool_json):
        (preset,) = toolrecord.presets(tool_json)
        return preset['n'], preset['v_f']

    def test_the_library_plan_is_the_tool_as_the_preset_save_leaves_it(self, rig):
        reply = self._plan()
        assert reply['preset']['library']['rows'] == [
            {'library': 'cloud/Shop/Datron', 'title': '6mm 3FL', 'status': 'update',
             'text': 'Presets: 9 changes.', 'notes': []},
            {'library': 'cloud/Shop/Archive/Old', 'title': '', 'status': 'skip',
             'text': 'Excluded from matching in Settings > Tool Sync.', 'notes': []}]
        source = entry._session['state']['push']['rows']['s0']['source']['tool']
        assert self._slotting(source) == (12000.0, 1500.0)
        assert self._slotting(rig.shelf.tools[0].data) == (9000.0, 1200.0)
        assert rig.calls == []

    def test_the_document_is_written_first_then_only_the_matched_library(self, rig):
        reply = self._apply(self._plan(), True)
        assert [(r['row'], r['status'], r['target']) for r in reply['results']] == [
            ('preset', 'done', 'Preset Slotting on 6mm 3FL'),
            ('library', 'skipped', 'cloud/Shop/Archive/Old'),
            ('s0', 'done', '6mm 3FL in cloud/Shop/Datron')]
        assert rig.calls == ['document', ('library', SHOP)] and 'next' not in reply
        assert self._slotting(rig.store[SHOP]['data'][0]) == (12000.0, 1500.0)
        assert rig.store[ARCHIVE] == {'data': [tool('old')]}

    def test_a_document_write_that_fails_writes_no_library(self, rig, monkeypatch):
        monkeypatch.setattr(library, 'write_operation_tool',
                            lambda *a, **k: (False, 'Fusion refused the tool.', {}))
        reply = self._apply(self._plan(), True)
        assert [(r['row'], r['status']) for r in reply['results']] == [
            ('preset', 'failed'), ('library', 'skipped'), ('library', 'skipped')]
        assert reply['results'][1]['message'] == ('Not updated: the preset was not saved to the '
                                                  'document tool.')
        assert rig.calls == [] and self._slotting(rig.store[SHOP]['data'][0]) == (9000.0, 1200.0)
        assert 'next' not in reply

    def test_a_library_that_fails_leaves_the_saved_document_tool_done(self, rig, monkeypatch):
        monkeypatch.setattr(library, 'save_library',
                            lambda *_a: (False, 'Fusion did not update the library.'))
        reply = self._apply(self._plan(), True)
        lines = [(r['row'], r['status'], r['message']) for r in reply['results']][::2]
        assert lines[0][:2] == ('preset', 'done')
        # The planned stepdown is not usable in place on this preset, so the tool is replaced.
        assert lines[0][2].startswith('Preset updated on the document tool. The document tool '
                                      'was replaced, as the preset could not be written in place')
        assert 'The replaced document tool was removed.' in lines[0][2]
        assert lines[1] == ('s0', 'failed', 'Fusion did not update the library.')
        assert self._slotting(rig.shelf.tools[0].data) == (12000.0, 1500.0)
        assert reply['summary'] == '1 updated, 1 failed, 1 skipped'

    def test_save_to_document_only_offers_the_next_step_and_writes_no_library(self, rig):
        reply = self._apply(self._plan(), False, libs=())
        assert [(r['row'], r['status']) for r in reply['results']] == [('preset', 'done')]
        assert reply['next'] == {'mode': 'push', 'operation_ids': ['100']}
        assert rig.calls == ['document']

    def test_a_shared_preset_name_and_id_reach_only_the_matched_library_tool(self, rig):
        shared = {'start-values': {'presets': [dict(PRESET, name='Aluminum Full Cut',
                                                    guid='539a9488')]}}
        eight = {'description': '8mm 3FL', 'product-id': 'AC-800',
                 'geometry': geo(DC=8.0, SFDM=8.0)}
        other = tool('b', **eight, **shared)
        rig.shelf.tools[0].data = tool('a', **shared)
        rig.shelf.tools.append(_Cutter(copy.deepcopy(other)))
        rig.shelf.ops[0]._preset = types.SimpleNamespace(name='Aluminum Full Cut')
        library_other, library_same = tool('lib-b', **eight, **shared), tool('lib-a', **shared)
        rig.store[SHOP] = {'data': [library_other, library_same]}
        reply = self._plan()
        assert reply['preset']['library']['rows'][0]['title'] == '6mm 3FL'
        self._apply(reply, True)
        assert rig.store[SHOP]['data'][0] == library_other
        (written,) = toolrecord.presets(rig.store[SHOP]['data'][1])
        assert (written['n'], written['guid']) == (12000.0, '539a9488')
        assert [t.data for t in rig.shelf.tools if t.data['guid'] == 'b'] == [other]

    def test_a_re_preview_reuses_the_libraries_until_the_selection_changes(self, rig):
        other = 'cloud://Shop/Haas.tools'
        rig.store[other] = {'data': [tool('haas')]}
        entry._library_pairs.append((other, 'cloud/Shop/Haas'))
        self._plan()
        self._plan()
        assert rig.reads == [SHOP]
        self._plan((SHOP, other))
        assert rig.reads == [SHOP, SHOP, other]
        self._apply(self._plan((SHOP, other)), True, libs=(SHOP, other))
        written = len(rig.reads)
        assert rig.reads[3:written].count(SHOP) == 2         # read before the write, verified
        entry._on_plan({'mode': 'preset', 'operation_ids': ['100'], 'method': 'auto',
                        'preset_action': 'new', 'new_name': 'Finish', 'libraries': [SHOP, other]})
        assert rig.reads[written:] == [SHOP, other]

    def test_the_use_boxes_start_as_the_preset_has_them_and_the_choice_is_planned(self, rig):
        request = {'mode': 'preset', 'operation_ids': ['100'], 'preset_action': 'update'}
        reply = entry._on_plan(request)
        held = entry._session['state']
        assert held['fields'] == {'use_stepdown': False, 'stepdown': True, 'use_stepover': False,
                                  'stepover': True, 'ramp_angle': True}
        assert [(f['key'], f['checked'], f['under']) for f in reply['preset']['fields']] == [
            ('use_stepdown', False, ''), ('stepdown', True, 'use_stepdown'),
            ('use_stepover', False, ''), ('stepover', True, 'use_stepover'),
            ('ramp_angle', True, '')]
        assert 'stepdown' not in held['plan']['preset']
        assert held['plan']['preset']['use-stepdown'] is False
        entry._on_plan(dict(request, fields={'use_stepdown': True}))
        planned = entry._session['state']['plan']['preset']
        assert (planned['stepdown'], planned['use-stepdown']) == (pytest.approx(2.0), True)
        reply = entry._on_plan(dict(request, fields={'use_stepdown': True, 'stepdown': False}))
        assert reply['preset']['error'] == ('Preset Slotting stores no stepdown. Select Save '
                                            'stepdown.')
        assert not reply['preset']['can_save']
        rig.shelf.tools[0].data = tool('a', **{'start-values': {'presets': [dict(
            PRESET, stepdown=1.0, **{'use-stepdown': True})]}})
        entry._on_plan(request)
        assert entry._session['state']['fields']['use_stepdown'] is True
        entry._on_plan(dict(request, preset_action='new', new_name='Fin',
                            fields={'use_stepdown': True, 'stepdown': False}))
        held = entry._session['state']
        assert held['fields']['stepdown'] is True
        assert held['plan']['preset']['stepdown'] == pytest.approx(2.0)

    def test_an_apply_for_other_libraries_or_an_old_preview_is_refused(self, rig):
        reply = self._plan()
        with pytest.raises(app_data.PageError, match='libraries changed since the preview'):
            self._apply(reply, True, libs=(SHOP,))
        with pytest.raises(app_data.PageError, match='out of date'):
            entry._on_apply({'plan_id': reply['plan_id'] - 1, 'action': 'update',
                             'update_library': True, 'libraries': [SHOP, ARCHIVE]})
        assert rig.calls == [] and entry._session['state'] is not None
        assert self._apply(reply, True)['results'][0]['status'] == 'done'


# ---------------------------------------------------------------------------------------------
# Replace Tool: relink the operations to a different tool and set a chosen preset's values
# ---------------------------------------------------------------------------------------------
class TestPresetOperationWrites:
    def test_only_the_independent_values_are_written_and_an_unused_stepover_is_skipped(self):
        preset = {'n': 8000.0, 'v_f': 900.0, 'v_f_plunge': 300.0, 'stepdown': 1.0,
                  'use-stepdown': True, 'stepover': 3.0, 'use-stepover': False,
                  'tool-coolant': 'flood', 'ramp-angle': 2.0, 'v_c': 170.0, 'f_z': 0.05}
        writes = library.preset_operation_writes(preset, inch=False)
        # v_c and f_z are coupled values Fusion re-derives: never written onto the operation.
        assert writes == {'tool_spindleSpeed': '8000', 'tool_feedCutting': '900 mm/min',
                          'tool_feedPlunge': '300 mm/min', 'tool_stepdown': '1 mm',
                          'tool_coolant': "'flood'", 'tool_rampAngle': '2'}

    def test_feeds_and_lengths_carry_the_tools_unit(self):
        writes = library.preset_operation_writes({'n': 8000.0, 'v_f': 50.0, 'stepdown': 0.1,
                                                  'use-stepdown': True}, inch=True)
        assert writes['tool_feedCutting'] == '50 in/min' and writes['tool_stepdown'] == '0.1 in'


class TestApplyPresetValues:
    def test_each_written_parameter_takes_the_preset_value(self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        op = shelf.ops[0]
        ok, why, applied = library.apply_preset_values(
            op, {'n': 8000.0, 'v_f': 900.0, 'tool-coolant': 'mist'}, 'millimeters')
        assert ok, why
        assert op.parameters.itemByName('tool_spindleSpeed').value.value == 8000.0
        assert op.parameters.itemByName('tool_feedCutting').value.value == 900.0
        assert op.parameters.itemByName('tool_coolant').value.value == 'mist'
        assert {a['param']: a['status'] for a in applied} == {
            'tool_spindleSpeed': 'set', 'tool_feedCutting': 'set', 'tool_coolant': 'set'}

    def test_a_silent_no_op_write_is_reported_failed_not_ok(self):
        shelf = _ToolShelf([tool('a')])
        op = _Job('Face', 100, _cutting_knobs(tool_spindleSpeed={'stuck': True}), shelf,
                  tool_=shelf.tools[0], resets=_RESETS)
        shelf.ops.append(op)
        ok, why, applied = library.apply_preset_values(op, {'n': 8000.0, 'v_f': 900.0},
                                                       'millimeters')
        assert not ok and 'Spindle speed did not take' in why
        # The feed, which is not stuck, still took: a per-parameter record, not all-or-nothing.
        assert {a['param']: a['status'] for a in applied} == {
            'tool_spindleSpeed': 'failed', 'tool_feedCutting': 'set'}

    def test_a_parameter_the_operation_lacks_is_skipped_not_failed(self):
        shelf = _ToolShelf([tool('a')])
        # An operation without a ramp-angle parameter: the preset's ramp angle is not an error.
        op = _Job('Face', 100, [_Knob('tool_spindleSpeed', '12000')], shelf, tool_=shelf.tools[0],
                  resets={})
        shelf.ops.append(op)
        ok, _why, applied = library.apply_preset_values(op, {'n': 8000.0, 'ramp-angle': 3.0},
                                                        'millimeters')
        assert ok
        assert {a['param']: a['status'] for a in applied} == {
            'tool_spindleSpeed': 'set', 'tool_rampAngle': 'missing'}


class TestReplaceOperationTool:
    PRESET_FAST = {'name': 'Fast', 'n': 8000.0, 'v_f': 900.0, 'tool-coolant': 'mist'}

    def test_every_operation_moves_to_the_new_tool_and_the_unused_source_is_retired(self,
                                                                                   from_json):
        cam, shelf = _world([tool('a')], [('Face', 0), ('Pocket', 0)])
        before = json.loads(shelf.ops[0].tool.toJson())
        ok, why, detail = library.replace_operation_tool(
            cam, shelf.ops, tool('b', description='Replacement'), before, self.PRESET_FAST)
        assert ok, why
        # The source 'a' is retired once no operation uses it; the replacement 'b' is the one entry.
        assert [t.data['guid'] for t in shelf.tools] == ['b'] and shelf.removed == [0]
        assert all(op._tool is shelf.tools[0] for op in shelf.ops)
        assert [r['ok'] for r in detail['operations']] == [True, True]
        for op in shelf.ops:
            assert op.parameters.itemByName('tool_spindleSpeed').value.value == 8000.0
            assert op.parameters.itemByName('tool_coolant').value.value == 'mist'
        assert all(a['status'] == 'set' for r in detail['operations'] for a in r['preset'])

    def test_an_operation_that_fails_leaves_the_others_done_with_their_preset_set(self, from_json):
        # A read-only cutting parameter makes one operation's PRESET write fail (the relink to the
        # new tool succeeds for both); the earlier one still gets its preset, and the failure is
        # reported for its own operation only.
        shelf = _ToolShelf([tool('a')])
        good = _Job('Face', 100, _cutting_knobs(), shelf, tool_=shelf.tools[0], resets=_RESETS)
        stuck = _Job('Pocket', 101, _cutting_knobs(tool_feedCutting={'raises': True}), shelf,
                     tool_=shelf.tools[0], resets=_RESETS)
        shelf.ops.extend([good, stuck])
        cam = types.SimpleNamespace(documentToolLibrary=shelf)
        before = json.loads(good.tool.toJson())
        ok, _why, detail = library.replace_operation_tool(
            cam, shelf.ops, tool('b', description='Replacement'), before, self.PRESET_FAST)
        assert not ok
        rows = detail['operations']
        assert rows[0]['ok'] and not rows[1]['ok']
        # Both operations moved to the new tool; Face took the chosen preset, Pocket's preset write
        # failed on the read-only feed and is reported as a partial.
        assert good._tool.data['guid'] == 'b' and stuck._tool.data['guid'] == 'b'
        assert good.parameters.itemByName('tool_spindleSpeed').value.value == 8000.0
        assert all(a['status'] == 'set' for a in rows[0]['preset'])
        assert rows[1]['preset'] and any(a['status'] == 'failed' for a in rows[1]['preset'])
        assert 'Tool replaced.' in rows[1]['why'] and 'could not be set' in rows[1]['why']
        # Both operations relinked, so the unused source tool is retired.
        assert 'a' not in [t.data['guid'] for t in shelf.tools]

    def test_a_tool_changed_since_the_preview_is_refused_and_nothing_moves(self, from_json):
        cam, shelf = _world([tool('a')], [('Face', 0)])
        stale = json.loads(shelf.ops[0].tool.toJson())
        stale['description'] = 'Changed since the preview'
        ok, why, _detail = library.replace_operation_tool(
            cam, shelf.ops, tool('b'), stale, self.PRESET_FAST)
        assert not ok and why == library.TOOL_CHANGED
        assert [t.data['guid'] for t in shelf.tools] == ['a'] and from_json == []
