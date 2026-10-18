# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""How the Settings dialog arranges module settings into pages. Pure - no adsk - so it is tested.

PAGES, NOT ONE TAB PER MODULE
    Every module that registers settings used to get its own tab. Four of them (Automatic Import
    Settings, Clean Chamfer, Color Holes, Surface Offset) hold one or two settings each, so they
    share one "Design Tools" page,
    each under its own heading with a divider between. Every other module keeps its own page, in the
    order the settings file lists them, with the feature on/off page always first.

SHORT LABELS, NOT WRAPPED ONES
    A Fusion command input draws its name in a fixed-width label column. Drawing a long label as a
    text block above an unnamed control looked broken (the control's value floated off on its own),
    so a module instead gives each setting a short label that fits, plus an optional note drawn as a
    wrapping text line under the control - see plan_sections / SETTINGS_SECTIONS.

TWO COLUMNS
    The feature on/off page is a table split into two columns, filled top-to-bottom then left-to-right
    so the alphabetical-ish order still reads down each column.
"""

import math

FEATURE_PAGE_ID = 'FEATURE_ENABLEMENT'

#: Characters per line of a full-width text block at the dialog's default width.
CHARS_PER_LINE = 78


def combined_pages(module_prefix):
    """The pages that merge several small modules: [(page_id, title, [module_id, ...])]."""
    return [
        ('DESIGN_TOOLS', 'Design Tools', [
            f'{module_prefix}updateDocSettings',
            f'{module_prefix}CleanChamfer',
            f'{module_prefix}Color_Holes',
            f'{module_prefix}Surface_Offset',
        ]),
    ]


def plan_pages(module_ids, module_prefix):
    """Order the settings modules into pages: [(page_id, title_or_None, [module_id, ...])].

    title None means "use the module's own name". A combined page appears where its FIRST member
    would have appeared, and only with the members that actually exist; a combined page none of
    whose members exist is dropped. The feature page is always first when present.
    """
    ids = list(module_ids)
    present = set(ids)
    member_of = {}
    for page_id, title, members in combined_pages(module_prefix):
        live = [m for m in members if m in present]
        if live:
            for m in live:
                member_of[m] = (page_id, title, live)

    pages, placed = [], set()
    if FEATURE_PAGE_ID in present:
        pages.append((FEATURE_PAGE_ID, None, [FEATURE_PAGE_ID]))
        placed.add(FEATURE_PAGE_ID)
    for module_id in ids:
        if module_id in placed:
            continue
        if module_id in member_of:
            page_id, title, live = member_of[module_id]
            pages.append((page_id, title, live))
            placed.update(live)
        else:
            pages.append((module_id, None, [module_id]))
            placed.add(module_id)
    return pages


def wrap_rows(text, chars_per_line=CHARS_PER_LINE):
    """Rows a read-only text block needs to show 'text' without clipping (at least 1)."""
    return max(1, math.ceil(len(text or '') / max(1, chars_per_line)))


def two_columns(items):
    """Split items into (row, column) cells: top-to-bottom down column 0, then down column 1."""
    rows = math.ceil(len(items) / 2)
    return [(i % rows if rows else 0, i // rows if rows else 0, item) for i, item in enumerate(items)]


# ---------------------------------------------------------------------------------------------
# Sections within a page
# ---------------------------------------------------------------------------------------------
#: A module may declare SETTINGS_SECTIONS, its settings grouped under subheadings in display order:
#:     [(heading, [item, ...]), (heading, [item, ...], {'columns': 2}), ...]
#: where an item is 'key', ('key', 'Short label') or ('key', 'Short label', 'note shown below').
#: Short labels fit Fusion's label column; the full stored label stays as the control's tooltip.
#: {'columns': 2} draws a section of checkboxes as a two-column grid, like the feature page.
Section = tuple


def plan_sections(keys, sections=None):
    """[(heading, columns, [(key, label_or_None, note_or_None), ...]), ...] for one module's keys.

    Keys the sections do not mention are kept, under 'Other', so a setting added without updating
    the sections still shows. Section items naming keys the module does not have are dropped.
    With no sections, everything is one untitled section in stored order.
    """
    keys = list(keys)
    if not sections:
        return [(None, 1, [(k, None, None) for k in keys])] if keys else []
    present, placed, plan = set(keys), set(), []
    for section in sections:
        heading, items = section[0], section[1]
        columns = int((section[2] if len(section) > 2 else {}).get('columns', 1))
        rows = []
        for item in items:
            key, label, note = (item, None, None) if isinstance(item, str) else (
                tuple(item) + (None, None))[:3]
            if key in present and key not in placed:
                rows.append((key, label, note))
                placed.add(key)
        if rows:
            plan.append((heading, columns, rows))
    rest = [(k, None, None) for k in keys if k not in placed]
    if rest:
        plan.append(('Other', 1, rest))
    return plan
