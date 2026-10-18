# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Plan a pull (library -> document) or a push (document -> library) before anything is written.

Pure - no adsk. A plan is a list of rows the review page shows. Every candidate carries its field
changes GROUP BY GROUP (sync.preview) and the groups that cannot be copied with the reason, so the
page can show exactly the checked groups' changes. The write is recomputed from the final choices by
resolve_pull / resolve_push with the same sync.apply, so the preview and the write cannot disagree.

PULL - every operation's document tool is matched against the chosen library. Exactly one match is
pre-chosen; several are an AMBIGUITY the user resolves on the page (no choice is made); none is a
miss. A preset an operation uses that the library tool lacks is noted - the document's own preset
of that name is kept by the by-name merge, so nothing is silently dropped.

PUSH - one document tool is matched against every library the user picked; EVERY match becomes a
candidate, enabled by default (the user clears any). Each copies the checked groups onto the library
tool, then clamps its presets to the machine's rpm cap when the library sits in a machine folder
with one. Clamping touches presets only, so a candidate carries two clamp lists - with and without
the Presets group - and the page shows the one matching the Presets check box.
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


def plan_pull(operations, library_tools, method):
    """Rows for pulling library tools into the document.

    operations:    [{'ref': op_ref, 'name': str, 'tool': tool_json, 'preset': preset_name or ''}]
    library_tools: [(lib_ref, tool_json)] - the chosen library's tools

    Returns rows: {'tool': doc_json, 'summary', 'operations': [op dicts], 'status':
                   'match'|'ambiguous'|'none'|'no_tool', 'chosen': lib_ref or None,
                   'candidates': [candidate(...)]}
    """
    rows = []
    # An operation with no tool cannot be matched; it gets its own row so it is reported, never
    # silently dropped, and the next operation is still planned.
    for op in operations:
        if not op.get('tool'):
            rows.append({'tool': None, 'summary': {'name': f"{op['name']} (no tool)", 'presets': []},
                         'operations': [op], 'candidates': [], 'chosen': None, 'status': 'no_tool'})
    per_tool = _rows_by_guid((op['ref'], op['tool']) for op in operations if op.get('tool'))
    ops_by_ref = {op['ref']: op for op in operations}
    lib_by_ref = dict(library_tools)
    for _guid, members in per_tool:
        doc_json = members[0][1]
        ops = [ops_by_ref[ref] for ref, _ in members]
        refs = matching.find(doc_json, library_tools, method)
        candidates = [candidate(doc_json, ops, ref, lib_by_ref[ref]) for ref in refs]
        status = 'match' if len(refs) == 1 else ('ambiguous' if refs else 'none')
        rows.append({'tool': doc_json, 'summary': toolrecord.summarize(doc_json), 'operations': ops,
                     'candidates': candidates, 'chosen': refs[0] if len(refs) == 1 else None,
                     'status': status})
    return rows


def candidate(doc_json, ops, ref, lib_json):
    """One library tool as a pull candidate.

    {'ref', 'json', 'summary', 'changes': {group: [change]}, 'refused': {group: why},
     'presets_missing': [preset names the operations use that the library tool lacks]}
    """
    changes, refused = sync.preview(doc_json, lib_json)
    out = {'ref': ref, 'json': lib_json, 'summary': toolrecord.summarize(lib_json),
           'changes': changes, 'refused': refused}
    have = {p.casefold() for p in out['summary']['presets']}
    wanted = {op.get('preset') for op in ops if op.get('preset')}
    out['presets_missing'] = sorted(p for p in wanted if p.casefold() not in have)
    return out


def _refusal(refused, groups):
    return next((refused[g] for g in groups if g in refused), '')


def resolve_pull(row, ref, groups):
    """(document tool JSON for the chosen candidate with the final groups, '') or (None, why)."""
    cand = next((c for c in row['candidates'] if str(c['ref']) == str(ref)), None)
    if cand is None:
        return None, 'The selected library tool is not a match for this tool. Select Preview again.'
    why = _refusal(cand.get('refused') or {}, groups)
    if why:
        return None, why
    try:
        after, _changes = sync.apply(row['tool'], cand['json'], groups)
    except sync.SyncRefused as refusal:
        return None, str(refusal)
    return after, ''


def plan_push(doc_json, libraries, method, rpm_settings, presets_refused=''):
    """Candidates for pushing one document tool into the matching library tools.

    libraries:       [{'url': str, 'tools': [(index, tool_json), ...]}]
    rpm_settings:    the Tool Sync settings dict (machines.rpm_cap reads the per-machine caps)
    presets_refused: a reason the Presets group cannot travel for this tool ('' when it can)

    Returns rows: {'url', 'index', 'before', 'summary', 'machine', 'rpm_cap', 'changes':
                   {group: [change]}, 'refused': {group: why}, 'rpm_changes': {'with_presets':
                   [clamp], 'without_presets': [clamp]}, 'enabled'}
    """
    rows = []
    for library in libraries:
        url = library['url']
        machine = machines.machine_of(url)
        cap = machines.rpm_cap(rpm_settings, machine[0]) if machine else None
        candidates = [(index, tool_json) for index, tool_json in library['tools']]
        by_index = dict(candidates)
        for index in matching.find(doc_json, candidates, method):
            before = by_index[index]
            changes, refused = sync.preview(before, doc_json)
            if presets_refused:
                refused['presets'] = presets_refused
                changes.pop('presets', None)
            clamps = {'with_presets': [], 'without_presets': []}
            if cap:
                clamps['without_presets'] = rpm.clamp_tool(before, cap)[1]
                if 'presets' not in refused:
                    with_presets = sync.apply(before, doc_json, ['presets'])[0]
                    clamps['with_presets'] = rpm.clamp_tool(with_presets, cap)[1]
            rows.append({'url': url, 'index': index, 'before': before,
                         'summary': toolrecord.summarize(before),
                         'machine': machine[1] if machine else '', 'rpm_cap': cap,
                         'changes': changes, 'refused': refused, 'rpm_changes': clamps,
                         'enabled': True})
    return rows


def resolve_push(row, doc_json, groups):
    """(library tool JSON with the final groups and its rpm clamp, '') or (None, why)."""
    why = _refusal(row.get('refused') or {}, groups)
    if why:
        return None, why
    try:
        after, _changes = sync.apply(row['before'], doc_json, groups)
    except sync.SyncRefused as refusal:
        return None, str(refusal)
    if row.get('rpm_cap'):
        after, _rpm = rpm.clamp_tool(after, row['rpm_cap'])
    return after, ''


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
#: operation_values_to_preset); the expressions map keeps what the user typed. LIVE CHECK (live
#: check 4): tool_feedRetract / v_f_retract, tool_stepdown and tool_stepover names and units.
_PRESET_VALUE_KEYS = {
    'tool_spindleSpeed': 'n', 'tool_rampSpindleSpeed': 'n_ramp', 'tool_surfaceSpeed': 'v_c',
    'tool_feedCutting': 'v_f', 'tool_feedPlunge': 'v_f_plunge', 'tool_feedRamp': 'v_f_ramp',
    'tool_feedEntry': 'v_f_leadIn', 'tool_feedExit': 'v_f_leadOut',
    'tool_feedTransition': 'v_f_transition', 'tool_feedRetract': 'v_f_retract',
    'tool_feedPerTooth': 'f_z', 'tool_feedPerRevolution': 'f_n', 'tool_stepdown': 'stepdown',
    'tool_stepover': 'stepover',
}
_PRESET_TEXT_KEYS = {'tool_coolant': 'tool-coolant', 'tool_rampAngle': 'ramp-angle'}
_FEED_LIKE = ('v_f', 'v_f_plunge', 'v_f_ramp', 'v_f_leadIn', 'v_f_leadOut', 'v_f_transition',
              'v_f_retract')
_LENGTH_LIKE = ('f_z', 'f_n', 'stepdown', 'stepover')


#: Fusion's internal length unit is the centimetre: a 0.15 mm chip load reads 0.015.
_CM_TO_MM = 10.0


def preset_from_operation(base_preset, values, expressions, unit):
    """A preset JSON carrying an operation's current cutting values.

    base_preset: the document tool's preset the operation uses (its name/id/material are kept)
    values:      {parameter_name: value} in Fusion's INTERNAL units as .value.value reports them:
                 feeds mm/min, lengths (feed per tooth/rev, stepdown, stepover) cm, rpm, surface
                 speed mm/min
    expressions: {parameter_name: expression} from the operation. A preset holds only what the user
                 typed, so an expression is kept when it is a plain literal ('34000.', '600 fpm',
                 '.003 in') or is the base preset's own expression for that field; Fusion's default
                 formulas ('tool_diameter * Math.PI * tool_spindleSpeed') are dropped
    unit:        the tool's 'unit' ('inches' / 'millimeters') - preset numbers are in the tool's unit
    """
    out = copy.deepcopy(base_preset) if base_preset else {'name': 'From operation'}
    base_expressions = (base_preset or {}).get('expressions') or {}
    inch = str(unit).lower().startswith('inch')
    to_tool_unit = toolrecord.INCH if inch else 1.0
    # Surface speed: fpm for inch tools (1 fpm = 304.8 mm/min), m/min for mm tools.
    vc_div = 304.8 if inch else 1000.0
    for param, key in _PRESET_VALUE_KEYS.items():
        if param not in values or values[param] is None:
            continue
        value = float(values[param])
        if key == 'v_c':
            value /= vc_div
        elif key in _FEED_LIKE:
            value /= to_tool_unit
        elif key in _LENGTH_LIKE:
            value = value * _CM_TO_MM / to_tool_unit
        out[key] = value
    for param, key in _PRESET_TEXT_KEYS.items():
        if param in values and values[param] is not None:
            out[key] = values[param]
    typed = {p: e for p, e in (expressions or {}).items()
             if p in _PRESET_VALUE_KEYS and isinstance(e, str) and e.strip()
             and (rpm.literal(e) is not None or base_expressions.get(p) == e)}
    if typed:
        out['expressions'] = typed
    else:
        out.pop('expressions', None)
    return out
