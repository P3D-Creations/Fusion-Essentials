# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Clamp a preset's spindle speed to a machine's limit, keeping chip load. Pure - no adsk.

THE RULE
    A preset whose rpm (n) is above the cap is brought down to the cap, and every feedrate is scaled
    by the same ratio, s = cap / n. Feed per tooth (f_z = v_f / (n * flutes)) and feed per rev
    (f_n = v_f / n) are therefore unchanged - the cutter takes the same bite, just turning slower.
    Surface speed falls with rpm (v_c = pi * D * n), so it is scaled too. Presets at or under the cap
    are untouched.

A PRESET IS NUMBERS PLUS THE EXPRESSIONS THE USER TYPED
    A preset stores computed values (n, v_c, v_f, v_f_plunge, ...) AND an "expressions" map of the
    fields the user actually entered - e.g. tool_surfaceSpeed "600 fpm", tool_feedPerTooth ".003 in",
    tool_feedPlunge "tool_feedCutting*.3". When Fusion re-evaluates a preset, a typed surface speed or
    spindle speed drives rpm, so clamping only the numbers would be undone the next time the preset
    is opened. The driving expressions are rewritten with the numbers:
        tool_spindleSpeed       -> the cap
        tool_surfaceSpeed       a literal ("600 fpm") is scaled by s; a formula is left alone
        tool_rampSpindleSpeed   a literal above the cap is scaled by s
        feed fields             a literal ("40 in/min") is scaled by s; a formula relative to another
                                feed ("tool_feedCutting*.3") already follows it and is left alone
        feed per tooth / rev    never touched - holding them is the point
    Probe feeds have nothing to do with rpm and are left alone.
"""

import copy
import re

_LITERAL = re.compile(r'^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z/ ]*?)\s*$')

#: Expression fields whose literal value scales with rpm.
_SCALED_FEED_FIELDS = ('tool_feedCutting', 'tool_feedEntry', 'tool_feedExit', 'tool_feedTransition',
                       'tool_feedRamp', 'tool_feedPlunge', 'tool_feedRetract')
_HELD_FIELDS = ('tool_feedPerTooth', 'tool_feedPerRevolution', 'tool_feedRetractPerRevolution')


def literal(expression):
    """(number, unit_text) for a plain literal like '600 fpm' or '.003 in', else None."""
    match = _LITERAL.match(str(expression or ''))
    if not match:
        return None
    return float(match.group(1)), match.group(2)


def _scaled_literal(expression, factor):
    parsed = literal(expression)
    if parsed is None:
        return None
    number, unit = parsed
    return f'{number * factor:.6g}{(" " + unit) if unit else ""}'


def clamp_preset(preset, cap):
    """(new_preset, change) - change is None when the preset is already within the cap.

    change: {'name', 'rpm_before', 'rpm_after', 'scale', 'feed_before', 'feed_after',
             'expressions': {field: (before, after)}}
    """
    n = preset.get('n')
    if not cap or not isinstance(n, (int, float)) or n <= cap:
        return preset, None
    s = cap / n
    out = copy.deepcopy(preset)
    out['n'] = cap
    ramp = out.get('n_ramp')
    if isinstance(ramp, (int, float)) and ramp > cap:
        out['n_ramp'] = min(cap, ramp * s)
    if isinstance(out.get('v_c'), (int, float)):
        out['v_c'] = out['v_c'] * s
    for k, v in list(out.items()):
        if k.startswith('v_f') and isinstance(v, (int, float)):
            out[k] = v * s

    rewritten = {}
    expressions = out.get('expressions')
    if isinstance(expressions, dict):
        for field, expr in list(expressions.items()):
            new = None
            if field == 'tool_spindleSpeed':
                new = f'{cap:.6g}'
            elif field == 'tool_rampSpindleSpeed':
                parsed = literal(expr)
                if parsed and parsed[0] > cap:
                    new = _scaled_literal(expr, s)
            elif field == 'tool_surfaceSpeed' or field in _SCALED_FEED_FIELDS:
                new = _scaled_literal(expr, s)
            if new is not None and new != expr:
                expressions[field] = new
                rewritten[field] = (expr, new)

    change = {'name': preset.get('name', ''), 'rpm_before': n, 'rpm_after': cap, 'scale': s,
              'feed_before': preset.get('v_f'), 'feed_after': out.get('v_f'),
              'expressions': rewritten}
    return out, change


def clamp_tool(tool_json, cap):
    """(new_tool_json, [change, ...]) clamping every preset of one tool."""
    out = copy.deepcopy(tool_json)
    changes = []
    presets = ((out.get('start-values') or {}).get('presets')) or []
    for i, preset in enumerate(presets):
        new, change = clamp_preset(preset, cap)
        if change:
            presets[i] = new
            changes.append(change)
    return out, changes
