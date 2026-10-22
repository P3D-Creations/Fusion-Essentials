# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Save an operation's edited feeds and speeds as a preset of its document tool. Pure - no adsk.

The user is in an operation dialog, has changed the cutting values, and selects Save Preset.
plan_preset_save builds the candidate preset (plan.preset_from_operation, based on the operation's
current preset), decides whether it UPDATES an existing preset or adds a NEW one, and returns the
diff the compare window shows. apply_preset_save writes the plan's preset into the tool JSON with
sync.merge_presets - the same by-name merge every other path uses, so an update keeps the preset's
guid and the operations that point at it stay linked.

The document write is library.write_operation_tool (DocumentToolLibrary.update with feeds and
speeds kept, verified, with fallbacks); pushing the changed tool on to the libraries is
plan.plan_push. Neither is repeated here.

MODE
    new_name empty            update the operation's preset (refused when it has none: a new
                              preset needs a name)
    new_name names a preset   update THAT preset (case- and space-insensitive); when it is not the
                              operation's own preset the plan says it overwrites another preset
    new_name is new           add a preset of that name

THE DIFF IS THE WRITE
    Every key of the preset that changes is listed (the familiar ones first), labelled and in the
    tool's units from app_data.PRESET_FIELDS (the one label table), so the compare window cannot
    hide a change apply_preset_save makes.
"""

import copy
import uuid

from . import app_data, plan, sync, toolrecord

#: The order the compare window lists keys in; any other labelled key follows, alphabetically.
#: A key app_data.PRESET_FIELDS has no label for (material, use-stepdown ...) is not listed.
DIFF_KEYS = ('n', 'v_c', 'v_f', 'v_f_plunge', 'v_f_ramp', 'f_z', 'f_n', 'stepdown', 'stepover',
             'tool-coolant', 'ramp-angle')
_IGNORED_KEYS = ('guid', 'name', 'expressions')


def _norm(name):
    return sync.preset_key(name)


def rename_collision(name, existing_names):
    """The existing preset name that `name` would collide with (case- and space-insensitive), or
    None. An empty name collides with nothing."""
    wanted = _norm(name)
    if not wanted:
        return None
    return next((n for n in existing_names if _norm(n) == wanted), None)


def free_name(name, existing_names):
    """name itself when free, else 'name 2', 'name 3', ... - the first that collides with nothing."""
    base = ' '.join(str(name or '').split()) or 'Preset'
    if rename_collision(base, existing_names) is None:
        return base
    i = 2
    while rename_collision(f'{base} {i}', existing_names) is not None:
        i += 1
    return f'{base} {i}'


def units(tool_json):
    """{'n', 'v_c', 'feed', 'length'} display units of a tool's preset numbers."""
    inch = toolrecord.unit_factor(tool_json) != 1.0
    return {name: app_data.preset_field(key, inch)[1]
            for name, key in (('n', 'n'), ('v_c', 'v_c'), ('feed', 'v_f'), ('length', 'f_z'))}


def _unit_of(key, u):
    """key's unit (app_data.PRESET_FIELDS) for the tool whose units() u is; ramp-angle is deg."""
    return app_data.preset_field(key, u.get('length') == 'in')[1]


def format_value(key, value, u):
    """A preset value as the compare window shows it: '9167 rpm', '82.5 in/min', '0.003 in'."""
    if value is None:
        return '-'
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    unit = _unit_of(key, u)
    if key in ('n', 'n_ramp'):
        text = f'{value:.0f}'
    elif unit in ('in', 'mm'):
        text = f'{value:.5g}'
    else:
        text = f'{value:.6g}'
    return f'{text} {unit}' if unit else text


def preset_diff(before, after, tool_json):
    """[{'key', 'label', 'before', 'after', 'before_text', 'after_text', 'unit', 'changed'}].

    before: the preset as it is (None for a new preset); after: what will be written.
    Every labelled key either side holds is listed; expressions as 'expressions.<parameter>'.
    An expression the preset does not store yet is a change only when its value row changes.
    """
    before = before or {}
    u = units(tool_json)
    keys = [k for k in DIFF_KEYS if k in before or k in after]
    extra = sorted({k for k in list(before) + list(after)
                    if k not in DIFF_KEYS and k not in _IGNORED_KEYS and app_data.labelled(k)})
    rows = []
    for key in keys + extra:
        old, new = before.get(key), after.get(key)
        rows.append({'key': key, 'label': app_data.preset_field(key, u.get('length') == 'in')[0],
                     'before': old, 'after': new,
                     'before_text': format_value(key, old, u),
                     'after_text': format_value(key, new, u), 'unit': _unit_of(key, u),
                     'changed': not sync.same_value(old, new)})
    value_changed = {r['key']: r['changed'] for r in rows}
    old_e = before.get('expressions') if isinstance(before.get('expressions'), dict) else {}
    new_e = after.get('expressions') if isinstance(after.get('expressions'), dict) else {}
    for param in list(old_e) + [p for p in new_e if p not in old_e]:
        if not app_data.labelled(param):
            continue
        old, new = old_e.get(param), new_e.get(param)
        changed = old != new and (old is not None or
                                  value_changed.get(app_data._PARAM_TO_KEY.get(param, param), True))
        rows.append({'key': f'expressions.{param}',
                     'label': app_data.preset_field(f'expressions.{param}', False)[0], 'before': old,
                     'after': new, 'before_text': '-' if old is None else str(old),
                     'after_text': '-' if new is None else str(new), 'unit': '',
                     'changed': changed})
    return rows


def _diameter(tool_json):
    """The tool's DC in its own unit, or None."""
    return ((tool_json or {}).get('geometry') or {}).get('DC')


def _find_preset(presets, name):
    """The one preset named `name` (case- and space-insensitive): (preset, '') or (None, why)."""
    wanted = _norm(name)
    hits = [p for p in presets if _norm(p.get('name')) == wanted]
    if len(hits) > 1:
        return None, (f'The tool has {len(hits)} presets named {name}. Rename one in the Tool '
                      'Library and try again.')
    return (hits[0], '') if hits else (None, '')


def plan_preset_save(doc_tool_json, op_preset_name, op_values, op_expressions, new_name=None,
                     include=None):
    """What saving the operation's cutting values as a preset would do.

    doc_tool_json:  the operation's document tool (Tool.toJson)
    op_preset_name: the operation's current preset name ('' / None when it has none)
    op_values / op_expressions: library.operation_cutting_values(op)
    new_name:       None / '' to update the operation's preset; otherwise the preset to write
    include:        the checked plan.PRESET_CHOICES (None: everything from the operation), as
                    plan.preset_from_operation reads them; its PresetChoiceError is the plan's
                    error. A note names a ramp angle left to Fusion on a new preset.

    Returns {'mode': 'update'|'new'|None, 'name', 'target': existing preset or None,
             'preset': the preset to write, 'base': the operation's preset or None,
             'diff': [preset_diff row] against the target (update) or the base (new),
             'unchanged': bool (update only), 'units', 'notes': [str],
             'error': '' or why nothing can be saved, 'tool_guid'}
    """
    tool_json = doc_tool_json or {}
    existing = toolrecord.presets(tool_json)
    out = {'mode': None, 'name': '', 'target': None, 'preset': None, 'base': None, 'diff': [],
           'unchanged': False, 'units': units(tool_json), 'notes': [], 'error': '',
           'tool_guid': tool_json.get('guid', '')}
    if not tool_json:
        out['error'] = 'The operation has no tool.'
        return out
    base, why = (None, '')
    if _norm(op_preset_name):
        base, why = _find_preset(existing, op_preset_name)
        if why:
            out['error'] = why
            return out
        if base is None:
            out['notes'].append(f"The operation's preset {op_preset_name} is not on its tool.")
    out['base'] = base
    wanted = ' '.join(str(new_name or '').split())
    if not wanted:
        if base is None:
            out['error'] = ('The operation uses no preset of this tool. Select Save as new '
                            'preset and enter a name.')
            return out
        target, mode, name = base, 'update', base.get('name', '')
    else:
        target, why = _find_preset(existing, wanted)
        if why:
            out['error'] = why
            return out
        if target is not None:
            mode, name = 'update', target.get('name', '')
            if base is not None and target is not base:
                out['notes'].append(f"Preset {name} is overwritten, not the operation's preset "
                                    f"{base.get('name', '')}.")
        else:
            mode, name = 'new', wanted
    try:
        candidate = plan.preset_from_operation(base, op_values or {}, op_expressions or {},
                                               tool_json.get('unit', ''), _diameter(tool_json),
                                               include, target if mode == 'update' else None)
    except plan.PresetChoiceError as refusal:
        out.update({'mode': mode, 'name': name, 'target': target, 'error': str(refusal)})
        return out
    candidate['name'] = name
    if mode == 'update' and target.get('guid'):
        candidate['guid'] = target['guid']
    elif mode == 'new':
        candidate['guid'] = str(uuid.uuid4())   # Fusion gives an id-less preset one of its own
    if plan.from_operation(include, 'stepover', mode == 'new') and \
            plan.full_width_stepover(op_values, tool_json.get('unit', ''), _diameter(tool_json)):
        out['notes'].append('Stepover equals the tool diameter and is not saved.')
    if mode == 'new':
        out['notes'] += [f'{app_data.preset_field(key, False)[0]} is not saved. Fusion sets its '
                         'own on the new preset.'
                         for field, (_param, key, _flag) in plan.OPTIONAL_FIELDS.items()
                         if key in sync.FILLED_PRESET_KEYS and key not in candidate
                         and not plan.from_operation(include, field, True)]
    # A new preset is compared with the operation's preset (its base); with none, all differ.
    diff = preset_diff(target if mode == 'update' else base, candidate, tool_json)
    out.update({'mode': mode, 'name': name, 'target': target, 'preset': candidate, 'diff': diff,
                'unchanged': mode == 'update' and not any(r['changed'] for r in diff)})
    return out


def apply_preset_save(doc_tool_json, plan_):
    """The document tool JSON with the plan's preset merged in by name. Raises ValueError when the
    plan carries an error, has nothing to write, or was made for a different tool."""
    if plan_.get('error'):
        raise ValueError(plan_['error'])
    if not plan_.get('preset'):
        raise ValueError('There is no preset to save. Select Preview again.')
    if plan_.get('tool_guid') and plan_['tool_guid'] != (doc_tool_json or {}).get('guid', ''):
        raise ValueError('The preview was made for another tool. Select Preview again.')
    out = copy.deepcopy(doc_tool_json)
    merged, _changes = sync.merge_presets(toolrecord.presets(out), [plan_['preset']])
    out.setdefault('start-values', {})['presets'] = merged
    written, why = _find_preset(merged, plan_['name'])
    if written is None:
        raise ValueError(why or f"Preset {plan_['name']} could not be saved to the tool.")
    return out
