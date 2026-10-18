# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Which machine a tool library belongs to, from where it lives. Pure - no adsk.

Libraries are organised by machine folder (seen live):
    hub://<Hub>/<Machine>/[<sub folders>/]<Library>.hub      e.g. hub://P3D Creations/Kern/Fraisa.hub
    cloud://<Machine>/[...]/<Library>
so the MACHINE is the first folder under the hub (or under the cloud root). A library sitting
directly in a root (local libraries, a cloud library at the top level) has no machine and no cap.

Each machine's limits are stored as settings rows keyed RPM_KEY_PREFIX + machine id, so the shared
Settings dialog can show and edit them; the machine id is the folder's url (stable, unique), the
row label is the folder's name. MATCH_KEY_PREFIX rows hold the user's override terms for
suggest_machines, which maps a CAM setup's machine (vendor / model / description) to its folder.
"""

import difflib
import re
from urllib.parse import unquote

RPM_KEY_PREFIX = 'rpm_cap::'
MATCH_KEY_PREFIX = 'machine_match::'


def machine_of(url):
    """(machine_id, display_name) for a library url, or None when it sits in no machine folder."""
    text = str(url or '')
    scheme, sep, rest = text.partition('://')
    if not sep:
        return None
    parts = [p for p in rest.split('/') if p]
    if scheme == 'hub':
        # hub://<Hub>/<Machine>/.../<Library>: needs a machine folder AND a library below it.
        if len(parts) >= 3:
            return f'hub://{parts[0]}/{parts[1]}', parts[1]
        return None
    if scheme == 'cloud':
        if len(parts) >= 2:
            return f'cloud://{parts[0]}', parts[0]
        return None
    return None


def rpm_key(machine_id):
    return RPM_KEY_PREFIX + machine_id


def rpm_cap(settings, machine_id):
    """The machine's rpm cap from a settings dict (0 / missing / bad -> None: no cap)."""
    row = settings.get(rpm_key(machine_id)) if isinstance(settings, dict) else None
    value = row.get('default') if isinstance(row, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def rpm_label(display_name):
    """The tooltip of a machine folder's maximum spindle speed row."""
    return f'Maximum spindle speed for the {display_name} folder, in rpm. 0 = no limit.'


def rpm_row(display_name):
    """A new settings row for a machine (0 = no limit). The label is the dialog's tooltip."""
    return {'type': 'number', 'label': rpm_label(display_name), 'default': 0, 'min': 0,
            'max': 200000}


def folder_name(machine_id):
    """The machine folder's name as the user reads it: the id's last path part, %-decoded."""
    parts = [p for p in str(machine_id or '').partition('://')[2].split('/') if p]
    return unquote(parts[-1]) if parts else str(machine_id or '')


def section_items(settings, prefix):
    """[(key, folder name)] for every stored row under prefix, sorted by name: the Settings
    dialog's short labels. Derived from the key, so a stored label (the tooltip) does not repeat
    what the section heading already says."""
    keys = [k for k, v in (settings or {}).items()
            if isinstance(k, str) and k.startswith(prefix) and isinstance(v, dict)]
    items = [(k, folder_name(k[len(prefix):])) for k in keys]
    return sorted(items, key=lambda item: (item[1].casefold(), item[0]))


# ---------------------------------------------------------------------------------------------
# Which machine folder a CAM setup's machine belongs to
# ---------------------------------------------------------------------------------------------
# Scores (0..1). A folder is confident at CONFIDENT_SCORE or above; from MIN_SCORE up it is listed
# as a guess only. A model match outranks a vendor match, so a shop with one vendor's machines in
# two folders ("Datron M8", "Datron Neo") is told apart by the model.
OVERRIDE_SCORE = 1.0        # one of the user's terms (Settings > Tool Sync) is in the machine
EQUAL_SCORE = 0.95          # folder name == model, vendor + model, or description
MODEL_SCORE = 0.9           # folder name contains the model / vendor + model, or is inside the model
SPAN_SCORE = 0.88           # folder name is inside vendor + model and reaches past the vendor
DESCRIPTION_SCORE = 0.85    # folder name inside the description, or the reverse
VENDOR_SCORE = 0.75         # folder name == / contains / inside the vendor only
FUZZY_WEIGHT = 0.8          # otherwise a SequenceMatcher ratio r scores r * FUZZY_WEIGHT (typos)
CONFIDENT_SCORE = 0.7       # so a vendor-only match is confident, a fuzzy one needs r >= 0.875
MIN_SCORE = 0.5
MIN_CONTAINED = 3           # containment ignores a contained text shorter than this ("5", "X")


def match_key(machine_id):
    return MATCH_KEY_PREFIX + machine_id


def match_label(display_name):
    """The tooltip of a machine folder's match terms row."""
    return (f'Setups whose machine vendor, model or description contains one of these terms use '
            f'the {display_name} folder. Separate terms with commas. Leave blank to match '
            'automatically.')


def match_row(display_name):
    """A new settings row: comma-separated terms that tie setups to this folder ('' = automatic)."""
    return {'type': 'text', 'default': '', 'label': match_label(display_name)}


def relabel(settings):
    """Set every stored machine row's tooltip to the current wording (a stored row keeps the
    label it was created with). Returns True when a label changed."""
    changed = False
    for key, row in (settings or {}).items():
        if not (isinstance(key, str) and isinstance(row, dict)):
            continue
        for prefix, label in ((RPM_KEY_PREFIX, rpm_label), (MATCH_KEY_PREFIX, match_label)):
            if key.startswith(prefix):
                text = label(folder_name(key[len(prefix):]))
                if row.get('label') != text:
                    row['label'] = text
                    changed = True
    return changed


def match_overrides(settings):
    """{machine_id: override text} for every non-blank match row in a settings dict."""
    out = {}
    for key, row in (settings or {}).items():
        if not (isinstance(key, str) and key.startswith(MATCH_KEY_PREFIX) and isinstance(row, dict)):
            continue
        text = row.get('default')
        if isinstance(text, str) and text.strip():
            out[key[len(MATCH_KEY_PREFIX):]] = text
    return out


def _compact(text):
    """Case-, space- and punctuation-free text, so 'Datron M8-Cube' and 'datron m8cube' agree."""
    return re.sub(r'[\W_]+', '', unquote(str(text or '')).casefold())


def override_terms(text):
    """[(term as typed, compacted)] for the comma-separated terms of an override; a term shorter
    than MIN_CONTAINED once compacted ('5', 'X') is left out, as it would be inside any machine."""
    terms = ((part.strip(), _compact(part)) for part in str(text or '').split(','))
    return [(typed, compact) for typed, compact in terms if len(compact) >= MIN_CONTAINED]


def _within(small, big):
    return len(small) >= MIN_CONTAINED and small in big


def _auto_score(folder, fields):
    """(score, why) for one compacted folder name against a machine's compacted fields; the
    first rule that holds wins, so the rules run from the most to the least specific."""
    vendor, model, description = fields['vendor'], fields['model'], fields['description']
    both = vendor + model if vendor and model else ''
    rules = (
        (EQUAL_SCORE, model and folder == model, 'folder name matches the machine model'),
        (EQUAL_SCORE, both and folder == both,
         'folder name matches the machine vendor and model'),
        (EQUAL_SCORE, description and folder == description,
         'folder name matches the machine description'),
        (MODEL_SCORE, both and _within(both, folder),
         'folder name contains the machine vendor and model'),
        (MODEL_SCORE, model and _within(model, folder), 'folder name contains the machine model'),
        (MODEL_SCORE, model and _within(folder, model), 'folder name is part of the machine model'),
        (SPAN_SCORE, both and _within(folder, both) and folder not in vendor,
         'folder name is part of the machine vendor and model'),
        (DESCRIPTION_SCORE, description and _within(folder, description),
         'folder name is part of the machine description'),
        (DESCRIPTION_SCORE, description and _within(description, folder),
         'folder name contains the machine description'),
        (VENDOR_SCORE, vendor and (folder == vendor or _within(vendor, folder)
                                   or _within(folder, vendor)),
         'folder name matches the machine vendor'),
    )
    for score, hit, why in rules:
        if hit:
            return score, why
    texts = [t for t in (model, both, description, vendor) if t]
    ratio = max((difflib.SequenceMatcher(None, folder, t).ratio() for t in texts), default=0.0)
    return round(ratio * FUZZY_WEIGHT, 3), f'folder name is {ratio:.0%} similar to the machine'


def suggest_machines(setup_machine, machine_folders, overrides=None):
    """[(machine_id, score, reason)] of the folders a setup's machine may belong to, best first.

    setup_machine:   {'vendor', 'model', 'description'} (library.machine_facts) or None
    machine_folders: [(machine_id, display_name)]
    overrides:       {machine_id: 'term, term'}: a folder with terms matches (OVERRIDE_SCORE) only
                     when one is inside the vendor, model or description, case and punctuation
                     ignored; its automatic match is off, so a term can also stop a false match.
    Only scores >= MIN_SCORE are returned; confident() picks the confident top. Tied folders are
    all kept, ordered by name, so the caller shows every one rather than picking one. The reason
    reads after the folder's name: 'Datron (folder name matches the machine vendor)'.
    """
    raw = setup_machine or {}
    fields = {k: _compact(raw.get(k, '')) for k in ('vendor', 'model', 'description')}
    if not any(fields.values()):
        return []
    haystack = [v for v in fields.values() if v]
    overrides = overrides or {}
    found, seen = [], set()
    for machine_id, display in machine_folders or ():
        if machine_id in seen:
            continue
        seen.add(machine_id)
        name = unquote(str(display or folder_name(machine_id)))
        terms = override_terms(overrides.get(machine_id))
        if terms:
            hit = next((typed for typed, term in terms if any(term in h for h in haystack)), None)
            if hit is not None:
                found.append((machine_id, OVERRIDE_SCORE,
                              f'the machine contains the match term "{hit}"', name))
            continue
        folder = _compact(name)
        if not folder:
            continue
        score, why = _auto_score(folder, fields)
        if score >= MIN_SCORE:
            found.append((machine_id, score, why, name))
    found.sort(key=lambda f: (-f[1], f[3].casefold(), f[0]))
    return [(machine_id, score, reason) for machine_id, score, reason, _name in found]


def confident(suggestions):
    """The suggestions tied at the top score when that score is confident, else []."""
    if not suggestions or suggestions[0][1] < CONFIDENT_SCORE:
        return []
    top = suggestions[0][1]
    return [s for s in suggestions if abs(s[1] - top) < 1e-9]
