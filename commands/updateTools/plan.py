# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Plan a pull (library -> document) or a push (document -> library) before anything is written.

Pure - no adsk. A plan is a list of rows the review screen shows; each row carries the before and
after tool JSON and the exact field changes (from sync.apply) and rpm clamps (from rpm.clamp_tool)
that writing it would make. The writer later applies EXACTLY the rows' 'after' JSON, so the preview
and the write cannot disagree.

PULL - every operation's document tool is matched against the chosen library. A document tool with
exactly one match gets that match; several matches are an AMBIGUITY the user resolves on the screen
(the row carries every candidate and no choice); none is a miss. The operation's preset is looked up
by name on the matched tool, and a preset the library tool no longer has is flagged rather than
silently dropped.

PUSH - one document tool is matched against every library the user picked; EVERY match becomes a row,
enabled by default (the user unticks any). Each row copies the ticked groups onto the library tool,
then clamps its presets to the machine's rpm cap when the library sits in a machine folder with one.
"""

import copy

from . import machines, matching, rpm, sync, toolrecord


def _rows_by_guid(tools):
    """Group (ref, json) pairs by tool guid, keeping first-seen order."""
    order, groups = [], {}
    for ref, tool_json in tools:
        guid = tool_json.get('guid') or f'noguid:{id(tool_json)}'
        if guid not in groups:
            order.append(guid)
            groups[guid] = []
        groups[guid].append((ref, tool_json))
    return [(guid, groups[guid]) for guid in order]


def plan_pull(operations, library_tools, method, groups):
    """Rows for pulling library tools into the document.

    operations:    [{'ref': op_ref, 'name': str, 'tool': tool_json, 'preset': preset_name or ''}]
    library_tools: [(lib_ref, tool_json)] - the chosen library's tools
    groups:        sync groups to copy from the library tool onto the document tool

    Returns rows: {'tool': doc_json, 'operations': [op dicts], 'candidates': [lib_ref...],
                   'chosen': lib_ref or None, 'status': 'match'|'ambiguous'|'none',
                   'after': json or None, 'changes': [...], 'presets_missing': [names]}
    """
    rows = []
    # An operation with no tool cannot be matched; it gets its own row so it is reported, never
    # silently dropped, and the next operation is still planned.
    for op in operations:
        if not op.get('tool'):
            rows.append({'tool': None, 'summary': {'name': f"{op['name']} (no tool)", 'presets': []},
                         'operations': [op], 'candidates': [], 'chosen': None, 'status': 'no_tool',
                         'after': None, 'changes': [], 'presets_missing': [], 'refused': ''})
    per_tool = _rows_by_guid((op['ref'], op['tool']) for op in operations if op.get('tool'))
    ops_by_ref = {op['ref']: op for op in operations}
    lib_by_ref = dict(library_tools)
    for _guid, members in per_tool:
        doc_json = members[0][1]
        ops = [ops_by_ref[ref] for ref, _ in members]
        candidates = matching.find(doc_json, library_tools, method)
        row = {'tool': doc_json, 'summary': toolrecord.summarize(doc_json), 'operations': ops,
               'candidates': candidates, 'chosen': None, 'status': 'none', 'after': None,
               'changes': [], 'presets_missing': [], 'refused': ''}
        if len(candidates) == 1:
            choose(row, candidates[0], lib_by_ref[candidates[0]], groups)
        elif candidates:
            row['status'] = 'ambiguous'
        rows.append(row)
    return rows


def choose(row, lib_ref, lib_json, groups):
    """Resolve a pull row to one library tool (the user's pick, or the single match)."""
    row['chosen'] = lib_ref
    row['status'] = 'match'
    row['library_summary'] = toolrecord.summarize(lib_json)
    try:
        row['after'], row['changes'] = sync.apply(row['tool'], lib_json, groups)
        row['refused'] = ''
    except sync.SyncRefused as refusal:
        row['after'], row['changes'], row['refused'] = None, [], str(refusal)
    have = {p.casefold() for p in toolrecord.summarize(lib_json)['presets']}
    wanted = {op.get('preset') for op in row['operations'] if op.get('preset')}
    row['presets_missing'] = sorted(p for p in wanted if p.casefold() not in have)
    return row


def plan_push(doc_json, libraries, method, groups, rpm_settings):
    """Rows for pushing one document tool into the matching library tools.

    libraries:    [{'url': str, 'tools': [(index, tool_json), ...]}]
    rpm_settings: the Update Tools settings dict (machines.rpm_cap reads the per-machine caps)

    Returns rows: {'url', 'index', 'before', 'after', 'changes', 'rpm_changes', 'rpm_cap',
                   'machine', 'enabled', 'refused'}
    """
    rows = []
    for library in libraries:
        url = library['url']
        machine = machines.machine_of(url)
        cap = machines.rpm_cap(rpm_settings, machine[0]) if machine else None
        candidates = [(index, tool_json) for index, tool_json in library['tools']]
        for index in matching.find(doc_json, candidates, method):
            before = dict(candidates)[index]
            row = {'url': url, 'index': index, 'before': before, 'after': None, 'changes': [],
                   'rpm_changes': [], 'rpm_cap': cap, 'machine': machine[1] if machine else '',
                   'enabled': True, 'refused': '', 'summary': toolrecord.summarize(before)}
            try:
                after, changes = sync.apply(before, doc_json, groups)
            except sync.SyncRefused as refusal:
                row['refused'] = str(refusal)
                rows.append(row)
                continue
            if cap:
                after, rpm_changes = rpm.clamp_tool(after, cap)
                row['rpm_changes'] = rpm_changes
            row['after'], row['changes'] = after, changes
            rows.append(row)
    return rows


def plan_rpm_audit(libraries, rpm_settings):
    """Rows for clamping every out-of-range preset in machine-folder libraries.

    libraries: [{'url': str, 'tools': [(index, tool_json), ...]}]
    Returns rows (one per tool that changes): {'url', 'index', 'before', 'after', 'rpm_changes',
    'rpm_cap', 'machine', 'enabled'}; libraries without a cap contribute nothing.
    """
    rows = []
    for library in libraries:
        machine = machines.machine_of(library['url'])
        cap = machines.rpm_cap(rpm_settings, machine[0]) if machine else None
        if not cap:
            continue
        for index, tool_json in library['tools']:
            after, changes = rpm.clamp_tool(tool_json, cap)
            if changes:
                rows.append({'url': library['url'], 'index': index, 'before': tool_json,
                             'after': after, 'rpm_changes': changes, 'rpm_cap': cap,
                             'machine': machine[1], 'enabled': True,
                             'summary': toolrecord.summarize(tool_json)})
    return rows


# ---------------------------------------------------------------------------------------------
# An operation's edited cutting values -> the document tool's preset
# ---------------------------------------------------------------------------------------------
#: Operation parameter -> preset JSON value key. Values are the tool's own units (see
#: operation_values_to_preset); the expressions map keeps what the user typed.
_PRESET_VALUE_KEYS = {
    'tool_spindleSpeed': 'n', 'tool_rampSpindleSpeed': 'n_ramp', 'tool_surfaceSpeed': 'v_c',
    'tool_feedCutting': 'v_f', 'tool_feedPlunge': 'v_f_plunge', 'tool_feedRamp': 'v_f_ramp',
    'tool_feedEntry': 'v_f_leadIn', 'tool_feedExit': 'v_f_leadOut',
    'tool_feedTransition': 'v_f_transition', 'tool_feedPerTooth': 'f_z',
    'tool_feedPerRevolution': 'f_n', 'tool_stepdown': 'stepdown', 'tool_stepover': 'stepover',
}
_PRESET_TEXT_KEYS = {'tool_coolant': 'tool-coolant', 'tool_rampAngle': 'ramp-angle'}
_FEED_LIKE = ('v_f', 'v_f_plunge', 'v_f_ramp', 'v_f_leadIn', 'v_f_leadOut', 'v_f_transition')
_LENGTH_LIKE = ('f_z', 'f_n', 'stepdown', 'stepover')


def preset_from_operation(base_preset, values, expressions, unit):
    """A preset JSON carrying an operation's current cutting values.

    base_preset: the document tool's preset the operation uses (its name/id/material are kept)
    values:      {parameter_name: value} in Fusion's INTERNAL units (mm/min feeds, mm lengths,
                 rpm, mm/min surface speed) as the API's .value.value reports them
    expressions: {parameter_name: expression} as typed in the operation dialog
    unit:        the tool's 'unit' ('inches' / 'millimeters') - preset numbers are in the tool's unit
    """
    out = copy.deepcopy(base_preset) if base_preset else {'name': 'From operation'}
    inch = str(unit).lower().startswith('inch')
    feed_div = toolrecord.INCH if inch else 1.0
    # Surface speed: fpm for inch tools (1 fpm = 304.8 mm/min), m/min for mm tools.
    vc_div = 304.8 if inch else 1000.0
    for param, key in _PRESET_VALUE_KEYS.items():
        if param not in values or values[param] is None:
            continue
        value = float(values[param])
        if key == 'v_c':
            value /= vc_div
        elif key in _FEED_LIKE or key in _LENGTH_LIKE:
            value /= feed_div
        out[key] = value
    for param, key in _PRESET_TEXT_KEYS.items():
        if param in values and values[param] is not None:
            out[key] = values[param]
    typed = {p: e for p, e in (expressions or {}).items()
             if p in _PRESET_VALUE_KEYS and isinstance(e, str) and e.strip()}
    if typed:
        out['expressions'] = typed
    return out
