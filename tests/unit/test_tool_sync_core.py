# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The tool-sync engine's pure core: matching, field-group sync, rpm clamping, machine folders, plans."""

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


toolrecord, matching, sync, rpm, machines, plan = (
    _load(n) for n in ('toolrecord', 'matching', 'sync', 'rpm', 'machines', 'plan'))

# A synthetic inch bull-nose end mill in the shape Tool.toJson() returns.
PRESET = {
    'name': 'Slotting', 'guid': 'p-1', 'n': 9167.32, 'n_ramp': 9167.32, 'v_c': 600.0, 'v_f': 82.506,
    'v_f_plunge': 24.752, 'v_f_ramp': 41.253, 'v_f_leadIn': 82.506, 'f_z': 0.003, 'f_n': 0.0027,
    'expressions': {'tool_feedPerTooth': '.003 in', 'tool_feedPlunge': 'tool_feedCutting*.3',
                    'tool_feedRamp': 'tool_feedCutting*.5', 'tool_surfaceSpeed': '600 fpm'},
}
TOOL = {
    'guid': 'g-1', 'type': 'bull nose end mill', 'unit': 'inches',
    'description': '1/4" 3FL Bull', 'vendor': 'ACME', 'product-id': 'AC-3156',
    'product-link': 'https://example.invalid/AC-3156',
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


def _lib_tool(**changes):
    t = tool(**changes)
    t['guid'] = changes.get('guid', 'lib-1')
    return t


def _metric_twin(**changes):
    """The library tool as a mm tool: the same cutter, so the matcher still pairs it."""
    geometry = {k: v * 25.4 if k in toolrecord.LENGTH_KEYS else v
                for k, v in TOOL['geometry'].items()}
    return _lib_tool(unit='millimeters', geometry=geometry, **changes)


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

    def test_geometry_ignores_the_tip_diameter_a_library_save_fills_in(self):
        document = tool(geometry=dict(TOOL['geometry'], **{'tip-diameter': 0}))
        saved = tool(geometry=dict(TOOL['geometry'], **{'tip-diameter': 0.25,
                                                        'shoulder-diameter': 0.25}))
        assert matching.find(document, [('lib', saved)], 'geometry') == ['lib']

    def test_a_document_copy_with_a_new_guid_is_found_by_product_id_not_guid(self):
        library_original = _lib_tool(guid='lib-guid')
        document_copy = tool(guid='doc-guid')
        assert matching.find(document_copy, [(0, library_original)], 'guid') == []
        assert matching.find(document_copy, [(0, library_original)], 'product_id') == [0]
        assert matching.DEFAULT_METHOD == 'auto'

    def test_a_settings_value_with_an_earlier_label_still_names_its_method(self):
        stored = ['Product ID', 'Description (name)', 'Geometry', 'Tool number',
                  'Same library copy (guid)']
        assert matching.method_from_label('Description', stored) == 'description'
        assert matching.method_from_label('Description (name)', stored) == 'description'
        assert matching.method_from_label('Same library copy (guid)', stored) == 'guid'
        assert matching.method_from_label('Description (name)', stored[:4]) == matching.DEFAULT_METHOD
        assert matching.method_from_label('nonsense', stored) == matching.DEFAULT_METHOD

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

    def test_float_noise_is_not_a_change(self):
        target = tool(geometry=dict(TOOL['geometry'], assemblyGaugeLength=59.38))
        source = tool(geometry=dict(TOOL['geometry'], assemblyGaugeLength=59.379999999999995))
        _out, changes = sync.apply(target, source, ['geometry'])
        assert changes == []
        _out, changes = sync.apply(target, tool(geometry=dict(TOOL['geometry'],
                                                              assemblyGaugeLength=59.4)), ['geometry'])
        assert [c['field'] for c in changes] == ['geometry.assemblyGaugeLength']

    def test_same_value_tolerance_is_relative_with_an_absolute_floor(self):
        assert sync.same_value(34000.0, 34000.00001)
        assert not sync.same_value(34000.0, 34001.0)
        assert sync.same_value(0.0, 1e-12) and not sync.same_value(0.0, 1e-6)
        assert sync.same_value({'a': [1.0, 'x']}, {'a': [1.0000000001, 'x']})
        assert not sync.same_value(True, 1)

    def test_number_is_off_by_default_both_ways_and_name_on(self):
        for direction in ('pull', 'push'):
            assert 'number' not in sync.DEFAULT_GROUPS[direction]
            assert 'name' in sync.DEFAULT_GROUPS[direction]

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
        assert {c['field'] for c in changes} == {'preset Slotting / n', 'preset Finishing'}

    def test_presets_merge_by_the_name_save_preset_finds_spacing_aside(self):
        target = [dict(PRESET, name='Slotting  Fast', guid='p-7')]
        merged, _changes = sync.merge_presets(target, [dict(PRESET, name=' slotting fast', n=1.0)])
        assert len(merged) == 1 and merged[0]['guid'] == 'p-7' and merged[0]['n'] == 1.0

    def test_a_preset_change_names_each_differing_key_even_when_rpm_and_feed_agree(self):
        source = dict(PRESET, f_z=0.004, expressions=dict(PRESET['expressions'],
                                                          tool_feedPerTooth='.004 in'))
        _out, changes = sync.apply(tool(), tool(**{'start-values': {'presets': [source]}}),
                                   ['presets'])
        rows = {c['field']: (c['before'], c['after']) for c in changes}
        assert rows == {'preset Slotting / f_z': (0.003, 0.004),
                        'preset Slotting / expression tool_feedPerTooth': ('.003 in', '.004 in')}

    @pytest.mark.parametrize('source_expressions, written', [
        ({'tool_description': "'Datron 8mm'"}, {'tool_description': "'Datron 8mm'"}),
        (None, None),
    ])
    def test_a_changed_name_takes_the_sources_expression_or_drops_the_stale_one(
            self, source_expressions, written):
        target = tool(description='Datron 8mm 17mm LOC',
                      expressions={'tool_description': "'Datron 8mm 17mm LOC'"})
        out, changes = sync.apply(target, tool(description='Datron 8mm',
                                               expressions=source_expressions), ['name'])
        assert out.get('expressions') == written      # an emptied dict leaves no key (Fusion files none)
        assert [c['field'] for c in changes] == ['description']

    def test_only_the_expressions_of_changed_fields_move(self):
        held = {'tool_description': "'1/4\" 3FL Bull'", 'tool_bodyLength': '1.5 in',
                'tool_fluteLength': '.375 in', 'tool_productId': "'AC-3156'"}
        source = tool(geometry=dict(TOOL['geometry'], LB=2.0),
                      expressions={'tool_bodyLength': '2 in', 'tool_fluteLength': '.5 in'})
        out, _changes = sync.apply(tool(expressions=held), source, ['lbh', 'name', 'description'])
        assert out['expressions'] == dict(held, tool_bodyLength='2 in')

    def test_a_length_expression_is_not_carried_between_units(self):
        source = _metric_twin(expressions={'tool_bodyLength': '50 mm'})
        source['geometry']['LB'] = 50.0
        out, _changes = sync.apply(tool(expressions={'tool_bodyLength': '1.5 in'}), source,
                                   ['lbh'])
        assert 'expressions' not in out and out['geometry']['LB'] == pytest.approx(50.0 / 25.4)

    def test_a_rederived_preset_value_alone_is_no_change_and_keeps_the_target_value(self):
        source = dict(PRESET, v_c=612.0, f_n=0.0031, v_f_transition=90.0)
        target = tool(**{'start-values': {'presets': [dict(PRESET, v_f_transition=82.506)]}})
        out, changes = sync.apply(target, tool(**{'start-values': {'presets': [source]}}),
                                  ['presets'])
        assert changes == []
        (kept,) = toolrecord.presets(out)
        assert (kept['v_c'], kept['f_n'], kept['v_f_transition']) == (600.0, 0.0027, 82.506)

    @pytest.mark.parametrize('driver', ['n', 'v_f'])
    def test_a_rederived_value_travels_when_spindle_speed_or_feed_differs(self, driver):
        source = dict(PRESET, v_c=612.0, **{driver: PRESET[driver] * 1.02})
        out, changes = sync.apply(tool(), tool(**{'start-values': {'presets': [source]}}),
                                  ['presets'])
        assert {c['field'] for c in changes} == {f'preset Slotting / {driver}',
                                                 'preset Slotting / v_c'}
        assert toolrecord.presets(out)[0]['v_c'] == 612.0

    def test_presets_across_units_are_refused(self):
        with pytest.raises(sync.SyncRefused):
            sync.apply(tool(unit='millimeters'), tool(), ['presets'])

    def test_preview_per_group_is_the_same_as_applying_them_together(self):
        source = tool(description='Renamed', vendor='Other',
                      geometry=dict(TOOL['geometry'], LB=2.0, LCF=0.5),
                      holder={'description': 'Other holder', 'unit': 'inches', 'gaugeLength': 3},
                      **{'start-values': {'presets': [dict(PRESET, n=12000.0)]}})
        by_group, refused = sync.preview(tool(), source)
        assert refused == {}
        together = sync.apply(tool(), source, list(sync.GROUPS))[1]
        flat = [c for g in sync.GROUPS for c in by_group[g]]
        key = lambda c: (c['group'], c['field'])
        assert sorted(flat, key=key) == sorted(together, key=key)
        assert {c['group'] for c in flat} == {'lbh', 'geometry', 'holder', 'name', 'description',
                                              'presets'}

    def test_preview_reports_a_refused_group_and_keeps_the_others(self):
        by_group, refused = sync.preview(tool(unit='millimeters', geometry={'LB': 10.0}), tool())
        assert set(refused) == {'presets'} and 'Clear Presets.' in refused['presets']
        assert [c['field'] for c in by_group['lbh']] == ['geometry.LB']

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
        assert rpm.literal('34000.') == (34000.0, '')
        assert rpm.literal('tool_feedCutting*.3') is None


class TestMachines:
    def test_machine_is_the_first_folder_under_the_hub(self):
        assert machines.machine_of('hub://Shop Hub/Kern/Fraisa.hub') == ('hub://Shop Hub/Kern', 'Kern')
        assert machines.machine_of('hub://Shop Hub/UMC500/Drills and Taps/Taps - All.hub') == \
            ('hub://Shop Hub/UMC500', 'UMC500')

    def test_root_level_libraries_have_no_machine(self):
        assert machines.machine_of('hub://Shop Hub/Loose.hub') is None
        assert machines.machine_of('toollibraryroot://Local/Library') is None
        assert machines.machine_of('cloud://Scratch library') is None

    def test_rpm_cap_reads_zero_as_no_cap(self):
        key = machines.rpm_key('hub://H/Kern')
        assert machines.rpm_cap({key: {'default': 0}}, 'hub://H/Kern') is None
        assert machines.rpm_cap({key: {'default': 24000}}, 'hub://H/Kern') == 24000.0
        assert machines.rpm_cap({}, 'hub://H/Kern') is None

    def test_settings_rows_are_labelled_by_folder_name_alone(self):
        # The section heading names the setting; the stored label is the tooltip.
        stored = {machines.rpm_key('hub://H/Kern'): machines.rpm_row('Kern'),
                  machines.rpm_key('hub://H/KIA%20Lathe'): machines.rpm_row('KIA%20Lathe'),
                  machines.rpm_key('hub://H/datron'): {'label': 'datron max RPM', 'default': 0},
                  machines.match_key('hub://H/Kern'): machines.match_row('Kern'),
                  'match_method': {'default': 'x'}}
        assert machines.rpm_row('Kern')['label'] == \
            'Maximum spindle speed for the Kern folder, in rpm. 0 = no limit.'
        assert [label for _k, label in machines.section_items(stored, machines.RPM_KEY_PREFIX)] == \
            ['datron', 'Kern', 'KIA Lathe']
        assert machines.section_items(stored, machines.MATCH_KEY_PREFIX) == \
            [(machines.match_key('hub://H/Kern'), 'Kern')]

    def test_relabel_gives_stored_rows_the_current_tooltip_and_leaves_values(self):
        stored = {machines.rpm_key('hub://H/KIA%20Lathe'): {'label': 'KIA Lathe max RPM',
                                                           'default': 24000},
                  machines.match_key('hub://H/Kern'): {'label': 'old', 'default': 'kmc'},
                  'match_method': {'label': 'Match tools by', 'default': 'x'}}
        assert machines.relabel(stored) is True
        assert stored[machines.rpm_key('hub://H/KIA%20Lathe')] == {
            'label': machines.rpm_label('KIA Lathe'), 'default': 24000}
        assert stored[machines.match_key('hub://H/Kern')] == {
            'label': machines.match_label('Kern'), 'default': 'kmc'}
        assert stored['match_method']['label'] == 'Match tools by'
        assert machines.relabel(stored) is False

    def test_match_rows_are_blank_text_and_only_non_blank_ones_override(self):
        row = machines.match_row('Kern')
        assert (row['type'], row['default']) == ('text', '')
        stored = {machines.match_key('hub://H/Kern'): dict(row, default=' Micro HD, Evo '),
                  machines.match_key('hub://H/Datron'): row,
                  machines.match_key('hub://H/UMC'): dict(row, default='  '),
                  machines.rpm_key('hub://H/Kern'): {'default': 'not a match row'}}
        assert machines.match_overrides(stored) == {'hub://H/Kern': ' Micro HD, Evo '}
        assert machines.override_terms(' Micro HD, ,Evo ') == [('Micro HD', 'microhd'), ('Evo', 'evo')]


SHOP = [('hub://P/Datron', 'Datron'), ('hub://P/Kern', 'Kern'), ('hub://P/UMC500', 'UMC500'),
        ('hub://P/KIA%20Lathe', 'KIA Lathe'), ('hub://P/All Tools', 'All Tools'),
        ('hub://P/zDev', 'zDev')]


def _best(machine, folders=SHOP, overrides=None):
    return [m for m, _s, _w in machines.confident(machines.suggest_machines(machine, folders,
                                                                             overrides))]


class TestSuggestMachines:
    def test_exact_model_name_is_the_top_match(self):
        ranked = machines.suggest_machines({'vendor': 'Haas', 'model': 'UMC500', 'description': ''},
                                           SHOP)
        assert ranked[0][:2] == ('hub://P/UMC500', machines.EQUAL_SCORE)
        assert 'model' in ranked[0][2]

    def test_case_spaces_and_punctuation_do_not_matter(self):
        assert _best({'vendor': 'HAAS', 'model': 'umc-500 ', 'description': ''}) == ['hub://P/UMC500']
        assert _best({'vendor': '', 'model': 'Datron M8-Cube', 'description': ''},
                     [('a', 'datron m8cube'), ('b', 'Kern')]) == ['a']

    def test_folder_named_in_the_description_matches(self):
        machine = {'vendor': '', 'model': '', 'description': 'Kern Micro HD 5-axis'}
        ranked = machines.suggest_machines(machine, SHOP)
        assert ranked[0][:2] == ('hub://P/Kern', machines.DESCRIPTION_SCORE)
        assert _best(machine) == ['hub://P/Kern']

    def test_the_user_shop_case_vendor_only_is_confident(self):
        # setup.machine on a Datron M8Cube reads vendor 'Datron', model 'M8Cube' (to verify live)
        ranked = machines.suggest_machines({'vendor': 'Datron', 'model': 'M8Cube',
                                            'description': ''}, SHOP)
        assert [r[0] for r in ranked] == ['hub://P/Datron']
        assert machines.VENDOR_SCORE >= machines.CONFIDENT_SCORE
        assert _best({'vendor': 'KIA', 'model': 'KL-200', 'description': ''}) == ['hub://P/KIA%20Lathe']

    def test_the_model_tells_two_folders_of_one_vendor_apart(self):
        folders = [('a', 'Datron Neo'), ('b', 'Datron M8')]
        assert _best({'vendor': 'Datron', 'model': 'M8Cube', 'description': ''}, folders) == ['b']

    def test_no_match_suggests_nothing(self):
        assert _best({'vendor': 'Generic', 'model': '3-axis mill', 'description': ''}) == []
        assert machines.suggest_machines(None, SHOP) == []
        assert machines.suggest_machines({'vendor': ' ', 'model': '', 'description': ''}, SHOP) == []

    def test_a_short_name_is_not_found_inside_a_longer_one(self):
        # "X5" inside "MAX5" would be a coincidence, not a match.
        assert _best({'vendor': '', 'model': 'MAX5', 'description': ''}, [('x', 'X5')]) == []

    def test_a_near_miss_spelling_is_fuzzy_but_still_confident(self):
        ranked = machines.suggest_machines({'vendor': 'Kearn', 'model': '', 'description': ''}, SHOP)
        assert ranked[0][0] == 'hub://P/Kern'
        assert machines.CONFIDENT_SCORE <= ranked[0][1] < machines.VENDOR_SCORE

    def test_an_override_wins_and_turns_off_that_folders_automatic_match(self):
        machine = {'vendor': 'Datron', 'model': 'M8Cube', 'description': ''}
        overrides = {'hub://P/zDev': 'm8 cube, neo'}
        ranked = machines.suggest_machines(machine, SHOP, overrides)
        assert ranked[0] == ('hub://P/zDev', machines.OVERRIDE_SCORE,
                             'the machine contains the match term "m8 cube"')
        assert _best(machine, overrides=overrides) == ['hub://P/zDev']
        # A term that does not match silences a false automatic match.
        assert _best(machine, overrides={'hub://P/Datron': 'Neo'}) == []

    def test_a_term_too_short_to_mean_anything_is_ignored(self):
        machine = {'vendor': 'Haas', 'model': 'VF-5', 'description': ''}
        assert machines.override_terms('5, x, VF-5') == [('VF-5', 'vf5')]
        assert _best(machine, overrides={'hub://P/zDev': '5'}) == []
        assert _best({'vendor': 'Datron', 'model': 'M8', 'description': ''},
                     overrides={'hub://P/Datron': '8'}) == ['hub://P/Datron']   # automatic again

    def test_ties_keep_every_tied_folder_in_name_order(self):
        folders = [('hub://B/Kern', 'Kern'), ('hub://A/kern', 'kern'), ('hub://A/Datron', 'Datron')]
        best = _best({'vendor': 'Kern', 'model': '', 'description': ''}, folders)
        assert best == ['hub://A/kern', 'hub://B/Kern']
        assert machines.confident([('a', 0.6, 'guess')]) == []


class TestPlanPull:
    def test_single_match_is_chosen_with_changes_by_group(self):
        ops = [{'ref': 'op1', 'name': 'Face', 'tool': tool(), 'preset': 'Slotting'},
               {'ref': 'op2', 'name': 'Pocket', 'tool': tool(), 'preset': 'Finishing'}]
        lib = [(0, _lib_tool(geometry=dict(TOOL['geometry'], LB=1.75)))]
        rows = plan.plan_pull(ops, lib, 'description')
        assert len(rows) == 1
        row = rows[0]
        assert row['status'] == 'match' and row['chosen'] == 0
        assert [op['name'] for op in row['operations']] == ['Face', 'Pocket']
        cand = row['candidates'][0]
        assert [c['field'] for c in cand['changes']['lbh']] == ['geometry.LB']
        assert cand['changes']['name'] == [] and cand['refused'] == {}
        assert cand['presets_missing'] == ['Finishing']
        after, why = plan.resolve_pull(row, 0, ['lbh'])
        assert why == '' and after['geometry']['LB'] == 1.75 and after['guid'] == 'g-1'

    def test_several_matches_are_ambiguous_not_guessed(self):
        lib = [(0, _lib_tool()), (1, _lib_tool(guid='lib-2', geometry=dict(TOOL['geometry'], LB=9)))]
        rows = plan.plan_pull([{'ref': 'o', 'name': 'x', 'tool': tool(), 'preset': ''}], lib,
                              'product_id')
        assert rows[0]['status'] == 'ambiguous' and rows[0]['chosen'] is None
        assert [c['ref'] for c in rows[0]['candidates']] == [0, 1]
        after, _ = plan.resolve_pull(rows[0], '1', ['lbh'])
        assert after['geometry']['LB'] == 9

    def test_resolving_a_ref_that_is_not_a_candidate_is_refused(self):
        rows = plan.plan_pull([{'ref': 'o', 'name': 'x', 'tool': tool(), 'preset': ''}],
                              [(0, _lib_tool())], 'product_id')
        after, why = plan.resolve_pull(rows[0], 5, ['lbh'])
        assert after is None and why.endswith('Select Preview again.')

    def test_resolving_with_a_refused_group_ticked_is_refused(self):
        metric = _metric_twin()
        rows = plan.plan_pull([{'ref': 'o', 'name': 'x', 'tool': tool(), 'preset': ''}],
                              [(0, metric)], 'product_id')
        after, why = plan.resolve_pull(rows[0], 0, ['lbh', 'presets'])
        assert after is None and 'Clear Presets.' in why
        assert plan.resolve_pull(rows[0], 0, ['lbh'])[0] is not None

    def test_a_toolless_operation_is_reported_and_the_rest_still_planned(self):
        ops = [{'ref': 'bare', 'name': 'Probe', 'tool': None, 'preset': ''},
               {'ref': 'op', 'name': 'Face', 'tool': tool(), 'preset': ''}]
        rows = plan.plan_pull(ops, [(0, _lib_tool())], 'product_id')
        assert [r['status'] for r in rows] == ['no_tool', 'match']
        assert rows[0]['operations'][0]['name'] == 'Probe'

    def test_index_zero_library_tool_is_a_real_match(self):
        rows = plan.plan_pull([{'ref': 'o', 'name': 'x', 'tool': tool(), 'preset': 'Slotting'}],
                              [(0, _lib_tool(guid='g-1'))], 'guid')
        assert rows[0]['status'] == 'match' and rows[0]['chosen'] == 0

    def test_no_match_is_reported(self):
        rows = plan.plan_pull([{'ref': 'o', 'name': 'x', 'tool': tool(), 'preset': ''}], [], 'guid')
        assert rows[0]['status'] == 'none' and rows[0]['candidates'] == []


class TestPlanPush:
    def test_every_match_in_every_library_is_a_candidate_with_rpm_clamp(self):
        doc = tool(description='Renamed')
        kern = {'url': 'hub://H/Kern/Main.hub', 'tools': [(0, _lib_tool()), (1, _lib_tool(guid='lib-2'))]}
        loose = {'url': 'hub://H/Loose.hub', 'tools': [(0, _lib_tool(guid='lib-3'))]}
        settings = {machines.rpm_key('hub://H/Kern'): {'default': 6000}}
        rows = plan.plan_push(doc, [kern, loose], 'product_id', settings)
        assert [(r['url'], r['index']) for r in rows] == [(kern['url'], 0), (kern['url'], 1),
                                                          (loose['url'], 0)]
        # Two equal candidates in Kern: neither is checked; Loose holds one clear match.
        assert [r['enabled'] for r in rows] == [False, False, True]
        assert {r['tier'] for r in rows} == {'certain'}
        assert [c['after'] for c in rows[0]['changes']['name']] == ['Renamed']
        assert rows[0]['rpm_cap'] == 6000
        assert [c['name'] for c in rows[0]['rpm_changes']['with_presets']] == ['Slotting']
        assert rows[2]['rpm_cap'] is None and rows[2]['rpm_changes']['with_presets'] == []
        after, _ = plan.resolve_push(rows[0], doc, ['name', 'presets'])
        assert after['description'] == 'Renamed'
        assert after['start-values']['presets'][0]['n'] == 6000

    def test_clamps_follow_the_presets_tick(self):
        doc = tool(**{'start-values': {'presets': [dict(PRESET, n=5000.0)]}})
        lib = {'url': 'hub://H/Kern/Main.hub', 'tools': [(0, _lib_tool())]}   # library at 9167 rpm
        settings = {machines.rpm_key('hub://H/Kern'): {'default': 6000}}
        row = plan.plan_push(doc, [lib], 'product_id', settings)[0]
        assert row['rpm_changes']['with_presets'] == []          # the pushed 5000 rpm fits
        assert [c['name'] for c in row['rpm_changes']['without_presets']] == ['Slotting']
        kept, _ = plan.resolve_push(row, doc, ['lbh'])
        assert kept['start-values']['presets'][0]['n'] == 6000   # the library's own preset clamped
        pushed, _ = plan.resolve_push(row, doc, ['presets'])
        assert pushed['start-values']['presets'][0]['n'] == 5000

    def test_a_refused_group_is_marked_and_resolving_it_is_refused(self):
        metric = _metric_twin()
        row = plan.plan_push(tool(), [{'url': 'hub://H/K/L.hub', 'tools': [(0, metric)]}],
                             'description', {})[0]
        assert 'Clear Presets.' in row['refused']['presets']
        assert plan.resolve_push(row, tool(), ['presets'])[0] is None
        assert plan.resolve_push(row, tool(), ['lbh'])[0] is not None

    def test_a_source_level_presets_refusal_reaches_every_candidate(self):
        row = plan.plan_push(tool(), [{'url': 'hub://H/K/L.hub', 'tools': [(0, _lib_tool())]}],
                             'product_id', {}, presets_refused='two operations disagree')[0]
        assert row['refused'] == {'presets': 'two operations disagree'}
        assert 'presets' not in row['changes']
        assert plan.resolve_push(row, tool(), ['presets']) == (None, 'two operations disagree')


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
                  'tool_feedPerTooth': 0.00762, 'tool_coolant': 'flood',         # 0.003 in, in cm
                  'tool_feedRetract': 2540.0}                                    # 100 ipm
        expressions = {'tool_surfaceSpeed': '600 fpm', 'tool_feedPerTooth': '.003 in',
                       'tool_coolant': "'flood'"}
        p = plan.preset_from_operation(PRESET, values, expressions, 'inches')
        assert p['name'] == 'Slotting' and p['guid'] == 'p-1'
        assert p['n'] == 8000 and p['v_c'] == pytest.approx(600)
        assert p['v_f'] == pytest.approx(82.5) and p['v_f_plunge'] == pytest.approx(24.75)
        assert 'v_f_retract' not in p                  # a preset has no retract feedrate
        assert p['f_z'] == pytest.approx(0.003) and p['tool-coolant'] == 'flood'
        assert p['expressions'] == {'tool_surfaceSpeed': '600 fpm', 'tool_feedPerTooth': '.003 in'}

    def test_mm_tool_lengths_come_from_centimetres(self):
        values = {'tool_surfaceSpeed': 125000.0, 'tool_feedCutting': 800.0,
                  'tool_feedPerTooth': 0.015, 'tool_stepdown': 0.6}
        p = plan.preset_from_operation({'name': 'x'}, values, {}, 'millimeters')
        assert p['v_c'] == pytest.approx(125) and p['v_f'] == 800
        assert p['f_z'] == pytest.approx(0.15) and p['stepdown'] == pytest.approx(6.0)

    OFF = {'name': 'x', 'use-stepdown': False, 'use-stepover': False}

    def test_a_stepdown_is_always_written_and_turns_its_flag_on(self):
        p = plan.preset_from_operation(self.OFF, {'tool_stepdown': 0.15}, {}, 'millimeters', 8.0)
        assert p['stepdown'] == pytest.approx(1.5) and p['use-stepdown'] is True
        assert p['use-stepover'] is False and 'stepover' not in p

    def test_a_stepover_is_written_and_turns_its_flag_on(self):
        p = plan.preset_from_operation(self.OFF, {'tool_stepover': 0.24}, {}, 'millimeters', 8.0)
        assert p['stepover'] == pytest.approx(2.4) and p['use-stepover'] is True

    @pytest.mark.parametrize('stepover_cm', [0.8, 0.8 * (1 + 0.9e-3), 0.8 * (1 - 0.9e-3)])
    def test_a_full_width_stepover_is_not_written_and_turns_its_flag_off(self, stepover_cm):
        base = dict(self.OFF, stepover=2.0, **{'use-stepover': True})
        p = plan.preset_from_operation(base, {'tool_stepover': stepover_cm},
                                       {'tool_stepover': '8 mm'}, 'millimeters', 8.0)
        assert 'stepover' not in p and p['use-stepover'] is False and 'expressions' not in p

    def test_a_stepover_just_past_the_tolerance_is_written(self):
        p = plan.preset_from_operation(self.OFF, {'tool_stepover': 0.8 * (1 + 1.1e-3)}, {},
                                       'millimeters', 8.0)
        assert p['use-stepover'] is True and p['stepover'] == pytest.approx(8.0088)

    @pytest.mark.parametrize('unit, diameter, full', [('inches', 0.25, True),
                                                      ('millimeters', 6.35, True),
                                                      ('millimeters', 0.25, False)])
    def test_the_stepover_is_compared_with_the_diameter_in_the_tools_unit(self, unit, diameter,
                                                                         full):
        assert plan.full_width_stepover({'tool_stepover': 0.635}, unit, diameter) is full

    def test_without_a_value_on_the_operation_the_flags_stay_as_the_base_has_them(self):
        base = dict(self.OFF, **{'use-stepdown': True})
        p = plan.preset_from_operation(base, {'tool_feedCutting': 800.0}, {}, 'millimeters', 8.0)
        assert (p['use-stepdown'], p['use-stepover']) == (True, False)

    def test_only_typed_values_become_expressions_not_fusion_default_formulas(self):
        expressions = {
            'tool_spindleSpeed': '34000.', 'tool_feedCutting': '5100.',
            'tool_surfaceSpeed': 'tool_diameter * Math.PI * tool_spindleSpeed',
            'tool_feedPlunge': "tool_type == 'probe' ? tool_feedProbe : tool_feedCutting",
        }
        p = plan.preset_from_operation({'name': 'x'}, {'tool_spindleSpeed': 34000.0}, expressions,
                                       'millimeters')
        assert p['expressions'] == {'tool_spindleSpeed': '34000.', 'tool_feedCutting': '5100.'}

    def test_a_formula_the_preset_itself_holds_is_kept(self):
        p = plan.preset_from_operation(PRESET, {}, {'tool_feedPlunge': 'tool_feedCutting*.3',
                                                    'tool_feedRamp': 'tool_feedCutting*.25'},
                                       'inches')
        assert p['expressions'] == {'tool_feedPlunge': 'tool_feedCutting*.3'}

    def test_no_typed_values_leaves_no_stale_expressions(self):
        p = plan.preset_from_operation(PRESET, {'tool_spindleSpeed': 5000.0}, {}, 'inches')
        assert 'expressions' not in p

    STORED = {'name': 'x', 'stepdown': 2.0, 'use-stepdown': True, 'stepover': 1.0,
              'use-stepover': True, 'ramp-angle': 3.0, 'expressions': {'tool_stepdown': '2 mm'}}
    OP = {'tool_stepdown': 0.6, 'tool_stepover': 0.18, 'tool_rampAngle': 2.0,
          'tool_feedCutting': 800.0}

    ALL = set(plan.PRESET_CHOICES)
    FLAGGED = [('stepdown', 'use-stepdown', 6.0), ('stepover', 'use-stepover', 1.8)]

    @pytest.mark.parametrize('kept', [None, STORED])
    @pytest.mark.parametrize('key, flag, _op_value', FLAGGED)
    def test_use_off_writes_no_value_and_turns_the_flag_off(self, kept, key, flag, _op_value):
        p = plan.preset_from_operation(self.STORED, self.OP, {'tool_stepdown': '6 mm'},
                                       'millimeters', 8.0, self.ALL - {f'use_{key}'}, kept)
        assert key not in p and p[flag] is False and p['v_f'] == 800.0
        assert ('tool_stepdown' in p.get('expressions', {})) is (key != 'stepdown')

    @pytest.mark.parametrize('key, flag, _op_value', FLAGGED)
    def test_save_off_keeps_the_value_an_update_stores(self, key, flag, _op_value):
        p = plan.preset_from_operation(self.STORED, self.OP, {'tool_stepdown': '6 mm'},
                                       'millimeters', 8.0, self.ALL - {key}, kept=self.STORED)
        assert (p[key], p[flag]) == (self.STORED[key], True)
        assert p['expressions'].get('tool_stepdown') == ('2 mm' if key == 'stepdown'
                                                         else '6 mm')

    @pytest.mark.parametrize('key, flag, op_value', FLAGGED)
    def test_a_new_preset_saves_every_value_it_uses(self, key, flag, op_value):
        p = plan.preset_from_operation(self.STORED, self.OP, {}, 'millimeters', 8.0,
                                       self.ALL - {key})
        assert (p[key], p[flag]) == (pytest.approx(op_value), True)

    def test_ramp_angle_off_is_kept_on_an_update_and_left_to_fusion_on_a_new_preset(self):
        choice = self.ALL - {'ramp_angle'}
        update = plan.preset_from_operation(self.STORED, self.OP, {}, 'millimeters', 8.0, choice,
                                            kept=self.STORED)
        new = plan.preset_from_operation(self.STORED, self.OP, {}, 'millimeters', 8.0, choice)
        assert update['ramp-angle'] == 3.0 and 'ramp-angle' not in new

    def test_a_used_value_with_nothing_to_take_is_refused(self):
        bare = {'name': 'x', 'use-stepdown': False}
        with pytest.raises(plan.PresetChoiceError, match='^Preset x stores no stepdown. Select '
                                                         'Save stepdown.$'):
            plan.preset_from_operation(bare, self.OP, {}, 'millimeters', 8.0,
                                       self.ALL - {'stepdown'}, kept=bare)
        no_value = {'tool_feedCutting': 800.0}
        with pytest.raises(plan.PresetChoiceError, match='^The operation has no stepdown and '
                                                         'preset x stores none. Clear Use '
                                                         'stepdown.$'):
            plan.preset_from_operation(bare, no_value, {}, 'millimeters', 8.0, self.ALL)
        p = plan.preset_from_operation(self.STORED, no_value, {}, 'millimeters', 8.0, self.ALL)
        assert (p['stepdown'], p['use-stepdown']) == (2.0, True)

    def test_every_box_checked_is_what_no_choice_writes(self):
        assert plan.preset_from_operation(self.STORED, self.OP, {}, 'millimeters', 8.0,
                                          self.ALL, kept=self.STORED) == \
            plan.preset_from_operation(self.STORED, self.OP, {}, 'millimeters', 8.0)

    @pytest.mark.parametrize('shown, planned', [
        ({'rampAngle': 4.0, 'plungeAngle': 3.0}, 4.0), ({'plungeAngle': 3.0}, 3.0), ({}, 2.0)])
    def test_the_ramp_angle_comes_from_the_parameter_the_dialog_shows(self, shown, planned):
        p = plan.preset_from_operation(None, dict(shown, tool_rampAngle=2.0), {}, 'millimeters')
        assert p['ramp-angle'] == planned
