# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Tool Sync's scored matcher (research/tool-matching-design.md, sections 4-6 and 11): one test per
plausible ranking bug, the Settings that steer it, the master-library chain, and the pipe from
plan.plan_pull through app_data to the page rows. Synthetic tools; no adsk."""

import copy
import json
import random
import time

import pytest

from test_tool_sync_core import _load

matching, plan, rpm = _load('matching'), _load('plan'), _load('rpm')
app_data, machines = _load('app_data'), _load('machines')

PRESET = {'name': 'Alu Rough', 'guid': 'p-m', 'n': 30000.0, 'v_c': 565.5, 'v_f': 3000.0,
          'v_f_plunge': 900.0, 'f_z': 0.05, 'f_n': 0.1,
          'expressions': {'tool_spindleSpeed': '30000', 'tool_feedPerTooth': '0.05 mm'}}


def mk(tool_type='flat end mill', dc=6.0, nof=3, re=0.0, lcf=18.0, unit='millimeters', **top):
    """A tool in the shape Tool.toJson() returns; geometry in the tool's unit."""
    out = {'guid': top.pop('guid', 'g-doc'), 'type': tool_type, 'unit': unit,
           'description': '6mm 3FL Alu ZrN', 'vendor': 'Fraisa', 'product-id': 'X6564100',
           'geometry': {'DC': dc, 'NOF': nof, 'RE': re, 'LCF': lcf, 'OAL': 57.0, 'LB': 22.0},
           'holder': {'description': 'HSK-E40 ER16', 'guid': 'h-1', 'unit': unit},
           'post-process': {'number': 4}, 'start-values': {'presets': [copy.deepcopy(PRESET)]}}
    out.update(top)
    return out


def score(doc, lib, **ctx):
    return matching.score_pair(doc, lib, ctx)


def codes(result):
    return [r['code'] for r in result['reasons']]


class TestTiers:
    def test_product_id_and_geometry_agreeing_is_certain_despite_a_rename(self):
        r = score(mk(description='MicroX Alu Rougher 6mm 17mm LOC'),
                  mk(guid='lib', description='MicroX Alu Rougher 6mm'))
        assert r['tier'] == 'certain'
        assert {'product_id_equal', 'geometry_equal', 'name_contains'} <= set(codes(r))

    def test_geometry_alone_is_possible_never_selected(self):
        bare = dict(mk(), **{'product-id': '', 'vendor': '', 'description': ''})
        lib = dict(bare, guid='lib', holder={})
        r = score(dict(bare, holder={}), lib)
        assert r['tier'] == 'possible' and 'product_id_missing' in codes(r)
        assert matching.choose([dict(r, ref=0)], {'threshold': 'likely'}) is None
        # Vendor, holder, taper, preset and a near description score past 'likely', and the pair
        # is still geometry only: possible.
        near = score(dict(mk(), **{'product-id': ''}, description='Alu rougher 6mm'),
                     dict(mk(guid='lib'), **{'product-id': ''}, description='Alu roughing 6mm'))
        assert near['score'] >= matching.MATCH_CONFIG['thresholds']['likely']
        assert near['tier'] == 'possible' and 'geometry_only' in codes(near)

    def test_a_different_diameter_or_type_is_a_veto_whatever_else_agrees(self):
        assert score(mk(), mk(dc=8.0))['tier'] == 'no'
        assert score(mk(), mk(tool_type='ball end mill'))['tier'] == 'no'

    def test_inch_and_mm_copies_of_one_cutter_pair_within_the_rounding(self):
        inch = mk(unit='inches', dc=0.0787, lcf=18.0 / 25.4, description='.0787 (2mm) 3FL',
                  geometry={'DC': 0.0787, 'NOF': 3, 'RE': 0.0, 'LCF': 18.0 / 25.4})
        metric = mk(dc=2.0, description='2mm 3FL', guid='lib',
                    geometry={'DC': 2.0, 'NOF': 3, 'RE': 0.0, 'LCF': 18.0})
        r = score(inch, metric)
        assert r['tier'] == 'certain'
        assert next(x for x in r['reasons'] if x['code'] == 'geometry_equal')['args']['mixed_units']

    def test_a_blank_field_is_no_evidence_not_a_mismatch(self):
        r = score(mk(vendor=''), mk(guid='lib'))
        assert r['tier'] == 'certain' and r['vendor'] == 'missing'
        assert not [x for x in r['reasons'] if x['sign'] == '-']

    def test_holder_and_taper_are_signals_not_gates(self):
        assert score(mk(), mk(guid='lib', holder={'description': 'CAT40 ER32'}))['tier'] == 'certain'
        no_id = {'product-id': ''}      # below the 100 clamp, so the points show
        same = score(mk(**no_id), mk(guid='lib', **no_id))
        other = score(mk(**no_id), mk(guid='lib', holder={'description': 'CAT40 ER32'}, **no_id))
        assert same['tier'] == other['tier'] == 'likely'
        assert 'holder_equal' in codes(same) and 'taper_differs' in codes(other)
        pts = matching.MATCH_CONFIG['points']
        assert same['score'] - other['score'] == pts['holder'] + pts['taper'] - pts['taper_differs']

    def test_spindle_tapers_are_read_in_their_common_spellings(self):
        for text, token in (('HSK40E-SF.25', 'hsk-e40'), ('HSK 63 A', 'hsk-a63'),
                            ('CT40 holder', 'cat40'), ('BT-30', 'bt30'), ('Capto C4', 'capto-c4'),
                            ('UMC-ER11-3.0 v2', 'er11'), ('Shrink fit', None)):
            assert matching.taper_of(text) == token, text


class TestVendors:
    def test_aliases_and_longer_company_names_are_the_same_vendor(self):
        for a, b in (('Datron', 'DATRON Dynamics'), ('Fraisa', 'Fraisa USA'),
                     ('HARVEY TOOL', 'Harvey'), ('Kyocera', 'Kyocera/SGS'), ('Maritool', 'MariTool')):
            assert matching.compare_vendors(a, b) == 'equal', (a, b)
        assert score(mk(vendor='Datron'), mk(guid='lib', vendor='DATRON Dynamics'))['tier'] == 'certain'

    def test_a_shared_word_with_other_added_words_is_only_similar(self):
        for a, b in (('Union Tool', 'Union Butterfield'), ('Precision', 'Precision Twist Drill'),
                     ('Precision Twist Drill', 'Precision')):
            assert matching.compare_vendors(a, b) == 'similar', (a, b)

    def test_a_typo_still_matches_but_only_as_likely(self):
        assert matching.compare_vendors('Fraisa', 'Friasa') == 'similar'
        r = score(mk(vendor='Fraisa'), mk(guid='lib', vendor='Friasa'))
        assert r['tier'] == 'likely'

    def test_a_different_vendor_ranks_low_and_is_never_selected(self):
        r = score(mk(vendor='Maritool'), mk(guid='lib', vendor='Harvey Tool'))
        assert r['tier'] == 'low' and 'vendor_different' in codes(r)
        assert matching.choose([dict(r, ref=0)], {'threshold': 'likely'}) is None
        ranked = matching.rank(mk(vendor='Maritool'),
                               [(0, mk(guid='a', vendor='Harvey Tool')),
                                (1, dict(mk(guid='b', vendor='Maritool'), **{'product-id': ''},
                                         description='6mm 3FL Alu ZrN'))])
        assert [c['ref'] for c in ranked] == [1, 0]     # a low candidate sorts last


class TestChoose:
    def _two(self, gap):
        return [{'ref': 'a', 'tier': 'certain', 'score': 90},
                {'ref': 'b', 'tier': 'possible', 'score': 90 - gap}]

    def test_the_margin_is_exact(self):
        margin = matching.MATCH_CONFIG['margin']
        assert matching.choose(self._two(margin)) == 'a'
        assert matching.choose(self._two(margin - 1)) is None

    def test_auto_select_off_and_the_threshold(self):
        likely = [{'ref': 'a', 'tier': 'likely', 'score': 60}]
        certain = [{'ref': 'a', 'tier': 'certain', 'score': 90}]
        assert matching.choose(certain) == 'a'
        assert matching.choose(certain, {'auto_select': False}) is None
        assert matching.choose(likely) is None
        assert matching.choose(likely, {'threshold': 'likely'}) == 'a'

    def test_two_certain_copies_in_one_library_select_neither(self):
        rows = plan.plan_pull([{'ref': 'o', 'name': 'Face', 'tool': mk(), 'preset': ''}],
                              [(0, mk(guid='l0')), (1, mk(guid='l1'))], 'auto')
        assert rows[0]['status'] == 'ambiguous' and rows[0]['chosen'] is None

    def test_two_document_tools_on_one_library_tool_are_a_conflict(self):
        other = dict(mk(guid='g-2'), **{'product-id': ''})
        ops = [{'ref': 'o1', 'name': 'Face', 'tool': mk(), 'preset': ''},
               {'ref': 'o2', 'name': 'Pocket', 'tool': other, 'preset': ''}]
        rows = plan.plan_pull(ops, [(0, mk(guid='lib'))], 'auto', {'prefs': {'threshold': 'likely'}})
        assert [r['status'] for r in rows] == ['conflict', 'conflict']
        assert [r['chosen'] for r in rows] == [None, None]
        assert rows[0]['conflict_with'] == [other['description']]


class TestRanking:
    def test_order_does_not_depend_on_the_input_order(self):
        tools = [(n, mk(guid=f'l{n}', dc=6.0 + (n % 3) * 0.001,
                        **{'product-id': f'X{n % 4}'})) for n in range(40)]
        first = matching.rank(mk(), tools)
        for seed in range(5):
            shuffled = tools[:]
            random.Random(seed).shuffle(shuffled)
            assert [(c['ref'], c['score']) for c in matching.rank(mk(), shuffled)] == \
                [(c['ref'], c['score']) for c in first]

    def test_a_large_library_ranks_in_reasonable_time(self):
        lib = [(n, mk(guid=f'l{n}', dc=1 + (n % 200) * 0.1, description=f'Tool {n} 3FL',
                      **{'product-id': f'P{n}'})) for n in range(2000)]
        index = matching.Index(lib)
        start = time.perf_counter()
        for k in range(100):
            matching.rank(mk(guid=f'd{k}', dc=1 + k * 0.1, **{'product-id': f'P{k}'}), index)
        assert time.perf_counter() - start < 5.0

    def test_a_method_only_narrows_the_candidates(self):
        lib = [(0, mk(guid='a')), (1, dict(mk(guid='b'), description='Other name'))]
        assert [c['ref'] for c in matching.rank(mk(), lib, 'description')] == [0]
        # The filter keeps the candidate; the diameter veto still drops it.
        assert matching.rank(mk(description='x'), [(0, mk(dc=8.0, description='x'))],
                             'description') == []

    def test_rank_all_offers_every_tool_even_the_dissimilar_ones(self):
        # Replace Tool: a 6 mm source and three different tools - rank() drops them all, rank_all
        # keeps every one (no candidate pre-filter, no tier floor), best match first.
        src = mk(dc=6.0, **{'product-id': 'P6'})
        others = [(0, mk(guid='a', dc=8.0, **{'product-id': 'P8a'})),
                  (1, mk(guid='b', dc=3.0, **{'product-id': 'P3'})),
                  (2, mk(guid='c', dc=8.0, **{'product-id': 'P8b'}))]
        assert matching.rank(src, others) == []
        refs = [c['ref'] for c in matching.rank_all(src, others)]
        assert sorted(refs) == [0, 1, 2]
        # The source tool is never in the pool the caller passes, so it is never offered.
        scores = [c['score'] for c in matching.rank_all(src, others)]
        assert scores == sorted(scores, reverse=True)


# ---------------------------------------------------------------------------------------------
# Master library chain
# ---------------------------------------------------------------------------------------------
KERN_COPY = 'hub://Shop/Kern/Fraisa.hub'
MASTER = 'hub://Shop/All Tools/Fraisa.hub'


def _machine_copy(cap):
    """The master tool as copied into a machine library: its presets limited to cap."""
    copied = rpm.clamp_tool(mk(guid='kern-1'), cap)[0]
    copied['post-process'] = {'number': 12}
    return copied


class TestMasterChain:
    def test_the_master_copy_is_found_by_product_id_and_geometry(self):
        masters = [{'url': MASTER, 'tools': [(3, mk(guid='master-1')), (4, mk(guid='m2', dc=8.0))]}]
        found, reason = matching.master_copy(_machine_copy(18000), masters)
        assert (found['url'], found['index'], reason) == (MASTER, 3, '')

    def test_no_master_copy_when_none_or_two_match_and_the_page_says_which(self):
        other_vendor = [{'url': MASTER, 'tools': [(0, mk(guid='m', vendor='Harvey Tool'))]}]
        twice = [{'url': MASTER, 'tools': [(0, mk(guid='m1')), (1, mk(guid='m2'))]}]
        assert matching.master_copy(_machine_copy(18000), other_vendor) == (None, 'none')
        assert matching.master_copy(_machine_copy(18000), twice) == (None, 'several')
        for masters, line in ((other_vendor, 'No master copy found in the master libraries.'),
                              (twice, 'More than one master copy matches.')):
            option = plan.master_option(mk(), _machine_copy(18000), masters, None)
            view = app_data._master_view(option, MASTER, None, False)
            assert view['lines'][0] == line and view['available'] is False

    def test_master_presets_limited_again_keep_the_chip_load(self):
        # The copy was limited to 18000 rpm; the machine now allows 24000: the master's ideal
        # 30000 comes back down to 24000, not up from the stale 18000.
        doc = mk(guid='doc', **{'start-values': {'presets': [dict(PRESET, n=18000.0, v_f=1800.0)]}})
        rows = plan.plan_pull([{'ref': 'o', 'name': 'Face', 'tool': doc, 'preset': 'Alu Rough'}],
                              [(0, _machine_copy(18000))], 'auto',
                              {'masters': [{'url': MASTER, 'tools': [(3, mk(guid='master-1'))]}],
                               'rpm_cap': 24000.0})
        option = rows[0]['candidates'][0]['master']
        assert option['found'] and option['url'] == MASTER
        after, why = plan.resolve_pull(rows[0], 0, ['presets'], 'master')
        preset = after['start-values']['presets'][0]
        assert why == '' and preset['n'] == 24000.0
        assert preset['v_f'] / (preset['n'] * 3) == pytest.approx(PRESET['v_f'] / (PRESET['n'] * 3))
        assert preset['f_z'] == PRESET['f_z']
        copy_after, _ = plan.resolve_pull(rows[0], 0, ['presets'], 'copy')
        assert copy_after['start-values']['presets'][0]['n'] == 18000.0

    def test_a_master_in_another_unit_is_named_but_not_offered(self):
        inch_master = mk(guid='master-1', unit='inches',
                         geometry={'DC': 6 / 25.4, 'NOF': 3, 'RE': 0.0, 'LCF': 18 / 25.4})
        option = plan.master_option(mk(), _machine_copy(18000),
                                    [{'url': MASTER, 'tools': [(0, inch_master)]}], 24000.0)
        assert option['found'] and option['json'] is None and 'another unit' in option['why']


# ---------------------------------------------------------------------------------------------
# Settings > Tool Sync and the page
# ---------------------------------------------------------------------------------------------
PAIRS = [(KERN_COPY, 'hub/Shop/Kern/Fraisa.hub'), (MASTER, 'hub/Shop/All Tools/Fraisa.hub'),
         ('hub://Shop/Archive/Old.hub', 'hub/Shop/Archive/Old.hub'),
         ('hub://Shop/Kern2/Archive2.hub', 'hub/Shop/Kern2/Archive2.hub')]


def _settings(**rows):
    return {key: {'default': value} for key, value in rows.items()}


class TestSettings:
    def test_preferences_read_from_their_rows(self):
        assert app_data.match_prefs({}) == {'auto_select': True, 'threshold': 'certain'}
        prefs = app_data.match_prefs(_settings(auto_select=False, auto_select_threshold='Likely'))
        assert prefs == {'auto_select': False, 'threshold': 'likely'}

    def test_excluded_paths_match_whole_folder_and_library_names(self):
        labels = dict(PAIRS)
        settings = _settings(excluded_libraries='Shop/Archive, hub/Shop/Kern2')
        kept, excluded = app_data.split_excluded([u for u, _ in PAIRS], labels, settings)
        assert excluded == ['hub://Shop/Archive/Old.hub', 'hub://Shop/Kern2/Archive2.hub']
        by_name = app_data.split_excluded([u for u, _ in PAIRS], labels,
                                          _settings(excluded_libraries='Archive'))[1]
        assert by_name == ['hub://Shop/Archive/Old.hub']        # not Archive2: whole names only
        assert 'skipped' in app_data.excluded_note(excluded, labels)[0]

    def test_the_tree_marks_excluded_and_master_libraries(self):
        tree = app_data.library_tree(PAIRS, _settings(excluded_libraries='Archive',
                                                      master_libraries='All Tools'))
        nodes = {}

        def walk(node):
            nodes[node['id']] = node
            for child in node.get('children') or ():
                walk(child)
        for root in tree:
            walk(root)
        assert nodes['hub://Shop/Archive/Old.hub']['excluded']
        assert nodes['hub:hub://Shop/Archive']['excluded'] and not nodes['hub:hub://Shop/Kern']['excluded']
        assert nodes[MASTER]['master'] and not nodes[KERN_COPY]['master']
        assert not nodes[KERN_COPY]['excluded']
        assert app_data.master_urls(PAIRS, _settings(master_libraries='All Tools')) == [MASTER]


def _op(ref, name, tool_json):
    return {'ref': ref, 'name': name, 'tool': tool_json, 'preset': 'Alu Rough', 'setup': 'S1',
            'setup_id': 's1', 'machine': None}


class TestPipeToThePage:
    def test_plan_pull_to_page_rows(self):
        doc = mk(guid='doc', **{'start-values': {'presets': [dict(PRESET, n=18000.0)]}})
        # A same-geometry tool of another vendor, without a product id: listed Low, far enough
        # below to leave the Best one selected.
        lib = [(0, _machine_copy(18000)),
               (1, dict(mk(guid='x', vendor='Harvey Tool'), **{'product-id': ''}))]
        options = app_data.pull_options(
            _settings(master_libraries='All Tools'), KERN_COPY, {'folders': ['hub://Shop/Kern']},
            24000.0, [{'url': MASTER, 'tools': [(3, mk(guid='master-1'))]}])
        assert options['ctx'] == {'same_machine': True}
        rows, state = app_data.pull_plan([_op('1', 'Face', doc)], [_op('1', 'Face', doc)], lib,
                                         'auto', None, options)
        row = rows[0]
        assert row['status'] == 'match' and row['chosen'] == '0'
        best, low = row['candidates']
        assert (best['rank']['label'], low['rank']['label']) == ('Best', 'Low')
        # Signals lead with a one-line match summary and drop every 'Same ...' statement.
        assert best['rank']['signals'][0].startswith('Matched on Product ID')
        assert not any('Same' in s for s in best['rank']['signals'])
        assert any(s.startswith('Vendor differs: Fraisa and Harvey Tool') for s in low['rank']['signals'])
        assert best['cols']['diameter'] == '6 mm' and best['cols']['library'] == 'Kern/Fraisa'
        assert best['cols']['number'] == 'T12'
        assert [k for k, _ in app_data.CANDIDATE_COLUMNS] == list(best['cols'])
        assert best['master']['lines'] == ['Master: All Tools/Fraisa.',
                                           'Machine copy: Kern/Fraisa, limited to 24000 rpm.']
        assert best['master']['available'] and best['master']['clamps'][0]['line'].startswith(
            'Spindle speed 30000 -> 24000 rpm')
        assert json.loads(json.dumps(rows)) == rows
        writes, results = app_data.pull_writes(
            {'rows': [{'id': row['id'], 'chosen': '0', 'groups': ['presets'],
                       'presets_from': 'master'}]}, state)
        assert results == [] and writes[0]['tool']['start-values']['presets'][0]['n'] == 24000.0
        _, refused = app_data.pull_writes(
            {'rows': [{'id': row['id'], 'chosen': '0', 'groups': ['presets'],
                       'presets_from': 'ideal'}]}, state)
        assert refused[0]['status'] == 'failed'

    def test_push_checks_only_the_clear_pick_and_never_a_shared_one(self):
        libraries = [{'url': KERN_COPY, 'tools': [(0, mk(guid='lib'))]}]
        sources = [{'guid': g, 'tool': mk(guid=g), 'original': mk(guid=g), 'operations': [],
                    'preset_changes': [], 'presets_refused': '', 'notes': [], 'inch': False}
                   for g in ('d1', 'd2')]
        page, state = app_data.push_plan(sources[:1], libraries, 'auto', {}, dict(PAIRS))
        assert page[0]['candidates'][0]['enabled'] and page[0]['candidates'][0]['rank']['label'] == 'Best'
        page, state = app_data.push_plan(sources, libraries, 'auto', {}, dict(PAIRS))
        assert [r['candidates'][0]['enabled'] for r in page] == [False, False]
        assert not state['rows']['s0']['candidates'][0]['enabled']
        assert 'also matches this library tool' in page[0]['candidates'][0]['notes'][-1]


def _preset(name='Alu', **kw):
    out = {'name': name}
    out.update(kw)
    return out


class TestClosestPreset:
    def test_the_nearest_preset_wins_and_the_ranking_is_ordered_by_closeness(self):
        source = _preset('Alu Rough', n=30000.0, v_f=3000.0, f_z=0.05)
        far = _preset('Steel', n=12000.0, v_f=800.0, f_z=0.02)
        near = _preset('Alu', n=29000.0, v_f=3100.0, f_z=0.052)
        exact = _preset('Alu Rough', n=30000.0, v_f=3000.0, f_z=0.05)
        result = matching.closest_preset(source, [far, near, exact])
        assert result['best'] == 2                                   # the exact twin
        assert [r['index'] for r in result['ranking']] == [2, 1, 0]  # exact, near, far
        assert result['ranking'][0]['score'] > result['ranking'][1]['score'] > \
            result['ranking'][2]['score']

    def test_a_zero_against_a_nonzero_value_scores_nothing_for_that_field(self):
        # f_z 0 vs 0.05 contributes nothing; n equal still carries the pair.
        assert matching._nearness(0.0, 0.05) == 0.0
        assert matching._nearness(30000.0, 30000.0) == 1.0
        hi = matching.preset_closeness(_preset(n=30000.0, f_z=0.05),
                                       _preset(n=30000.0, f_z=0.05))[0]
        lo = matching.preset_closeness(_preset(n=30000.0, f_z=0.05),
                                       _preset(n=30000.0, f_z=0.0))[0]
        assert hi > lo

    def test_a_field_only_one_preset_holds_is_no_evidence(self):
        # The candidate adds a coolant the source lacks: no coolant term either way.
        score, detail = matching.preset_closeness(_preset(n=30000.0),
                                                  _preset(n=30000.0, **{'tool-coolant': 'flood'}))
        assert not any(d['key'] == 'tool-coolant' for d in detail)
        assert score == matching.preset_closeness(_preset(n=30000.0), _preset(n=30000.0))[0]

    def test_a_shared_use_flag_and_coolant_raise_the_score_only_when_set(self):
        base = _preset(n=30000.0)
        both_slot = matching.preset_closeness(dict(base, **{'use-stepover': True, 'stepover': 3.0}),
                                              dict(base, **{'use-stepover': True, 'stepover': 3.0}))
        flag_differs = matching.preset_closeness(
            dict(base, **{'use-stepover': True, 'stepover': 3.0}),
            dict(base, **{'use-stepover': False}))
        assert both_slot[0] > flag_differs[0]
        # Two presets that both leave use-stepover off are not credited for the absent flag.
        neither = matching.preset_closeness(base, base)
        assert not any(d['key'] == 'use-stepover' for d in neither[1])

    def test_no_candidates_has_no_best_and_no_source_keeps_input_order(self):
        assert matching.closest_preset(_preset(), []) == {'best': None, 'ranking': []}
        result = matching.closest_preset(None, [_preset('A'), _preset('B')])
        assert result['best'] == 0 and [r['index'] for r in result['ranking']] == [0, 1]
