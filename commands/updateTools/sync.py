# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Copy chosen parts of one tool onto another, on the tools' JSON. Pure - no adsk.

The user ticks which GROUPS travel, per tool and per match. apply() returns the new target JSON plus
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
    'name': 'Name',
    'description': 'Comment & vendor',
    'number': 'Tool number',
    'presets': 'Presets',
}

_DESCRIPTION_FIELDS = ('vendor', 'product-id', 'product-link')
_NUMBER_FIELDS = ('number', 'length-offset', 'diameter-offset')
_GEOMETRY_TOP_FIELDS = ('type', 'shaft', 'BMC', 'GRADE')


class SyncRefused(ValueError):
    """A group that cannot be copied safely; the message names the group and why."""


def _scale(source, target):
    """Factor converting the source tool's length unit into the target's."""
    return toolrecord.unit_factor(source) / toolrecord.unit_factor(target)


def _converted_geometry(values, factor):
    return {k: (v * factor if k in toolrecord.LENGTH_KEYS and isinstance(v, (int, float))
                and not isinstance(v, bool) else v) for k, v in values.items()}


def _record(changes, group, field, before, after):
    if before != after:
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
                    raise SyncRefused('geometry: the shaft profile cannot be converted between '
                                      'inch and mm tools - untick Geometry or match a same-unit tool')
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
            raise SyncRefused('presets: the source and target tools use different units, and '
                              'preset feeds cannot be converted safely - untick Presets')
        merged, preset_changes = merge_presets(toolrecord.presets(out), toolrecord.presets(source))
        out.setdefault('start-values', {})['presets'] = merged
        changes.extend(preset_changes)

    return out, changes


def merge_presets(target_presets, source_presets):
    """Merge by name (case-insensitive): replace same-named, add new, keep target-only."""
    by_name = {p.get('name', '').casefold(): i for i, p in enumerate(target_presets)}
    merged = [copy.deepcopy(p) for p in target_presets]
    changes = []
    for src in source_presets:
        name = src.get('name', '')
        index = by_name.get(name.casefold())
        incoming = copy.deepcopy(src)
        if index is None:
            merged.append(incoming)
            changes.append({'group': 'presets', 'field': f'preset {name}', 'before': None,
                            'after': _preset_line(incoming)})
            continue
        current = merged[index]
        if current.get('guid'):
            incoming['guid'] = current['guid']      # operations reference presets by id
        if _comparable(current) != _comparable(incoming):
            changes.append({'group': 'presets', 'field': f'preset {name}',
                            'before': _preset_line(current), 'after': _preset_line(incoming)})
        merged[index] = incoming
    return merged, changes


def _comparable(preset):
    return {k: v for k, v in preset.items() if k != 'guid'}


def _preset_line(preset):
    """A one-line summary for the preview: rpm and cutting feed."""
    n, vf = preset.get('n'), preset.get('v_f')
    rpm = f'{n:.0f} rpm' if isinstance(n, (int, float)) else '? rpm'
    feed = f'feed {vf:.4g}' if isinstance(vf, (int, float)) else 'feed ?'
    return f'{rpm}, {feed}'
