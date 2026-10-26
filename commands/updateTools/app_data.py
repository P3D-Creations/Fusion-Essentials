# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Everything the Tool Sync page shows, and everything it sends back, as JSON-safe dicts. Pure.

entry.py reads Fusion (operations, libraries, settings) and writes it; this module only shapes:
    document_facts      operations / setups / machines for the scope and filter controls
    choose_operations   the operations a plan covers (scope + setup/machine filters)
    library_tree        the hub / cloud / local folder tree with machine badges and rpm caps, and
                        the libraries Settings excludes from matching or names as masters
    match_prefs, pull_options, split_excluded, master_urls
                        the Tool Sync settings that steer matching, read for one plan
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
                        Preset) around the document_tools / presets engine rows
    preset_library_view / preset_library_writes
                        Save and Update Library: the push plan of the saved tool, one row per
                        library, and the push_writes payload for the matched library tools
Values reach the page already formatted (fmt), so the page never re-derives a number. A card's
'svg' is a key into the reply's 'svgs' map (Thumbs), so a drawing crosses to the page once.
"""

import copy
import hashlib
import json
import time
from urllib.parse import unquote

from . import machines, matching, plan, sync, toolrecord

MODES = ('pull', 'push', 'audit', 'clean', 'dedupe', 'tidy', 'preset', 'replace', 'history',
         'mirror')
SCOPES = ('document', 'selected', 'active')
SCOPE_ROOT_LABELS = {'hub': 'Hub Libraries', 'cloud': 'Cloud', 'local': 'Local'}
NO_MACHINE_KEY = ''
NO_MACHINE_LABEL = 'No machine'


class PageError(ValueError):
    """A request the page sent that cannot be planned or applied; the message says why."""


# ---------------------------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------------------------
def fmt(value):
    """A value as the page shows it: numbers to 6 significant digits, nothing as 'None'."""
    if value is None or value == '':
        return 'None'
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, float):
        return f'{value:.6g}'
    if isinstance(value, (dict, list)):
        return 'Set'
    return str(value)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _with_unit(value, unit):
    """fmt(value) followed by its unit when the value is a number: '6 mm', '9000 rpm'."""
    return f'{fmt(value)} {unit}' if unit and _is_number(value) else fmt(value)


def plural(n, one, many=None):
    """'1 operation' / '2 operations'."""
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _inch(tool_or_summary):
    return str((tool_or_summary or {}).get('unit', '')).lower().startswith('inch')


def _length(summary, key, unit_inch):
    value = summary.get(key)
    if not _is_number(value):
        return None
    return f'{value / toolrecord.INCH:.6g} in' if unit_inch else f'{value:.6g} mm'


#: summarize() length keys -> the label a tool card shows them under, in card order.
FACT_LENGTHS = (('Diameter', 'diameter_mm'), ('Flute length', 'flute_length_mm'),
                ('Length below holder', 'lbh_mm'), ('Overall length', 'overall_length_mm'),
                ('Corner radius', 'corner_radius_mm'))


def facts(summary):
    """[[label, value]] fact rows for a tool card (['Diameter', '6 mm']), in the tool's own unit.
    The page renders them as a two-column table; Presets carries the names as a list, one per
    line."""
    if not summary:
        return []
    inch = _inch(summary)
    out = []
    if summary.get('type'):
        out.append(['Type', summary['type'][:1].upper() + summary['type'][1:]])
    for label, key in FACT_LENGTHS:
        text = _length(summary, key, inch)
        if text is not None and not (key == 'corner_radius_mm' and summary.get(key) == 0):
            out.append([label, text])
    flutes = summary.get('flutes')
    if _is_number(flutes) and flutes:
        out.append(['Flutes', f'{flutes:g}'])
    if summary.get('number') is not None:
        out.append(['Number', f"T{summary['number']}"])
    if summary.get('product_id'):
        out.append(['Product ID', summary['product_id']])
    if summary.get('vendor'):
        out.append(['Vendor', summary['vendor']])
    if summary.get('holder'):
        out.append(['Holder', summary['holder']])
    if summary.get('presets'):
        out.append(['Presets', list(summary['presets'])])
    return out


#: Tool JSON geometry key -> Fusion's field label. A key in toolrecord.LENGTH_KEYS is a length in
#: the tool's unit; a key in ANGLE_KEYS is in degrees; any other is a count.
GEOMETRY_LABELS = {
    'DC': 'Diameter', 'LCF': 'Flute length', 'OAL': 'Overall length',
    'LB': 'Length below holder', 'RE': 'Corner radius', 'NOF': 'Number of flutes',
    'SFDM': 'Shaft diameter', 'TA': 'Taper angle', 'SIG': 'Tip angle', 'NT': 'Number of teeth',
    'TP': 'Thread pitch', 'shoulder-length': 'Shoulder length',
    'shoulder-diameter': 'Shoulder diameter', 'tip-diameter': 'Tip diameter',
    'tip-length': 'Tip length', 'tip-offset': 'Tip offset',
    'assemblyGaugeLength': 'Assembly gauge length', 'upper-radius': 'Upper radius',
    'lower-radius': 'Lower radius', 'profile-radius': 'Profile radius',
    'axial-distance': 'Axial distance', 'chamfer-width': 'Chamfer width',
    'thread-tip-width': 'Thread tip width', 'thread-tip-radius': 'Thread tip radius',
    'kerf-width': 'Kerf width', 'nozzle-diameter': 'Nozzle diameter',
    'head-clearance': 'Head clearance',
}
ANGLE_KEYS = frozenset({'TA', 'SIG'})
#: The other tool fields sync.apply records a change for -> Fusion's field label.
TOOL_FIELDS = {
    'type': 'Type', 'shaft': 'Shaft', 'BMC': 'Material', 'GRADE': 'Grade', 'holder': 'Holder',
    'description': 'Description', 'comment': 'Comment', 'vendor': 'Vendor',
    'product-id': 'Product ID', 'product-link': 'Product link', 'number': 'Number',
    'length-offset': 'Length offset', 'diameter-offset': 'Diameter offset',
}


def field_label(field, inch):
    """(label, unit) for a sync change field: 'geometry.DC' -> ('Diameter', 'mm'), 'comment',
    'preset Slotting' (a preset added: its name), 'preset Slotting / v_f' -> ('Slotting: Cutting
    feedrate', 'mm/min'), 'preset Slotting / expression tool_feedPlunge'. Unknown keys read as is."""
    text = str(field or '')
    if text.startswith('geometry.'):
        key = text[len('geometry.'):]
        if key in toolrecord.LENGTH_KEYS:
            unit = 'in' if inch else 'mm'
        else:
            unit = 'deg' if key in ANGLE_KEYS else ''
        return GEOMETRY_LABELS.get(key, key), unit
    if text.startswith('preset '):
        name, sep, key = text[len('preset '):].rpartition(' / ')
        if not sep:
            return key, ''
        label, unit = preset_field(key, inch)
        return f'{name}: {label}', unit
    return TOOL_FIELDS.get(text, text), ''


def change_rows(changes, inch=False):
    """Engine changes -> [{'group', 'label', 'key', 'field', 'before', 'after'}]: 'field' is the
    Fusion label (field_label), values formatted with the target tool's units ('inch'); a
    structured value (the shaft profile) reads 'Changed'."""
    out = []
    for c in changes:
        label, unit = field_label(c['field'], inch)
        before, after = c['before'], c['after']
        if isinstance(before, (dict, list)) or isinstance(after, (dict, list)):
            before_text, after_text = ('None' if before is None else ''), 'Changed'
        else:
            before_text, after_text = _with_unit(before, unit), _with_unit(after, unit)
        out.append({'group': c['group'], 'label': sync.GROUP_LABELS.get(c['group'], c['group']),
                    'key': c['field'], 'field': label, 'before': before_text,
                    'after': after_text})
    return out


def clamp_rows(clamps, inch=False):
    """rpm.clamp_tool changes -> [{'name', 'line', 'expressions': [[label, before, after]]}]:
    'Spindle speed 30000 -> 24000 rpm, Cutting feedrate 1200 -> 960 mm/min'."""
    feed_label, feed_unit = preset_field('v_f', inch)
    out = []
    for c in clamps:
        line = f"Spindle speed {c['rpm_before']:.0f} -> {c['rpm_after']:.0f} rpm"
        if _is_number(c.get('feed_before')) and _is_number(c.get('feed_after')):
            line += (f", {feed_label} {fmt(float(c['feed_before']))} -> "
                     f"{fmt(float(c['feed_after']))} {feed_unit}")
        out.append({'name': c['name'], 'line': line,
                    'expressions': [[preset_field(f'expressions.{f}', inch)[0], fmt(b), fmt(a)]
                                    for f, (b, a) in (c.get('expressions') or {}).items()]})
    return out


def _without_hub_ext(name):
    """A library file name without its '.hub' extension (case-insensitive)."""
    return name[:-4] if name.casefold().endswith('.hub') else name


def library_label(labels, url):
    """A library's display path ({url: display}), else its url's path %-decoded: a result line
    never shows a raw hub:// url, and a hub library's '.hub' extension is dropped from the name."""
    scheme, sep, rest = str(url or '').partition('://')
    found = (labels or {}).get(url)
    label = found if found else unquote(rest if sep else scheme)
    if scheme.casefold() == 'hub' and label:
        parts = label.split('/')
        parts[-1] = _without_hub_ext(parts[-1])
        label = '/'.join(parts)
    return label


# ---------------------------------------------------------------------------------------------
# Library history: the stored backups of one library, for the Restore view
# ---------------------------------------------------------------------------------------------
def when(timestamp):
    """A backup timestamp (epoch seconds) as the page shows it, in the local time zone."""
    try:
        return time.strftime('%Y-%m-%d %H:%M', time.localtime(float(timestamp)))
    except (TypeError, ValueError, OSError):
        return ''


def history_row(entry):
    """One backup as a page row: {'file', 'when', 'timestamp', 'tools'}."""
    return {'file': entry.get('file', ''), 'when': when(entry.get('timestamp')),
            'timestamp': entry.get('timestamp'),
            'tools': plural(int(entry.get('tool_count') or 0), 'tool')}


def history_view(backup_entries, url, labels):
    """The Restore view for one library: its display path and its backups, newest first.
    backup_entries: library.list_library_backups output."""
    return {'mode': 'history', 'library': url, 'library_label': library_label(labels, url),
            'backups': [history_row(e) for e in backup_entries]}


# ---------------------------------------------------------------------------------------------
# Hub -> cloud library mirror: the Sync mirrors view (the engine is library.sync_* )
# ---------------------------------------------------------------------------------------------
#: The Settings > Tool Sync row (a text list, one 'HUB_URL => CLOUD_URL' line per pair) that maps
#: each hub master library to the cloud copy it is mirrored onto.
MIRROR_KEY = 'mirror_libraries'


def mirror_status_line(status):
    """One sentence for a mirror pair's hub and cloud read (library.mirror_status output)."""
    if not status.get('hub_ok'):
        return 'The hub library could not be read: ' + sentence(status.get('hub_why')
                                                                or 'unknown reason.')
    line = f"Hub reads {plural(int(status.get('hub_tools') or 0), 'tool')}."
    present = status.get('cloud_present')
    if present is True:
        line += (' The cloud mirror is overwritten from the hub; its current version is backed up '
                 'first.')
    elif present is False:
        line += ' No cloud library is at the mirror address.'
    return line


def mirror_row(row_id, hub_url, cloud_url, status, labels):
    """One configured mirror pair as a page row: {'id', 'hub', 'cloud' (display names, no .hub),
    'hub_ok', 'status'}."""
    return {'id': row_id, 'hub': library_label(labels, hub_url),
            'cloud': library_label(labels, cloud_url), 'hub_ok': bool(status.get('hub_ok')),
            'status': mirror_status_line(status)}


def mirror_view(pairs, statuses, problems, labels):
    """The Sync mirrors view (mode 'mirror'): one row per configured hub -> cloud pair with its
    display names and the hub / cloud read, plus a note for each malformed config line. pairs and
    statuses are aligned ([(hub, cloud)] and [library.mirror_status])."""
    rows = [mirror_row(f'm{i}', hub, cloud, statuses[i], labels)
            for i, (hub, cloud) in enumerate(pairs)]
    notes = [sentence(p) for p in problems]
    if not pairs and not problems:
        notes.append('No hub to cloud mirrors are set in Settings > Tool Sync.')
    return {'mode': 'mirror', 'rows': rows, 'notes': notes}


class Thumbs:
    """svg_fn wrapped for one reply: each tool is drawn once, a renderer failure is '' (the page's
    placeholder), and a card carries a KEY into .svgs ({key: svg}) rather than the drawing, so a
    drawing many cards share crosses to the page once."""

    def __init__(self, svg_fn):
        self._fn, self._cache, self.svgs = svg_fn, {}, {}

    def __call__(self, tool_json):
        if not tool_json:
            return ''
        key = json.dumps(tool_json, sort_keys=True, default=str)
        if key not in self._cache:
            try:
                svg = self._fn(tool_json) if self._fn else ''
            except Exception:
                svg = ''
            svg = svg if isinstance(svg, str) else ''
            ref = hashlib.sha1(svg.encode('utf-8')).hexdigest()[:16] if svg else ''
            if ref:
                self.svgs[ref] = svg
            self._cache[key] = ref
        return self._cache[key]


def _thumbs(svg_fn):
    """svg_fn as a Thumbs (an existing one is shared, so one reply carries one drawing map)."""
    return svg_fn if isinstance(svg_fn, Thumbs) else Thumbs(svg_fn)


def sentence(text):
    """An engine message as a sentence for the page: first letter upper case, a final period."""
    text = str(text or '').strip()
    if not text:
        return ''
    text = text[0].upper() + text[1:]
    return text if text[-1] in '.?' else text + '.'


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
        raise PageError(f'Unknown scope {scope!r}; expected one of {SCOPES}.')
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
        notes.append(f"{plural(len(missing), 'selected operation')} "
                     f"{'is' if len(missing) == 1 else 'are'} no longer in the document. "
                     'Select Refresh.')
    seen = set()
    rows = []
    for i in wanted:
        if i in by_id and i not in seen:
            seen.add(i)
            rows.append(by_id[i])
    return rows, notes


# ---------------------------------------------------------------------------------------------
# Matching settings: auto-select, exclusions, master libraries
# ---------------------------------------------------------------------------------------------
AUTO_SELECT_KEY = 'auto_select'
THRESHOLD_KEY = 'auto_select_threshold'
EXCLUDED_KEY = 'excluded_libraries'
MASTER_KEY = 'master_libraries'
#: A matching tier as the page and Settings name it.
TIER_LABELS = {'certain': 'Best', 'likely': 'Likely', 'possible': 'Possible', 'low': 'Low'}
TIER_TIPS = {
    'certain': 'Product ID and geometry agree.',
    'likely': 'Product ID, or geometry and description, agree.',
    'possible': 'Only one kind of evidence agrees. Select it to use it.',
    'low': 'The vendors differ. Select it only when it is the same tool.',
}
_SCOPE_WORDS = ('hub', 'cloud', 'local', 'hub libraries')
#: Matching tier -> its rank for sorting candidate cards, best first (matching.TIERS order).
_TIER_ORDER = {tier: n for n, tier in enumerate(matching.TIERS)}


def _setting(settings, key, default=None):
    row = (settings or {}).get(key)
    return row.get('default', default) if isinstance(row, dict) else default


def match_prefs(settings):
    """{'auto_select': bool, 'threshold': 'certain'|'likely'} for matching.choose."""
    by_label = {label: tier for tier, label in TIER_LABELS.items()}
    threshold = by_label.get(_setting(settings, THRESHOLD_KEY), 'certain')
    return {'auto_select': _setting(settings, AUTO_SELECT_KEY, True) is not False,
            'threshold': threshold if threshold in ('certain', 'likely') else 'certain'}


def _path_parts(text):
    parts = [p.strip().casefold() for p in str(text or '').split('/') if p.strip()]
    parts = [p[:-4] if p.endswith('.hub') else p for p in parts]
    return parts[1:] if parts and parts[0] in _SCOPE_WORDS else parts


def path_terms(text):
    """The comma-separated library or folder paths of a Settings row, each as its parts."""
    return [t for t in (_path_parts(part) for part in str(text or '').split(',')) if t]


def path_listed(display, terms):
    """True when a library's display path contains one of the terms as whole parts
    ('Shop Hub/Archive' lists every library in that folder; 'Archive' every folder of that name)."""
    parts = _path_parts(display)
    return any(parts[i:i + len(t)] == t for t in terms for i in range(len(parts) - len(t) + 1))


def split_excluded(urls, labels, settings):
    """(urls matching may use, urls Settings > Tool Sync excludes), in the given order."""
    terms = path_terms(_setting(settings, EXCLUDED_KEY, ''))
    kept, excluded = [], []
    for url in urls:
        (excluded if terms and path_listed(library_label(labels, url), terms) else kept).append(url)
    return kept, excluded


def excluded_note(excluded, labels):
    """The plan note for the selected libraries Preview skipped ([] when none)."""
    if not excluded:
        return []
    names = ', '.join(library_label(labels, u) for u in excluded)
    verb = 'is' if len(excluded) == 1 else 'are'
    return [f"{plural(len(excluded), 'selected library', 'selected libraries')} {verb} excluded "
            f'from matching in Settings > Tool Sync and {verb} skipped: {names}.']


def master_urls(pairs, settings):
    """The urls of the libraries Settings > Tool Sync names as master libraries, in walk order."""
    terms = path_terms(_setting(settings, MASTER_KEY, ''))
    return [url for url, display in pairs or () if terms and path_listed(display, terms)]


def short_path(url):
    """A library's path below its hub, without the extension: 'Kern/Fraisa'."""
    scheme, sep, rest = str(url or '').partition('://')
    parts = [unquote(p) for p in (rest if sep else scheme).split('/') if p]
    if scheme == 'hub' and len(parts) > 1:
        parts = parts[1:]
    if parts:
        parts[-1] = _without_hub_ext(parts[-1])
    return '/'.join(parts)


def short_label(labels, url):
    """A library's display path for a card: the folders and library name, without the location
    word, the hub name and the .hub extension ('Datron/Fraisa'). library_label still holds the
    full path for the card's hover title."""
    full = library_label(labels, url)
    parts = [p for p in full.split('/') if p]
    if parts and parts[0].casefold() in _SCOPE_WORDS:
        parts = parts[2:] if parts[0].casefold() == 'hub' and len(parts) > 2 else parts[1:]
    if parts:
        parts[-1] = _without_hub_ext(parts[-1])
    return '/'.join(parts) or full


def pull_options(settings, url, suggestion, rpm_cap, masters):
    """plan.plan_pull's options for one library: the auto-select preferences, whether the
    library sits in the machine folder the setups suggest (the tool number then counts), the
    master libraries (loaded, without the chosen one) and the library's rpm cap."""
    machine = machines.machine_of(url)
    same = bool(suggestion and machine and machine[0] in (suggestion.get('folders') or ()))
    return {'prefs': match_prefs(settings), 'ctx': {'same_machine': same},
            'masters': [m for m in masters or () if m['url'] != url], 'rpm_cap': rpm_cap,
            'library_url': url}


# ---------------------------------------------------------------------------------------------
# The library tree
# ---------------------------------------------------------------------------------------------
def _machine_badge(machine, settings):
    if not machine:
        return None
    return {'id': machine[0], 'name': machine[1], 'cap': machines.rpm_cap(settings, machine[0])}


def library_tree(pairs, settings):
    """[root node] from list_libraries' [(url, display)].

    folder:  {'id', 'kind': 'folder', 'name', 'machine': badge or None, 'children': [...],
              'excluded': every library below it is excluded}
    library: {'id': url, 'kind': 'library', 'name', 'url', 'path': display, 'machine': badge,
              'excluded', 'master'}
    Roots are the walk's scopes (hub / cloud / local); below them the folders come from the url's
    own path, so a machine folder is exactly the url prefix machines.machine_of names, and only
    that folder carries the machine badge (with its rpm cap, None = no cap). 'excluded' and
    'master' follow the Settings > Tool Sync rows of those names.
    """
    excluded_terms = path_terms(_setting(settings, EXCLUDED_KEY, ''))
    master_terms = path_terms(_setting(settings, MASTER_KEY, ''))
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
                         'path': display, 'machine': _machine_badge(machine, settings),
                         'excluded': path_listed(display, excluded_terms),
                         'master': path_listed(display, master_terms)})

    def mark(node):
        if node['kind'] == 'library':
            return node['excluded']
        flags = [mark(child) for child in node['children']]
        node['excluded'] = bool(flags) and all(flags)
        return node['excluded']

    for root in roots:
        mark(root)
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
    confident). 'text' is the line the page shows above the tree ('Suggested folder: Datron
    (folder name matches the machine vendor).'); 'line' names the machine, one line per machine.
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
            found = '; '.join(f"{f['name']} ({f['reason']})" for f in best)
            if len(best) > 1:
                text = f'Suggested folders, an equal match: {found}.'
                line = f'{label}: {found}, an equal match.'
            else:
                text, line = f'Suggested folder: {found}.', f'{label}: {found}.'
        else:
            line = f'No machine folder matches {label}.'
            if ranked:
                line += f' Closest: {names[ranked[0][0]]} ({ranked[0][2]}).'
            text = line + ' Select a library, or set match terms in Settings > Tool Sync.'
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
    picked = ', '.join(library_label(library_labels, u) for u in outside)
    verb = 'is' if len(outside) == 1 else 'are'
    return [f"{plural(len(outside), 'selected library', 'selected libraries')} {verb} outside "
            f'the suggested machine folder {folders}: {picked}.']


# ---------------------------------------------------------------------------------------------
# Operation-dialog buttons and right-click entries: what opens directly
# ---------------------------------------------------------------------------------------------
#: Fusion's fixed operation-dialog labels and what Tool Sync does for each.
DIALOG_BUTTONS = (('Select Assembly...', 'Update Tool from Library'),
                  ('Get Cutting Data', 'Save Preset'))
ROUTE_TITLES = {'pull': 'Update Tool from Library', 'preset': 'Save Preset'}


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
            route['note'] = f'{len(ops)} operations are selected. Save Preset works on one operation.'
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


#: The candidate table's columns, labelled from the field tables above.
CANDIDATE_COLUMNS = (('number', TOOL_FIELDS['number']), ('description', TOOL_FIELDS['description']),
                     ('vendor', TOOL_FIELDS['vendor']), ('product_id', TOOL_FIELDS['product-id']),
                     ('diameter', GEOMETRY_LABELS['DC']), ('flute_length', GEOMETRY_LABELS['LCF']),
                     ('lbh', GEOMETRY_LABELS['LB']), ('holder', TOOL_FIELDS['holder']),
                     ('library', 'Library'))


def columns(summary, library=''):
    """{column key: text} of one candidate row, lengths in the tool's own unit."""
    inch = _inch(summary)
    number = summary.get('number')
    return {'number': '' if number is None else f'T{number}',
            'description': summary.get('name') or '', 'vendor': summary.get('vendor') or '',
            'product_id': summary.get('product_id') or '',
            'diameter': _length(summary, 'diameter_mm', inch) or '',
            'flute_length': _length(summary, 'flute_length_mm', inch) or '',
            'lbh': _length(summary, 'lbh_mm', inch) or '', 'holder': summary.get('holder') or '',
            'library': library}


def _mm(value, inch):
    return f'{value / toolrecord.INCH:.6g} in' if inch else f'{value:.6g} mm'


def _pair(args, inch, label=''):
    a, b = args.get('a'), args.get('b')
    if label and _is_number(a) and _is_number(b):
        a, b = _mm(a, inch), _mm(b, inch)
    elif isinstance(a, list):
        a, b = ', '.join(map(str, a)).upper(), ', '.join(map(str, b)).upper()
    return f'{a} and {b}'


def reason_text(reason, inch=False):
    """One matching reason as the page shows it ('Same Product ID X6564100')."""
    code, args = reason['code'], reason.get('args') or {}
    field = args.get('field', '')
    texts = {
        'product_id_equal': lambda: f"Same {TOOL_FIELDS['product-id']} {args.get('value', '')}",
        'product_id_related': lambda: f"Related {TOOL_FIELDS['product-id']}s {_pair(args, inch)}",
        'product_id_differs': lambda: f"{TOOL_FIELDS['product-id']} differs: {_pair(args, inch)}",
        'product_id_missing': lambda: f"{TOOL_FIELDS['product-id']} not set",
        'vendor_equal': lambda: 'Same vendor' + (f" ({_pair(args, inch)})"
                                                 if args.get('a') != args.get('b') else ''),
        'vendor_similar': lambda: f'Similar vendor names: {_pair(args, inch)}',
        'vendor_different': lambda: f'Vendor differs: {_pair(args, inch)}',
        'vendor_missing': lambda: 'Vendor not set',
        'geometry_equal': lambda: 'Same geometry' + (' (inch and mm)' if args.get('mixed_units')
                                                     else ''),
        'geometry_partial': lambda: 'Geometry partly set',
        'geometry_only': lambda: 'Matched on geometry only',
        'type_differs': lambda: f"{TOOL_FIELDS['type']} differs: {_pair(args, inch)}",
        'diameter_differs': lambda: f"{GEOMETRY_LABELS['DC']} differs: "
                                    f"{_pair(args, inch, 'DC')}",
        'field_differs': lambda: f"{GEOMETRY_LABELS.get(field, field)} differs: "
                                 f"{_pair(args, inch, field if field in toolrecord.LENGTH_KEYS else '')}",
        'name_equal': lambda: f"Same {TOOL_FIELDS['description'].lower()}",
        'name_contains': lambda: f"Similar {TOOL_FIELDS['description'].lower()}",
        'name_differs': lambda: f"{TOOL_FIELDS['description']} differs",
        'coating_differs': lambda: f'Coating differs: {_pair(args, inch)}',
        'name_size_differs': lambda: f"Sizes in the {TOOL_FIELDS['description'].lower()}s differ",
        'holder_equal': lambda: f"Same {TOOL_FIELDS['holder'].lower()} {args.get('value', '')}",
        'holder_differs': lambda: f"{TOOL_FIELDS['holder']} differs",
        'taper_equal': lambda: f"Same spindle taper {str(args.get('a', '')).upper()}",
        'taper_differs': lambda: (f"Spindle taper differs: {str(args.get('a', '')).upper()} and "
                                  f"{str(args.get('b', '')).upper()}"),
        'number_equal': lambda: f"Same {TOOL_FIELDS['number'].lower()} T{args.get('value', '')}",
        'preset_shared': lambda: 'Same preset names',
        'same_library_copy': lambda: f"Same {matching.METHOD_LABELS['guid']}",
    }
    return texts[code]() if code in texts else code


_SIGN_ORDER = {'+': 0, '-': 1, '~': 2, '.': 3}

#: A reason's attribute name for the one-line summary, by code. '+' reasons name what the match
#: rests on; '-' reasons name what differs. field_differs reads its own field label at use.
_SUMMARY_ATTR = {
    'product_id_equal': TOOL_FIELDS['product-id'], 'product_id_differs': TOOL_FIELDS['product-id'],
    'same_library_copy': matching.METHOD_LABELS['guid'].lower(),
    'vendor_equal': 'vendor', 'vendor_different': 'vendor',
    'geometry_equal': 'geometry', 'diameter_differs': GEOMETRY_LABELS['DC'].lower(),
    'type_differs': TOOL_FIELDS['type'].lower(),
    'name_equal': TOOL_FIELDS['description'].lower(),
    'name_differs': TOOL_FIELDS['description'].lower(),
    'coating_differs': 'coating', 'name_size_differs': 'size',
    'holder_equal': TOOL_FIELDS['holder'].lower(), 'holder_differs': TOOL_FIELDS['holder'].lower(),
    'taper_equal': 'spindle taper', 'taper_differs': 'spindle taper',
    'number_equal': TOOL_FIELDS['number'].lower(), 'preset_shared': 'preset names',
}


def _summary_attr(reason):
    if reason['code'] == 'field_differs':
        field = (reason.get('args') or {}).get('field', '')
        return GEOMETRY_LABELS.get(field, field).lower()
    return _SUMMARY_ATTR.get(reason['code'], '')


def _distinct(items):
    seen, out = set(), []
    for x in items:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def match_summary(reasons):
    """One line naming what the match rests on and what differs ('Matched on geometry; product
    ID, description differ'), or '' when nothing was matched on."""
    matched = _distinct(_summary_attr(r) for r in reasons if r['sign'] == '+')
    differ = _distinct(_summary_attr(r) for r in reasons if r['sign'] == '-')
    if not matched:
        return ''
    line = 'Matched on ' + ', '.join(matched)
    if differ:
        line += '; ' + ', '.join(differ) + (' differ' if len(differ) > 1 else ' differs')
    return line


def rank_view(ranked, inch=False):
    """{'tier', 'label', 'tip', 'score', 'signals'} of one ranked candidate: a one-line match
    summary, then only the specific differences. Agreeing fields are named in the summary, never
    repeated as 'Same ...' lines."""
    reasons = ranked.get('reasons') or ()
    diffs = sorted((r for r in reasons if r['sign'] in ('-', '~')),
                   key=lambda r: _SIGN_ORDER.get(r['sign'], 9))
    summary = match_summary(reasons)
    signals = ([sentence(summary)] if summary else []) \
        + [sentence(reason_text(r, inch)) for r in diffs]
    return {'tier': ranked['tier'], 'label': TIER_LABELS.get(ranked['tier'], ''),
            'tip': TIER_TIPS.get(ranked['tier'], ''), 'score': ranked['score'],
            'signals': signals}


def _master_view(master, library_url, rpm_cap, inch):
    """The master chain lines of a pull candidate, and the master option's changes."""
    copy_line = f'Machine copy: {short_path(library_url)}'
    if rpm_cap:
        copy_line += f', limited to {rpm_cap:.0f} rpm'
    if not master.get('found'):
        missing = ('More than one master copy matches.' if master.get('reason') == 'several' else
                   'No master copy found in the master libraries.')
        return {'lines': [missing, copy_line + '.'], 'available': False}
    lines = [f"Master: {short_path(master['url'])}.", copy_line + '.']
    if master.get('why'):
        lines.append(sentence(master['why']))
    return {'lines': lines, 'available': bool(master.get('json')), 'cap': rpm_cap,
            'changes': change_rows([c for g in sync.GROUPS
                                    for c in (master.get('changes') or {}).get(g, [])], inch),
            'refused': _refused(master.get('refused')),
            'clamps': clamp_rows(master.get('clamps') or (), inch)}


def pull_plan(op_rows, all_op_rows, library_tools, method, svg_fn=None, options=None):
    """(page rows, state) for pulling one library's tools into the document.

    op_rows:       the operations in scope; all_op_rows: every operation in the document, so the
                   page can offer "replace in every operation using this tool"
    library_tools: [(index, tool_json)] of the chosen library
    options:       pull_options output (plan.plan_pull's options plus 'library_url')
    A candidate card adds 'rank' (rank_view), 'cols' (columns) and 'master' (the chain, or None).
    """
    if method not in matching.METHODS:
        raise PageError(f'unknown match method {method!r}; expected one of {matching.METHODS}')
    opts = options or {}
    thumbs = _thumbs(svg_fn)
    engine_rows = plan.plan_pull([dict(r) for r in op_rows], library_tools, method, opts)
    library_text = short_path(opts.get('library_url')) if opts.get('library_url') else ''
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
            missing = cand['presets_missing']
            if missing:
                notes.append(f"The library tool has no {'preset' if len(missing) == 1 else 'presets'} "
                             + ', '.join(missing) + ". The document tool's preset of that name "
                             'is kept.')
            inch = _inch(row['tool'])
            card.update({'ref': str(cand['ref']), 'changes': change_rows(
                [c for g in sync.GROUPS for c in cand['changes'].get(g, [])], inch),
                'refused': _refused(cand['refused']), 'notes': notes,
                'rank': rank_view(cand, inch), 'cols': columns(cand['summary'], library_text),
                'master': None if cand.get('master') is None else _master_view(
                    cand['master'], opts.get('library_url'), opts.get('rpm_cap'), inch)})
            candidates.append(card)
        notes = []
        if row['status'] == 'conflict':
            notes.append(f"Another document tool, {', '.join(row['conflict_with'])}, matches the "
                         'same library tool. Select the match for each tool.')
        page.append({'id': row_id, 'status': row['status'], 'left': left,
                     'chosen': None if row['chosen'] is None else str(row['chosen']),
                     'best_tier': row.get('best_tier', 'no'), 'notes': notes,
                     'candidates': candidates})
    return page, state


def _groups(raw):
    groups = [g for g in (raw or []) if g in sync.GROUPS]
    unknown = [g for g in (raw or []) if g not in sync.GROUPS]
    return groups, unknown


def result_line(row_id, status, message, ref=None, target=''):
    return {'row': row_id, 'ref': ref, 'status': status, 'message': str(message or ''),
            'target': target}


def _refused(refused):
    return {group: str(why) for group, why in (refused or {}).items()}


NOT_IN_PLAN = 'Not in the current preview. Select Preview again.'


def pull_writes(payload, state):
    """(writes, results) from the page's Apply.

    payload: {'replace_in': 'all'|'selected', 'rows': [{'id', 'chosen': ref|'none'|None,
              'groups': [...], 'presets_from': 'copy'|'master' (default 'copy')}]}
    writes:  [{'row', 'ref', 'tool': document tool JSON, 'before': the tool JSON the preview
              showed, 'operations': [{'id', 'name', 'preset'}]}]
    results: one line for each row decided before any write (skipped / failed)
    """
    if state.get('mode') != 'pull':
        raise PageError('The preview is not Update from Library. Select Preview again.')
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
            results.append(result_line(row_id, 'failed', f'Unknown fields {unknown}.', chosen))
            continue
        if not groups:
            results.append(result_line(row_id, 'skipped', 'No fields are selected.', chosen))
            continue
        presets_from = decision.get('presets_from') or 'copy'
        if presets_from not in ('copy', 'master'):
            results.append(result_line(row_id, 'failed', f'Unknown preset source {presets_from!r}.',
                                       chosen))
            continue
        after, why = plan.resolve_pull(row, chosen, groups, presets_from)
        if after is None:
            results.append(result_line(row_id, 'failed', why, chosen))
            continue
        if sync.same_value(after, row['tool']):
            results.append(result_line(row_id, 'skipped', 'Already matches the library tool.',
                                   chosen))
            continue
        ops = held['all_ops'] if replace_in == 'all' else held['selected_ops']
        writes.append({'row': row_id, 'ref': str(chosen), 'tool': after, 'before': row['tool'],
                       'operations': ops})
    return writes, results


# ---------------------------------------------------------------------------------------------
# Replace Tool: swap one source document tool for a different tool across the operations that use
# it, choosing the replacement and the preset it uses (matching.closest_preset).
# ---------------------------------------------------------------------------------------------
def replace_scope(op_rows, source_guid):
    """(targets, skipped): the operations in scope that use the source document tool, and the rest.

    targets: op rows whose tool guid is source_guid. skipped: [{'op', 'reason'}] for an operation
    in scope with no tool ('no tool') or a different tool ('uses a different tool') - it is
    reported, never silently swapped onto the wrong tool."""
    targets, skipped = [], []
    for row in op_rows:
        tool_json = row.get('tool')
        if tool_json and tool_json.get('guid') == source_guid:
            targets.append(row)
        else:
            skipped.append({'op': row, 'reason': 'no tool' if not tool_json
                            else 'uses a different tool'})
    return targets, skipped


def _reference_preset(targets, source_json):
    """(name, preset JSON or None): the preset the target operations most use (the common case),
    found on the source tool, so closest_preset has one source preset to rank against."""
    counts = {}
    for row in targets:
        name = _one_space(row.get('preset'))
        if name:
            counts[name] = counts.get(name, 0) + 1
    name = max(counts, key=lambda n: (counts[n], n)) if counts else ''
    found = next((p for p in toolrecord.presets(source_json)
                  if sync.preset_key(p.get('name')) == sync.preset_key(name)), None)
    return name, found


def _closeness_lines(detail, inch):
    """Short ASCII lines saying why a preset ranks where it does, from closest_preset detail."""
    lines = []
    for row in detail or ():
        label = preset_field(row['key'], inch)[0] if labelled(row['key']) else row['key']
        if row['near'] >= 0.999:
            lines.append(f'{label} matches')
        elif isinstance(row.get('a'), (int, float)) and isinstance(row.get('b'), (int, float)) \
                and not isinstance(row.get('a'), bool):
            lines.append(f"{label} {fmt(row['a'])} vs {fmt(row['b'])}")
        else:
            lines.append(f'{label} differs')
    return lines


def _preset_options(source_preset, candidate_presets, inch):
    """(options, best index): one option per candidate preset, best first by closest_preset, each
    {'index', 'name', 'score', 'why': [line]}. index is the preset's position on the tool."""
    ranked = matching.closest_preset(source_preset, candidate_presets)
    options = [{'index': r['index'], 'name': r['name'] or '(unnamed preset)',
                'score': r['score'], 'why': _closeness_lines(r['detail'], inch)}
               for r in ranked['ranking']]
    return options, ranked['best']


def _replace_candidate(ref, tool_json, ranked, source_preset, library_text, thumbs):
    """One replacement tool as a Replace Tool candidate card."""
    summary = toolrecord.summarize(tool_json)
    inch = _inch(summary)
    card = _card(tool_json, summary, thumbs)
    options, best = _preset_options(source_preset, toolrecord.presets(tool_json), inch)
    card.update({'ref': ref, 'cols': columns(summary, library_text),
                 'rank': rank_view(ranked, inch) if ranked else None,
                 'presets': options, 'preset_best': best})
    return card


def replace_plan(source_json, targets, skipped, library_tools, other_tools, method,
                 svg_fn=None, options=None):
    """(page view, state) for replacing one source document tool across the target operations.

    source_json:   the document tool the target operations use (the tool being replaced)
    targets:       op rows in scope that use the source tool (replace_scope)
    skipped:       [{'op', 'reason'}] op rows in scope on another tool - reported, not changed
    library_tools: [(ref, tool_json)] of the chosen library, ranked as replacement candidates
    other_tools:   [(ref, tool_json)] other document tools offered as replacements
    options:       {'prefs', 'ctx', 'library_url'} as pull_plan
    The replacement's closest preset to the reference preset is preselected (candidate 'preset_best');
    library candidates are reffed 'L<ref>', document tools 'D<ref>', so their indices never clash.
    """
    if method not in matching.METHODS:
        raise PageError(f'unknown match method {method!r}; expected one of {matching.METHODS}')
    opts = options or {}
    thumbs = _thumbs(svg_fn)
    library_text = short_path(opts.get('library_url')) if opts.get('library_url') else ''
    ref_name, source_preset = _reference_preset(targets, source_json)
    pools = (('L', library_tools or [], library_text), ('D', other_tools or [], 'Document'))
    cards, state_cands, chosen = [], {}, None
    for prefix, tools, text in pools:
        by_ref = dict(tools)
        # Replace offers every tool ranked by closeness (rank_all), not the same-tool matcher
        # (rank), which excludes a dissimilar tool - the whole point of a replacement. The user
        # chooses; nothing is auto-selected.
        ranked = matching.rank_all(source_json, tools, opts.get('ctx')) if tools else []
        pick = None
        for c in ranked:
            ref = f"{prefix}{c['ref']}"
            tool_json = by_ref[c['ref']]
            cards.append(_replace_candidate(ref, tool_json, c, source_preset, text, thumbs))
            state_cands[ref] = {'json': tool_json, 'presets': toolrecord.presets(tool_json)}
            if pick is not None and c['ref'] == pick:
                chosen = ref
    summary = toolrecord.summarize(source_json)
    view = {'mode': 'replace', 'source': dict(_card(source_json, summary, thumbs),
                                              facts=facts(summary)),
            'reference_preset': ref_name, 'chosen': chosen,
            'targets': [_op_line(op) for op in targets],
            'skipped': [{'name': s['op'].get('name', ''), 'reason': s['reason']} for s in skipped],
            'candidates': cards}
    state = {'mode': 'replace', 'source': {'guid': (source_json or {}).get('guid', ''),
             'json': source_json, 'preset': ref_name},
             'targets': [_op_line(op) for op in targets], 'candidates': state_cands}
    return view, state


def replace_writes(payload, state):
    """(writes, results) from Replace Tool's Apply.

    payload: {'chosen': candidate ref | 'none' | None, 'preset': the preset index on the chosen
              tool, or None to leave the replacement's own values}
    writes:  [{'row', 'ref', 'tool': the replacement tool JSON, 'before': the source tool JSON,
              'preset': the chosen preset JSON or None, 'operations': [op line]}] (one write)
    """
    if state.get('mode') != 'replace':
        raise PageError('The preview is not Replace Tool. Select Preview again.')
    chosen = payload.get('chosen')
    if chosen in (None, '', 'none'):
        return [], [result_line('r0', 'skipped', 'Not changed (no replacement selected).')]
    cand = state['candidates'].get(str(chosen))
    if cand is None:
        return [], [result_line('r0', 'failed', NOT_IN_PLAN, chosen)]
    targets = state['targets']
    if not targets:
        return [], [result_line('r0', 'skipped', 'No operation uses the tool to replace.', chosen)]
    preset_json, idx, presets = None, payload.get('preset'), cand['presets']
    if idx not in (None, ''):
        try:
            i = int(idx)
        except (TypeError, ValueError):
            return [], [result_line('r0', 'failed', f'Unknown preset {idx!r}.', chosen)]
        if not 0 <= i < len(presets):
            return [], [result_line('r0', 'failed', 'The selected preset is not on the '
                                    'replacement tool. Select Preview again.', chosen)]
        preset_json = presets[i]
    write = {'row': 'r0', 'ref': str(chosen), 'tool': cand['json'],
             'before': state['source']['json'], 'preset': preset_json, 'operations': targets}
    return [write], []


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
            src['notes'].append(f"Operation {entry.get('name', '')} uses no preset, so its cutting "
                                'values are not copied to the library.')
            continue
        key = sync.preset_key(preset_name)
        base = next((p for p in toolrecord.presets(tool)
                     if sync.preset_key(p.get('name')) == key), None)
        edited = plan.preset_from_operation(base, entry.get('values') or {},
                                            entry.get('expressions') or {}, tool.get('unit'),
                                            (tool.get('geometry') or {}).get('DC'))
        edited['name'] = preset_name if base is None else base.get('name', preset_name)
        held = src['edited'].get(key)
        if held is None:
            src['edited'][key] = (entry.get('name', ''), edited)
        elif not sync.same_value(_comparable_preset(held[1]), _comparable_preset(edited)):
            src['presets_refused'] = (
                f"Operations {held[0]} and {entry.get('name', '')} have different cutting values "
                f'for preset {preset_name}, so the preset is not copied to the library. Update '
                'the library from one operation, or clear Presets.')
    out = []
    for src in sources.values():
        tool = copy.deepcopy(src['original'])
        src['inch'] = _inch(tool)
        changes = []
        if src['edited']:
            merged, changes = sync.merge_presets(toolrecord.presets(tool),
                                                 [e for _n, e in src['edited'].values()])
            tool.setdefault('start-values', {})['presets'] = merged
        out.append({'guid': src['guid'], 'tool': tool, 'original': src['original'],
                    'operations': src['operations'], 'preset_changes': changes,
                    'inch': src['inch'],
                    'presets_refused': src['presets_refused'], 'notes': src['notes']})
    if notes_without_tool and out:
        n = len(notes_without_tool)
        out[0]['notes'].append(f"{plural(n, 'operation')} without a tool "
                               f"{'was' if n == 1 else 'were'} skipped: "
                               + ', '.join(notes_without_tool) + '.')
    return out


def push_plan(sources, libraries, method, settings, library_labels, svg_fn=None, note_fn=None,
              options=None):
    """(page rows, state) for pushing document tools into the picked libraries.

    libraries:      [{'url', 'tools': [(index, tool_json)]}] freshly loaded
    library_labels: {url: display path}
    note_fn:        url -> the note a write to that library carries (library.write_note: the hub
                    replace warning), shown on the candidate
    options:        {'prefs', 'ctx'} for plan.plan_push (default: match_prefs(settings))
    A library tool two source tools would both update is checked for neither (matching.shared).
    """
    opts = options or {'prefs': match_prefs(settings)}
    if method not in matching.METHODS:
        raise PageError(f'unknown match method {method!r}; expected one of {matching.METHODS}')
    thumbs = _thumbs(svg_fn)
    page, state = [], {'mode': 'push', 'rows': {}, 'labels': dict(library_labels or {})}
    for n, src in enumerate(sources):
        row_id = f's{n}'
        engine = plan.plan_push(src['tool'], libraries, method, settings, src['presets_refused'],
                                opts)
        state['rows'][row_id] = {'source': src, 'candidates': engine}
        summary = toolrecord.summarize(src['tool'])
        left = _card(src['tool'], summary, thumbs)
        notes = list(src['notes'])
        if src['presets_refused']:
            notes.append(src['presets_refused'])
        left.update({'operations': [o['name'] for o in src['operations']],
                     'preset_changes': change_rows(src['preset_changes'],
                                                   src.get('inch', _inch(src['original']))),
                     'notes': notes,
                     'can_update_document': bool(src['preset_changes'])
                     and not src['presets_refused']})
        candidates = []
        for k, cand in enumerate(engine):
            card = _card(cand['before'], cand['summary'], thumbs)
            inch = _inch(cand['before'])
            card.update({
                'ref': str(k), 'library': short_label(library_labels, cand['url']),
                'library_full': library_label(library_labels, cand['url']),
                'machine': cand['machine'], 'cap': cand['rpm_cap'],
                'changes': change_rows([c for g in sync.GROUPS
                                        for c in cand['changes'].get(g, [])], inch),
                'refused': _refused(cand['refused']),
                'clamps': {'with_presets': clamp_rows(cand['rpm_changes']['with_presets'], inch),
                           'without_presets': clamp_rows(cand['rpm_changes']['without_presets'],
                                                         inch)},
                'enabled': cand['enabled'], 'notes': [],
                'replace_note': _replace_note(note_fn, cand['url']),
                'rank': rank_view(cand, inch),
                'cols': columns(cand['summary'], short_path(cand['url']))})
            candidates.append(card)
        # Candidates matched library by library; show them best match first, ties stable. 'ref'
        # still indexes the engine rows in state, so reordering the cards does not move the writes.
        candidates.sort(key=lambda c: (_TIER_ORDER.get(c['rank']['tier'], len(matching.TIERS)),
                                        -c['rank']['score']))
        page.append({'id': row_id, 'status': 'match' if engine else 'none', 'left': left,
                     'candidates': candidates})
    _revoke_shared(page, state)
    return page, state


def _revoke_shared(page, state):
    """Clear the check of every library tool two source rows would both update, with a note."""
    names = {row['id']: row['left']['title'] for row in page}
    picks = [(row['id'], (state['rows'][row['id']]['candidates'][int(c['ref'])]['url'],
                          state['rows'][row['id']]['candidates'][int(c['ref'])]['index']))
             for row in page for c in row['candidates'] if c['enabled']]
    clashes = matching.shared(picks)
    for row in page:
        for card in row['candidates']:
            engine = state['rows'][row['id']]['candidates'][int(card['ref'])]
            owners = clashes.get((engine['url'], engine['index']))
            if card['enabled'] and owners:
                card['enabled'] = engine['enabled'] = False
                others = ', '.join(names[o] for o in owners if o != row['id'])
                card['notes'].append(f'Document tool {others} also matches this library tool. '
                                     'Check it for one of them.')


def _replace_note(note_fn, url):
    """The one-off note a write to this library carries (the hub replace warning), as a sentence
    or ''. The page states it once under the results, not on every card."""
    note = note_fn(url) if note_fn else ''
    return sentence(note) if note else ''


def _library_write(row_id, ref, url, index, before, after, name, target):
    return {'row': row_id, 'ref': ref, 'url': url, 'index': index, 'before': before,
            'after': after, 'name': name, 'target': target}


def _target(name, labels, url):
    """A library write's result-line target: 'tool in <library display path>'."""
    return f'{name} in {library_label(labels, url)}'


def push_writes(payload, state):
    """(library_writes {url: [write]}, document_writes, results) from the page's Apply.

    payload: {'rows': [{'id', 'update_document': bool, 'candidates': [{'ref', 'enabled',
              'groups'}]}]}
    document_writes: [{'row', 'tool', 'before': the document tool JSON the preview showed,
                      'operations'}] - one per source tool (guid), never one per operation.
    A library tool targeted by two rows in one Apply is written once; the second is refused,
    because the two updates would overwrite each other.
    """
    if state.get('mode') != 'push':
        raise PageError('The preview is not Update Library. Select Preview again.')
    labels = state.get('labels') or {}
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
                documents.append({'row': row_id, 'tool': src['tool'], 'before': src['original'],
                                  'operations': src['operations']})
        for pick in decision.get('candidates') or []:
            ref = str(pick.get('ref'))
            k = _as_int(ref)
            if k is None or not 0 <= k < len(held['candidates']):
                results.append(result_line(row_id, 'failed', 'The library tool is not in the '
                                           'preview. Select Preview again.', ref))
                continue
            cand = held['candidates'][k]
            target = _target(cand['summary']['name'], labels, cand['url'])
            if not pick.get('enabled'):
                results.append(result_line(row_id, 'skipped', 'Not checked.', ref, target))
                continue
            groups, unknown = _groups(pick.get('groups'))
            if unknown:
                results.append(result_line(row_id, 'failed', f'Unknown fields {unknown}.', ref,
                                           target))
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
                results.append(result_line(row_id, 'failed', 'Another document tool also updates '
                                           'this library tool. Clear one of them and try again.',
                                           ref, target))
                continue
            targeted[key] = row_id
            by_url.setdefault(cand['url'], []).append(_library_write(
                row_id, ref, cand['url'], cand['index'], cand['before'], after,
                cand['summary']['name'], target))
    return by_url, documents, results


# ---------------------------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------------------------
def audit_plan(libraries, settings, library_labels, svg_fn=None, note_fn=None):
    """(page rows, state): every tool whose presets exceed its machine folder's rpm cap; note_fn
    as in push_plan."""
    thumbs = _thumbs(svg_fn)
    page, state = [], {'mode': 'audit', 'rows': {}, 'labels': dict(library_labels or {})}
    for n, row in enumerate(plan.plan_rpm_audit(libraries, settings)):
        row_id = f'a{n}'
        state['rows'][row_id] = row
        card = _card(row['before'], row['summary'], thumbs)
        card.update({'id': row_id, 'library': library_label(library_labels, row['url']),
                     'machine': row['machine'], 'cap': row['rpm_cap'],
                     'clamps': clamp_rows(row['rpm_changes'], _inch(row['before'])),
                     'enabled': True, 'notes': [],
                     'replace_note': _replace_note(note_fn, row['url'])})
        page.append(card)
    return page, state


def audit_writes(payload, state):
    """(library_writes {url: [write]}, results) for the checked audit rows."""
    if state.get('mode') != 'audit':
        raise PageError('The preview is not Limit Spindle Speed. Select Preview again.')
    by_url, results, labels = {}, [], state.get('labels') or {}
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        row = state['rows'].get(row_id)
        if row is None:
            results.append(result_line(row_id, 'failed', NOT_IN_PLAN))
            continue
        target = _target(row['summary']['name'], labels, row['url'])
        if not decision.get('enabled'):
            results.append(result_line(row_id, 'skipped', 'Not checked.', None, target))
            continue
        by_url.setdefault(row['url'], []).append(_library_write(
            row_id, None, row['url'], row['index'], row['before'], row['after'],
            row['summary']['name'], target))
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
        target = write.get('target') or _target(write['name'], {}, write['url'])
        if not 0 <= index < len(tools) or not sync.same_value(tools[index], write['before']):
            refused.append(result_line(write['row'], 'failed', 'The library tool changed since the '
                                   'preview. Select Preview again.', write['ref'], target))
            continue
        tools[index] = write['after']
        indices.append(index)
    return out, indices, refused


_SUMMARY_WORDS = (('done', 'updated'), ('failed', 'failed'), ('skipped', 'skipped'))


def summary(results):
    """'3 updated, 1 failed, 2 skipped' for the page's status line."""
    counts = [(word, sum(1 for r in results if r['status'] == s)) for s, word in _SUMMARY_WORDS]
    parts = [f'{n} {word}' for word, n in counts if n]
    return ', '.join(parts) if parts else 'Nothing was applied'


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


#: The reason a tool whose usage could not be read is never removed or merged.
USAGE_UNKNOWN = 'Which operations use this tool could not be read, so it is not removed.'


def clean_view(engine_rows, doc_tools, svg_fn=None):
    """(page rows, state, notes) for Clean Unused Tools.

    engine_rows: document_tools.plan_clean output - {'index', 'guid', 'status': 'unused' |
                 'unknown', 'enabled', 'why'}; a row whose index no longer holds its guid is
                 noted, not listed
    page row:    {'id', 'guid', 'index', 'title', 'number', 'diameter', 'type', 'facts', 'svg',
                  'checked', 'disabled', 'note'}: an unused tool is checked; a tool whose usage
                 could not be read is unchecked and disabled, its note the engine's reason
    """
    thumbs = _thumbs(svg_fn)
    by_index = dict(doc_tools or ())
    page, state, notes = [], {'mode': 'clean', 'rows': {}}, []
    for n, row in enumerate(engine_rows or ()):
        index, guid = row.get('index'), row.get('guid', '')
        tool_json = by_index.get(index)
        if tool_json is None or tool_json.get('guid', '') != guid:
            notes.append('A tool the preview found is no longer in the document tool library and '
                         'is not listed.')
            continue
        row_id = f'c{n}'
        removable = row.get('status') == 'unused' and row.get('enabled') is True
        cols = _tool_columns(index, tool_json, thumbs)
        state['rows'][row_id] = {'index': index, 'guid': guid, 'tool': tool_json,
                                 'name': cols['title'], 'removable': removable}
        note = '' if removable else (sentence(row.get('why')) or USAGE_UNKNOWN)
        page.append(dict(cols, id=row_id, guid=guid, checked=removable, disabled=not removable,
                         note=note))
    return page, state, notes


def clean_writes(payload, state):
    """(targets [{'row', 'index', 'guid', 'tool', 'name'}], results) for the checked rows; a row
    the preview showed disabled is refused, whatever the page sends."""
    if state.get('mode') != 'clean':
        raise PageError('The preview is not Clean Unused Tools. Select Preview again.')
    targets, results = [], []
    for decision in payload.get('rows') or []:
        row_id = str(decision.get('id'))
        held = state['rows'].get(row_id)
        if held is None:
            results.append(result_line(row_id, 'failed', NOT_IN_PLAN))
        elif not decision.get('enabled'):
            results.append(result_line(row_id, 'skipped', 'Not checked.', None, held['name']))
        elif not held['removable']:
            results.append(result_line(row_id, 'failed', USAGE_UNKNOWN, None, held['name']))
        else:
            targets.append({'row': row_id, 'index': held['index'], 'guid': held['guid'],
                            'tool': held['tool'], 'name': held['name']})
    return targets, results


def _by_guid(doc_tools):
    out = {}
    for index, tool_json in doc_tools or ():
        out.setdefault(tool_json.get('guid', ''), []).append((index, tool_json))
    return out


def clean_recheck(targets, doc_tools, usage):
    """(targets still safe to remove, with their current index, and results for the rest), from
    the library re-read just before removing. A tool is found by guid; one that no longer reads
    the same, that an operation now uses, or whose usage cannot be read now is refused."""
    current = _by_guid(doc_tools)
    usage = usage or {}
    keep, results = [], []
    for t in targets:
        hits = current.get(t['guid']) or []
        if len(hits) != 1 or not sync.same_value(hits[0][1], t['tool']):
            results.append(result_line(t['row'], 'failed', 'The document tool changed since the '
                                       'preview. Select Preview again.', None, t['name']))
            continue
        index = hits[0][0]
        if index not in usage:
            results.append(result_line(t['row'], 'failed', USAGE_UNKNOWN, None, t['name']))
        elif usage[index]:
            used = ', '.join(usage[index])
            results.append(result_line(t['row'], 'failed', f'Now used by {used}. Not removed.',
                                       None, t['name']))
        else:
            keep.append(dict(t, index=index))
    return keep, results


def clean_results(targets, removed, failed):
    """One result line per target from library.remove_document_tools' (removed, failed) - both
    lists of dicts keyed by 'guid' - plus a failure for every tool reported lost."""
    done = {r.get('guid') for r in removed or ()}
    why = {f.get('guid'): f.get('why', '') for f in failed or () if not f.get('lost')}
    out = []
    for t in targets:
        if t['guid'] in done:
            out.append(result_line(t['row'], 'done', 'Removed from the document.', None, t['name']))
        elif t['guid'] in why:
            out.append(result_line(t['row'], 'failed', sentence(why[t['guid']])
                                   or 'Not removed.', None, t['name']))
        else:
            out.append(result_line(t['row'], 'failed', 'Fusion reported no result for this '
                                   'tool. Select Preview to read the document tools again.', None,
                                   t['name']))
    for f in failed or ():
        if f.get('lost'):
            out.append(result_line('', 'failed', sentence(f.get('why')), None,
                                   f.get('name') or '(unnamed tool)'))
    return out


def _as_int(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if str(number) == str(value).strip() else None


DEDUPE_ACTIONS = ('merge', 'renumber', 'skip')


def _group_members(row):
    if row.get('kind') == 'identical':
        return [row.get('keep') or {}] + list(row.get('replace') or ())
    return list(row.get('members') or ())


def dedupe_view(engine_rows, doc_tools, svg_fn=None):
    """(page rows, state, notes) for Deduplicate Tools from document_tools.plan_dedupe rows.

    identical row: {'key', 'kind': 'identical', 'enabled', 'keep': member, 'replace': [member],
                    'relink': [{'operation', 'from_guid', 'to_guid', ...}], 'notes'}
    near row:      {'key', 'kind': 'near', 'members': [member + {'reasons'}], 'resolutions':
                    [{'action': 'merge', 'keep_guid'} | {'action': 'renumber', 'guid',
                    'number'}], 'notes'}
    member:        {'index', 'guid', 'number', 'summary', 'operations', 'usage_known', 'clone'}
    page row:      {'id': key, 'status': kind, 'enabled', 'keep': guid or None, 'tools':
                    [{'guid', 'index', 'title', 'number', 'diameter', 'type', 'facts', 'svg',
                    'uses', 'operations', 'differences', 'clone'}], 'relink': [{'op_name', 'from',
                    'to'}], 'renumber_options': [{'guid', 'title', 'number'}], 'notes'}
    Tools are named by guid, as library.apply_dedupe finds them; a row whose members no longer
    match the document tools is noted, not listed.
    """
    thumbs = _thumbs(svg_fn)
    by_index = dict(doc_tools or ())
    page, state, notes = [], {'mode': 'dedupe', 'rows': {}}, []
    for row in engine_rows or ():
        key, kind = str(row.get('key', '')), row.get('kind')
        members = _group_members(row)
        tools, held, titles = [], {}, {}
        for m in members:
            tool_json = by_index.get(m.get('index'))
            if tool_json is None or not m.get('guid') or tool_json.get('guid', '') != m['guid']:
                break
            cols = _tool_columns(m['index'], tool_json, thumbs)
            ops = list(m.get('operations') or ())
            tools.append(dict(cols, guid=m['guid'], uses=len(ops), operations=ops,
                              differences=[sentence(r) for r in m.get('reasons') or ()],
                              clone=bool(m.get('clone'))))
            held[m['guid']] = tool_json
            titles[m['guid']] = f"{cols['number']} {cols['title']}".strip()
        if kind not in ('identical', 'near') or len(held) != len(members) or len(held) < 2:
            notes.append('A group of duplicate tools no longer matches the document tools and is '
                         'not listed. Select Preview again.')
            continue
        if kind == 'identical':
            keep, enabled = row['keep']['guid'], bool(row.get('enabled'))
            relink = [{'op_name': r.get('operation', ''), 'from': titles.get(r.get('from_guid'), ''),
                       'to': titles.get(r.get('to_guid'), '')} for r in row.get('relink') or ()]
            renumber = []
        else:
            keep, enabled, relink = None, True, []
            renumber = [{'guid': r['guid'], 'title': titles[r['guid']], 'number': r.get('number')}
                        for r in row.get('resolutions') or ()
                        if r.get('action') == 'renumber' and r.get('guid') in held]
        state['rows'][key] = {'row': row, 'kind': kind, 'tools': held, 'titles': titles,
                              'keep': keep, 'enabled': enabled}
        page.append({'id': key, 'status': kind, 'enabled': enabled, 'keep': keep, 'tools': tools,
                     'relink': relink, 'renumber_options': renumber,
                     'notes': [sentence(n) for n in row.get('notes') or ()]})
    return page, state, notes


def dedupe_decisions(payload, state, numbers):
    """(decisions {row key: document_tools.resolve_dedupe decision}, results) from the Apply.

    payload rows: [{'id', 'action': 'merge'|'renumber'|'skip'|None, 'keep': guid,
                    'renumber': {guid: number}}]
    identical merge -> {'keep_guid'} (refused when the row is disabled: usage unknown); near
    merge -> {'action': 'merge', 'keep_guid'}; near renumber of ONE tool to a positive number no
    document tool holds and no other row of this Apply takes -> {'action': 'renumber', 'guid',
    'number'}. Anything else is refused here, before the engine runs; a skip is not a decision.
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
            results.append(result_line(row_id, 'skipped', 'Not changed: neither Merge into nor '
                                       'Renumber is selected.'))
            continue
        identical = held['kind'] == 'identical'
        if action == 'merge':
            keep = str(decision.get('keep') or held['keep'] or '')
            if keep not in held['tools']:
                results.append(result_line(row_id, 'failed', 'The tool to keep is not in this '
                                           'group. Select Preview again.'))
            elif identical and not held['enabled']:
                results.append(result_line(row_id, 'failed', 'Which operations use a tool of this '
                                           'group could not be read, so it is not merged.'))
            else:
                decisions[row_id] = ({'keep_guid': keep} if identical else
                                     {'action': 'merge', 'keep_guid': keep})
            continue
        wanted, why, guid, number = decision.get('renumber') or {}, '', None, None
        if identical:
            why = 'Identical tools are merged, not renumbered.'
        elif not wanted:
            why = 'Enter the new tool number.'
        elif len(wanted) > 1:
            why = 'Renumber one tool at a time.'
        else:
            guid, raw = next(iter(wanted.items()))
            number, title = _as_int(raw), held['titles'].get(guid, str(guid))
            if guid not in held['tools']:
                why = 'The tool to renumber is not in this group. Select Preview again.'
            elif number is None or number <= 0:
                why = f'{title}: enter a tool number greater than 0, not {raw}.'
            elif number in numbers or number in taken:
                why = f'{title}: tool number {number} is already in use.'
        if why:
            results.append(result_line(row_id, 'failed', why))
            continue
        taken.add(number)
        decisions[row_id] = {'action': 'renumber', 'guid': guid, 'number': number}
    return decisions, results


def dedupe_recheck(decisions, state, doc_tools):
    """(decisions whose tools still read as previewed - found by guid - and results for the rest)."""
    current = _by_guid(doc_tools)
    keep, results = {}, []
    for row_id, decision in decisions.items():
        held = state['rows'][row_id]
        changed = [held['titles'][g] for g, tool_json in held['tools'].items()
                   if len(current.get(g) or ()) != 1
                   or not sync.same_value(current[g][0][1], tool_json)]
        if changed:
            results.append(result_line(row_id, 'failed', 'Changed since the preview: '
                                       + ', '.join(changed) + '. Select Preview again.'))
        else:
            keep[row_id] = decision
    return keep, results


def dedupe_results(report, state, decided_rows):
    """library.apply_dedupe's report as result lines: one per operation relinked, tool removed or
    kept, renumber and error, plus a failure for each decided row the report says nothing about."""
    if not isinstance(report, dict):
        report = {'errors': [{'row': r, 'why': 'Fusion returned a result Tool Sync cannot read. '
                                               'Select Preview to read the document tools again.'}
                             for r in decided_rows]}

    def title(row_id, guid):
        return ((state['rows'].get(row_id) or {}).get('titles') or {}).get(guid) or str(guid or '')

    def joined(*parts):
        return ' '.join(p for p in parts if p)

    out = []
    for merge in report.get('merges') or ():
        row_id = str(merge.get('row', ''))
        keep = title(row_id, merge.get('keep_guid'))
        for op in merge.get('operations') or ():
            if op.get('ok'):
                out.append(result_line(row_id, 'done', joined(f'Moved to {keep}.',
                                                              sentence(op.get('why'))),
                                       None, op.get('operation', '')))
            else:
                out.append(result_line(row_id, 'failed', sentence(op.get('why'))
                                       or 'The operation could not be moved.', None,
                                       op.get('operation', '')))
        for r in merge.get('removed') or ():
            out.append(result_line(row_id, 'done', 'Removed from the document.', None,
                                   title(row_id, r.get('guid'))))
        for f in merge.get('failed') or ():
            out.append(result_line(row_id, 'failed', sentence(f.get('why')) or 'Not merged.',
                                   None, title(row_id, f.get('guid'))))
    for r in report.get('renumbers') or ():
        row_id = str(r.get('row', ''))
        target = title(row_id, r.get('guid'))
        if r.get('ok'):
            out.append(result_line(row_id, 'done', joined(
                f"Renumbered to T{r.get('number')}.", sentence(r.get('why')),
                *((r.get('detail') or {}).get('notes') or ())), None, target))
        else:
            out.append(result_line(row_id, 'failed', sentence(r.get('why'))
                                   or 'The tool could not be renumbered.', None, target))
    for e in report.get('errors') or ():
        out.append(result_line(str(e.get('row', '')), 'failed', sentence(e.get('why'))
                               or 'The group could not be applied.'))
    for key in report.get('skipped') or ():
        out.append(result_line(str(key), 'skipped', 'Not changed.'))
    reported = {r['row'] for r in out}
    for row_id in decided_rows:
        if row_id not in reported:
            out.append(result_line(row_id, 'failed', 'No result was reported for this group.'))
    return out


def tidy_reply(clean, dedupe):
    """Combine the Clean Unused Tools and Deduplicate Tools previews into one Tidy Tools preview.

    clean, dedupe: each the (reply, state) its planner returns. The merged reply carries one row
    list - the clean rows (each tagged kind 'clean') then the dedupe rows (tagged 'dedupe', ids
    prefixed 'dd-' so the two sections never share an id) - and the merged state keeps each
    engine's own state under 'clean' / 'dedupe' for its applier.
    """
    clean_reply, clean_state = clean
    dedupe_reply, dedupe_state = dedupe
    for row in clean_reply['rows']:
        row['kind'] = 'clean'
    prefixed = {}
    for row in dedupe_reply['rows']:
        old_id = row['id']
        row['id'] = 'dd-' + old_id
        row['kind'] = 'dedupe'
        prefixed[row['id']] = dedupe_state['rows'][old_id]
    reply = {'rows': clean_reply['rows'] + dedupe_reply['rows'],
             'notes': clean_reply['notes'] + dedupe_reply['notes'],
             'tool_count': clean_reply['tool_count'],
             'numbers_in_use': dedupe_reply['numbers_in_use']}
    return reply, {'mode': 'tidy', 'clean': clean_state,
                   'dedupe': dict(dedupe_state, rows=prefixed)}


# ---------------------------------------------------------------------------------------------
# Save Preset (Get Cutting Data): an operation's cutting values into its tool's preset
# ---------------------------------------------------------------------------------------------
#: Preset key -> (Fusion's field label, unit for an inch tool, unit for a mm tool). The one label
#: table: presets.py and document_tools.py read it too. tool_feedRetract has no preset key.
PRESET_FIELDS = {
    'n': ('Spindle speed', 'rpm', 'rpm'), 'n_ramp': ('Ramp spindle speed', 'rpm', 'rpm'),
    'v_c': ('Surface speed', 'ft/min', 'm/min'),
    'v_f': ('Cutting feedrate', 'in/min', 'mm/min'),
    'v_f_plunge': ('Plunge feedrate', 'in/min', 'mm/min'),
    'v_f_ramp': ('Ramp feedrate', 'in/min', 'mm/min'),
    'v_f_leadIn': ('Lead-in feedrate', 'in/min', 'mm/min'),
    'v_f_leadOut': ('Lead-out feedrate', 'in/min', 'mm/min'),
    'v_f_transition': ('Transition feedrate', 'in/min', 'mm/min'),
    'tool_feedRetract': ('Retract feedrate', 'in/min', 'mm/min'),
    'f_z': ('Feed per tooth', 'in', 'mm'), 'f_n': ('Feed per revolution', 'in', 'mm'),
    'stepdown': ('Maximum stepdown', 'in', 'mm'), 'stepover': ('Maximum stepover', 'in', 'mm'),
    'tool-coolant': ('Coolant', '', ''), 'ramp-angle': ('Ramp angle', 'deg', 'deg'),
}
_PARAM_TO_KEY = dict(plan._PRESET_VALUE_KEYS, **plan._PRESET_TEXT_KEYS)


def labelled(field):
    """True when PRESET_FIELDS labels field: a preset key or an operation parameter."""
    return _PARAM_TO_KEY.get(field, field) in PRESET_FIELDS


def preset_field(field, inch):
    """(label, unit) for a diff field: a preset key ('v_f'), an operation parameter
    ('tool_feedCutting'), or either behind a path ('preset Slotting / v_f',
    'expressions.tool_feedPlunge', 'expression tool_feedPlunge'). An expression has no unit; an
    unknown field reads as 'Cutting value' and its raw name is logged (printed, as futil.log)."""
    text = str(field or '')
    leaf = text.split('/')[-1].strip().split('.')[-1]
    expression = 'expression' in text
    if leaf.startswith('expression '):
        leaf = leaf[len('expression '):]
    key = _PARAM_TO_KEY.get(leaf, leaf)
    if key not in PRESET_FIELDS:
        print(f'Tool sync: no label for the field {text!r}; shown as Cutting value')
    label, inch_unit, mm_unit = PRESET_FIELDS.get(key, ('Cutting value', '', ''))
    if expression:
        return f'{label} (expression)', ''
    return label, inch_unit if inch else mm_unit


def blank_preset_plan():
    """A Save Preset plan in presets.plan_preset_save's shape while the new name is still blank."""
    return {'mode': 'new', 'name': '', 'target': None, 'preset': None, 'base': None, 'diff': [],
            'unchanged': False, 'notes': [], 'error': ''}


def _one_space(text):
    return ' '.join(str(text or '').split())


def preset_view(result, op_row, tool_json, svg_fn=None, requested=None):
    """The Save Preset view from presets.plan_preset_save's result.

    requested: the page's choice, 'update' or 'new' (default: the plan's mode). A 'new' request
    whose name the engine resolves to an existing preset is a collision, never an overwrite.
    {'operation': {'id', 'name', 'setup', 'machine', 'preset'}, 'tool': card, 'unit': 'mm'|'in',
     'existing': [preset names], 'mode': requested, 'target': the preset name, 'unchanged',
     'collision', 'error', 'notes', 'diff': [{'key', 'label', 'before', 'after', 'changed'}]
     (every labelled key, formatted by the engine), 'compared': the preset the diff's 'before'
     column is ('' for none), 'can_update', 'can_save', 'note', 'library': None}
    'library' is filled by the caller (preset_library_view) when the preset can be saved, and
    'fields' (preset_fields_view) always.
    """
    result = result or {}
    mode = result.get('mode')
    requested = requested or mode
    if requested not in ('update', 'new'):
        raise PageError(f'The preset plan has an unknown mode {mode!r}.')
    tool_summary = toolrecord.summarize(tool_json)
    inch = str(tool_summary.get('unit', '')).lower().startswith('inch')
    name = _one_space(result.get('name'))
    error = sentence(result.get('error'))
    collision = name if (requested == 'new' and mode == 'update' and name) else None
    unchanged = mode == 'update' and bool(result.get('unchanged'))
    diff = [{'key': str(d.get('key', '')), 'label': str(d.get('label') or d.get('key', '')),
             'before': str(d.get('before_text', fmt(d.get('before')))),
             'after': str(d.get('after_text', fmt(d.get('after')))),
             'changed': bool(d.get('changed'))}
            for d in result.get('diff') or ()]
    compared = result.get('target') if mode == 'update' else result.get('base')
    notes = [sentence(n) for n in result.get('notes') or ()]
    if error:
        can_save, note = False, error
    elif collision:
        can_save, note = False, f'A preset named {collision} already exists on this tool.'
    elif requested == 'new' and not name:
        can_save, note = False, 'Enter a name for the new preset.'
    elif unchanged:
        can_save, note = False, f"The operation's cutting values match preset {name}."
    else:
        can_save, note = mode == requested and bool(name), ' '.join(notes)
    _key, label = machine_key(op_row.get('machine'))
    return {'operation': {'id': str(op_row['ref']), 'name': op_row.get('name', ''),
                          'setup': op_row.get('setup', ''), 'machine': label,
                          'preset': op_row.get('preset', '')},
            'tool': _card(tool_json, tool_summary, _thumbs(svg_fn)),
            'unit': 'in' if inch else 'mm', 'existing': tool_summary['presets'],
            'mode': requested, 'target': name, 'unchanged': unchanged, 'collision': collision,
            'error': error, 'notes': notes, 'diff': diff,
            'compared': _one_space((compared or {}).get('name')),
            'can_update': bool(op_row.get('preset')), 'can_save': can_save, 'note': note,
            'library': None}


#: The groups Save and Update Library copies into a library tool: the presets, nothing else.
PRESET_PUSH_GROUPS = ('presets',)


def preset_library_view(urls, refused, push_rows, push_state, labels, method):
    """(rows, matched) for Save Preset's Library tools group: one row per selected library, in order.

    refused: {url: why} for the libraries not matched (excluded, unreadable, not listed);
    push_rows / push_state: push_plan of the ONE tool as the preset save leaves it.
    row: {'url', 'library', 'title', 'status': 'update'|'skip', 'text', 'notes'}; matched:
    {url: candidate ref} of the library tool each 'update' row writes (PRESET_PUSH_GROUPS only).
    """
    held = ((push_state or {}).get('rows') or {}).get('s0') or {'candidates': []}
    cards = push_rows[0]['candidates'] if push_rows else []
    rows, matched = [], {}
    for url in urls:
        row = {'url': url, 'library': library_label(labels, url), 'title': '', 'status': 'skip',
               'text': refused.get(url, ''), 'notes': []}
        rows.append(row)
        if url in refused:
            continue
        here = [c for c in cards if held['candidates'][int(c['ref'])]['url'] == url]
        picked = [c for c in here if c['enabled']]
        if not picked:
            if len(here) > 1:
                row['text'] = ('Multiple matches, none selected automatically. Select one in '
                               'Update Library.')
            elif here:
                row.update(title=here[0]['title'], text='One match, not selected automatically. '
                                                        'Select it in Update Library.')
            else:
                by = '' if method == 'auto' else f' by {matching.METHOD_LABELS.get(method, method)}'
                row['text'] = f'No tool in this library matches{by}.'
            continue
        card = picked[0]
        row.update(title=card['title'], notes=list(card['notes']))
        if 'presets' in card['refused']:
            row['text'] = card['refused']['presets']
            continue
        count = sum(1 for c in card['changes'] if c['group'] in PRESET_PUSH_GROUPS)
        clamps = card['clamps']['with_presets']
        if not count and not clamps:
            row['text'] = 'No differences in the presets.'
            continue
        text = f"Presets: {plural(count, 'change')}."
        if clamps:
            text += f" Spindle speed limited to {card['cap']:.0f} rpm."
        row.update(status='update', text=text)
        matched[url] = card['ref']
    return rows, matched


def preset_library_writes(payload, held):
    """(push_writes payload for the matched library tools, a skipped line for every other
    library) for Save and Update Library; refuses when the page's libraries are not the ones the
    preview matched. held: the preset plan state, its 'library' {'urls', 'rows', 'matched'}."""
    lib = held.get('library')
    if lib is None:
        raise PageError('The preview has no library tools. Select Preview again.')
    if sorted(str(u) for u in payload.get('libraries') or ()) != sorted(lib['urls']):
        raise PageError('The selected libraries changed since the preview. Select Preview again.')
    if not lib['urls']:
        raise PageError('Select at least one library to update.')
    skipped = [result_line('library', 'skipped', r['text'], None, r['library'])
               for r in lib['rows'] if r['url'] not in lib['matched']]
    picks = [{'ref': ref, 'enabled': True, 'groups': list(PRESET_PUSH_GROUPS)}
             for ref in lib['matched'].values()]
    return {'rows': [{'id': 's0', 'update_document': False, 'candidates': picks}]}, skipped


def preset_request(data, op_row):
    """(op preset name, new_name or None) for a Save Preset plan request: an update needs the
    operation to use a preset; a new preset's name may still be blank (the view says so)."""
    action = data.get('preset_action') or ('update' if op_row.get('preset') else 'new')
    if action not in ('update', 'new'):
        raise PageError(f"Unknown preset action {action!r}; expected 'update' or 'new'.")
    if action == 'update':
        if not op_row.get('preset'):
            raise PageError(f"Operation {op_row.get('name', '')} uses no preset. Select Save as "
                            'new preset.')
        return op_row['preset'], None
    return op_row.get('preset', ''), str(data.get('new_name') or '').strip()


#: Save Preset's check boxes: plan.PRESET_CHOICES field -> label.
PRESET_FIELD_LABELS = {'use_stepdown': 'Use stepdown', 'stepdown': 'Save stepdown',
                       'use_stepover': 'Use stepover', 'stepover': 'Save stepover',
                       'ramp_angle': 'Save ramp angle'}
#: A Use box's tooltip: what the preset means with the box off.
_USE_TITLES = {'use_stepdown': 'Off: the preset is good for any depth up to the flute length.',
               'use_stepover': 'Off: the preset is good for any width up to the tool diameter.'}


def _field_choice(raw):
    """The page's 'fields' dict ({} for none); refuses an unknown field or a value not a bool."""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise PageError(f'Unknown preset fields {raw!r}.')
    unknown = sorted(set(raw) - set(plan.PRESET_CHOICES))
    if unknown or any(not isinstance(v, bool) for v in raw.values()):
        raise PageError(f'Unknown preset fields {raw!r}; expected true or false for '
                        f'{list(plan.PRESET_CHOICES)}.')
    return raw


def preset_fields(data, source=None, new=False):
    """{field: bool} for every plan.PRESET_CHOICES field from the page's 'fields' choice. Left out:
    a Use box as source (the preset saved from or updated) has its use-stepdown / use-stepover,
    off with none; a Save box on. A Save box is on while its Use box is off, and for a new preset
    while it is on: a new preset takes the operation's value."""
    raw = _field_choice(data.get('fields'))
    uses = {use: plan.OPTIONAL_FIELDS[field][2] for field, use in plan.USE_FIELDS.items()}
    out = {f: raw[f] if f in raw else (bool((source or {}).get(uses[f])) if f in uses else True)
           for f in plan.PRESET_CHOICES}
    for field, use in plan.USE_FIELDS.items():
        if new or not out[use]:
            out[field] = True
    return out


def preset_fields_view(choice, values, tool_json):
    """[{'key', 'label', 'value', 'checked', 'under', 'title'}] for the check boxes in
    plan.PRESET_CHOICES order: value is the operation's value in the tool's unit ('2 mm',
    '2 deg'; '' for none or a Use box), under the Use box a Save box shows beneath, or ''."""
    inch = _inch(tool_json)
    converted = plan.preset_from_operation(None, values or {}, {}, (tool_json or {}).get('unit', ''))
    out = []
    for field in plan.PRESET_CHOICES:
        key = plan.OPTIONAL_FIELDS[field][1] if field in plan.OPTIONAL_FIELDS else None
        value = converted.get(key) if key else None
        out.append({'key': field, 'label': PRESET_FIELD_LABELS[field], 'checked': choice[field],
                    'value': '' if value is None else _with_unit(value, preset_field(key, inch)[1]),
                    'under': plan.USE_FIELDS.get(field, ''), 'title': _USE_TITLES.get(field, '')})
    return out


def preset_check(payload, held):
    """The held preset plan when the page's Apply matches the previewed choice and it can be
    saved; else refuses. held: {'mode': 'preset', 'plan': engine result, 'action': requested,
    'fields': the preset_fields choice previewed}; a field the payload leaves out is as held."""
    if held.get('mode') != 'preset':
        raise PageError('The preview is not Save Preset. Select Preview again.')
    result = held['plan']
    requested = held.get('action') or result.get('mode')
    if payload.get('action') != requested:
        raise PageError('The preset choice changed since the preview. Select Preview again.')
    chosen = held.get('fields') or {}
    if dict(chosen, **_field_choice(payload.get('fields'))) != chosen:
        raise PageError('The cutting values to save changed since the preview. Select Preview '
                        'again.')
    if result.get('error'):
        raise PageError(sentence(result['error']))
    name = _one_space(result.get('name'))
    if requested == 'new':
        typed = _one_space(payload.get('name'))
        if not typed:
            raise PageError('Enter a name for the new preset.')
        if result.get('mode') != 'new':
            raise PageError(f'A preset named {name} already exists on this tool.')
        if typed != name:
            raise PageError('The preset name changed since the preview. Select Preview again.')
    elif result.get('mode') != 'update':
        raise PageError('The preset choice changed since the preview. Select Preview again.')
    elif result.get('unchanged'):
        raise PageError(f"Nothing to update: the operation's cutting values match preset {name}.")
    return result
