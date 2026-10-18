# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The document's own tool library: clean unused tools, find and merge duplicates. Pure - no adsk.

Inputs are plain data: doc_tools = [(index, tool_json)] in document-library order and
usage = {index: [operation name, ...]} (library.document_tool_usage). The Fusion side
(library.remove_document_tools, relink_preserving, apply_dedupe) does the writing and the verifying.

CLEAN
    A tool no operation uses is removable. A tool whose usage could not be read (its index is ABSENT
    from usage) is NOT unused - it is listed as 'unknown', disabled, so a read failure can never
    turn into a deleted tool.

DUPLICATES - IDENTICAL vs NEAR
    Shops pick one library tool twice and get two copies (new guids, maybe different numbers).
    same_cutter(a, b) is the identity seam: type, the identity geometry (IDENTITY_GEOMETRY, lengths
    in mm, within GEOMETRY_TOL_MM) and vendor / product id (normalised; a blank on either side is
    no evidence and is not compared). The hybrid scorer in research/tool-matching-design.md can
    replace same_cutter later (tier 'certain' == same cutter) without touching the grouping below.
    Two tools that are the same cutter are then
        IDENTICAL  same holder (guid or description), same LB within LB_TOL_MM and the same presets
                   (by name; every cutting value within PRESET_REL_TOL, converted to mm units;
                   typed expressions when both tools share a unit). Tool number may differ.
        NEAR       anything else - the same cutter in a different assembly. Never merged
                   automatically: the user picks merge-into or renumber.

THE KEEPER
    Of an identical set, the tool more operations use is kept; a tie goes to the lower tool number,
    then the lower index. Every other copy's operations are relinked to the keeper. A relink to a
    keeper with a different number CHANGES THE NUMBER THOSE OPERATIONS POST WITH - the row says so.
"""

import copy
import re

from . import app_data, sync, toolrecord

#: The geometry that identifies a cutter (matching.py uses the same list). LB is the assembly's.
IDENTITY_GEOMETRY = ('DC', 'NOF', 'RE', 'LCF', 'OAL', 'SFDM', 'TA', 'SIG', 'NT', 'TP')
GEOMETRY_TOL_MM = 1e-6
LB_TOL_MM = 0.01
PRESET_REL_TOL = 1e-6
PRESET_ABS_TOL = 1e-9
#: The words the page shows for compare()'s difference keys.
DIFFERENCE_WORDS = {'holder': 'holder', 'LB': 'length below holder', 'presets': 'presets'}
#: Preset values compared between two copies; feeds and lengths are converted to mm units first.
PRESET_NUMBER_KEYS = ('n', 'n_ramp', 'v_c', 'v_f', 'v_f_plunge', 'v_f_ramp', 'v_f_leadIn',
                      'v_f_leadOut', 'v_f_transition', 'v_f_retract', 'f_z', 'f_n', 'stepdown',
                      'stepover', 'ramp-angle')
PRESET_TEXT_KEYS = ('tool-coolant',)
_PRESET_FEED_KEYS = ('v_f', 'v_f_plunge', 'v_f_ramp', 'v_f_leadIn', 'v_f_leadOut', 'v_f_transition',
                     'v_f_retract')
_PRESET_LENGTH_KEYS = ('f_z', 'f_n', 'stepdown', 'stepover')
_FPM_TO_M_PER_MIN = 0.3048

#: Restore check for an operation's cutting parameters (library.relink_preserving).
CUTTING_REL_TOL = 1e-9
CUTTING_ABS_TOL = 1e-12


# ---------------------------------------------------------------------------------------------
# Normalising
# ---------------------------------------------------------------------------------------------
def norm_id(value):
    """Vendor / product id as a comparable key: casefold, whitespace and punctuation removed."""
    return re.sub(r'[\W_]+', '', str(value or '').casefold())


def _norm_name(value):
    return ' '.join(str(value or '').split()).casefold()


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _close(a, b, rel, floor):
    a, b = float(a), float(b)
    return abs(a - b) <= max(floor, rel * max(abs(a), abs(b)))


#: Fusion's clone of a document tool carries a brace-style guid ('{c94afbd9-...}') - measured live
#: when an operation's preset is set to one Fusion did not auto-select.
_BRACE_GUID = re.compile(r'^\{[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}$')


def is_brace_guid(guid):
    return bool(_BRACE_GUID.match(str(guid or '')))


def same_apart_from_guid(a, b):
    """True when two tool JSONs are equal (float noise aside) once their guids are set aside."""
    def strip(tool_json):
        return {k: v for k, v in tool_json.items() if k != 'guid'}
    return sync.same_value(strip(a), strip(b))


def clones_in(indices, tools):
    """{clone index: [original index]} - a brace-guid entry whose JSON equals a non-brace entry's
    apart from the guid is Fusion's clone of it (every such original is listed)."""
    originals = [i for i in indices if not is_brace_guid(tools[i].get('guid'))]
    out = {}
    for i in indices:
        if is_brace_guid(tools[i].get('guid')):
            source = [o for o in originals if same_apart_from_guid(tools[o], tools[i])]
            if source:
                out[i] = source
    return out


def number_of(tool_json):
    number = toolrecord.post(tool_json).get('number')
    return number if _is_number(number) else None


# ---------------------------------------------------------------------------------------------
# Identity and classification
# ---------------------------------------------------------------------------------------------
def same_cutter(a, b):
    """(same, [reason]) - is b the same cutter as a? Reasons name what differs.

    THE IDENTITY SEAM: the scored matcher (research/tool-matching-design.md) may replace this, so
    callers use only its boolean and its reasons.
    """
    reasons = []
    if (a.get('type') or '') != (b.get('type') or ''):
        reasons.append(f"type {a.get('type') or 'None'} vs {b.get('type') or 'None'}")
    ga, gb = toolrecord.geometry_mm(a), toolrecord.geometry_mm(b)
    for key in IDENTITY_GEOMETRY:
        va, vb = ga.get(key), gb.get(key)
        if va is None and vb is None:
            continue
        if va is None or vb is None or abs(float(va) - float(vb)) > GEOMETRY_TOL_MM:
            label, unit = app_data.field_label(f'geometry.{key}', False)
            reasons.append(f'{label} {_fmt_value(va, unit)} vs {_fmt_value(vb, unit)}')
    for field in ('vendor', 'product-id'):
        ka, kb = norm_id(a.get(field)), norm_id(b.get(field))
        if ka and kb and ka != kb:
            reasons.append(f'{app_data.TOOL_FIELDS[field]} {a.get(field)} vs {b.get(field)}')
    return not reasons, reasons


def _fmt_value(value, unit):
    """A compared number for a reason: 6 significant digits and its unit, or 'None'."""
    if value is None:
        return 'None'
    return f'{float(value):.6g} {unit}'.strip()


def _same_holder(a, b):
    ha, hb = a.get('holder') or {}, b.get('holder') or {}
    guid_a, guid_b = ha.get('guid') or '', hb.get('guid') or ''
    desc_a, desc_b = _norm_name(ha.get('description')), _norm_name(hb.get('description'))
    if guid_a and guid_a == guid_b:
        return True
    if desc_a and desc_a == desc_b:
        return True
    # Neither holder names itself: both absent is the same (no holder), anything else is not.
    return not (guid_a or guid_b or desc_a or desc_b)


def holder_label(tool_json):
    holder = tool_json.get('holder') or {}
    return holder.get('description') or holder.get('guid') or '(no holder)'


def lb_mm(tool_json):
    return toolrecord.geometry_mm(tool_json).get(toolrecord.LBH_KEY)


def _same_lb(a, b):
    la, lb = lb_mm(a), lb_mm(b)
    if la is None or lb is None:
        return la is None and lb is None
    return abs(la - lb) <= LB_TOL_MM


def _preset_in_mm(preset, tool_json):
    """A preset's comparable numbers with feeds in mm/min, lengths in mm, surface speed m/min."""
    factor = toolrecord.unit_factor(tool_json)
    out = {}
    for key in PRESET_NUMBER_KEYS:
        value = preset.get(key)
        if not _is_number(value):
            out[key] = value
            continue
        value = float(value)
        if key in _PRESET_FEED_KEYS or key in _PRESET_LENGTH_KEYS:
            value *= factor
        elif key == 'v_c' and factor != 1.0:
            value *= _FPM_TO_M_PER_MIN
        out[key] = value
    return out


def preset_differences(a, b):
    """['Preset <name>: <field label>' ...] - empty when both tools carry the same presets."""
    pa = sorted(toolrecord.presets(a), key=lambda p: _norm_name(p.get('name')))
    pb = sorted(toolrecord.presets(b), key=lambda p: _norm_name(p.get('name')))
    names_a = [_norm_name(p.get('name')) for p in pa]
    names_b = [_norm_name(p.get('name')) for p in pb]
    if names_a != names_b:
        return ['presets ' + (', '.join(p.get('name', '') for p in pa) or 'None') + ' vs '
                + (', '.join(p.get('name', '') for p in pb) or 'None')]
    same_unit = toolrecord.unit_factor(a) == toolrecord.unit_factor(b)
    out = []
    for preset_a, preset_b in zip(pa, pb):
        name = preset_a.get('name', '')
        va, vb = _preset_in_mm(preset_a, a), _preset_in_mm(preset_b, b)
        for key in PRESET_NUMBER_KEYS:
            x, y = va.get(key), vb.get(key)
            if x is None and y is None:
                continue
            if _is_number(x) and _is_number(y):
                if _close(x, y, PRESET_REL_TOL, PRESET_ABS_TOL):
                    continue
            elif x == y:
                continue
            out.append(f'preset {name}: {app_data.preset_field(key, False)[0]}')
        for key in PRESET_TEXT_KEYS:
            if preset_a.get(key) != preset_b.get(key):
                out.append(f'preset {name}: {app_data.preset_field(key, False)[0]}')
        if same_unit and (preset_a.get('expressions') or {}) != (preset_b.get('expressions') or {}):
            out.append(f'preset {name}: expressions')
    return out


def compare(a, b):
    """{'relation': 'identical'|'near'|'different', 'differences': [field], 'reasons': [str]}.

    differences names the assembly fields that make a same-cutter pair NEAR: 'holder', 'LB',
    'presets'. reasons carries the detail (which preset key, the cutter mismatch).
    """
    same, why = same_cutter(a, b)
    if not same:
        return {'relation': 'different', 'differences': [], 'reasons': why}
    differences, reasons = [], []
    if not _same_holder(a, b):
        differences.append('holder')
        reasons.append(f'holder {holder_label(a)} vs {holder_label(b)}')
    if not _same_lb(a, b):
        differences.append('LB')
        reasons.append(f'length below holder {_fmt_mm(lb_mm(a))} vs {_fmt_mm(lb_mm(b))}')
    presets = preset_differences(a, b)
    if presets:
        differences.append('presets')
        reasons.extend(presets)
    return {'relation': 'near' if differences else 'identical', 'differences': differences,
            'reasons': reasons}


def _fmt_mm(value):
    return _fmt_value(value, 'mm')


# ---------------------------------------------------------------------------------------------
# Function 1: clean unused tools
# ---------------------------------------------------------------------------------------------
def plan_clean(doc_tools, usage):
    """Rows for the tools no operation uses.

    doc_tools: [(index, tool_json)]; usage: {index: [operation names]} - an index ABSENT from usage
    means its usage could not be read.
    Returns rows in index order: {'index', 'guid', 'summary', 'status': 'unused'|'unknown',
    'enabled', 'why'}. 'unknown' rows are disabled and are never removed by a default apply.
    """
    rows = []
    for index, tool_json in sorted(doc_tools, key=lambda pair: pair[0]):
        base = {'index': index, 'guid': tool_json.get('guid', ''),
                'summary': toolrecord.summarize(tool_json)}
        if index not in usage:
            rows.append(dict(base, status='unknown', enabled=False,
                             why='Which operations use this tool could not be read, so it is not '
                                 'removed.'))
        elif not usage[index]:
            rows.append(dict(base, status='unused', enabled=True, why=''))
    return rows


def removal_order(indices):
    """Distinct indices, highest first - removing one shifts every later index down by one."""
    return sorted({int(i) for i in indices}, reverse=True)


def verify_removal(before, after, targets, protected=()):
    """Compare two reads of the document library around a removal. Pure.

    before / after: [guid] in library order; targets: guids meant to go; protected: guids that
    must stay (tools in use). Returns {'removed': [guid], 'still_there': [guid],
    'lost': [guid]} - lost is every non-target tool that vanished (a protected one included).
    """
    remaining = list(after)
    removed, still_there = [], []
    for guid in targets:
        if guid in remaining:
            still_there.append(guid)
        else:
            removed.append(guid)
    expected = list(before)
    for guid in targets:
        if guid in expected:
            expected.remove(guid)
    lost = []
    pool = list(remaining)
    for guid in expected:
        if guid in pool:
            pool.remove(guid)
        else:
            lost.append(guid)
    for guid in protected:
        if guid not in remaining and guid not in lost:
            lost.append(guid)
    return {'removed': removed, 'still_there': still_there, 'lost': lost}


# ---------------------------------------------------------------------------------------------
# Function 2: duplicates
# ---------------------------------------------------------------------------------------------
def find_duplicates(doc_tools):
    """Groups of document tools that are the same cutter.

    A tool joins a group only when it is the same cutter as EVERY member (no chains through a blank
    product id). Within a group, tools identical to each other form a class.
    Returns [{'members': [index], 'tools': {index: tool_json}, 'classes': [[index]],
              'kind': 'identical'|'near', 'pairs': [{'a', 'b', 'relation', 'differences',
              'reasons'}], 'notes': [str]}] - only groups of two or more tools, in index order.
    """
    ordered = sorted(doc_tools, key=lambda pair: pair[0])
    groups = []
    for index, tool_json in ordered:
        home = None
        for group in groups:
            if all(same_cutter(group['tools'][m], tool_json)[0] for m in group['members']):
                home = group
                break
        if home is None:
            groups.append({'members': [index], 'tools': {index: tool_json}})
        else:
            home['members'].append(index)
            home['tools'][index] = tool_json
    out = []
    for group in groups:
        if len(group['members']) < 2:
            continue
        tools = group['tools']
        classes = []
        for index in group['members']:
            target = next((c for c in classes
                           if all(compare(tools[m], tools[index])['relation'] == 'identical'
                                  for m in c)), None)
            if target is None:
                classes.append([index])
            else:
                target.append(index)
        pairs = []
        members = group['members']
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                result = compare(tools[a], tools[b])
                pairs.append(dict(result, a=a, b=b))
        notes = []
        names = {_norm_name(tools[m].get('description')) for m in members}
        if len(names) > 1:
            notes.append('The descriptions differ: ' + ', '.join(
                tools[m].get('description', '') or 'None' for m in members) + '.')
        out.append({'members': list(members), 'tools': dict(tools), 'classes': classes,
                    'kind': 'identical' if len(classes) == 1 else 'near', 'pairs': pairs,
                    'notes': notes})
    return out


def next_free_number(number_in_use, start=1):
    """The lowest tool number >= start not in number_in_use."""
    used = {int(n) for n in number_in_use if _is_number(n)}
    number = max(1, int(start))
    while number in used:
        number += 1
    return number


def _keeper(indices, tools, usage, clones=None):
    """Never a Fusion clone while its original is in the set (the clone took the operations, so
    'more operations' would otherwise keep it); then more operations, then the lower tool number
    (none sorts last), then the lower index."""
    clones = clones or {}

    def rank(index):
        number = number_of(tools[index])
        return (index in clones, -len(usage.get(index) or []),
                number if number is not None else float('inf'), index)
    return min(indices, key=rank)


def _member(index, tool_json, usage, clones=None):
    clone_of = (clones or {}).get(index) or []
    return {'index': index, 'guid': tool_json.get('guid', ''), 'number': number_of(tool_json),
            'summary': toolrecord.summarize(tool_json),
            'operations': list(usage.get(index) or []),
            'usage_known': index in usage, 'clone': bool(clone_of), 'clone_of': clone_of}


def _label(member):
    number = member['number']
    name = member['summary'].get('name') or '(unnamed tool)'
    return f'T{number} {name}' if number is not None else f'{name} (no tool number)'


def _posts_as(number):
    return f'T{number}' if number is not None else 'a tool without a number'


def plan_dedupe(groups, usage, number_in_use):
    """Rows for the duplicate groups.

    groups:        find_duplicates(...)
    usage:         {index: [operation names]} (an absent index = usage unknown)
    number_in_use: tool numbers already taken (the document's, plus any the machine reserves)

    IDENTICAL row (one per identical class of two or more):
        {'key', 'kind': 'identical', 'status': 'identical', 'enabled': True,
         'keep': member, 'replace': [member], 'relink': [{'operation', 'from_index', 'from_guid',
         'to_index', 'to_guid', 'number_before', 'number_after'}], 'notes': [str]}
        enabled is False (with a note) when any member's usage is unknown.
    NEAR row (one per group with two or more classes; its members are each class's keeper):
        {'key', 'kind': 'near', 'status': 'near', 'enabled': False, 'choice': None,
         'members': [member + {'holder', 'lb_mm', 'presets', 'differs': [field],
                               'reasons': [str]}],
         'differences': [field], 'resolutions': [{'action': 'merge', 'keep_index', 'keep_guid',
         'label'} | {'action': 'renumber', 'index', 'guid', 'number', 'label'}], 'notes': [str]}
    member: {'index', 'guid', 'number', 'summary', 'operations', 'usage_known', 'clone',
             'clone_of': [index]}
    A brace-guid entry identical to another apart from its guid is Fusion's clone of it (clones_in);
    it is never the keeper while its original is in the class, so collapsing it is the default.
    """
    taken = {int(n) for n in number_in_use if _is_number(n)}
    rows = []
    for g, group in enumerate(groups):
        tools = group['tools']
        keepers = []
        for c, cls in enumerate(group['classes']):
            clones = clones_in(cls, tools)
            keep = _keeper(cls, tools, usage, clones)
            keepers.append(keep)
            if len(cls) < 2:
                continue
            keep_m = _member(keep, tools[keep], usage, clones)
            replace = [_member(i, tools[i], usage, clones) for i in cls if i != keep]
            relink, notes = [], list(group.get('notes') or [])
            for m in replace:
                if m['clone']:
                    notes.append(f'{_label(m)} is a copy Fusion made of {_label(keep_m)} when a '
                                 f'preset was selected. Its operations move to {_label(keep_m)} '
                                 'and keep their cutting values.')
            for m in replace:
                for op in m['operations']:
                    relink.append({'operation': op, 'from_index': m['index'],
                                   'from_guid': m['guid'], 'to_index': keep,
                                   'to_guid': keep_m['guid'], 'number_before': m['number'],
                                   'number_after': keep_m['number']})
                if m['operations'] and m['number'] != keep_m['number']:
                    n = len(m['operations'])
                    notes.append(f"{n} {'operation' if n == 1 else 'operations'} of {_label(m)} "
                                 f"will post as {_posts_as(keep_m['number'])}.")
            unknown = [m for m in [keep_m] + replace if not m['usage_known']]
            if unknown:
                notes.append('Which operations use ' + ', '.join(_label(m) for m in unknown)
                             + ' could not be read, so the tools are not merged.')
            rows.append({'key': f'dup-{g}-{c}', 'kind': 'identical', 'status': 'identical',
                         'enabled': not unknown, 'keep': keep_m, 'replace': replace,
                         'relink': relink, 'notes': notes})
        if len(group['classes']) < 2:
            continue
        rows.append(_near_row(f'near-{g}', group, keepers, usage, taken))
    return rows


def _near_row(key, group, keepers, usage, taken):
    tools = group['tools']
    members = []
    differences = []
    for index in keepers:
        member = _member(index, tools[index], usage)
        differs, reasons = [], []
        for other in keepers:
            if other == index:
                continue
            result = compare(tools[index], tools[other])
            for field in result['differences']:
                if field not in differs:
                    differs.append(field)
            for reason in result['reasons']:
                if reason not in reasons:
                    reasons.append(reason)
        for field in differs:
            if field not in differences:
                differences.append(field)
        member.update({'holder': holder_label(tools[index]), 'lb_mm': lb_mm(tools[index]),
                       'presets': [p.get('name', '') for p in toolrecord.presets(tools[index])],
                       'differs': differs, 'reasons': reasons})
        members.append(member)
    resolutions = [{'action': 'merge', 'keep_index': m['index'], 'keep_guid': m['guid'],
                    'label': f'Merge into {_label(m)}'} for m in members]
    by_number, unused = {}, []
    for m in members:
        if m['number'] is not None:
            by_number.setdefault(m['number'], []).append(m)
    for number, sharing in sorted(by_number.items()):
        if len(sharing) < 2:
            continue
        for m in sharing:
            if m['usage_known'] and not m['operations']:
                # write_document_tool changes a document tool only through its operations
                unused.append(f'{_label(m)} is not offered for renumbering: no operation uses it.')
                continue
            free = next_free_number(taken)
            taken.add(free)
            resolutions.append({'action': 'renumber', 'index': m['index'], 'guid': m['guid'],
                                'number': free,
                                'label': f'Renumber {_label(m)} to T{free}'})
    words = [DIFFERENCE_WORDS.get(d, d) for d in differences]
    differ = words[0] if len(words) == 1 else ', '.join(words[:-1]) + ' and ' + words[-1]
    notes = list(group.get('notes') or [])
    notes.append(f'The same cutter with a different {differ}.' if words else 'The same cutter.')
    notes += unused
    return {'key': key, 'kind': 'near', 'status': 'near', 'enabled': False, 'choice': None,
            'members': members, 'differences': differences, 'resolutions': resolutions,
            'notes': notes}


_NOT_IN_GROUP = 'The selected tool is not in this group. Select Preview again.'


def resolve_dedupe(rows, decisions):
    """Turn rows + the user's decisions into the writes. Pure.

    decisions: {row_key: decision}
        identical row: absent -> follow the row (when enabled); {'enabled': False} -> skip;
                       {'keep_guid': g} -> keep that member instead (it must be one of the row's)
        near row:      absent / {'action': None} -> skip; {'action': 'merge', 'keep_guid': g};
                       {'action': 'renumber', 'guid': g, 'number': n}
    Returns {'merges': [{'row', 'kind', 'keep_guid', 'remove_guids': [g]}],
             'renumbers': [{'row', 'guid', 'number'}], 'skipped': [row_key],
             'errors': [{'row', 'why'}]}
    """
    out = {'merges': [], 'renumbers': [], 'skipped': [], 'errors': []}
    for row in rows:
        key = row['key']
        decision = (decisions or {}).get(key)
        if row['kind'] == 'identical':
            guids = [row['keep']['guid']] + [m['guid'] for m in row['replace']]
            if decision is None:
                if not row.get('enabled'):
                    out['skipped'].append(key)
                    continue
                decision = {}
            if decision.get('enabled') is False:
                out['skipped'].append(key)
                continue
            keep = decision.get('keep_guid') or row['keep']['guid']
            if keep not in guids:
                out['errors'].append({'row': key, 'why': _NOT_IN_GROUP})
                continue
            out['merges'].append({'row': key, 'kind': 'identical', 'keep_guid': keep,
                                  'remove_guids': [g for g in guids if g != keep]})
            continue
        action = (decision or {}).get('action')
        if not action:
            out['skipped'].append(key)
            continue
        guids = [m['guid'] for m in row['members']]
        if action == 'merge':
            keep = decision.get('keep_guid')
            if keep not in guids:
                out['errors'].append({'row': key, 'why': _NOT_IN_GROUP})
                continue
            out['merges'].append({'row': key, 'kind': 'near', 'keep_guid': keep,
                                  'remove_guids': [g for g in guids if g != keep]})
        elif action == 'renumber':
            guid, number = decision.get('guid'), decision.get('number')
            if guid not in guids:
                out['errors'].append({'row': key, 'why': _NOT_IN_GROUP})
            elif not isinstance(number, int) or isinstance(number, bool) or number < 0:
                out['errors'].append({'row': key, 'why': f'Tool number {number} is not a whole '
                                                         'number of 0 or more.'})
            else:
                out['renumbers'].append({'row': key, 'guid': guid, 'number': number})
        else:
            out['errors'].append({'row': key, 'why': f'unknown action {action!r}; expected '
                                                     "'merge' or 'renumber'"})
    return out


def check_merge(kind, keep_json, remove_json):
    """'' when remove_json may still be merged into keep_json at apply time, else why not.

    An identical merge needs the pair still IDENTICAL (the document may have changed since the
    plan); a near merge the user chose needs it still the same cutter.
    """
    result = compare(keep_json, remove_json)
    if result['relation'] == 'different':
        return ('The tools are no longer the same cutter (' + '; '.join(result['reasons'])
                + '). Select Preview again.')
    if kind == 'identical' and result['relation'] != 'identical':
        return ('The tools are no longer identical (' + '; '.join(result['reasons'])
                + '). Select Preview again.')
    return ''


def renumbered(tool_json, number):
    """A copy of tool_json with number, length offset and diameter offset all set to number."""
    out = copy.deepcopy(tool_json)
    post = out.setdefault('post-process', {})
    for field in ('number', 'length-offset', 'diameter-offset'):
        post[field] = number
    return out


# ---------------------------------------------------------------------------------------------
# Keeping an operation's cutting parameters across a relink
# ---------------------------------------------------------------------------------------------
def same_cutting_value(a, b):
    if _is_number(a) and _is_number(b):
        return _close(a, b, CUTTING_REL_TOL, CUTTING_ABS_TOL)
    return a == b


def to_restore(captured_values, captured_expressions, now_values, now_expressions):
    """[param] whose captured expression must be written back: its value or expression moved."""
    out = []
    for param, expression in captured_expressions.items():
        if (now_expressions.get(param) != expression
                or not same_cutting_value(captured_values.get(param), now_values.get(param))):
            out.append(param)
    return out


def cutting_mismatches(captured_values, now_values):
    """[{'param', 'before', 'after'}] for every captured value that reads back differently."""
    out = []
    for param, before in captured_values.items():
        after = now_values.get(param)
        if param not in now_values or not same_cutting_value(before, after):
            out.append({'param': param, 'before': before,
                        'after': after if param in now_values else '(missing)'})
    return out
