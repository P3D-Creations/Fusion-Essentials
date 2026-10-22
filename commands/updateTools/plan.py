# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Plan a pull (library -> document) or a push (document -> library) before anything is written.

Pure - no adsk. A plan is a list of rows the review page shows. Every candidate carries its field
changes GROUP BY GROUP (sync.preview) and the groups that cannot be copied with the reason, so the
page can show exactly the checked groups' changes. The write is recomputed from the final choices by
resolve_pull / resolve_push with the same sync.apply, so the preview and the write cannot disagree.

PULL - every operation's document tool is ranked against the chosen library (matching.rank). A
candidate is pre-chosen only by matching.choose (auto-select on, one clear winner at the threshold
tier); two document tools whose picks are the same library tool are both left unchosen
('conflict'). A preset an operation uses that the library tool lacks is noted - the document's own
preset of that name is kept by the by-name merge, so nothing is silently dropped. With master
libraries, a candidate in a machine library also offers its master copy's presets limited to the
machine's rpm cap (master_option).

PUSH - one document tool is ranked against every library the user picked; every candidate is
listed and only matching.choose's pick in each library is enabled. Each copies the checked groups
onto the library tool, then clamps its presets to the machine's rpm cap when the library sits in a
machine folder with one. Clamping touches presets only, so a candidate carries two clamp lists -
with and without the Presets group - and the page shows the one matching the Presets check box.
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


def plan_pull(operations, library_tools, method, options=None):
    """Rows for pulling library tools into the document.

    operations:    [{'ref': op_ref, 'name': str, 'tool': tool_json, 'preset': preset_name or ''}]
    library_tools: [(lib_ref, tool_json)] - the chosen library's tools
    options:       {'prefs': matching.choose prefs, 'ctx': matching.score_pair ctx, 'masters':
                    [{'url', 'tools'}] master libraries, 'rpm_cap': the chosen library's cap}

    Returns rows: {'tool': doc_json, 'summary', 'operations': [op dicts], 'status':
                   'match'|'ambiguous'|'review'|'conflict'|'none'|'no_tool', 'chosen': lib_ref or
                   None, 'best_tier', 'conflict_with': [tool names], 'candidates': [candidate(...)]}
    """
    opts = options or {}
    rows = []
    # An operation with no tool cannot be matched; it gets its own row so it is reported, never
    # silently dropped, and the next operation is still planned.
    for op in operations:
        if not op.get('tool'):
            rows.append({'tool': None, 'summary': {'name': f"{op['name']} (no tool)", 'presets': []},
                         'operations': [op], 'candidates': [], 'chosen': None, 'status': 'no_tool',
                         'best_tier': 'no', 'conflict_with': []})
    per_tool = _rows_by_guid((op['ref'], op['tool']) for op in operations if op.get('tool'))
    ops_by_ref = {op['ref']: op for op in operations}
    lib_by_ref = dict(library_tools)
    index = matching.Index(library_tools)
    masters = [{'url': m['url'], 'tools': matching.Index(m['tools'])}
               for m in opts.get('masters') or ()]
    planned = []
    for _guid, members in per_tool:
        doc_json = members[0][1]
        ops = [ops_by_ref[ref] for ref, _ in members]
        ranked = matching.rank(doc_json, index, method, opts.get('ctx'))
        candidates = [dict(candidate(doc_json, ops, c['ref'], lib_by_ref[c['ref']]),
                           score=c['score'], tier=c['tier'], reasons=c['reasons'],
                           vendor=c['vendor'],
                           master=master_option(doc_json, lib_by_ref[c['ref']], masters,
                                                opts.get('rpm_cap')) if masters else None)
                      for c in ranked]
        planned.append({'tool': doc_json, 'summary': toolrecord.summarize(doc_json),
                        'operations': ops, 'candidates': candidates,
                        'chosen': matching.choose(ranked, opts.get('prefs')),
                        'best_tier': ranked[0]['tier'] if ranked else 'no', 'conflict_with': []})
    clashes = matching.shared([(n, row['chosen']) for n, row in enumerate(planned)])
    for n, row in enumerate(planned):
        owners = clashes.get(row['chosen'])
        if owners:
            row['conflict_with'] = [planned[o]['summary']['name'] for o in owners if o != n]
            row['chosen'] = None
        row['status'] = _pull_status(row, bool(owners))
    return rows + planned


def _pull_status(row, clash):
    if clash:
        return 'conflict'
    if row['chosen'] is not None:
        return 'match'
    count = len(row['candidates'])
    return 'none' if not count else ('ambiguous' if count > 1 else 'review')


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


def master_source(lib_json, master_json, cap):
    """(the machine-library tool carrying its master copy's presets, limited to cap with feed per
    tooth held, and the clamp changes). The master holds the ideal speeds; cap None keeps them."""
    limited, clamps = rpm.clamp_tool(master_json, cap) if cap else (master_json, [])
    out = copy.deepcopy(lib_json)
    # LIVE CHECK: a preset taken from another library tool's JSON (its own preset guids) pulls into
    # a document tool like the machine copy's preset does; sync.merge_presets keeps the target ids.
    out.setdefault('start-values', {})['presets'] = copy.deepcopy(toolrecord.presets(limited))
    return out, clamps


def master_option(doc_json, lib_json, masters, cap):
    """The master-library side of one pull candidate: {'found': False, 'reason': 'none' |
    'several'}, or {'found': True, 'url', 'index', 'json' (master_source) or None, 'changes',
    'refused', 'clamps', 'why'}; 'why' says why the master's presets are not offered."""
    found, reason = matching.master_copy(lib_json, masters)
    if found is None:
        return {'found': False, 'reason': reason}
    out = {'found': True, 'url': found['url'], 'index': found['index'], 'json': None,
           'changes': {}, 'refused': {}, 'clamps': [], 'why': ''}
    if toolrecord.unit_factor(found['json']) != toolrecord.unit_factor(lib_json):
        out['why'] = 'The master tool uses another unit, so its presets are not offered.'
        return out
    source, out['clamps'] = master_source(lib_json, found['json'], cap)
    out['json'] = source
    out['changes'], out['refused'] = sync.preview(doc_json, source)
    return out


def _refusal(refused, groups):
    return next((refused[g] for g in groups if g in refused), '')


def resolve_pull(row, ref, groups, presets_from='copy'):
    """(document tool JSON for the chosen candidate with the final groups, '') or (None, why).
    presets_from 'master' takes the candidate's master_option source instead of the tool."""
    cand = next((c for c in row['candidates'] if str(c['ref']) == str(ref)), None)
    if cand is None:
        return None, 'The selected library tool is not a match for this tool. Select Preview again.'
    source, refused = cand['json'], cand.get('refused') or {}
    if presets_from == 'master':
        master = cand.get('master') or {}
        if not master.get('json'):
            return None, ('The library tool has no master copy to take presets from. Select '
                          'Preview again.')
        source, refused = master['json'], master.get('refused') or {}
    why = _refusal(refused, groups)
    if why:
        return None, why
    try:
        after, _changes = sync.apply(row['tool'], source, groups)
    except sync.SyncRefused as refusal:
        return None, str(refusal)
    return after, ''


def plan_push(doc_json, libraries, method, rpm_settings, presets_refused='', options=None):
    """Candidates for pushing one document tool into the matching library tools.

    libraries:       [{'url': str, 'tools': [(index, tool_json), ...]}]
    rpm_settings:    the Tool Sync settings dict (machines.rpm_cap reads the per-machine caps)
    presets_refused: a reason the Presets group cannot travel for this tool ('' when it can)
    options:         {'prefs', 'ctx'} as plan_pull

    Returns rows, ranked within each library: {'url', 'index', 'before', 'summary', 'machine',
                   'rpm_cap', 'changes': {group: [change]}, 'refused': {group: why},
                   'rpm_changes': {'with_presets': [clamp], 'without_presets': [clamp]},
                   'enabled', 'score', 'tier', 'reasons', 'vendor'}
    """
    opts = options or {}
    rows = []
    for library in libraries:
        url = library['url']
        machine = machines.machine_of(url)
        cap = machines.rpm_cap(rpm_settings, machine[0]) if machine else None
        by_index = dict(library['tools'])
        ranked = matching.rank(doc_json, library['tools'], method, opts.get('ctx'))
        pick = matching.choose(ranked, opts.get('prefs'))
        for ranked_one in ranked:
            index = ranked_one['ref']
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
                         'enabled': pick is not None and index == pick,
                         'score': ranked_one['score'], 'tier': ranked_one['tier'],
                         'reasons': ranked_one['reasons'], 'vendor': ranked_one['vendor']})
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
#: operation_values_to_preset); the expressions map keeps what the user typed. A preset has no
#: retract feedrate, so tool_feedRetract stays on the operation.
_PRESET_VALUE_KEYS = {
    'tool_spindleSpeed': 'n', 'tool_rampSpindleSpeed': 'n_ramp', 'tool_surfaceSpeed': 'v_c',
    'tool_feedCutting': 'v_f', 'tool_feedPlunge': 'v_f_plunge', 'tool_feedRamp': 'v_f_ramp',
    'tool_feedEntry': 'v_f_leadIn', 'tool_feedExit': 'v_f_leadOut',
    'tool_feedTransition': 'v_f_transition',
    'tool_feedPerTooth': 'f_z', 'tool_feedPerRevolution': 'f_n', 'tool_stepdown': 'stepdown',
    'tool_stepover': 'stepover',
}
_PRESET_TEXT_KEYS = {'tool_coolant': 'tool-coolant', 'tool_rampAngle': 'ramp-angle'}
_FEED_LIKE = ('v_f', 'v_f_plunge', 'v_f_ramp', 'v_f_leadIn', 'v_f_leadOut', 'v_f_transition')
_LENGTH_LIKE = ('f_z', 'f_n', 'stepdown', 'stepover')
#: The flag a written key sets: Fusion turns it on when the key is present (measured), so the
#: plan sets it too and the written preset reads back as written.
_FLAGGED_KEYS = {'stepdown': 'use-stepdown', 'stepover': 'use-stepover'}
#: A stepover within this relative tolerance of the tool diameter is a full-width cut: no stepover.
FULL_WIDTH_REL_TOL = 1e-3
#: The cutting values Save Preset may leave out: field -> (operation parameter, preset key, flag).
OPTIONAL_FIELDS = {'stepdown': ('tool_stepdown', 'stepdown', 'use-stepdown'),
                   'stepover': ('tool_stepover', 'stepover', 'use-stepover'),
                   'ramp_angle': ('tool_rampAngle', 'ramp-angle', None)}
#: The Use box of a flagged field: off, the preset does not use it (flag False, no key written).
USE_FIELDS = {'stepdown': 'use_stepdown', 'stepover': 'use_stepover'}
#: Save Preset's check boxes, in page order: the Use boxes and the OPTIONAL_FIELDS.
PRESET_CHOICES = ('use_stepdown', 'stepdown', 'use_stepover', 'stepover', 'ramp_angle')
#: Where an operation shows its ramp angle, first present wins (measured): 2D strategies show
#: rampAngle (= tool_rampAngle), Bore shows plungeAngle; tool_rampAngle itself is hidden.
#: library.operation_cutting_values reads the first two only while they are visible.
RAMP_ANGLE_SOURCES = ('rampAngle', 'plungeAngle', 'tool_rampAngle')

#: Fusion's internal length unit is the centimetre: a 0.15 mm chip load reads 0.015.
_CM_TO_MM = 10.0


def full_width_stepover(values, unit, diameter):
    """True when the operation's tool_stepover (cm) equals the tool diameter (DC, in the tool's
    unit) within FULL_WIDTH_REL_TOL, once converted to the tool's unit."""
    stepover = (values or {}).get('tool_stepover')
    if stepover is None or not isinstance(diameter, (int, float)) or diameter <= 0:
        return False
    to_tool_unit = toolrecord.INCH if str(unit).lower().startswith('inch') else 1.0
    return abs(float(stepover) * _CM_TO_MM / to_tool_unit - diameter) <= (
        FULL_WIDTH_REL_TOL * diameter)


class PresetChoiceError(ValueError):
    """A Use box is on with no value to use; the message names the box to change."""


def from_operation(include, field, new):
    """True when the preset takes OPTIONAL_FIELDS field from the operation: include is the checked
    PRESET_CHOICES (None: everything). A new preset saves every field it uses."""
    if include is None:
        return True
    use = USE_FIELDS.get(field)
    if use is None:
        return field in include
    return use in include and (field in include or new)


def _sources(include, values, base, kept):
    """{field: the preset its key, flag and expression come from, or None (not written)} for each
    OPTIONAL_FIELDS field not taken from the operation (from_operation). Raises PresetChoiceError."""
    out = {}
    if include is None:
        return out
    for field, (param, key, flag) in OPTIONAL_FIELDS.items():
        taken = from_operation(include, field, kept is None)
        if taken and values.get(param) is not None:
            continue
        if flag is None:
            if not taken:
                out[field] = kept      # a new preset leaves it to Fusion (sync.FILLED_PRESET_KEYS)
            continue
        if USE_FIELDS[field] not in include:
            out[field] = None
            continue
        source = kept if kept is not None else base
        if key not in (source or {}):
            name = (source or {}).get('name', '')
            if not taken:
                raise PresetChoiceError(f'Preset {name} stores no {field}. Select Save {field}.')
            stored = f' and preset {name} stores none' if source else ''
            raise PresetChoiceError(f'The operation has no {field}{stored}. Clear Use {field}.')
        out[field] = source
    return out


def preset_from_operation(base_preset, values, expressions, unit, diameter=None, include=None,
                          kept=None):
    """A preset JSON carrying an operation's current cutting values.

    base_preset: the document tool's preset the operation uses (its name/id/material are kept)
    values:      {parameter_name: value} in Fusion's INTERNAL units as .value.value reports them:
                 feeds mm/min, lengths (feed per tooth/rev, stepdown, stepover) cm, rpm, surface
                 speed mm/min; the ramp angle (deg) is the first of RAMP_ANGLE_SOURCES present
    expressions: {parameter_name: expression} from the operation. A preset holds only what the user
                 typed, so an expression is kept when it is a plain literal ('34000.', '600 fpm',
                 '.003 in') or is the base preset's own expression for that field; Fusion's default
                 formulas ('tool_diameter * Math.PI * tool_spindleSpeed') are dropped
    unit:        the tool's 'unit' ('inches' / 'millimeters') - preset numbers are in the tool's unit
    diameter:    the tool's DC in its unit. A written stepdown / stepover sets its use-* flag True;
                 a full-width stepover (full_width_stepover) is not written and sets use-stepover
                 False; with no value on the operation the flag stays as the base has it.
    include:     the checked PRESET_CHOICES (None: everything from the operation). Use off: the
                 key is not written and its flag is False. Use on: the operation's value, or with
                 Save off or no value on the operation the stored one (kept, the preset updated;
                 base for a new preset) with the flag on - PresetChoiceError when there is none.
                 Ramp angle off: kept's, or for a new preset none (Fusion files its own).
    """
    out = copy.deepcopy(base_preset) if base_preset else {'name': 'From operation'}
    ramp = next((values[p] for p in RAMP_ANGLE_SOURCES if values.get(p) is not None), None)
    values = dict(values, tool_rampAngle=ramp)
    base_expressions = (base_preset or {}).get('expressions') or {}
    sources = _sources(include, values, base_preset, kept)
    skipped = {OPTIONAL_FIELDS[f][0] for f in sources}
    if 'tool_stepover' not in skipped and full_width_stepover(values, unit, diameter):
        skipped.add('tool_stepover')
        out.pop('stepover', None)
        out['use-stepover'] = False
    inch = str(unit).lower().startswith('inch')
    to_tool_unit = toolrecord.INCH if inch else 1.0
    # Surface speed: fpm for inch tools (1 fpm = 304.8 mm/min), m/min for mm tools.
    vc_div = 304.8 if inch else 1000.0
    for param, key in _PRESET_VALUE_KEYS.items():
        if param not in values or values[param] is None or param in skipped:
            continue
        value = float(values[param])
        if key == 'v_c':
            value /= vc_div
        elif key in _FEED_LIKE:
            value /= to_tool_unit
        elif key in _LENGTH_LIKE:
            value = value * _CM_TO_MM / to_tool_unit
        out[key] = value
        if key in _FLAGGED_KEYS:
            out[_FLAGGED_KEYS[key]] = True
    for param, key in _PRESET_TEXT_KEYS.items():
        if param in values and values[param] is not None and param not in skipped:
            out[key] = values[param]
    typed = {p: e for p, e in (expressions or {}).items()
             if p in _PRESET_VALUE_KEYS and p not in skipped and isinstance(e, str) and e.strip()
             and (rpm.literal(e) is not None or base_expressions.get(p) == e)}
    for field, source in sources.items():
        param, key, flag = OPTIONAL_FIELDS[field]
        if key in (source or {}):
            out[key] = copy.deepcopy(source[key])
        else:
            out.pop(key, None)
        if flag:
            out[flag] = source is not None
        held = (source or {}).get('expressions') or {}
        if param in held:
            typed[param] = held[param]
    if typed:
        out['expressions'] = typed
    else:
        out.pop('expressions', None)
    return out
