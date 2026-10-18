# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The tool-sync engine's pure core: matching, field-group sync, rpm clamping, machine folders."""

import copy
import importlib.util
import os
import sys
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DIR = os.path.join(REPO_ROOT, 'commands', 'updateTools')
_PKG = 'fetoolsync'


def _load(name):
    if _PKG not in sys.modules:
        package = types.ModuleType(_PKG)
        package.__path__ = [_DIR]
        sys.modules[_PKG] = package
    full = f'{_PKG}.{name}'
    if full not in sys.modules:
        spec = importlib.util.spec_from_file_location(full, os.path.join(_DIR, f'{name}.py'))
        module = importlib.util.module_from_spec(spec)
        sys.modules[full] = module
        spec.loader.exec_module(module)
    return sys.modules[full]


toolrecord, matching, sync, rpm, machines = (_load(n) for n in
                                             ('toolrecord', 'matching', 'sync', 'rpm', 'machines'))

# A real tool's shape (Kern/_Main Library, read live), trimmed.
PRESET = {
    'name': 'Slotting', 'guid': 'p-1', 'n': 9167.32, 'n_ramp': 9167.32, 'v_c': 600.0, 'v_f': 82.506,
    'v_f_plunge': 24.752, 'v_f_ramp': 41.253, 'v_f_leadIn': 82.506, 'f_z': 0.003, 'f_n': 0.0027,
    'expressions': {'tool_feedPerTooth': '.003 in', 'tool_feedPlunge': 'tool_feedCutting*.3',
                    'tool_feedRamp': 'tool_feedCutting*.5', 'tool_surfaceSpeed': '600 fpm'},
}
TOOL = {
    'guid': 'g-1', 'type': 'bull nose end mill', 'unit': 'inches',
    'description': '1/4" 3FL Bull', 'vendor': 'HAAS', 'product-id': '03-3156',
    'product-link': 'https://example/03-3156',
    'geometry': {'DC': 0.25, 'NOF': 3, 'RE': 0.01, 'LCF': 0.375, 'OAL': 4.0, 'LB': 1.5, 'SFDM': 0.25},
    'holder': {'description': 'HSK40E-SF.25', 'guid': 'h-1', 'unit': 'inches', 'gaugeLength': 2.5},
    'post-process': {'number': 78, 'length-offset': 78, 'diameter-offset': 78, 'comment': ''},
    'start-values': {'presets': [PRESET]},
}


def tool(**changes):
    t = copy.deepcopy(TOOL)
    for k, v in changes.items():
        t[k] = v
    return t


class TestMatching:
    def test_every_candidate_is_returned_never_the_last_one_only(self):
        lib = [('a', tool()), ('b', tool(guid='g-2')), ('c', tool(**{'product-id': 'x'}))]
        assert matching.find(tool(), lib, 'product_id') == ['a', 'b']
        assert matching.find(tool(), lib, 'description') == ['a', 'b', 'c']

    def test_empty_keys_never_match(self):
        blank = tool(**{'product-id': '  '})
        assert matching.find(blank, [('a', blank)], 'product_id') == []

    def test_text_keys_ignore_case_and_spacing(self):
        other = tool(description='1/4"  3fl BULL ')
        assert matching.find(tool(), [('a', other)], 'description') == ['a']

    def test_geometry_ignores_lbh_and_units(self):
        metric = tool(unit='millimeters', geometry={'DC': 6.35, 'NOF': 3, 'RE': 0.254, 'LCF': 9.525,
                                                    'OAL': 101.6, 'LB': 50.0, 'SFDM': 6.35})
        assert matching.find(tool(), [('m', metric)], 'geometry') == ['m']
        bigger = tool(geometry=dict(TOOL['geometry'], DC=0.26))
        assert matching.find(tool(), [('b', bigger)], 'geometry') == []

    def test_unknown_method_is_refused(self):
        with pytest.raises(ValueError):
            matching.key(tool(), 'colour')


class TestSync:
    def test_only_ticked_groups_change_and_every_change_is_listed(self):
        source = tool(description='New name', geometry=dict(TOOL['geometry'], LB=2.0, DC=0.25))
        out, changes = sync.apply(tool(), source, ['lbh'])
        assert out['geometry']['LB'] == 2.0 and out['description'] == TOOL['description']
        assert [c['field'] for c in changes] == ['geometry.LB']

    def test_lbh_converts_between_units(self):
        metric_target = tool(unit='millimeters', geometry={'LB': 30.0})
        out, _ = sync.apply(metric_target, tool(), ['lbh'])
        assert out['geometry']['LB'] == pytest.approx(38.1)

    def test_presets_merge_by_name_and_keep_the_target_preset_id(self):
        faster = dict(PRESET, guid='other-id', n=12000.0)
        extra = dict(PRESET, name='Finishing', guid='p-9')
        target = tool()
        target['start-values']['presets'].append(dict(PRESET, name='Target only', guid='p-5'))
        out, changes = sync.apply(target, tool(**{'start-values': {'presets': [faster, extra]}}),
                                  ['presets'])
        by_name = {p['name']: p for p in out['start-values']['presets']}
        assert by_name['Slotting']['n'] == 12000.0 and by_name['Slotting']['guid'] == 'p-1'
        assert 'Finishing' in by_name and 'Target only' in by_name
        assert {c['field'] for c in changes} == {'preset Slotting', 'preset Finishing'}

    def test_presets_across_units_are_refused(self):
        with pytest.raises(sync.SyncRefused):
            sync.apply(tool(unit='millimeters'), tool(), ['presets'])

    def test_inputs_are_not_mutated(self):
        target, source = tool(), tool(description='x')
        sync.apply(target, source, list(sync.GROUPS))
        assert target == TOOL and source['description'] == 'x'


class TestRpmClamp:
    def test_under_the_cap_is_untouched(self):
        assert rpm.clamp_preset(PRESET, 10000)[1] is None

    def test_clamp_scales_feeds_and_keeps_chip_load(self):
        out, change = rpm.clamp_preset(PRESET, 6000)
        s = 6000 / 9167.32
        assert out['n'] == 6000 and out['n_ramp'] == 6000
        assert out['v_f'] == pytest.approx(82.506 * s)
        assert out['v_f_plunge'] == pytest.approx(24.752 * s)
        assert out['f_z'] == PRESET['f_z'] and out['f_n'] == PRESET['f_n']
        assert out['v_f'] / (out['n'] * 3) == pytest.approx(PRESET['v_f'] / (PRESET['n'] * 3))
        assert change['scale'] == pytest.approx(s)

    def test_typed_surface_speed_is_rewritten_so_fusion_cannot_undo_the_clamp(self):
        out, change = rpm.clamp_preset(PRESET, 6000)
        e = out['expressions']
        assert rpm.literal(e['tool_surfaceSpeed'])[0] == pytest.approx(600 * 6000 / 9167.32, rel=1e-5)
        assert rpm.literal(e['tool_surfaceSpeed'])[1] == 'fpm'
        # relative and per-tooth expressions already follow the clamp and are left alone
        assert e['tool_feedPlunge'] == 'tool_feedCutting*.3'
        assert e['tool_feedPerTooth'] == '.003 in'
        assert set(change['expressions']) == {'tool_surfaceSpeed'}

    def test_a_typed_spindle_speed_becomes_the_cap(self):
        preset = dict(PRESET, expressions={'tool_spindleSpeed': '9167', 'tool_feedCutting': '40 in/min'})
        out, _ = rpm.clamp_preset(preset, 6000)
        assert out['expressions']['tool_spindleSpeed'] == '6000'
        assert rpm.literal(out['expressions']['tool_feedCutting'])[0] == pytest.approx(40 * 6000 / 9167.32, rel=1e-5)

    def test_clamp_tool_reports_each_clamped_preset(self):
        t = tool()
        t['start-values']['presets'].append(dict(PRESET, name='Slow', n=3000.0))
        out, changes = rpm.clamp_tool(t, 6000)
        assert [c['name'] for c in changes] == ['Slotting']
        assert out['start-values']['presets'][1]['n'] == 3000.0

    def test_literal_parsing(self):
        assert rpm.literal('600 fpm') == (600.0, 'fpm')
        assert rpm.literal('82.5in/min') == (82.5, 'in/min')
        assert rpm.literal('tool_feedCutting*.3') is None


class TestMachines:
    def test_machine_is_the_first_folder_under_the_hub(self):
        assert machines.machine_of('hub://P3D Creations/Kern/Fraisa.hub') == \
            ('hub://P3D Creations/Kern', 'Kern')
        assert machines.machine_of('hub://P3D Creations/UMC500/Drills and Taps/Taps - All.hub') == \
            ('hub://P3D Creations/UMC500', 'UMC500')

    def test_root_level_libraries_have_no_machine(self):
        assert machines.machine_of('hub://P3D Creations/Loose.hub') is None
        assert machines.machine_of('toollibraryroot://Local/Library') is None
        assert machines.machine_of('cloud://API-TEST DELETE ME') is None

    def test_rpm_cap_reads_zero_as_no_cap(self):
        key = machines.rpm_key('hub://H/Kern')
        assert machines.rpm_cap({key: {'default': 0}}, 'hub://H/Kern') is None
        assert machines.rpm_cap({key: {'default': 24000}}, 'hub://H/Kern') == 24000.0
        assert machines.rpm_cap({}, 'hub://H/Kern') is None


plan = _load('plan')


def _lib_tool(**changes):
    t = tool(**changes)
    t['guid'] = changes.get('guid', 'lib-1')
    return t


class TestPlanPull:
    def test_single_match_is_chosen_and_previewed(self):
        ops = [{'ref': 'op1', 'name': 'Face', 'tool': tool(), 'preset': 'Slotting'},
               {'ref': 'op2', 'name': 'Pocket', 'tool': tool(), 'preset': 'Finishing'}]
        lib = [(0, _lib_tool(description=TOOL['description'], geometry=dict(TOOL['geometry'], LB=1.75)))]
        rows = plan.plan_pull(ops, lib, 'description', ['lbh'])
        assert len(rows) == 1
        row = rows[0]
        assert row['status'] == 'match' and row['chosen'] == 0
        assert [op['name'] for op in row['operations']] == ['Face', 'Pocket']
        assert row['after']['geometry']['LB'] == 1.75
        assert row['presets_missing'] == ['Finishing']      # the library tool has no such preset

    def test_several_matches_are_ambiguous_not_guessed(self):
        lib = [(0, _lib_tool()), (1, _lib_tool(guid='lib-2'))]
        rows = plan.plan_pull([{'ref': 'o', 'name': 'x', 'tool': tool(), 'preset': ''}], lib,
                              'product_id', ['lbh'])
        assert rows[0]['status'] == 'ambiguous' and rows[0]['candidates'] == [0, 1]
        assert rows[0]['chosen'] is None and rows[0]['after'] is None
        plan.choose(rows[0], 1, lib[1][1], ['lbh'])
        assert rows[0]['status'] == 'match' and rows[0]['chosen'] == 1

    def test_a_toolless_operation_is_reported_and_the_rest_still_planned(self):
        ops = [{'ref': 'bare', 'name': 'Probe', 'tool': None, 'preset': ''},
               {'ref': 'op', 'name': 'Face', 'tool': tool(), 'preset': ''}]
        rows = plan.plan_pull(ops, [(0, _lib_tool())], 'product_id', ['lbh'])
        assert [r['status'] for r in rows] == ['no_tool', 'match']
        assert rows[0]['operations'][0]['name'] == 'Probe'

    def test_index_zero_library_tool_is_a_real_match(self):
        rows = plan.plan_pull([{'ref': 'o', 'name': 'x', 'tool': tool(), 'preset': 'Slotting'}],
                              [(0, _lib_tool(guid='g-1'))], 'guid', ['presets'])
        assert rows[0]['status'] == 'match' and rows[0]['chosen'] == 0
        assert rows[0]['presets_missing'] == []

    def test_no_match_is_reported(self):
        rows = plan.plan_pull([{'ref': 'o', 'name': 'x', 'tool': tool(), 'preset': ''}], [],
                              'guid', ['lbh'])
        assert rows[0]['status'] == 'none'


class TestPlanPush:
    def test_every_match_in_every_library_is_a_row_with_rpm_clamp(self):
        doc = tool(description='Renamed')
        kern = {'url': 'hub://H/Kern/Main.hub', 'tools': [(0, _lib_tool()), (1, _lib_tool(guid='lib-2'))]}
        loose = {'url': 'hub://H/Loose.hub', 'tools': [(0, _lib_tool(guid='lib-3'))]}
        settings = {machines.rpm_key('hub://H/Kern'): {'default': 6000}}
        rows = plan.plan_push(doc, [kern, loose], 'product_id', ['name', 'presets'], settings)
        assert [(r['url'], r['index']) for r in rows] == [(kern['url'], 0), (kern['url'], 1),
                                                          (loose['url'], 0)]
        assert all(r['enabled'] for r in rows)
        assert rows[0]['after']['description'] == 'Renamed'
        assert rows[0]['rpm_cap'] == 6000 and rows[0]['after']['start-values']['presets'][0]['n'] == 6000
        assert rows[0]['rpm_changes'][0]['name'] == 'Slotting'
        assert rows[2]['rpm_cap'] is None and rows[2]['rpm_changes'] == []

    def test_a_refused_group_marks_the_row_instead_of_writing_it(self):
        metric = _lib_tool(unit='millimeters')
        rows = plan.plan_push(tool(), [{'url': 'hub://H/K/L.hub', 'tools': [(0, metric)]}],
                              'description', ['presets'], {})
        assert rows[0]['after'] is None and 'untick Presets' in rows[0]['refused']


class TestRpmAudit:
    def test_only_capped_machines_and_only_changed_tools(self):
        settings = {machines.rpm_key('hub://H/Kern'): {'default': 6000}}
        slow = _lib_tool(guid='slow')
        slow['start-values']['presets'][0]['n'] = 3000
        libs = [{'url': 'hub://H/Kern/A.hub', 'tools': [(0, _lib_tool()), (1, slow)]},
                {'url': 'hub://H/UMC500/B.hub', 'tools': [(0, _lib_tool(guid='u'))]}]
        rows = plan.plan_rpm_audit(libs, settings)
        assert [(r['url'], r['index']) for r in rows] == [('hub://H/Kern/A.hub', 0)]


class TestPresetFromOperation:
    def test_inch_tool_values_convert_from_internal_units(self):
        values = {'tool_spindleSpeed': 8000.0, 'tool_surfaceSpeed': 182880.0,   # 600 fpm
                  'tool_feedCutting': 2095.5, 'tool_feedPlunge': 628.65,        # 82.5 / 24.75 ipm
                  'tool_feedPerTooth': 0.0762, 'tool_coolant': 'flood'}
        expressions = {'tool_surfaceSpeed': '600 fpm', 'tool_feedPerTooth': '.003 in',
                       'tool_coolant': "'flood'"}
        p = plan.preset_from_operation(PRESET, values, expressions, 'inches')
        assert p['name'] == 'Slotting' and p['guid'] == 'p-1'
        assert p['n'] == 8000 and p['v_c'] == pytest.approx(600)
        assert p['v_f'] == pytest.approx(82.5) and p['v_f_plunge'] == pytest.approx(24.75)
        assert p['f_z'] == pytest.approx(0.003) and p['tool-coolant'] == 'flood'
        assert p['expressions'] == {'tool_surfaceSpeed': '600 fpm', 'tool_feedPerTooth': '.003 in'}

    def test_mm_tool_surface_speed_is_m_per_min(self):
        p = plan.preset_from_operation({'name': 'x'}, {'tool_surfaceSpeed': 125000.0,
                                                        'tool_feedCutting': 800.0}, {}, 'millimeters')
        assert p['v_c'] == pytest.approx(125) and p['v_f'] == 800


review_page = _load('review_page')


class TestReviewPage:
    def test_page_carries_rows_changes_and_candidates(self):
        rows = [{'id': '0', 'title': 'Tool A', 'tags': [('used by Face', '')],
                 'before': {'summary': toolrecord.summarize(tool()), 'svg': '<svg></svg>'},
                 'after': {'summary': toolrecord.summarize(tool(description='B')), 'svg': ''},
                 'changes': [{'group': 'name', 'field': 'description', 'before': 'A', 'after': 'B'}],
                 'rpm_changes': [{'name': 'Slotting', 'rpm_before': 9000, 'rpm_after': 6000,
                                  'scale': 0.667, 'feed_before': 82.5, 'feed_after': 55.0,
                                  'expressions': {'tool_surfaceSpeed': ('600 fpm', '400 fpm')}}],
                 'candidates': [('3', 'Lib tool 3')], 'enabled': False}]
        page = review_page.render('Pull', 'sub', rows)
        assert '<b>Tool A</b>' in page and 'used by Face' in page
        assert 'description' in page and '>A<' in page and '>B<' in page
        assert '6000 rpm' in page and '600 fpm' in page and '400 fpm' in page
        assert 'name="pick-0" value="3"' in page
        assert 'class="row off"' in page                   # disabled row starts unticked
        assert '<script>' in page and 'fusionSendData' in page

    def test_decisions_round_trip(self):
        got = review_page.decisions_from('{"action":"apply","rows":[{"id":"0","enabled":false,'
                                         '"chosen":"3"},{"id":"doc","enabled":true,"chosen":null}]}')
        assert got == {'0': (False, '3'), 'doc': (True, None)}
        assert review_page.decisions_from('') == {}

    def test_html_escapes_tool_text(self):
        rows = [{'id': '0', 'title': '<b>x</b>', 'tags': [], 'before': {'summary': None, 'svg': ''},
                 'after': None, 'changes': [], 'rpm_changes': [], 'candidates': [], 'enabled': True}]
        assert '&lt;b&gt;x&lt;/b&gt;' in review_page.render('t', 's', rows)
