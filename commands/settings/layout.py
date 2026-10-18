# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""How the Settings dialog arranges module settings into pages. Pure - no adsk - so it is tested.

PAGES, NOT ONE TAB PER MODULE
    Every module that registers settings used to get its own tab. Three of them (Clean Chamfer,
    Color Holes, Surface Offset) hold one or two settings each, so they share one "Design Tools" page,
    each under its own heading with a divider between. Every other module keeps its own page, in the
    order the settings file lists them, with the feature on/off page always first.

WRAPPING
    A Fusion command input draws its name in a fixed-width label column and truncates what does not
    fit. A label longer than WRAP_AT characters is therefore drawn as a full-width, read-only text
    block (which wraps) above an unnamed control, instead of being cut off mid-word.

TWO COLUMNS
    The feature on/off page is a table split into two columns, filled top-to-bottom then left-to-right
    so the alphabetical-ish order still reads down each column.
"""

import math

FEATURE_PAGE_ID = 'FEATURE_ENABLEMENT'

#: Labels longer than this get their own wrapping text block (see module docstring).
WRAP_AT = 46

#: Characters per line of a full-width text block at the dialog's default width.
CHARS_PER_LINE = 78


def combined_pages(module_prefix):
    """The pages that merge several small modules: [(page_id, title, [module_id, ...])]."""
    return [
        ('DESIGN_TOOLS', 'Design Tools', [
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


def needs_wrap(label):
    return len(label or '') > WRAP_AT


def wrap_rows(text, chars_per_line=CHARS_PER_LINE):
    """Rows a read-only text block needs to show 'text' without clipping (at least 1)."""
    return max(1, math.ceil(len(text or '') / max(1, chars_per_line)))


def two_columns(items):
    """Split items into (row, column) cells: top-to-bottom down column 0, then down column 1."""
    rows = math.ceil(len(items) / 2)
    return [(i % rows if rows else 0, i // rows if rows else 0, item) for i, item in enumerate(items)]
