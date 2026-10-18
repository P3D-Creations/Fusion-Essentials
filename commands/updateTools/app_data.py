# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Everything the Tool Sync page shows, and everything it sends back, as JSON-safe dicts. Pure.

entry.py reads Fusion (operations, libraries, settings) and writes it; this module only shapes:
    document_facts      operations / setups / machines for the scope and filter controls
    choose_operations   the operations a plan covers (scope + setup/machine filters)
    library_tree        the hub / cloud / local folder tree with machine badges and rpm caps
    machine_suggestions, scope_suggestion, suggestion_notes
                        the machine folder(s) a setup's machine suggests, for pre-ticking
    pull_plan, push_sources + push_plan, audit_plan
                        engine rows -> (page rows, state); 'state' stays in Python and holds the
                        JSON, the page only ever sees ids, ticks and formatted text
    pull_writes, push_writes, audit_writes
                        the page's decisions -> exactly what to write, via plan.resolve_*, plus a
                        result line for every row that is skipped or refused before writing
Values reach the page already formatted (fmt), so the page never re-derives a number.
"""

import copy
import json
from urllib.parse import unquote

from . import machines, matching, plan, sync, toolrecord

MODES = ('pull', 'push', 'audit')
SCOPES = ('document', 'selected', 'active')
SCOPE_ROOT_LABELS = {'hub': 'Hub', 'cloud': 'Cloud', 'local': 'Local'}
NO_MACHINE_KEY = ''
NO_MACHINE_LABEL = '(no machine)'


class PageError(ValueError):
    """A request the page sent that cannot be planned or applied; the message says why."""


# ---------------------------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------------------------
def fmt(value):
    """A value as the page shows it: floats to 6 significant digits, nothing as '(none)'."""
    if value is None or value == '':
        return '(none)'
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    if isinstance(value, float):
        return f'{value:.6g}'
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    return str(value)


def _length(summary, key, unit_inch):
    value = summary.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    return f'{value / toolrecord.INCH:.4f} in' if unit_inch else f'{value:.3f} mm'


def facts(summary):
    """Short fact strings for a tool card, lengths in the tool's own unit."""
    if not summary:
        return []
    inch = str(summary.get('unit', '')).lower().startswith('inch')
    out = []
    if summary.get('type'):
        out.append(summary['type'])
    for label, key in (('D', 'diameter_mm'), ('LOC', 'flute_length_mm'), ('LBH', 'lbh_mm'),
                       ('OAL', 'overall_length_mm'), ('RE', 'corner_radius_mm')):
        text = _length(summary, key, inch)
        if text is not None and not (key == 'corner_radius_mm' and summary.get(key) == 0):
            out.append(f'{label} {text}')
    if summary.get('flutes'):
        out.append(f"{summary['flutes']} fl")
    if summary.get('number') is not None:
        out.append(f"T{summary['number']}")
    if summary.get('product_id'):
        out.append(f"PID {summary['product_id']}")
    if summary.get('vendor'):
        out.append(summary['vendor'])
    if summary.get('holder'):
        out.append(f"holder {summary['holder']}")
    if summary.get('presets'):
        out.append('presets: ' + ', '.join(summary['presets']))
    return out


def change_rows(changes):
    """Engine changes -> [{'group', 'label', 'field', 'before', 'after'}] with formatted values."""
    return [{'group': c['group'], 'label': sync.GROUP_LABELS.get(c['group'], c['group']),
             'field': c['field'], 'before': fmt(c['before']), 'after': fmt(c['after'])}
            for c in changes]


def clamp_rows(clamps):
    """rpm.clamp_tool changes -> [{'name', 'line', 'expressions': [[field, before, after]]}]."""
    out = []
    for c in clamps:
        line = (f"{c['rpm_before']:.0f} -> {c['rpm_after']:.0f} rpm, feed "
                f"{fmt(c['feed_before'])} -> {fmt(c['feed_after'])} "
                f"(x{c['scale']:.3f}, chip load held)")
        out.append({'name': c['name'], 'line': line,
                    'expressions': [[f, fmt(b), fmt(a)] for f, (b, a) in
                                    (c.get('expressions') or {}).items()]})
    return out


class _Thumbs:
    """svg_fn wrapped so a renderer failure is '' (a placeholder), and each tool drawn once."""

    def __init__(self, svg_fn):
        self._fn, self._cache = svg_fn, {}

    def __call__(self, tool_json):
        if not tool_json:
            return ''
        key = json.dumps(tool_json, sort_keys=True, default=str)
        if key not in self._cache:
            try:
                svg = self._fn(tool_json) if self._fn else ''
                self._cache[key] = svg if isinstance(svg, str) else ''
            except Exception:
                self._cache[key] = ''
        return self._cache[key]


def _card(tool_json, summary, thumbs):
    return {'title': summary.get('name') or '(unnamed tool)', 'facts': facts(summary),
            'svg': thumbs(tool_json)}


# ---------------------------------------------------------------------------------------------
# The document: operations, setups, machines
# ---------------------------------------------------------------------------------------------
def machine_key(machine):
    """(key, label) for library.machine_facts output; a setup without a machine is its own key."""
    if not machine:
        return NO_MACHINE_KEY, NO_MACHINE_LABEL
    vendor, model = machine.get('vendor', ''), machine.get('model', '')
    description = machine.get('description', '')
    name = f'{vendor} {model}'.strip()
    if name:
        label = name if not description or description.casefold() in name.casefold() \
            else f'{name} ({description})'
        return f'{vendor}|{model}'.casefold(), label
    if description:
        return f'desc|{description}'.casefold(), description
    return 'unnamed', '(unnamed machine)'


def document_facts(op_rows, selected_ids=()):
    """{'operations', 'setups', 'machines'} for the page from library.operation_rows output."""
    selected = {str(i) for i in selected_ids or ()}
    operations, setups, machine_list = [], {}, {}
    for row in op_rows:
        key, label = machine_key(row.get('machine'))
        summary = toolrecord.summarize(row['tool']) if row.get('tool') else None
        operations.append({
            'id': str(row['ref']), 'name': row.get('name', ''), 'setup': row.get('setup', ''),
            'setup_id': str(row.get('setup_id', '')), 'machine': label, 'machine_key': key,
            'preset': row.get('preset', ''), 'selected': str(row['ref']) in selected,
            'tool': None if summary is None else {
                'name': summary['name'], 'number': summary['number'], 'type': summary['type'],
                'product_id': summary['product_id'], 'facts': facts(summary)[:4]},
        })
        setup_id = str(row.get('setup_id', ''))
        entry = setups.setdefault(setup_id, {'id': setup_id, 'name': row.get('setup', ''),
                                             'machine': label, 'machine_key': key, 'count': 0})
        entry['count'] += 1
        m = machine_list.setdefault(key, {'key': key, 'label': label, 'count': 0})
        m['count'] += 1
    return {'operations': operations, 'setups': list(setups.values()),
            'machines': list(machine_list.values())}


def choose_operations(op_rows, scope, operation_ids=(), setup_ids=(), machine_keys=()):
    """(rows, notes): the operations one plan covers.

    'document' takes every operation, narrowed by the setup and machine filters (an empty filter
    keeps everything). 'selected' / 'active' take exactly the given ids; an id no longer in the
    document is noted, never guessed at.
    """
    if scope not in SCOPES:
        raise PageError(f'unknown scope {scope!r}; expected one of {SCOPES}')
    notes = []
    if scope == 'document':
        setups = {str(s) for s in setup_ids or ()}
        keys = {str(k) for k in machine_keys or ()}
        rows = [r for r in op_rows
                if (not setups or str(r.get('setup_id', '')) in setups)
                and (not keys or machine_key(r.get('machine'))[0] in keys)]
        return rows, notes
    wanted = [str(i) for i in operation_ids or ()]
    by_id = {str(r['ref']): r for r in op_rows}
    missing = [i for i in wanted if i not in by_id]
    if missing:
        notes.append(f"{len(missing)} selected operation(s) are no longer in the document "
                     f"(id {', '.join(missing)})")
    seen = set()
    rows = []
    for i in wanted:
        if i in by_id and i not in seen:
            seen.add(i)
            rows.append(by_id[i])
    return rows, notes


# ---------------------------------------------------------------------------------------------
# The library tree
# ---------------------------------------------------------------------------------------------
def _machine_badge(machine, settings):
    if not machine:
        return None
    return {'id': machine[0], 'name': machine[1], 'cap': machines.rpm_cap(settings, machine[0])}


def library_tree(pairs, settings):
    """[root node] from list_libraries' [(url, display)].

    folder:  {'id', 'kind': 'folder', 'name', 'machine': badge or None, 'children': [...]}
    library: {'id': url, 'kind': 'library', 'name', 'url', 'path': display, 'machine': badge}
    Roots are the walk's scopes (hub / cloud / local); below them the folders come from the url's
    own path, so a machine folder is exactly the url prefix machines.machine_of names, and only
    that folder carries the machine badge (with its rpm cap, None = no cap).
    """
    roots, nodes = [], {}

    def node(node_id, name, siblings, machine=None):
        found = nodes.get(node_id)
        if found is None:
            found = {'id': node_id, 'kind': 'folder', 'name': name, 'machine': machine,
                     'children': []}
            nodes[node_id] = found
            siblings.append(found)
        return found

    for url, display in pairs:
        display_parts = [p for p in str(display or '').split('/') if p]
        scope = display_parts[0] if display_parts else 'other'
        root = node(f'root:{scope}', SCOPE_ROOT_LABELS.get(scope, scope), roots)
        scheme, sep, rest = str(url).partition('://')
        parts = [p for p in rest.split('/') if p] if sep else display_parts[1:]
        machine = machines.machine_of(url)
        siblings = root['children']
        for depth in range(len(parts) - 1):
            prefix = f'{scheme}://' + '/'.join(parts[:depth + 1]) if sep else \
                '/'.join(parts[:depth + 1])
            badge = _machine_badge(machine, settings) if machine and machine[0] == prefix else None
            folder = node(f'{scope}:{prefix}', unquote(parts[depth]), siblings, badge)
            siblings = folder['children']
        leaf = display_parts[-1] if display_parts else (unquote(parts[-1]) if parts else url)
        siblings.append({'id': url, 'kind': 'library', 'name': leaf, 'url': url,
                         'path': display, 'machine': _machine_badge(machine, settings)})
    return roots


# ---------------------------------------------------------------------------------------------
# Which machine folder the setups' machines suggest
# ---------------------------------------------------------------------------------------------
def machine_folders(pairs):
    """[(machine_id, folder name)] of every machine folder holding a library, in walk order."""
    seen, out = set(), []
    for url, _display in pairs or ():
        machine = machines.machine_of(url)
        if machine and machine[0] not in seen:
            seen.add(machine[0])
            out.append((machine[0], machines.folder_name(machine[0])))
    return out


def machine_suggestions(op_rows, pairs, settings):
    """{machine_key: suggestion} for every machine the operations' setups use (init's reply).

    suggestion: {'key', 'label', 'folders': [{'id', 'name', 'score', 'reason'}], 'text'}
    'folders' is the confident top (machines.confident; several on a tie, [] when nothing is
    confident) and 'text' the line the page shows. A setup without a machine has no entry:
    there is nothing to match it by.
    """
    folders = machine_folders(pairs)
    names = dict(folders)
    overrides = machines.match_overrides(settings)
    out = {}
    for row in op_rows:
        machine = row.get('machine')
        key, label = machine_key(machine)
        if key in out or key == NO_MACHINE_KEY:
            continue
        ranked = machines.suggest_machines(machine, folders, overrides)
        best = [{'id': m, 'name': names[m], 'score': score, 'reason': why}
                for m, score, why in machines.confident(ranked)]
        if best:
            text = f'Suggested for {label}: ' + '; '.join(
                f"{f['name']} ({f['reason']})" for f in best)
            if len(best) > 1:
                text += ' - a tie, so every one is suggested'
        else:
            text = f'No machine folder matches {label} confidently'
            if ranked:
                text += f' (closest: {names[ranked[0][0]]}, {ranked[0][2]})'
            text += (' - pick the libraries by hand, or give a folder match terms in Settings > '
                     'Tool Sync.')
        out[key] = {'key': key, 'label': label, 'folders': best, 'text': text}
    return out


def scope_suggestion(op_rows, pairs, settings):
    """{'folders': [machine_id], 'lines': [str], 'mixed': bool} for the operations of one plan,
    or None when no setup in scope has a machine. 'mixed': the setups use different machines;
    each one's folder is suggested and the first line says so."""
    per_machine = machine_suggestions(op_rows, pairs, settings)
    if not per_machine:
        return None
    folders = []
    for entry in per_machine.values():
        folders += [f['id'] for f in entry['folders'] if f['id'] not in folders]
    lines = [entry['text'] for entry in per_machine.values()]
    mixed = len(per_machine) > 1
    if mixed:
        lines.insert(0, f'The setups in scope use {len(per_machine)} different machines - each '
                        "one's folder is suggested.")
    return {'folders': folders, 'lines': lines, 'mixed': mixed}


def suggestion_notes(suggestion, urls, library_labels):
    """A plan note naming the picked libraries outside every suggested machine folder ([] when
    there is no confident suggestion or every pick is inside one): the rpm cap and the tools
    come from the folder, so a pick from another machine's folder deserves a second look."""
    if not suggestion or not suggestion['folders']:
        return []
    outside = [u for u in urls if (machines.machine_of(u) or (None,))[0] not in suggestion['folders']]
    if not outside:
        return []
    folders = ', '.join(machines.folder_name(m) for m in suggestion['folders'])
    picked = ', '.join(library_labels.get(u, u) for u in outside)
    return [f'{len(outside)} picked library(ies) sit outside the machine folder suggested for the '
            f'setups in scope ({folders}): {picked}']


# ---------------------------------------------------------------------------------------------
# Pull
# ---------------------------------------------------------------------------------------------
def _op_line(op):
    return {'id': str(op['ref']), 'name': op.get('name', ''), 'preset': op.get('preset', ''),
            'setup': op.get('setup', '')}


def pull_plan(op_rows, all_op_rows, library_tools, method, svg_fn=None):
    """(page rows, state) for pulling one library's tools into the document.

    op_rows:       the operations in scope; all_op_rows: every operation in the document, so the
                   page can offer "replace in every operation using this tool"
    library_tools: [(index, tool_json)] of the chosen library
    """
    if method not in matching.METHODS:
        raise PageError(f'unknown match method {method!r}; expected one of {matching.METHODS}')
    thumbs = _Thumbs(svg_fn)
    engine_rows = plan.plan_pull([dict(r) for r in op_rows], library_tools, method)
    by_guid = {}
    for r in all_op_rows:
        if r.get('tool') and r['tool'].get('guid'):
            by_guid.setdefault(r['tool']['guid'], []).append(_op_line(r))
    page, state = [], {'mode': 'pull', 'rows': {}}
    for n, row in enumerate(engine_rows):
        row_id = f'p{n}'
        selected_ops = [_op_line(op) for op in row['operations']]
        every_op = by_guid.get((row['tool'] or {}).get('guid'), selected_ops) if row['tool'] \
            else selected_ops
        state['rows'][row_id] = {'row': row, 'selected_ops': selected_ops, 'all_ops': every_op}
        left = _card(row['tool'], row['summary'], thumbs)
        left.update({'operations': [o['name'] for o in selected_ops],
                     'all_operations': [o['name'] for o in every_op]})
        candidates = []
        for cand in row['candidates']:
            card = _card(cand['json'], cand['summary'], thumbs)
            notes = []
            if cand['presets_missing']:
                notes.append('library tool has no preset ' + ', '.join(
                    repr(p) for p in cand['presets_missing']) + " - the document's own preset of "
                    'that name is kept')
            card.update({'ref': str(cand['ref']), 'changes': change_rows(
                [c for g in sync.GROUPS for c in cand['changes'].get(g, [])]),
                'refused': dict(cand['refused']), 'notes': notes})
            candidates.append(card)
        page.append({'id': row_id, 'status': row['status'], 'left': left,
                     'chosen': None if row['chosen'] is None else str(row['chosen']),
                     'candidates': candidates})
    return page, state


def _groups(raw):
    groups = [g for g in (raw or []) if g in sync.GROUPS]
    unknown = [g for g in (raw or []) if g not in sync.GROUPS]
    return groups, unknown


def result_line(row_id, status, message, ref=None, target=''):
    return {'row': row_id, 'ref': ref, 'status': status, 'message': message, 'target': target}


def pull_writes(payload, state):
    """(writes, results) from the page's Apply.

    payload: {'replace_in': 'all'|'selected', 'rows': [{'id', 'chosen': ref|'none'|None,
              'groups': [...]}]}
    writes:  [{'row', 'ref', 'tool': document tool JSON, 'operations': [{'id', 'name', 'preset'}]}]
    results: one line for each row decided before any write (skipped / failed)
    """
    if state.get('mode') != 'pull':
        raise PageError('the plan on screen is not a pull - preview again')
    replace_in = payload.get('replace_in') or 'selected'
    if replace_in not in ('all', 'selected'):
        raise PageError(f"unknown replace_in {replace_in!r}; expected 'all' or 'selected'")
    writes, results = [], []
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        held = state['rows'].get(row_id)
        if held is None:
            results.append(result_line(row_id, 'failed', 'this row is not in the current plan'))
            continue
        row, chosen = held['row'], decision.get('chosen')
        if chosen in (None, '', 'none'):
            results.append(result_line(row_id, 'skipped', 'left as it is (None chosen)'))
            continue
        groups, unknown = _groups(decision.get('groups'))
        if unknown:
            results.append(result_line(row_id, 'failed', f'unknown group(s) {unknown}', chosen))
            continue
        if not groups:
            results.append(result_line(row_id, 'skipped', 'nothing ticked to sync', chosen))
            continue
        after, why = plan.resolve_pull(row, chosen, groups)
        if after is None:
            results.append(result_line(row_id, 'failed', why, chosen))
            continue
        if sync.same_value(after, row['tool']):
            results.append(result_line(row_id, 'skipped', 'already the same as the library tool',
                                   chosen))
            continue
        ops = held['all_ops'] if replace_in == 'all' else held['selected_ops']
        writes.append({'row': row_id, 'ref': str(chosen), 'tool': after, 'operations': ops})
    return writes, results


# ---------------------------------------------------------------------------------------------
# Push
# ---------------------------------------------------------------------------------------------
def _comparable_preset(preset):
    return {k: v for k, v in preset.items() if k != 'guid'}


def push_sources(entries, use_operation_values):
    """The document tools to push, one per tool guid.

    entries: library.operation_rows output plus 'values' / 'expressions' from
             library.operation_cutting_values (only needed with use_operation_values)
    Returns [{'guid', 'tool': JSON to push, 'original': the stored document tool, 'operations':
              [op lines], 'preset_changes': [change], 'presets_refused': str, 'notes': [str]}]
    With use_operation_values, each operation's cutting values replace its preset (by name);
    two operations giving one preset different values refuse Presets for that tool rather than
    picking one of them.
    """
    sources, notes_without_tool = {}, []
    for entry in entries:
        tool = entry.get('tool')
        if not tool:
            notes_without_tool.append(entry.get('name', ''))
            continue
        guid = tool.get('guid') or f"noguid:{entry['ref']}"
        src = sources.setdefault(guid, {'guid': guid, 'original': tool, 'operations': [],
                                        'edited': {}, 'presets_refused': '', 'notes': []})
        src['operations'].append(_op_line(entry))
        if not use_operation_values:
            continue
        preset_name = entry.get('preset') or ''
        if not preset_name:
            src['notes'].append(f"operation '{entry.get('name', '')}' uses no preset - its "
                                'cutting values are not pushed')
            continue
        base = next((p for p in toolrecord.presets(tool)
                     if p.get('name', '').casefold() == preset_name.casefold()), None)
        edited = plan.preset_from_operation(base, entry.get('values') or {},
                                            entry.get('expressions') or {}, tool.get('unit'))
        edited['name'] = preset_name if base is None else base.get('name', preset_name)
        key = preset_name.casefold()
        held = src['edited'].get(key)
        if held is None:
            src['edited'][key] = (entry.get('name', ''), edited)
        elif not sync.same_value(_comparable_preset(held[1]), _comparable_preset(edited)):
            src['presets_refused'] = (
                f"operations '{held[0]}' and '{entry.get('name', '')}' give preset "
                f"'{preset_name}' different cutting values - push from one operation "
                '(right-click it) or untick Presets')
    out = []
    for src in sources.values():
        tool = copy.deepcopy(src['original'])
        changes = []
        if src['edited']:
            merged, changes = sync.merge_presets(toolrecord.presets(tool),
                                                 [e for _n, e in src['edited'].values()])
            tool.setdefault('start-values', {})['presets'] = merged
        out.append({'guid': src['guid'], 'tool': tool, 'original': src['original'],
                    'operations': src['operations'], 'preset_changes': changes,
                    'presets_refused': src['presets_refused'], 'notes': src['notes']})
    if notes_without_tool and out:
        out[0]['notes'].append(f"{len(notes_without_tool)} operation(s) without a tool skipped: "
                               + ', '.join(notes_without_tool))
    return out


def push_plan(sources, libraries, method, settings, library_labels, svg_fn=None):
    """(page rows, state) for pushing document tools into the picked libraries.

    libraries:      [{'url', 'tools': [(index, tool_json)]}] freshly loaded
    library_labels: {url: display path}
    """
    if method not in matching.METHODS:
        raise PageError(f'unknown match method {method!r}; expected one of {matching.METHODS}')
    thumbs = _Thumbs(svg_fn)
    page, state = [], {'mode': 'push', 'rows': {}}
    for n, src in enumerate(sources):
        row_id = f's{n}'
        engine = plan.plan_push(src['tool'], libraries, method, settings, src['presets_refused'])
        state['rows'][row_id] = {'source': src, 'candidates': engine}
        summary = toolrecord.summarize(src['tool'])
        left = _card(src['tool'], summary, thumbs)
        notes = list(src['notes'])
        if src['presets_refused']:
            notes.append(src['presets_refused'])
        left.update({'operations': [o['name'] for o in src['operations']],
                     'preset_changes': change_rows(src['preset_changes']), 'notes': notes,
                     'can_update_document': bool(src['preset_changes'])
                     and not src['presets_refused']})
        candidates = []
        for k, cand in enumerate(engine):
            card = _card(cand['before'], cand['summary'], thumbs)
            card.update({
                'ref': str(k), 'library': library_labels.get(cand['url'], cand['url']),
                'machine': cand['machine'], 'cap': cand['rpm_cap'],
                'changes': change_rows([c for g in sync.GROUPS
                                        for c in cand['changes'].get(g, [])]),
                'refused': dict(cand['refused']),
                'clamps': {'with_presets': clamp_rows(cand['rpm_changes']['with_presets']),
                           'without_presets': clamp_rows(cand['rpm_changes']['without_presets'])},
                'enabled': True, 'notes': []})
            candidates.append(card)
        page.append({'id': row_id, 'status': 'match' if engine else 'none', 'left': left,
                     'candidates': candidates})
    return page, state


def _library_write(row_id, ref, url, index, before, after, name):
    return {'row': row_id, 'ref': ref, 'url': url, 'index': index, 'before': before,
            'after': after, 'name': name}


def push_writes(payload, state):
    """(library_writes {url: [write]}, document_writes, results) from the page's Apply.

    payload: {'rows': [{'id', 'update_document': bool, 'candidates': [{'ref', 'enabled',
              'groups'}]}]}
    A library tool targeted by two rows in one Apply is written once; the second is refused,
    because the two pushes would overwrite each other.
    """
    if state.get('mode') != 'push':
        raise PageError('the plan on screen is not a push - preview again')
    by_url, documents, results, targeted = {}, [], [], {}
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        held = state['rows'].get(row_id)
        if held is None:
            results.append(result_line(row_id, 'failed', 'this row is not in the current plan'))
            continue
        src = held['source']
        if decision.get('update_document'):
            if src['presets_refused']:
                results.append(result_line(row_id, 'failed', src['presets_refused'], 'document'))
            elif src['preset_changes']:
                documents.append({'row': row_id, 'tool': src['tool'],
                                  'operations': src['operations']})
        for pick in decision.get('candidates') or []:
            ref = str(pick.get('ref'))
            try:
                cand = held['candidates'][int(ref)]
            except (ValueError, IndexError):
                results.append(result_line(row_id, 'failed', f'candidate {ref!r} is not in the plan',
                                       ref))
                continue
            target = f"{cand['summary']['name']} in {cand['url']}"
            if not pick.get('enabled'):
                results.append(result_line(row_id, 'skipped', 'not ticked', ref, target))
                continue
            groups, unknown = _groups(pick.get('groups'))
            if unknown:
                results.append(result_line(row_id, 'failed', f'unknown group(s) {unknown}', ref, target))
                continue
            after, why = plan.resolve_push(cand, src['tool'], groups)
            if after is None:
                results.append(result_line(row_id, 'failed', why, ref, target))
                continue
            if sync.same_value(after, cand['before']):
                results.append(result_line(row_id, 'skipped', 'nothing differs', ref, target))
                continue
            key = (cand['url'], cand['index'])
            if key in targeted:
                results.append(result_line(row_id, 'failed', f'this library tool is also targeted by '
                                       f'row {targeted[key]} - apply one of them at a time', ref,
                                       target))
                continue
            targeted[key] = row_id
            by_url.setdefault(cand['url'], []).append(_library_write(
                row_id, ref, cand['url'], cand['index'], cand['before'], after,
                cand['summary']['name']))
    return by_url, documents, results


# ---------------------------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------------------------
def audit_plan(libraries, settings, library_labels, svg_fn=None):
    """(page rows, state): every tool whose presets exceed its machine folder's rpm cap."""
    thumbs = _Thumbs(svg_fn)
    page, state = [], {'mode': 'audit', 'rows': {}}
    for n, row in enumerate(plan.plan_rpm_audit(libraries, settings)):
        row_id = f'a{n}'
        state['rows'][row_id] = row
        card = _card(row['before'], row['summary'], thumbs)
        card.update({'id': row_id, 'library': library_labels.get(row['url'], row['url']),
                     'machine': row['machine'], 'cap': row['rpm_cap'],
                     'clamps': clamp_rows(row['rpm_changes']), 'enabled': True})
        page.append(card)
    return page, state


def audit_writes(payload, state):
    """(library_writes {url: [write]}, results) for the ticked audit rows."""
    if state.get('mode') != 'audit':
        raise PageError('the plan on screen is not an audit - preview again')
    by_url, results = {}, []
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        row = state['rows'].get(row_id)
        if row is None:
            results.append(result_line(row_id, 'failed', 'this row is not in the current plan'))
            continue
        target = f"{row['summary']['name']} in {row['url']}"
        if not decision.get('enabled'):
            results.append(result_line(row_id, 'skipped', 'not ticked', None, target))
            continue
        by_url.setdefault(row['url'], []).append(_library_write(
            row_id, None, row['url'], row['index'], row['before'], row['after'],
            row['summary']['name']))
    return by_url, results


# ---------------------------------------------------------------------------------------------
# Writing libraries back
# ---------------------------------------------------------------------------------------------
def merge_library_writes(stored_json, writes):
    """(library JSON to save, indices, results for writes refused).

    stored_json is the library re-read just before writing. A target tool that no longer reads
    the same as it did at preview time is refused (someone changed the library since), and only
    the remaining targets are replaced in the FRESH JSON, so nothing else in it is overwritten.
    """
    out = copy.deepcopy(stored_json)
    tools = out.get('data') or []
    indices, refused = [], []
    for write in writes:
        index = write['index']
        target = f"{write['name']} in {write['url']}"
        if not 0 <= index < len(tools) or not sync.same_value(tools[index], write['before']):
            refused.append(result_line(write['row'], 'failed', 'the library tool changed since the '
                                   'preview - preview again', write['ref'], target))
            continue
        tools[index] = write['after']
        indices.append(index)
    return out, indices, refused


def summary(results):
    """'3 done, 1 failed, 2 skipped' for the page's status line."""
    counts = {s: sum(1 for r in results if r['status'] == s) for s in ('done', 'failed', 'skipped')}
    parts = [f'{n} {s}' for s, n in counts.items() if n]
    return ', '.join(parts) if parts else 'nothing to do'
