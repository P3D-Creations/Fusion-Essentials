# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Copy chosen parts of one tool onto another, on the tools' JSON. Pure - no adsk.

The user checks which GROUPS travel, per tool and per match. apply() returns the new target JSON plus
a list of every field it changed, which is exactly what the before/after preview shows - so the
preview cannot disagree with what gets written.

GROUPS (and the JSON each owns)
    lbh          geometry.LB - length below holder
    holder       the whole holder block
    geometry     every other geometry value, plus the tool type, shaft and body material
    name         description - what Fusion shows as the tool's name
    description  the comment and the vendor fields (vendor, product id, product link)
    number       tool number, length offset, diameter offset
    presets      start-values.presets, merged BY NAME: a preset the source has replaces the
                 same-named one on the target (keeping the target's preset id, so operations that
                 point at it stay linked) or is added; a preset only the target has is kept
    A field a group changes takes its top-level expression with it (FIELD_EXPRESSIONS): the
    source's, or none - never the target's stale one. It is not a change row of its own.

DEFAULTS
    DEFAULT_GROUPS is what the page checks first. 'number' is OFF both ways: library tools carry
    number 0 while a document numbers its tools, so pulling it would renumber every tool to T0.

EQUALITY
    Fusion stores 59.38 back as 59.379999999999995. Numbers equal within NUMBER_REL_TOL (relative)
    or NUMBER_ABS_TOL (absolute) are the same value, so float noise never shows as a change.

UNITS
    Tools can be in different units. Copying lengths between an inch tool and a mm tool converts
    them; a group that cannot be converted safely (presets across units) is refused with a reason
    rather than written with the wrong scale.
"""

import copy

from . import toolrecord

GROUPS = ('lbh', 'holder', 'geometry', 'name', 'description', 'number', 'presets')
GROUP_LABELS = {
    'lbh': 'Length below holder',
    'holder': 'Holder',
    'geometry': 'Geometry',
    'name': 'Description',
    'description': 'Comment and vendor',
    'number': 'Tool number',
    'presets': 'Presets',
}

DEFAULT_GROUPS = {
    'pull': ['lbh', 'holder', 'geometry', 'name', 'description', 'presets'],
    'push': ['lbh', 'holder', 'geometry', 'name', 'description', 'presets'],
}
NUMBER_REL_TOL = 1e-6
NUMBER_ABS_TOL = 1e-9

_DESCRIPTION_FIELDS = ('vendor', 'product-id', 'product-link')
_NUMBER_FIELDS = ('number', 'length-offset', 'diameter-offset')
_GEOMETRY_TOP_FIELDS = ('type', 'shaft', 'BMC', 'GRADE')

#: Preset values Fusion re-derives from n, v_f and the cutter when it files a tool (measured),
#: each with the preset expression that would carry it when the user typed it.
REDERIVED_PRESET_KEYS = {'v_c': 'tool_surfaceSpeed', 'f_n': 'tool_feedPerRevolution',
                         'f_z': 'tool_feedPerTooth', 'v_f_transition': 'tool_feedTransition'}

#: Preset keys Fusion files with a value of its own when a written preset leaves them out
#: (measured: DocumentToolLibrary.add gives such a preset ramp-angle 2).
FILLED_PRESET_KEYS = ('ramp-angle',)

#: A field's entry in the tool's top-level 'expressions' (its Tool.parameters name). Fusion files
#: a stale entry as written (measured on tool_description), so a changed field carries the source's.
FIELD_EXPRESSIONS = {
    'description': 'tool_description', 'product-id': 'tool_productId', 'vendor': 'tool_vendor',
    'product-link': 'tool_productLink', 'comment': 'tool_comment',
    'LB': 'tool_bodyLength', 'LCF': 'tool_fluteLength', 'shoulder-length': 'tool_shoulderLength',
    'DC': 'tool_diameter', 'RE': 'tool_cornerRadius', 'OAL': 'tool_overallLength',
    'SFDM': 'tool_shaftDiameter', 'shoulder-diameter': 'tool_shoulderDiameter',
    'NOF': 'tool_numberOfFlutes', 'number': 'tool_number', 'length-offset': 'tool_lengthOffset',
    'diameter-offset': 'tool_diameterOffset',
}


class SyncRefused(ValueError):
    """A group that cannot be copied safely; the message says why and which group to clear."""


def _scale(source, target):
    """Factor converting the source tool's length unit into the target's."""
    return toolrecord.unit_factor(source) / toolrecord.unit_factor(target)


def _converted_geometry(values, factor):
    return {k: (v * factor if k in toolrecord.LENGTH_KEYS and isinstance(v, (int, float))
                and not isinstance(v, bool) else v) for k, v in values.items()}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def same_value(a, b):
    """Equality that ignores float noise, recursing into dicts and lists."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if _is_number(a) and _is_number(b):
        a, b = float(a), float(b)
        return abs(a - b) <= max(NUMBER_ABS_TOL, NUMBER_REL_TOL * max(abs(a), abs(b)))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_value(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same_value(x, y) for x, y in zip(a, b))
    return a == b


def _record(changes, group, field, before, after):
    """Append a change row when before and after differ; True when it did."""
    if same_value(before, after):
        return False
    changes.append({'group': group, 'field': field, 'before': before, 'after': after})
    return True


def _carry_expression(out, source, field, factor):
    """Give out the source's expression for a changed field, or drop out's stale one. A length
    expression is not carried between units: the converted number stands alone."""
    param = FIELD_EXPRESSIONS.get(field)
    if param is None:
        return
    src = source.get('expressions') if isinstance(source.get('expressions'), dict) else {}
    held = out.get('expressions') if isinstance(out.get('expressions'), dict) else None
    if param in src and not (factor != 1.0 and field in toolrecord.LENGTH_KEYS):
        out['expressions'] = held if held is not None else {}
        out['expressions'][param] = src[param]
    elif held is not None:
        held.pop(param, None)
        if not held:
            out.pop('expressions', None)   # Fusion files no key for an empty dict (measured)


def apply(target, source, groups):
    """(new_target_json, changes). Never mutates its arguments; raises SyncRefused per group."""
    unknown = [g for g in groups if g not in GROUPS]
    if unknown:
        raise ValueError(f'unknown sync group(s) {unknown}; expected some of {GROUPS}')
    out = copy.deepcopy(target)
    changes = []
    factor = _scale(source, target)
    src_geo = source.get('geometry') or {}
    out_geo = out.setdefault('geometry', {})

    if 'lbh' in groups and toolrecord.LBH_KEY in src_geo:
        value = src_geo[toolrecord.LBH_KEY] * factor
        if _record(changes, 'lbh', 'geometry.LB', out_geo.get(toolrecord.LBH_KEY), value):
            _carry_expression(out, source, toolrecord.LBH_KEY, factor)
        out_geo[toolrecord.LBH_KEY] = value

    if 'geometry' in groups:
        converted = _converted_geometry(src_geo, factor)
        for k, v in converted.items():
            if k == toolrecord.LBH_KEY:
                continue
            if _record(changes, 'geometry', f'geometry.{k}', out_geo.get(k), v):
                _carry_expression(out, source, k, factor)
            out_geo[k] = v
        for k in _GEOMETRY_TOP_FIELDS:
            if k in source:
                if k == 'shaft' and factor != 1.0:
                    raise SyncRefused('The shaft profile cannot be converted between inch and '
                                      'mm tools. Clear Geometry, or select a tool in the same '
                                      'units.')
                _record(changes, 'geometry', k, out.get(k), source[k])
                out[k] = copy.deepcopy(source[k])

    if 'holder' in groups:
        _record(changes, 'holder', 'holder', (out.get('holder') or {}).get('description'),
                (source.get('holder') or {}).get('description'))
        out['holder'] = copy.deepcopy(source.get('holder') or {})

    if 'name' in groups:
        if _record(changes, 'name', 'description', out.get('description'),
                   source.get('description')):
            _carry_expression(out, source, 'description', factor)
        out['description'] = source.get('description', '')

    if 'description' in groups:
        src_post, out_post = toolrecord.post(source), out.setdefault('post-process', {})
        if _record(changes, 'description', 'comment', out_post.get('comment'),
                   src_post.get('comment')):
            _carry_expression(out, source, 'comment', factor)
        out_post['comment'] = src_post.get('comment', '')
        for k in _DESCRIPTION_FIELDS:
            if _record(changes, 'description', k, out.get(k), source.get(k)):
                _carry_expression(out, source, k, factor)
            out[k] = source.get(k, '')

    if 'number' in groups:
        src_post, out_post = toolrecord.post(source), out.setdefault('post-process', {})
        for k in _NUMBER_FIELDS:
            if k in src_post:
                if _record(changes, 'number', k, out_post.get(k), src_post[k]):
                    _carry_expression(out, source, k, factor)
                out_post[k] = src_post[k]

    if 'presets' in groups:
        if factor != 1.0:
            raise SyncRefused('The tools use different units, and preset feedrates cannot be '
                              'converted. Clear Presets.')
        merged, preset_changes = merge_presets(toolrecord.presets(out), toolrecord.presets(source))
        out.setdefault('start-values', {})['presets'] = merged
        changes.extend(preset_changes)

    return out, changes


def preset_key(name):
    """A preset name as merge_presets and presets._find_preset compare it: case and spacing aside."""
    return ' '.join(str(name or '').split()).casefold()


def merge_presets(target_presets, source_presets):
    """Merge by name (preset_key): replace same-named, add new, keep target-only.

    A replaced preset contributes one change per differing key ('preset Slotting / v_f') and typed
    expression. Where both agree on n and v_f, the target keeps a REDERIVED_PRESET_KEYS value whose
    typed expression they also agree on: Fusion re-derives it on filing, so it is no change.
    """
    by_name = {preset_key(p.get('name')): i for i, p in enumerate(target_presets)}
    merged = [copy.deepcopy(p) for p in target_presets]
    changes = []
    for src in source_presets:
        name = src.get('name', '')
        index = by_name.get(preset_key(name))
        incoming = copy.deepcopy(src)
        if index is None:
            merged.append(incoming)
            by_name[preset_key(name)] = len(merged) - 1
            changes.append({'group': 'presets', 'field': f'preset {name}', 'before': None,
                            'after': 'Added: ' + _preset_line(incoming)})
            continue
        current = merged[index]
        if current.get('guid'):
            incoming['guid'] = current['guid']      # operations reference presets by id
        if all(same_value(current.get(k), incoming.get(k)) for k in ('n', 'v_f')):
            typed = [p.get('expressions') if isinstance(p.get('expressions'), dict) else {}
                     for p in (current, incoming)]
            for key, param in REDERIVED_PRESET_KEYS.items():
                if key in current and typed[0].get(param) == typed[1].get(param):
                    incoming[key] = copy.deepcopy(current[key])
        changes.extend(preset_differences(name, current, incoming))
        merged[index] = incoming
    return merged, changes


_PRESET_IDENTITY_KEYS = ('guid', 'name')


def preset_differences(name, before, after):
    """[change] for every key whose value differs between two versions of one preset."""
    changes = []
    keys = [k for k in list(before) + [k for k in after if k not in before]
            if k not in _PRESET_IDENTITY_KEYS]
    for key in keys:
        old, new = before.get(key), after.get(key)
        if key == 'expressions' and (isinstance(old, dict) or isinstance(new, dict)):
            old, new = old if isinstance(old, dict) else {}, new if isinstance(new, dict) else {}
            for param in list(old) + [p for p in new if p not in old]:
                _record(changes, 'presets', f'preset {name} / expression {param}',
                        old.get(param), new.get(param))
            continue
        _record(changes, 'presets', f'preset {name} / {key}', old, new)
    return changes


def _preset_line(preset):
    """A one-line summary of a whole preset: spindle speed and cutting feedrate."""
    n, vf = preset.get('n'), preset.get('v_f')
    rpm = f'{n:.0f} rpm' if _is_number(n) else 'no spindle speed'
    feed = f'cutting feedrate {vf:.6g}' if _is_number(vf) else 'no cutting feedrate'
    return f'{rpm}, {feed}'


def preview(target, source):
    """What every group would change, one group at a time: ({group: [change]}, {group: reason}).

    The groups own disjoint fields, so the changes of any checked subset are exactly the union of
    those groups' lists - the page filters this preview by the checked groups and still equals the write.
    """
    by_group, refused = {}, {}
    for group in GROUPS:
        try:
            by_group[group] = apply(target, source, [group])[1]
        except SyncRefused as refusal:
            refused[group] = str(refusal)
    return by_group, refused
