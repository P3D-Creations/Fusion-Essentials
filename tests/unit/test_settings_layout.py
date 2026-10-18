# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""How the Settings dialog groups modules into pages (commands/settings/layout.py)."""

import importlib.util
import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_spec = importlib.util.spec_from_file_location(
    'fe_settings_layout', os.path.join(REPO_ROOT, 'commands', 'settings', 'layout.py'))
layout = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(layout)

P = 'GTF_FE_'
CHAMFER, HOLES, OFFSET = P + 'CleanChamfer', P + 'Color_Holes', P + 'Surface_Offset'


IMPORT = P + 'updateDocSettings'


def test_feature_page_first_and_design_tools_combined():
    ids = [IMPORT, CHAMFER, HOLES, 'FEATURE_ENABLEMENT', OFFSET, P + 'MCP']
    pages = layout.plan_pages(ids, P)
    assert pages[0][0] == 'FEATURE_ENABLEMENT'
    combined = [p for p in pages if p[0] == 'DESIGN_TOOLS']
    assert combined == [('DESIGN_TOOLS', 'Design Tools', [IMPORT, CHAMFER, HOLES, OFFSET])]
    # Every module lands on exactly one page.
    placed = [m for _id, _t, members in pages for m in members]
    assert sorted(placed) == sorted(ids)


def test_combined_page_keeps_only_present_members():
    pages = layout.plan_pages(['FEATURE_ENABLEMENT', HOLES], P)
    assert pages[1] == ('DESIGN_TOOLS', 'Design Tools', [HOLES])


def test_no_combined_page_without_members():
    pages = layout.plan_pages(['FEATURE_ENABLEMENT', P + 'MCP'], P)
    assert [p[0] for p in pages] == ['FEATURE_ENABLEMENT', P + 'MCP']


def test_two_columns_fill_down_then_across():
    cells = layout.two_columns(list('abcde'))
    assert [(r, c) for r, c, _ in cells] == [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1)]


def test_wrap_rows():
    assert layout.wrap_rows('') == 1
    assert layout.wrap_rows('x' * layout.CHARS_PER_LINE) == 1
    assert layout.wrap_rows('x' * (layout.CHARS_PER_LINE + 1)) == 2


def test_sections_order_label_and_note_and_keep_the_unlisted():
    sections = [('First', ['b', ('a', 'Short A', 'a note')]),
                ('Grid', ['c', 'missing'], {'columns': 2})]
    plan = layout.plan_sections(['a', 'b', 'c', 'd'], sections)
    assert plan == [('First', 1, [('b', None, None), ('a', 'Short A', 'a note')]),
                    ('Grid', 2, [('c', None, None)]),
                    ('Other', 1, [('d', None, None)])]


def test_no_sections_is_one_untitled_section_in_stored_order():
    assert layout.plan_sections(['x', 'y']) == [(None, 1, [('x', None, None), ('y', None, None)])]
