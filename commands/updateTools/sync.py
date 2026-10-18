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
    if not same_value(before, after):
        changes.append({'group': group, 'field': field, 'before': before, 'after': after})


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
        _record(changes, 'lbh', 'geometry.LB', out_geo.get(toolrecord.LBH_KEY), value)
        out_geo[toolrecord.LBH_KEY] = value

    if 'geometry' in groups:
        converted = _converted_geometry(src_geo, factor)
        for k, v in converted.items():
            if k == toolrecord.LBH_KEY:
                continue
            _record(changes, 'geometry', f'geometry.{k}', out_geo.get(k), v)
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
        _record(changes, 'name', 'description', out.get('description'), source.get('description'))
        out['description'] = source.get('description', '')

    if 'description' in groups:
        src_post, out_post = toolrecord.post(source), out.setdefault('post-process', {})
        _record(changes, 'description', 'comment', out_post.get('comment'), src_post.get('comment'))
        out_post['comment'] = src_post.get('comment', '')
        for k in _DESCRIPTION_FIELDS:
            _record(changes, 'description', k, out.get(k), source.get(k))
            out[k] = source.get(k, '')

    if 'number' in groups:
        src_post, out_post = toolrecord.post(source), out.setdefault('post-process', {})
        for k in _NUMBER_FIELDS:
            if k in src_post:
                _record(changes, 'number', k, out_post.get(k), src_post[k])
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

    A replaced preset contributes one change per differing key ('preset Slotting / v_f'), and one
    per differing typed expression ('preset Slotting / expression tool_surfaceSpeed'), so the
    preview says WHAT differs rather than two identical one-line summaries.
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
