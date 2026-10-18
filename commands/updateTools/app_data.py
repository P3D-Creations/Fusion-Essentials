# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Everything the Tool Sync page shows, and everything it sends back, as JSON-safe dicts. Pure.

entry.py reads Fusion (operations, libraries, settings) and writes it; this module only shapes:
    document_facts      operations / setups / machines for the scope and filter controls
    choose_operations   the operations a plan covers (scope + setup/machine filters)
    library_tree        the hub / cloud / local folder tree with machine badges and rpm caps
    machine_suggestions, scope_suggestion, suggestion_notes
                        the machine folder(s) a setup's machine suggests, for pre-selecting
    dialog_route        what an operation-dialog button or a right-click entry opens directly
    pull_plan, push_sources + push_plan, audit_plan
                        engine rows -> (page rows, state); 'state' stays in Python and holds the
                        JSON, the page only ever sees ids, check states and formatted text
    pull_writes, push_writes, audit_writes
                        the page's decisions -> exactly what to write, via plan.resolve_*, plus a
                        result line for every row that is skipped or refused before writing
    clean_view / clean_writes, dedupe_view / dedupe_decisions, preset_view / preset_check
                        the document-library views (Clean Unused Tools, Deduplicate Tools, Save
                        preset) around the document_tools / presets engine rows
Values reach the page already formatted (fmt), so the page never re-derives a number.
"""

import copy
import json
from urllib.parse import unquote

from . import machines, matching, plan, sync, toolrecord

MODES = ('pull', 'push', 'audit', 'clean', 'dedupe', 'preset')
SCOPES = ('document', 'selected', 'active')
SCOPE_ROOT_LABELS = {'hub': 'Hub', 'cloud': 'Cloud', 'local': 'Local'}
NO_MACHINE_KEY = ''
NO_MACHINE_LABEL = 'No machine'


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


def _setup_entry(setup_id, name, machine):
    key, label = machine_key(machine)
    return {'id': setup_id, 'name': name, 'machine': label, 'machine_key': key, 'count': 0,
            'operation_ids': []}


def document_facts(op_rows, selected_ids=(), setup_rows=None):
    """{'operations', 'setups', 'machines'} for the page from library.operation_rows output.

    setup_rows: [{'id', 'name', 'machine': machine_facts or None}] in browser order (cam.setups);
    'setups' follows that order, keeps a setup without operations, and lists each setup's
    operation ids in browser order. A setup only the operations name is appended after them.
    """
    selected = {str(i) for i in selected_ids or ()}
    operations, setups, machine_list = [], {}, {}
    for s in setup_rows or ():
        setup_id = str(s.get('id', ''))
        setups.setdefault(setup_id, _setup_entry(setup_id, s.get('name', ''), s.get('machine')))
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
        entry = setups.setdefault(setup_id, _setup_entry(setup_id, row.get('setup', ''),
                                                         row.get('machine')))
        entry['count'] += 1
        entry['operation_ids'].append(str(row['ref']))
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

    suggestion: {'key', 'label', 'folders': [{'id', 'name', 'score', 'reason'}], 'line',
                 'text'}
    'folders' is the confident top (machines.confident; several on a tie, [] when nothing is
    confident). 'text' is the line the page shows above the tree ('Suggested: Datron - name
    matches the vendor'); 'line' names the machine instead, for one line per machine.
    A setup without a machine has no entry: there is nothing to match it by.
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
            found = '; '.join(f"{f['name']} - {f['reason']}" for f in best)
            if len(best) > 1:
                found += ' (equal match)'
            text, line = f'Suggested: {found}', f'{label}: {found}'
        else:
            line = f'No machine folder matches {label}'
            if ranked:
                line += f'. Closest: {names[ranked[0][0]]} - {ranked[0][2]}'
            text = line + '. Select a library, or set match terms in Settings > Tool Sync.'
        out[key] = {'key': key, 'label': label, 'folders': best, 'line': line, 'text': text}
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
    mixed = len(per_machine) > 1
    if mixed:
        lines = [f"The setups use {len(per_machine)} machines. Each machine's folder is suggested."]
        lines += [entry['line'] for entry in per_machine.values()]
    else:
        lines = [entry['text'] for entry in per_machine.values()]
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
    return [f'{len(outside)} selected library(ies) are outside the suggested machine folder '
            f'({folders}): {picked}']


# ---------------------------------------------------------------------------------------------
# Operation-dialog buttons and right-click entries: what opens directly
# ---------------------------------------------------------------------------------------------
#: Fusion's fixed operation-dialog labels and what Tool Sync does for each.
DIALOG_BUTTONS = (('Select Assembly...', 'Update tool from library'),
                  ('Get Cutting Data', 'Save preset'))
ROUTE_TITLES = {'pull': 'Update tool from library', 'preset': 'Save preset'}


def _tree_libraries(nodes, machine_ids=None):
    """Library urls in tree order: all of them, or only those under the named machine folders."""
    out = []

    def walk(node, inside):
        if node['kind'] == 'library':
            if inside:
                out.append(node['url'])
            return
        here = inside or (machine_ids is not None and bool(node.get('machine'))
                          and node['machine']['id'] in machine_ids)
        for child in node.get('children') or ():
            walk(child, here)

    for root in nodes or ():
        walk(root, machine_ids is None)
    return out


def dialog_route(preselect, facts_out, suggestions, tree, remembered=None):
    """What a dialog button or right-click entry opens, or None for the main window.

    {'mode': 'pull'|'preset', 'title', 'view': 'review'|'preset'|'choose', 'operation_ids',
     'library': url or None, 'auto_plan': bool, 'note'}
    pull: the review opens directly when the default library remembered for the operations'
    machine is still in the tree, or the suggested folder(s) hold exactly one library; otherwise
    the library picker shows first and 'note' says why. preset: exactly one operation.
    """
    mode = (preselect or {}).get('mode')
    if mode not in ROUTE_TITLES:
        return None
    known = {o['id']: o for o in facts_out['operations']}
    ops = [known[str(i)] for i in (preselect.get('operation_ids') or []) if str(i) in known]
    route = {'mode': mode, 'title': ROUTE_TITLES[mode], 'view': 'choose',
             'operation_ids': [o['id'] for o in ops], 'library': None, 'auto_plan': False,
             'note': ''}
    if not ops:
        route['note'] = 'The operation is no longer in the document. Select Refresh.'
        return route
    if mode == 'preset':
        if len(ops) == 1:
            route.update(view='preset', auto_plan=True)
        else:
            route['note'] = f'{len(ops)} operations are selected. Save preset works on one operation.'
        return route
    keys = []
    for o in ops:
        if o['machine_key'] not in keys:
            keys.append(o['machine_key'])
    urls = _tree_libraries(tree)
    remembered_url = (remembered or {}).get(keys[0]) if len(keys) == 1 else None
    if remembered_url in urls:
        route['library'] = remembered_url
    else:
        folder_ids = {f['id'] for k in keys for f in (suggestions.get(k) or {}).get('folders', [])}
        libs = _tree_libraries(tree, folder_ids) if folder_ids else []
        if len(libs) == 1:
            route['library'] = libs[0]
        elif libs:
            route['note'] = (f'The suggested machine folder holds {len(libs)} libraries. Select '
                             'the library to update from.')
        else:
            route['note'] = 'No library is suggested for this machine. Select the library to update from.'
    if route['library']:
        route.update(view='review', auto_plan=True)
    return route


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
                notes.append('The library tool has no preset ' + ', '.join(
                    repr(p) for p in cand['presets_missing']) + ". The document tool's preset of "
                    'that name is kept.')
            card.update({'ref': str(cand['ref']), 'changes': change_rows(
                [c for g in sync.GROUPS for c in cand['changes'].get(g, [])]),
                'refused': _refused(cand['refused']), 'notes': notes})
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
    return {'row': row_id, 'ref': ref, 'status': status, 'message': fusion_words(message),
            'target': target}


#: Engine refusals (sync / plan) still say 'untick'; the page uses Fusion's wording.
_WORDING = (('untick ', 'clear '), ('Untick ', 'Clear '), (' ticked', ' selected'))


def fusion_words(text):
    """An engine message in the page's wording ('untick Presets' -> 'clear Presets')."""
    text = str(text or '')
    for old, new in _WORDING:
        text = text.replace(old, new)
    return text


def _refused(refused):
    return {group: fusion_words(why) for group, why in (refused or {}).items()}


NOT_IN_PLAN = 'Not in the current preview. Select Preview again.'


def pull_writes(payload, state):
    """(writes, results) from the page's Apply.

    payload: {'replace_in': 'all'|'selected', 'rows': [{'id', 'chosen': ref|'none'|None,
              'groups': [...]}]}
    writes:  [{'row', 'ref', 'tool': document tool JSON, 'operations': [{'id', 'name', 'preset'}]}]
    results: one line for each row decided before any write (skipped / failed)
    """
    if state.get('mode') != 'pull':
        raise PageError('The preview is not a Pull. Select Preview again.')
    replace_in = payload.get('replace_in') or 'selected'
    if replace_in not in ('all', 'selected'):
        raise PageError(f"unknown replace_in {replace_in!r}; expected 'all' or 'selected'")
    writes, results = [], []
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        held = state['rows'].get(row_id)
        if held is None:
            results.append(result_line(row_id, 'failed', NOT_IN_PLAN))
            continue
        row, chosen = held['row'], decision.get('chosen')
        if chosen in (None, '', 'none'):
            results.append(result_line(row_id, 'skipped', 'Not changed (None selected).'))
            continue
        groups, unknown = _groups(decision.get('groups'))
        if unknown:
            results.append(result_line(row_id, 'failed', f'Unknown group(s) {unknown}.', chosen))
            continue
        if not groups:
            results.append(result_line(row_id, 'skipped', 'Nothing selected to sync.', chosen))
            continue
        after, why = plan.resolve_pull(row, chosen, groups)
        if after is None:
            results.append(result_line(row_id, 'failed', why, chosen))
            continue
        if sync.same_value(after, row['tool']):
            results.append(result_line(row_id, 'skipped', 'Already matches the library tool.',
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
            src['notes'].append(f"Operation '{entry.get('name', '')}' uses no preset. Its "
                                'cutting values are not pushed.')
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
                f"Operations '{held[0]}' and '{entry.get('name', '')}' give preset "
                f"'{preset_name}' different cutting values. Push from one operation, or clear "
                'Presets.')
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
        out[0]['notes'].append(f"{len(notes_without_tool)} operation(s) without a tool were skipped: "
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
            notes.append(fusion_words(src['presets_refused']))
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
                'refused': _refused(cand['refused']),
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
        raise PageError('The preview is not a Push. Select Preview again.')
    by_url, documents, results, targeted = {}, [], [], {}
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        held = state['rows'].get(row_id)
        if held is None:
            results.append(result_line(row_id, 'failed', NOT_IN_PLAN))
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
                results.append(result_line(row_id, 'failed', f'Candidate {ref!r} is not in the preview.',
                                       ref))
                continue
            target = f"{cand['summary']['name']} in {cand['url']}"
            if not pick.get('enabled'):
                results.append(result_line(row_id, 'skipped', 'Not selected.', ref, target))
                continue
            groups, unknown = _groups(pick.get('groups'))
            if unknown:
                results.append(result_line(row_id, 'failed', f'Unknown group(s) {unknown}.', ref, target))
                continue
            after, why = plan.resolve_push(cand, src['tool'], groups)
            if after is None:
                results.append(result_line(row_id, 'failed', why, ref, target))
                continue
            if sync.same_value(after, cand['before']):
                results.append(result_line(row_id, 'skipped', 'No differences.', ref, target))
                continue
            key = (cand['url'], cand['index'])
            if key in targeted:
                results.append(result_line(row_id, 'failed', f'This library tool is also the target of '
                                       f'row {targeted[key]}. Apply one at a time.', ref,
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
        raise PageError('The preview is not an Audit. Select Preview again.')
    by_url, results = {}, []
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        row = state['rows'].get(row_id)
        if row is None:
            results.append(result_line(row_id, 'failed', NOT_IN_PLAN))
            continue
        target = f"{row['summary']['name']} in {row['url']}"
        if not decision.get('enabled'):
            results.append(result_line(row_id, 'skipped', 'Not selected.', None, target))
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
            refused.append(result_line(write['row'], 'failed', 'The library tool changed since the '
                                   'preview. Select Preview again.', write['ref'], target))
            continue
        tools[index] = write['after']
        indices.append(index)
    return out, indices, refused


def summary(results):
    """'3 done, 1 failed, 2 skipped' for the page's status line."""
    counts = {s: sum(1 for r in results if r['status'] == s) for s in ('done', 'failed', 'skipped')}
    parts = [f'{n} {s}' for s, n in counts.items() if n]
    return ', '.join(parts) if parts else 'Nothing to apply'


# ---------------------------------------------------------------------------------------------
# The document tool library: Clean Unused Tools, Deduplicate Tools
# ---------------------------------------------------------------------------------------------
def numbers_in_use(doc_tools):
    """The tool numbers the document's tools carry, as a set of ints."""
    out = set()
    for _index, tool_json in doc_tools or ():
        number = toolrecord.post(tool_json).get('number')
        if isinstance(number, (int, float)) and not isinstance(number, bool):
            out.add(int(number))
    return out


def _tool_columns(index, tool_json, thumbs):
    """The columns a document-tool row shows: name, number, diameter, facts and drawing."""
    s = toolrecord.summarize(tool_json)
    inch = str(s.get('unit', '')).lower().startswith('inch')
    number = s.get('number')
    return {'index': index, 'title': s['name'] or '(unnamed tool)',
            'number': '' if number is None else f'T{number}',
            'diameter': _length(s, 'diameter_mm', inch) or '', 'type': s.get('type', ''),
            'facts': facts(s), 'svg': thumbs(tool_json)}


def _row_index(row):
    return row if isinstance(row, int) and not isinstance(row, bool) else (row or {}).get('index')


def clean_view(engine_rows, doc_tools, svg_fn=None):
    """(page rows, state, notes) for Clean Unused Tools.

    engine_rows: document_tools.plan_clean output, one row per unused document tool naming it by
                 'index' (a bare int is read as the index); an index not in doc_tools is noted
    page row:    {'id', 'index', 'title', 'number', 'diameter', 'type', 'facts', 'svg',
                  'checked': True, 'note'}
    """
    thumbs = _Thumbs(svg_fn)
    by_index = dict(doc_tools or ())
    page, state, notes = [], {'mode': 'clean', 'rows': {}}, []
    for n, row in enumerate(engine_rows or ()):
        index = _row_index(row)
        tool_json = by_index.get(index)
        if tool_json is None:
            notes.append(f'Tool {index!r} from the clean plan is not in the document tool library '
                         'and is not listed.')
            continue
        row_id = f'c{n}'
        cols = _tool_columns(index, tool_json, thumbs)
        state['rows'][row_id] = {'index': index, 'tool': tool_json, 'name': cols['title']}
        note = (row.get('note') or row.get('reason') or '') if isinstance(row, dict) else ''
        page.append(dict(cols, id=row_id, checked=True, note=fusion_words(note)))
    return page, state, notes


def clean_writes(payload, state):
    """(targets [{'row', 'index', 'tool', 'name'}], results) for the checked rows."""
    if state.get('mode') != 'clean':
        raise PageError('The preview is not Clean Unused Tools. Select Preview again.')
    targets, results = [], []
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        held = state['rows'].get(row_id)
        if held is None:
            results.append(result_line(row_id, 'failed', NOT_IN_PLAN))
        elif not decision.get('enabled'):
            results.append(result_line(row_id, 'skipped', 'Not selected.', None, held['name']))
        else:
            targets.append(dict(held, row=row_id))
    return targets, results


def clean_recheck(targets, doc_tools, usage):
    """(targets still safe to remove, results for the rest), from the library re-read just
    before removing: a tool that no longer reads the same, or that an operation now uses, is
    refused rather than removed."""
    current = dict(doc_tools or ())
    keep, results = [], []
    for t in targets:
        now = current.get(t['index'])
        if now is None or not sync.same_value(now, t['tool']):
            results.append(result_line(t['row'], 'failed', 'The document tool changed since the '
                                       'preview. Select Preview again.', None, t['name']))
        elif (usage or {}).get(t['index']):
            used = ', '.join(usage[t['index']])
            results.append(result_line(t['row'], 'failed', f'Now used by {used}. Not removed.',
                                       None, t['name']))
        else:
            keep.append(t)
    return keep, results


def clean_results(targets, removed, failed):
    """One result line per target from library.remove_document_tools' (removed, failed)."""
    why = {index: reason for index, reason in failed or ()}
    out = []
    for t in targets:
        if t['index'] in (removed or ()):
            out.append(result_line(t['row'], 'done', 'Removed from the document.', None, t['name']))
        elif t['index'] in why:
            out.append(result_line(t['row'], 'failed', why[t['index']], None, t['name']))
        else:
            out.append(result_line(t['row'], 'failed', 'The removal reported no result for this '
                                   'tool.', None, t['name']))
    return out


def _difference_text(d):
    if isinstance(d, dict):
        field = d.get('field') or d.get('label') or ''
        if 'value' in d:
            return f"{field}: {fmt(d['value'])}"
        if 'before' in d or 'after' in d:
            return f"{field}: {fmt(d.get('before'))} -> {fmt(d.get('after'))}"
        return field or fmt(d)
    return fmt(d)


def _as_int(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if str(number) == str(value).strip() else None


DEDUPE_ACTIONS = ('merge', 'renumber', 'skip')


def dedupe_view(engine_rows, doc_tools, usage, svg_fn=None):
    """(page rows, state, notes) for Deduplicate Tools.

    engine_rows: document_tools.plan_dedupe output: {'id'?, 'status': 'identical'|'near',
                 'tools': [{'index', 'summary', 'uses', 'differences'}], 'keep', 'relink':
                 [{'op_name', 'op_id', 'from_index', 'to_index'}], 'renumber_options':
                 [{'index', 'number'}]}. A row without an 'id' gets 'd<n>'; the state keeps the
                 engine row with that id, so apply_dedupe and the decisions agree.
    usage:       library.document_tool_usage output {index: [operation names]}
    """
    thumbs = _Thumbs(svg_fn)
    by_index = dict(doc_tools or ())
    page, state, notes = [], {'mode': 'dedupe', 'rows': {}}, []
    for n, row in enumerate(engine_rows or ()):
        row_id = str(row.get('id') or f'd{n}')
        tools, held = [], {}
        for t in row.get('tools') or ():
            index = t.get('index')
            tool_json = by_index.get(index)
            if tool_json is None:
                continue
            ops = list((usage or {}).get(index) or ())
            uses = t.get('uses')
            count = len(uses) if isinstance(uses, list) else (
                uses if isinstance(uses, int) and not isinstance(uses, bool) else len(ops))
            tools.append(dict(_tool_columns(index, tool_json, thumbs), uses=count, operations=ops,
                              differences=[fusion_words(_difference_text(d))
                                           for d in t.get('differences') or ()]))
            held[index] = tool_json
        if len(tools) < 2:
            notes.append(f'Duplicate group {row_id} names fewer than two document tools and is '
                         'not listed.')
            continue
        status = row.get('status') if row.get('status') in ('identical', 'near') else 'near'
        titles = {t['index']: f"{t['number']} {t['title']}".strip() for t in tools}
        keep = row.get('keep') if row.get('keep') in held else None
        relink = [{'op_name': r.get('op_name', ''), 'op_id': str(r.get('op_id', '')),
                   'from': titles.get(r.get('from_index'), str(r.get('from_index'))),
                   'to': titles.get(r.get('to_index'), str(r.get('to_index')))}
                  for r in row.get('relink') or ()]
        renumber = [{'index': o['index'], 'title': titles[o['index']], 'number': o.get('number')}
                    for o in row.get('renumber_options') or () if o.get('index') in held]
        state['rows'][row_id] = {'row': dict(row, id=row_id), 'tools': held, 'status': status,
                                 'keep': keep, 'titles': titles}
        page.append({'id': row_id, 'status': status, 'tools': tools, 'keep': keep,
                     'relink': relink, 'renumber_options': renumber})
    return page, state, notes


def dedupe_decisions(payload, state, numbers):
    """(decisions {row_id: {'action', 'keep', 'renumber'}}, results) from the page's Apply.

    payload rows: [{'id', 'action': 'merge'|'renumber'|'skip'|None, 'keep': index,
                    'renumber': {index: number}}]. A merge keeps one of the group's tools; a
    renumber gives a group tool a positive number no document tool holds and no other row in
    this Apply takes. Anything else is refused here, before the engine runs.
    """
    if state.get('mode') != 'dedupe':
        raise PageError('The preview is not Deduplicate Tools. Select Preview again.')
    decisions, results, taken = {}, [], set()
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        held = state['rows'].get(row_id)
        if held is None:
            results.append(result_line(row_id, 'failed', NOT_IN_PLAN))
            continue
        action = decision.get('action') or 'skip'
        if action not in DEDUPE_ACTIONS:
            results.append(result_line(row_id, 'failed', f'Unknown action {action!r}.'))
            continue
        if action == 'skip':
            results.append(result_line(row_id, 'skipped', 'Not changed (no resolution selected).'))
            continue
        if action == 'merge':
            keep = _as_int(decision.get('keep'))
            if keep is None and held['status'] == 'identical':
                keep = held['keep']
            if keep not in held['tools']:
                results.append(result_line(row_id, 'failed', f'Tool {decision.get("keep")!r} is '
                                           'not in this group. Select the tool to keep.'))
                continue
            decisions[row_id] = {'action': 'merge', 'keep': keep, 'renumber': {}}
            continue
        wanted, why = {}, ''
        for raw_index, raw_number in (decision.get('renumber') or {}).items():
            index, number = _as_int(raw_index), _as_int(raw_number)
            title = held['titles'].get(index, str(raw_index))
            if index not in held['tools']:
                why = f'Tool {raw_index!r} is not in this group.'
            elif number is None or number <= 0:
                why = f'{title}: enter a positive tool number, not {raw_number!r}.'
            elif number in numbers or number in taken:
                why = f'{title}: tool number {number} is already in use.'
            if why:
                break
            wanted[index] = number
        if not why and not wanted:
            why = 'Enter the new tool number.'
        if why:
            results.append(result_line(row_id, 'failed', why))
            continue
        taken.update(wanted.values())
        decisions[row_id] = {'action': 'renumber', 'keep': None, 'renumber': wanted}
    return decisions, results


def dedupe_recheck(decisions, state, doc_tools):
    """(decisions whose tools still read as previewed, results for the rest)."""
    current = dict(doc_tools or ())
    keep, results = {}, []
    for row_id, decision in decisions.items():
        held = state['rows'][row_id]
        changed = [held['titles'][i] for i, tool_json in held['tools'].items()
                   if i not in current or not sync.same_value(current[i], tool_json)]
        if changed:
            results.append(result_line(row_id, 'failed', 'Changed since the preview: '
                                       + ', '.join(changed) + '. Select Preview again.'))
        else:
            keep[row_id] = decision
    return keep, results


def engine_results(raw, decided_rows):
    """document_tools.apply_dedupe output as result lines, plus a failure for each decided row
    the engine reported nothing for. An entry without a readable status is a failure."""
    out = []
    for r in raw or ():
        if not isinstance(r, dict):
            out.append(result_line('', 'failed', f'Unreadable result: {fmt(r)}'))
            continue
        status = r.get('status')
        if status not in ('done', 'failed', 'skipped'):
            status = ('done' if r['ok'] else 'failed') if isinstance(r.get('ok'), bool) else None
        message = r.get('message') or r.get('why') or r.get('error') or ''
        if status is None:
            status, message = 'failed', message or 'No status was reported.'
        target = r.get('target') or r.get('op_name') or r.get('tool') or ''
        out.append(result_line(str(r.get('row') or r.get('row_id') or ''), status, message,
                               r.get('ref'), str(target)))
    reported = {r['row'] for r in out}
    for row_id in decided_rows:
        if row_id not in reported:
            out.append(result_line(row_id, 'failed', 'No result was reported for this group.'))
    return out


# ---------------------------------------------------------------------------------------------
# Save preset (Get Cutting Data): an operation's cutting values into its tool's preset
# ---------------------------------------------------------------------------------------------
#: Preset key -> (Fusion's field label, unit for an inch tool, unit for a mm tool).
PRESET_FIELDS = {
    'n': ('Spindle speed', 'rpm', 'rpm'), 'n_ramp': ('Ramp spindle speed', 'rpm', 'rpm'),
    'v_c': ('Surface speed', 'ft/min', 'm/min'),
    'v_f': ('Cutting feedrate', 'in/min', 'mm/min'),
    'v_f_plunge': ('Plunge feedrate', 'in/min', 'mm/min'),
    'v_f_ramp': ('Ramp feedrate', 'in/min', 'mm/min'),
    'v_f_leadIn': ('Lead-in feedrate', 'in/min', 'mm/min'),
    'v_f_leadOut': ('Lead-out feedrate', 'in/min', 'mm/min'),
    'v_f_transition': ('Transition feedrate', 'in/min', 'mm/min'),
    'f_z': ('Feed per tooth', 'in', 'mm'), 'f_n': ('Feed per revolution', 'in', 'mm'),
    'stepdown': ('Maximum stepdown', 'in', 'mm'), 'stepover': ('Maximum stepover', 'in', 'mm'),
    'tool-coolant': ('Coolant', '', ''), 'ramp-angle': ('Ramp angle', 'deg', 'deg'),
}
_PARAM_TO_KEY = dict(plan._PRESET_VALUE_KEYS, **plan._PRESET_TEXT_KEYS)


def preset_field(field, inch):
    """(label, unit) for a diff field: a preset key ('v_f'), an operation parameter
    ('tool_feedCutting'), or either behind a path ('preset Slotting / v_f',
    'expressions.tool_feedPlunge'). An expression has no unit; an unknown field reads as is."""
    text = str(field or '')
    leaf = text.split('/')[-1].strip().split('.')[-1]
    key = _PARAM_TO_KEY.get(leaf, leaf)
    label, inch_unit, mm_unit = PRESET_FIELDS.get(key, (text, '', ''))
    if 'expressions' in text:
        return f'{label} (expression)', ''
    return label, inch_unit if inch else mm_unit


def _with_unit(value, unit):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and unit:
        return f'{fmt(float(value))} {unit}'
    return fmt(value)


def preset_view(result, op_row, tool_json, svg_fn=None):
    """The Save preset view from presets.plan_preset_save's result.

    {'operation': {'id', 'name', 'setup', 'machine', 'preset'}, 'tool': card, 'unit',
     'existing': [preset names], 'mode': 'update'|'new', 'target', 'unchanged', 'collision',
     'diff': [{'field', 'label', 'before', 'after'}], 'can_update', 'can_save', 'note'}
    """
    mode = (result or {}).get('mode')
    if mode not in ('update', 'new'):
        raise PageError(f'The preset plan has an unknown mode {mode!r}.')
    tool_summary = toolrecord.summarize(tool_json)
    inch = str(tool_summary.get('unit', '')).lower().startswith('inch')
    diff = []
    for d in result.get('diff') or ():
        label, unit = preset_field(d.get('field'), inch)
        diff.append({'field': str(d.get('field', '')), 'label': label,
                     'before': _with_unit(d.get('before'), unit),
                     'after': _with_unit(d.get('after'), unit)})
    collision = result.get('collision') or None
    unchanged = bool(result.get('unchanged'))
    target = str(result.get('target') or '').strip()
    if mode == 'update':
        can_save = bool(target) and not unchanged
        note = f"The operation's cutting values match preset {target}." if unchanged else ''
    else:
        can_save = bool(target) and not collision
        note = (f'A preset named {collision} already exists on this tool.' if collision else
                '' if target else 'Enter a name for the new preset.')
    _key, label = machine_key(op_row.get('machine'))
    return {'operation': {'id': str(op_row['ref']), 'name': op_row.get('name', ''),
                          'setup': op_row.get('setup', ''), 'machine': label,
                          'preset': op_row.get('preset', '')},
            'tool': _card(tool_json, tool_summary, _Thumbs(svg_fn)),
            'unit': 'inches' if inch else 'millimeters', 'existing': tool_summary['presets'],
            'mode': mode, 'target': target, 'unchanged': unchanged, 'collision': collision,
            'diff': diff, 'can_update': bool(op_row.get('preset')), 'can_save': can_save,
            'note': note}


def preset_request(data, op_row):
    """(op preset name, new_name or None) for a Save preset plan request: an update needs the
    operation to use a preset; a new preset's name may still be blank (the view says so)."""
    action = data.get('preset_action') or ('update' if op_row.get('preset') else 'new')
    if action not in ('update', 'new'):
        raise PageError(f"Unknown preset action {action!r}; expected 'update' or 'new'.")
    if action == 'update':
        if not op_row.get('preset'):
            raise PageError(f"Operation '{op_row.get('name', '')}' uses no preset. Select Save as "
                            'new preset.')
        return op_row['preset'], None
    return op_row.get('preset', ''), str(data.get('new_name') or '').strip()


def preset_check(payload, held):
    """The held preset plan when the page's Apply matches it and it can be saved; else refuses."""
    if held.get('mode') != 'preset':
        raise PageError('The preview is not Save preset. Select Preview again.')
    result = held['plan']
    action = payload.get('action')
    if action != result.get('mode'):
        raise PageError('The preset choice changed since the preview. Select Preview again.')
    if action == 'new':
        name = str(payload.get('name') or '').strip()
        if not name:
            raise PageError('Enter a name for the new preset.')
        if name != str(result.get('target') or '').strip():
            raise PageError('The preset name changed since the preview. Select Preview again.')
        if result.get('collision'):
            raise PageError(f"A preset named {result['collision']} already exists on this tool.")
    elif result.get('unchanged'):
        raise PageError("Nothing to update: the operation's cutting values match preset "
                        f"{result.get('target')}.")
    return result
