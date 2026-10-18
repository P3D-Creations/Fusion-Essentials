# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The Fusion side of tool sync: read and write tool libraries and the document's tools as JSON.

Everything here touches adsk; everything it decides is delegated to the pure modules (matching,
sync, rpm, plan). Tools travel as JSON because that is the one write path that keeps a preset's
typed expressions (measured 2026-10-18; see toolrecord).

EVERY WRITE IS VERIFIED
    updateToolLibrary returning True is not proof: the library is re-read from its url afterwards
    and the written tools are compared. A write whose re-read disagrees is reported as a failure.

HUB LIBRARIES ARE REPLACED, NOT UPDATED
    Measured live: for a hub:// library updateToolLibrary returns True and changes nothing (JSON
    and object paths alike), while cloud:// and local libraries take it normally. What works on a
    hub is deleteAsset(url) then importToolLibrary(json, <parent folder>, <same name>), which
    re-creates the library at the SAME url. save_library therefore REPLACES a hub library: it
    snapshots the content first, and on a failed import or verification re-imports the snapshot
    and reports both outcomes (a library deleted and not restored is said in so many words).
    Replacing a hub library likely resets its hub version history; the page must tell the user
    once, as a note on push / audit rows that target a hub library.

THE LIBRARY TREE IS WALKED WITH A BUDGET
    A hub can be large and the walk is a network read; it stops at MAX_FOLDERS and says so.
"""

import collections
import copy
import json
import time
from urllib.parse import unquote

import adsk.cam
import adsk.core

from ...lib import fusion360utils as futil
from . import app_data, document_tools, sync

LOCATIONS = (
    ('hub', 'HubLibraryLocation'),
    ('cloud', 'CloudLibraryLocation'),
    ('local', 'LocalLibraryLocation'),
)
MAX_DEPTH = 6
MAX_FOLDERS = 400


def tool_libraries():
    return adsk.cam.CAMManager.get().libraryManager.toolLibraries


def _url(text):
    return adsk.core.URL.create(text)


def list_libraries(scopes=('hub', 'cloud', 'local')):
    """[(url_str, display_path)] of every tool library under the chosen locations, plus a note
    when a walk hit its budget."""
    libs = tool_libraries()
    found, notes = [], []
    for scope, attr in LOCATIONS:
        if scope not in scopes:
            continue
        root = libs.urlByLocation(getattr(adsk.cam.LibraryLocations, attr))
        if root is None:
            continue
        budget = [MAX_FOLDERS]

        def walk(url, depth, path):
            if depth > MAX_DEPTH or budget[0] <= 0:
                notes.append(f'Not every library is listed: the search stopped at {path}. Select '
                             'Refresh, or move libraries into fewer folders.')
                return
            budget[0] -= 1
            try:
                assets = list(libs.childAssetURLs(url))
                folders = list(libs.childFolderURLs(url))
            except Exception as e:
                futil.log(f'Tool sync: could not read {path} ({type(e).__name__}: {e})')
                notes.append(f'{path} could not be read.')
                return
            for asset in assets:
                leaf = asset.leafName
                found.append((asset.toString(), f'{path}/{leaf}' if path else leaf))
            for folder in folders:
                leaf = folder.leafName
                walk(folder, depth + 1, f'{path}/{leaf}' if path else leaf)

        walk(root, 0, scope)
    return found, notes


#: read_library's why when no library is at the url (as against one that could not be read).
ABSENT = 'absent'


def read_library(url_text, libs=None):
    """(ToolLibrary, library_json, why): why is '' when it loaded, ABSENT when no library is at
    the url (toolLibraryAtURL answers None, or raises and its folder lists no such library), else
    why not. One ToolLibraries object serves the whole read: libs, or one obtained here."""
    try:
        libs = libs if libs is not None else tool_libraries()
    except Exception as e:
        return None, None, _logged('The tool libraries could not be read.', e)
    try:
        lib = libs.toolLibraryAtURL(_url(url_text))
        if lib is None:
            return None, None, ABSENT
        return lib, json.loads(lib.toJson()), ''
    except Exception as e:
        futil.log(f'Tool sync: could not load {url_text} ({type(e).__name__}: {e})')
        # Fusion keeps the error set after this raise: a new CAMManager.get() raises it again,
        # while a call on the held libs succeeds and clears it, so the listing uses libs.
        if _listed(libs, url_text) is False:
            return None, None, ABSENT
        return None, None, f'The library could not be read ({type(e).__name__}: {e}).'


def _listed(libs, url_text):
    """True / False: the library's folder lists url_text or not; None when the folder could not
    be listed. Read on the held libs (see read_library)."""
    folder = str(url_text).rstrip('/').rpartition('/')[0]
    try:
        listed = [a.toString() for a in libs.childAssetURLs(_url(folder))]
    except Exception as e:
        futil.log(f'Tool sync: could not list {folder} ({type(e).__name__}: {e})')
        return None
    return any(same_url(u, url_text) for u in listed)


def load_library(url_text, libs=None):
    """(ToolLibrary, library_json) for a url, or (None, None) when it does not load."""
    lib, data, _why = read_library(url_text, libs)
    return lib, data


def library_tools(library_json):
    """[(index, tool_json)] for a library's JSON."""
    return list(enumerate(library_json.get('data') or []))


def is_hub_url(url_text):
    return str(url_text or '').lower().startswith('hub://')


def hub_location(url_text):
    """(folder url, library name) of a hub library url: 'hub://H/zDev/FE%20Test.hub' ->
    ('hub://H/zDev', 'FE Test'). The name is %-decoded: importToolLibrary takes a plain name.
    LIVE CHECK (live check 1): does URL.toString() encode spaces, and does importToolLibrary with
    the decoded name re-create the library at the same url?"""
    folder, _, leaf = str(url_text).rstrip('/').rpartition('/')
    name = leaf[:-4] if leaf.lower().endswith('.hub') else leaf
    return folder, unquote(name)


def same_url(a, b):
    """True when two library urls name the same place once %-decoding and a trailing / are set
    aside ('hub://H/FE%20Test.hub' == 'hub://H/FE Test.hub')."""
    return unquote(str(a or '')).rstrip('/') == unquote(str(b or '')).rstrip('/')


HUB_REPLACE_NOTE = ('This hub library is saved by replacing it: it is deleted and imported again '
                    'at the same address. Its hub version history may be reset.')


def write_note(url_text):
    """The one note a push / audit row shows for its target library ('' unless it is a hub)."""
    return HUB_REPLACE_NOTE if is_hub_url(url_text) else ''


def save_library(url_text, library_json, written_indices):
    """Write a whole library back from JSON and verify the written tools landed. Returns (ok, why).

    Cloud and local libraries: updateToolLibrary. Hub libraries: replaced (_save_hub_library),
    because updateToolLibrary answers True there and changes nothing (measured live).
    """
    try:
        libs = tool_libraries()
    except Exception as e:
        return False, _logged('The tool libraries could not be read.', e, 'Nothing was changed.')
    if is_hub_url(url_text):
        return _save_hub_library(libs, url_text, library_json, written_indices)
    url = _url(url_text)
    try:
        lib = adsk.cam.ToolLibrary.createFromJson(json.dumps(library_json))
        if not libs.updateToolLibrary(url, lib):
            return False, 'Fusion did not update the library.'
    except Exception as e:
        return False, _logged('The library could not be written.', e)
    return _verify_saved(libs, url_text, library_json, written_indices)


def _logged(text, error, then=''):
    """'<text> (<Error>: <message>). <then> See the Text Commands window.' - the error is logged
    too. text is one sentence; then, optional, follows it."""
    futil.log(f'Tool sync: {text} {type(error).__name__}: {error}')
    detail = f"{text.rstrip('.')} ({type(error).__name__}: {error})."
    return ' '.join(p for p in (detail, then, 'See the Text Commands window.') if p)


def _shown(url_text):
    """A library url as a result line names it: its path, %-decoded."""
    return app_data.library_label({}, url_text)


def _import_hub(libs, url_text, library_json):
    """Re-create a hub library at url_text from JSON. Returns (ok, why)."""
    folder, name = hub_location(url_text)
    try:
        lib = adsk.cam.ToolLibrary.createFromJson(json.dumps(library_json))
        new_url = libs.importToolLibrary(lib, _url(folder), name)
    except Exception as e:
        return False, _logged('Fusion did not import the library.', e)
    if new_url is None:
        return False, 'Fusion did not import the library.'
    landed = _safe(lambda: new_url.toString(), str(new_url))
    if not same_url(landed, url_text):
        wrong = f'Fusion imported the library as {_shown(landed)}, not {_shown(url_text)}.'
        state, why, _answered = _delete_hub(libs, landed)
        if state == 'gone':
            return False, f'{wrong} {_shown(landed)} was removed.'
        return False, f'{wrong} It could not be removed and is still at {_shown(landed)}. {why}'
    return True, ''


#: How long _delete_hub waits for a deleted hub library to leave its folder's listing, and how
#: often it looks (deleteAsset took 2-14 s on a 4-tool hub library, measured live).
DELETE_WAIT_S = 20.0
POLL_S = 0.5
_sleep, _clock = time.sleep, time.monotonic


def _delete_hub(libs, url_text):
    """(state, why, answered): deleteAsset, then watch the folder's listing on the held libs for
    up to DELETE_WAIT_S. state 'gone' (no longer listed), 'there' (still listed) or 'unknown' (the
    folder could not be listed - never taken as deleted); answered: deleteAsset answered True."""
    try:
        answered = libs.deleteAsset(_url(url_text))
    except Exception as e:
        answered, error = False, _logged('Fusion did not delete the library.', e)
    else:
        error = '' if answered else 'Fusion did not delete the library.'
    deadline = _clock() + DELETE_WAIT_S
    while True:
        listed = _listed(libs, url_text)
        if listed is False:
            return 'gone', '', answered
        if _clock() >= deadline:
            break
        _sleep(POLL_S)
    if listed:
        return 'there', error or (f'The library is still listed {DELETE_WAIT_S:.0f} s after Fusion '
                                  'deleted it.'), answered
    return 'unknown', (f'{error} ' if error else '') + ('Whether the library was deleted could '
                                                        'not be read: its folder could not be '
                                                        'listed.'), answered


def _save_hub_library(libs, url_text, library_json, written_indices):
    """Replace a hub library: snapshot, deleteAsset, importToolLibrary under the same name, verify.

    Every call goes through the one ToolLibraries object libs (see read_library). When the delete
    cannot be confirmed, the new content is not imported; the snapshot is. On a failed import or
    verification - or a raise anywhere after the delete - the snapshot is re-imported (in a
    finally), and the message says both outcomes; not restored means its import failed.
    """
    _, snapshot, why = read_library(url_text, libs)
    if snapshot is None:
        found = 'No library is at this address.' if why == ABSENT else why
        return False, ('The hub library could not be read before it was replaced. '
                       f'{found} Nothing was changed.')
    state, why, answered = _delete_hub(libs, url_text)
    if state == 'there' and not answered:
        return False, f'The hub library could not be replaced. {why} Nothing was changed.'
    if state == 'there':
        return False, (f'The hub library could not be replaced. {why} The write was not applied. '
                       f'Select Refresh and check that {_shown(url_text)} is still listed.')
    ok, restored, restore_why = False, False, 'The restore was not attempted.'
    if state == 'unknown':
        why = f'{why} The new content was not imported.'
    else:
        why = 'The write stopped before it finished.'
    try:
        try:
            if state == 'gone':
                ok, why = _import_hub(libs, url_text, library_json)
                if ok:
                    ok, why = _verify_saved(libs, url_text, library_json, written_indices)
        except Exception as e:
            ok, why = False, _logged('The write stopped.', e)
    finally:
        if not ok:
            try:
                restored, restore_why = _restore_hub(libs, url_text, snapshot)
            except Exception as e:
                restored, restore_why = False, _logged('The restore failed.', e)
    if ok:
        return True, ''
    if restored:
        return False, (f'The hub library could not be written. {why} It was restored from the '
                       'copy read before the write.')
    where = (f'{_shown(url_text)} was deleted and is not in the hub.' if state == 'gone' else
             f'{_shown(url_text)} may be missing from the hub.')
    return False, (f'The hub library could not be written. {why} It could not be restored. '
                   f'{restore_why} {where} Import it again from a backup, or update it again '
                   'from the document.')


def _restore_hub(libs, url_text, snapshot):
    """Put the snapshot back at url_text (removing whatever the failed write left). (ok, why).
    A folder that cannot be listed does not stop the import: a library still at url_text makes
    Fusion import under another name, which _import_hub removes and reports."""
    if _listed(libs, url_text):
        state, why, _answered = _delete_hub(libs, url_text)
        if state == 'there':
            return False, f'The failed write could not be removed. {why}'
    ok, why = _import_hub(libs, url_text, snapshot)
    if not ok:
        return False, why
    snap = snapshot.get('data') or []
    return _verify_saved(libs, url_text, snapshot, range(len(snap)))


def _verify_saved(libs, url_text, library_json, written_indices):
    """Re-read a written library (on libs) and compare the written tools. Returns (ok, why)."""
    _, stored = load_library(url_text, libs)
    if stored is None:
        return False, 'The library could not be read again after the write.'
    stored_tools = stored.get('data') or []
    wanted = library_json.get('data') or []
    if len(stored_tools) != len(wanted):
        return False, (f'The library holds {len(stored_tools)} tools after the write; '
                       f'{len(wanted)} were expected.')
    for index in written_indices:
        if not same_tool(stored_tools[index], wanted[index]):
            name = wanted[index].get('description', '') or 'A tool'
            return False, f'{name} reads back differently from what was written.'
    return True, ''


#: Left out when a write is verified ('*': every list item): what Fusion fills in or re-derives on
#: filing a tool (each preset's sync.REDERIVED_PRESET_KEYS), save timestamps, and the
#: expressions.tool_description op.tool's transient copy lacks. n, v_f and other feeds are compared.
REDERIVED_FIELDS = ((('geometry', 'tip-diameter'), ('geometry', 'shoulder-diameter'),
                     ('geometry', 'assemblyGaugeLength'), ('last_modified',),
                     ('holder', 'last_modified'), ('expressions', 'tool_description'))
                    + tuple(('start-values', 'presets', '*', key)
                            for key in sync.REDERIVED_PRESET_KEYS))


def _drop(node, path):
    """Remove path from node in place; a '*' step covers every item of a list."""
    if not path:
        return
    key, rest = path[0], path[1:]
    if key == '*':
        children = node if isinstance(node, list) else []
    elif isinstance(node, dict) and not rest:
        node.pop(key, None)
        return
    else:
        children = [node.get(key)] if isinstance(node, dict) else []
    for child in children:
        _drop(child, rest)


def _without(tool_json, paths):
    out = copy.deepcopy(tool_json if isinstance(tool_json, dict) else {})
    for path in paths:
        _drop(out, path)
    expressions = out.get('expressions')
    if isinstance(expressions, dict):
        # op.tool's transient copy carries the active preset's expressions at the top (measured)
        for key in [k for k in expressions if is_cutting_parameter(str(k))]:
            expressions.pop(key)
    if expressions == {}:
        out.pop('expressions')             # Fusion files no key for an empty dict (measured)
    return out


def same_tool(a, b, ignore_guid=False):
    """True when two tool JSONs agree in EVERY field (sync.same_value: float noise aside), the
    REDERIVED_FIELDS set aside - and the guid too with ignore_guid (a tool filed under a new id)."""
    paths = REDERIVED_FIELDS + ((('guid',),) if ignore_guid else ())
    return sync.same_value(_without(a, paths), _without(b, paths))


# ---------------------------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------------------------
def get_cam():
    app = adsk.core.Application.get()
    doc = app.activeDocument
    if doc is None:
        return None
    try:
        return adsk.cam.CAM.cast(doc.products.itemByProductType('CAMProductType'))
    except Exception:
        return None


def operations_in(entities):
    """Every operation under the selected setups / folders / operations, de-duplicated, in order."""
    seen, out = set(), []

    def add(op):
        key = op.operationId
        if key not in seen:
            seen.add(key)
            out.append(op)

    for entity in entities:
        kind = entity.classType()
        if kind == 'adsk::cam::Operation':
            add(entity)
        elif kind in ('adsk::cam::Setup', 'adsk::cam::CAMFolder'):
            for op in entity.allOperations:
                add(op)
    return out


def _safe(getter, default=None):
    try:
        value = getter()
        return default if value is None else value
    except Exception:
        return default


def machine_facts(setup):
    """{'vendor', 'model', 'description'} of a setup's machine, or None when it has none."""
    machine = _safe(lambda: setup.machine)
    if not machine:
        return None
    return {'vendor': str(_safe(lambda: machine.vendor, '')).strip(),
            'model': str(_safe(lambda: machine.model, '')).strip(),
            'description': str(_safe(lambda: machine.description, '')).strip()}


def operation_rows(operations):
    """[{'ref': str(operationId), 'op': op, 'name', 'tool': tool_json or None, 'preset': name,
    'setup': name, 'setup_id': str, 'machine': machine_facts or None}]. 'ref' is the id as text
    (an Operation is not hashable, and the page sends ids back as strings)."""
    rows = []
    for op in operations:
        tool = _safe(lambda: op.tool)
        tool_json = json.loads(tool.toJson()) if tool else None
        preset = _safe(lambda: op.toolPreset.name, '')
        parent = _safe(lambda: op.parentSetup)
        rows.append({'ref': str(op.operationId), 'op': op, 'name': op.name, 'tool': tool_json,
                     'preset': preset,
                     'setup': _safe(lambda: parent.name, '') if parent else '',
                     'setup_id': str(_safe(lambda: parent.operationId, '')) if parent else '',
                     'machine': machine_facts(parent) if parent else None})
    return rows


def document_operations():
    """Every operation in the active document's CAM, in browser order ([] without CAM)."""
    cam = get_cam()
    if cam is None:
        return []
    ops = cam.allOperations
    return [ops.item(i) for i in range(ops.count)]


def selected_operations():
    """The operations under whatever is selected in Fusion's browser right now (setups and folders
    expand to their operations)."""
    entities = []
    try:
        sels = adsk.core.Application.get().userInterface.activeSelections
        for i in range(sels.count):
            entity = _safe(lambda: sels.item(i).entity)
            if entity is not None:
                entities.append(entity)
    except Exception:
        return []
    try:
        return operations_in(entities)
    except Exception:
        return []


def document_identity():
    """A string naming the active document, to refuse an apply after the user switched documents."""
    doc = adsk.core.Application.get().activeDocument
    if doc is None:
        return ''
    return str(_safe(lambda: doc.creationId, '') or _safe(lambda: doc.name, ''))


def document_name():
    doc = adsk.core.Application.get().activeDocument
    return _safe(lambda: doc.name, '') if doc else ''


#: Words that mark a tool_* operation parameter as a cutting value (feeds, speeds, steps, coolant).
_CUTTING_WORDS = ('feed', 'Speed', 'stepdown', 'stepover', 'coolant', 'rampAngle')


def is_cutting_parameter(name):
    """True for the tool_* operation parameters that carry cutting values."""
    return name.startswith('tool_') and any(w in name for w in _CUTTING_WORDS)


def operation_cutting_values(op):
    """({param: internal value}, {param: expression}) for the cutting parameters an operation holds."""
    values, expressions = {}, {}
    params = op.parameters
    for i in range(params.count):
        p = params.item(i)
        name = p.name
        if not is_cutting_parameter(name):
            continue
        try:
            value = p.value
            values[name] = value.value if hasattr(value, 'value') else None
        except Exception:
            values[name] = None
        try:
            expressions[name] = p.expression
        except Exception:
            pass
    return values, expressions


def _relink_via_tool_json(op, tool_json):
    """The second way to hand an operation a tool (unsupported Operation.toolJson): the tool is
    imported into the document tool library and Fusion no longer selects it, so the entry it filed
    (found by guid diff, _filed_entry) is linked. No preset is selected (see relink_preserving)."""
    cam = get_cam()
    doc_lib = cam.documentToolLibrary
    before = _guids(doc_lib)
    op.toolJson = json.dumps(tool_json)
    index, _why = _filed_entry(doc_lib, before, tool_json)
    if index is not None:
        op.tool = doc_lib.item(index)


def relink_operation(op, tool_json, preset_name):
    """Give an operation a tool built from tool_json, keeping its cutting values. Returns (ok, why).

    Now relink_preserving: measured live, op.toolPreset = <a preset other than the one Fusion
    auto-selected> makes Fusion CLONE the tool into the document library, so no preset is
    selected. The operation keeps its own cutting values (restored and verified); when the preset
    Fusion shows is not preset_name, why says so while ok stays True.
    """
    ok, why, _restored = relink_preserving(op, tool_json, preset_name)
    return ok, why


def update_document_tool(op, tool_json):
    """Write tool_json (same guid) over the operation's document tool, keeping every operation's
    cutting values and never selecting a preset (write_operation_tool). Returns (ok, why)."""
    preset = _safe(lambda: op.toolPreset.name, '')
    ok, why, _detail = write_operation_tool(get_cam(), op, tool_json, preset_name=preset)
    return ok, why


# ---------------------------------------------------------------------------------------------
# The document tool library: usage, removal, relinking that keeps cutting values, renumbering
# ---------------------------------------------------------------------------------------------
def as_list(result):
    """A Fusion result as a list, whichever shape it comes in.

    Measured live: DocumentToolLibrary.operationsByTool answers an OperationVector and
    toolsBySetupOrFolder a ToolVector - SWIG vectors with len() / [i] / iteration and NO .count or
    .item(). Collections (Operations, ToolPresets ...) answer .count / .item(i). A collection is
    read by index; anything else (a vector, a list) is iterated. None is [].
    """
    if result is None:
        return []
    count = getattr(result, 'count', None)
    if isinstance(count, int) and not isinstance(count, bool) and hasattr(result, 'item'):
        return [result.item(i) for i in range(count)]
    return list(result)


def read_document_tools(cam):
    """[(index, tool_json)] for the document tool library, in library order."""
    lib = cam.documentToolLibrary
    return [(i, json.loads(lib.item(i).toJson())) for i in range(lib.count)]


def _operations_using(lib, tool):
    """The operations that use a document tool. Raises when Fusion cannot answer."""
    return as_list(lib.operationsByTool(tool))


def document_tool_usage(cam):
    """{index: [operation name]} for every document tool whose usage could be read.

    A tool whose operationsByTool raises is LEFT OUT (and logged): unknown usage is not "unused",
    so document_tools.plan_clean lists it as 'unknown' and never offers it for removal.
    """
    lib = cam.documentToolLibrary
    usage = {}
    for i in range(lib.count):
        try:
            usage[i] = [_safe(lambda: op.name, '') for op in _operations_using(lib, lib.item(i))]
        except Exception as e:
            futil.log(f'Tool sync: could not read which operations use document tool {i} '
                      f'({type(e).__name__}: {e})')
    return usage


def _guids(lib):
    return [json.loads(lib.item(i).toJson()).get('guid', '') for i in range(lib.count)]


def _index_of(lib, guid, op=None):
    """(index, '') of the document tool with this guid, or (None, why). When several share the
    guid, the one op uses (any operation, without op) is taken; none or more than one refuses."""
    hits = [i for i, g in enumerate(_guids(lib)) if g == guid]
    if len(hits) == 1:
        return hits[0], ''
    if not hits:
        return None, 'The tool is no longer in the document. Select Preview again.'
    mine = str(_safe(lambda: op.operationId, '')) if op is not None else None
    used = []
    for i in hits:
        try:
            users = [str(_safe(lambda: u.operationId, '')) for u in
                     _operations_using(lib, lib.item(i))]
        except Exception:
            return None, _SHARED_ID
        if (mine in users) if mine is not None else users:
            used.append(i)
    if len(used) == 1:
        return used[0], ''
    return None, _SHARED_ID


_SHARED_ID = 'Several document tools have the same ID, so the tool is not changed.'


def _surplus(lib, guids_before):
    """[index] of the document tools filed since guids_before was read: every entry whose guid
    now appears more often than it did then (a re-used guid lists all its entries)."""
    after = _guids(lib)
    extra = collections.Counter(after) - collections.Counter(guids_before)
    return [i for i, g in enumerate(after) if g in extra]


def _filed_entry(lib, guids_before, tool_json, op=None):
    """(index, '') of the one document tool filed since guids_before that reads as tool_json
    (guid aside), or (None, why) - found by guid diff and content, never by position. Several
    such entries resolve to the one op uses, when op is given."""
    hits = [i for i in _surplus(lib, guids_before)
            if same_tool(json.loads(lib.item(i).toJson()), tool_json, ignore_guid=True)]
    if len(hits) > 1 and op is not None:
        mine = str(_safe(lambda: op.operationId, ''))
        hits = [i for i in hits if mine in {str(_safe(lambda: u.operationId, '')) for u in
                                            _safe(lambda: _operations_using(lib, lib.item(i)), [])}]
    if len(hits) == 1:
        return hits[0], ''
    if not hits:
        return None, 'no new document tool reads as the tool that was written'
    return None, f'{len(hits)} new document tools read as the tool that was written'


def _remove_strays(cam, guids_before):
    """Remove every brace-guid document tool filed since guids_before that no operation uses -
    Fusion's leftover of a refused update or a clone. Returns ([removed name], [why not])."""
    lib = cam.documentToolLibrary
    targets = []
    for i in _surplus(lib, guids_before):
        tool = lib.item(i)
        if not document_tools.is_brace_guid(json.loads(tool.toJson()).get('guid', '')):
            continue
        try:
            used = bool(_operations_using(lib, tool))
        except Exception:
            used = True                       # unknown usage is never removed
        if not used:
            targets.append(i)
    if not targets:
        return [], []
    removed, failed = remove_document_tools(cam, targets)
    return ([r['name'] or '(unnamed tool)' for r in removed],
            [f"{f['name'] or '(unnamed tool)'}: {f['why']}" for f in failed])


def remove_document_tools(cam, indices):
    """Remove document tools by index and verify by guid. Returns (removed, failed).

    Removal runs from the highest index down (each remove shifts the later indices). Before each
    remove the tool's guid is checked and its usage re-read: a tool an operation uses, or whose
    usage cannot be read, is refused. Afterwards the library is re-read: every target must be gone
    and every other tool still there.
    removed: [{'index', 'guid', 'name'}]
    failed:  [{'index', 'guid', 'name', 'why'}] - plus any tool that vanished without being asked
             for, marked 'lost': True
    """
    lib = cam.documentToolLibrary
    before = read_document_tools(cam)
    guids_before = [t.get('guid', '') for _, t in before]
    names = {t.get('guid', ''): t.get('description', '') for _, t in before}
    wanted = {int(i) for i in indices}
    removed, failed, targets, protected, reported = [], [], {}, [], {}

    def fail(index, guid, why, **extra):
        failed.append(dict({'index': index, 'guid': guid, 'name': names.get(guid, ''),
                            'why': why}, **extra))

    for i, tool_json in before:
        if i in wanted:
            continue
        try:
            if _operations_using(lib, lib.item(i)):
                protected.append(tool_json.get('guid', ''))
        except Exception:
            protected.append(tool_json.get('guid', ''))   # unknown usage: it must survive too
    for i in document_tools.removal_order(wanted):
        if not 0 <= i < len(before):
            fail(i, '', 'The tool is no longer in the document tool library. Select Preview '
                        'again.')
            continue
        guid = guids_before[i]
        if not guid or guids_before.count(guid) != 1:
            fail(i, guid, 'The tool has no unique ID, so its removal cannot be verified. Not '
                          'removed.')
            continue
        try:
            users = _operations_using(lib, lib.item(i))
        except Exception as e:
            fail(i, guid, _logged('Which operations use the tool could not be read.', e,
                                  'Not removed.'))
            continue
        if users:
            n = len(users)
            fail(i, guid, f"Used by {n} {'operation' if n == 1 else 'operations'}: "
                          + ', '.join(_safe(lambda: op.name, '?') for op in users)
                          + '. Not removed.')
            continue
        targets[i] = guid
    for i in sorted(targets, reverse=True):
        guid = targets[i]
        try:
            current = json.loads(lib.item(i).toJson()).get('guid', '')
            if current != guid:
                reported[guid] = ('The document tool library changed during the removal. Not '
                                  'removed. Select Preview again.')
                continue
            if not lib.remove(i):
                reported[guid] = 'Fusion did not remove the tool.'
        except Exception as e:
            reported[guid] = _logged('The tool could not be removed.', e)
    check = document_tools.verify_removal(guids_before, _guids(lib), list(targets.values()),
                                          protected)
    index_of_target = {g: i for i, g in targets.items()}
    for guid in check['removed']:
        removed.append({'index': index_of_target[guid], 'guid': guid, 'name': names.get(guid, '')})
    for guid in check['still_there']:
        fail(index_of_target[guid], guid, reported.get(guid)
             or 'The tool is still in the document after the removal.')
    for guid in check['lost']:
        fail(guids_before.index(guid) if guid in guids_before else None, guid,
             'This tool was not checked for removal but is no longer in the document.', lost=True)
    return removed, failed


def capture_cutting(op):
    """{param: expression} for every cutting parameter of an operation (is_cutting_parameter)."""
    return operation_cutting_values(op)[1]


def _restore_cutting(op, values0, expressions0):
    """Re-apply every captured expression that now reads differently, then verify by value.

    Returns (ok, why, restored); restored = [{'param', 'expression', 'before', 'reset_to',
    'after'}]. A parameter that does not read back its captured value is a failure, named with
    its before / after values.
    """
    values1, expressions1 = operation_cutting_values(op)
    pending = document_tools.to_restore(values0, expressions0, values1, expressions1)
    touched, errors, values2 = list(pending), {}, values1
    for _ in range(2):                    # a second pass settles expressions that refer to others
        if not pending:
            break
        for param in pending:
            try:
                op.parameters.itemByName(param).expression = expressions0[param]
            except Exception as e:
                errors[param] = f'{type(e).__name__}: {e}'
        values2, expressions2 = operation_cutting_values(op)
        pending = document_tools.to_restore(values0, expressions0, values2, expressions2)
    restored = [{'param': p, 'expression': expressions0[p], 'before': values0.get(p),
                 'reset_to': values1.get(p), 'after': values2.get(p)} for p in touched]
    mismatches = document_tools.cutting_mismatches(values0, values2)
    if not mismatches:
        return True, '', restored
    parts = []
    for m in mismatches:
        label = app_data.preset_field(m['param'], False)[0]
        text = f"{label} was {app_data.fmt(m['before'])}, now {app_data.fmt(m['after'])}"
        if m['param'] in errors:
            futil.log(f"Tool sync: writing {expressions0.get(m['param'])!r} to {m['param']} "
                      f"raised {errors[m['param']]}")
            text += f" (setting it to {expressions0.get(m['param'])} failed: {errors[m['param']]})"
        parts.append(text)
    return False, 'The cutting values could not be kept: ' + '; '.join(parts) + '.', restored


def relink_preserving(op, tool_index_or_json, preset_name, cam=None):
    """Give an operation another tool (and its same-named preset) WITHOUT changing its cutting values.

    tool_index_or_json: an index into the document tool library (links that existing tool), or a
    tool JSON dict / string (Tool.createFromJson, as relink_operation does).
    Every cutting parameter's expression is captured first; after the tool is set (Fusion then
    auto-selects a preset of the new tool and writes its literals - measured live), every one that
    reads back differently is written back EXACTLY, and the values are verified within
    document_tools.CUTTING_REL_TOL.
    NO PRESET IS EVER SELECTED: measured live, op.toolPreset = <a preset other than Fusion's
    auto choice> clones the tool into a new document-library entry and moves the operation onto
    the clone, and op.tool (a transient tool) cannot list presets at all. preset_name is only
    compared with the preset Fusion shows; a difference is a note ("values preserved; preset shown
    as X instead of Y"), not a failure.
    Returns (ok, why, restored): on ok=False why names each parameter that could not be restored
    with its before / after value, or the link that failed; on ok=True why is '' or that note.
    The tool is NOT set back on a failure - setting it back could reset the values again.
    """
    values0, expressions0 = operation_cutting_values(op)
    notes, failures = [], []
    cam = cam if cam is not None else get_cam()
    lib = cam.documentToolLibrary if cam is not None else None
    target, target_json = None, None
    count_before = _safe(lambda: lib.count) if lib is not None else None
    try:
        if isinstance(tool_index_or_json, int) and not isinstance(tool_index_or_json, bool):
            if lib is None or not 0 <= tool_index_or_json < lib.count:
                return False, 'The document tool is no longer in the document. Select Preview again.', []
            target = lib.item(tool_index_or_json)
            target_json = json.loads(target.toJson())
            op.tool = target
        else:
            target_json = (json.loads(tool_index_or_json) if isinstance(tool_index_or_json, str)
                           else tool_index_or_json)
            try:
                op.tool = adsk.cam.Tool.createFromJson(json.dumps(target_json))
            except Exception as first:
                try:
                    _relink_via_tool_json(op, target_json)
                except Exception as second:
                    raise RuntimeError(f'Tool.createFromJson: {first}; toolJson fallback: '
                                       f'{second}') from second
                futil.log(f"Tool sync: {_safe(lambda: op.name, '')} relinked through toolJson "
                          f'(Tool.createFromJson: {first})')
    except Exception as e:
        failures.append(_logged('The tool could not be replaced in the operation.', e))
    tool_set = not failures
    ok, why, restored = _restore_cutting(op, values0, expressions0)
    if not ok:
        failures.append(why)
    if tool_set:
        link = _verify_link(op, lib, target, target_json, count_before)
        if link:
            failures.append(link)
        shown = _safe(lambda: op.toolPreset.name, '') or ''
        if preset_name and _preset_key(shown) != _preset_key(preset_name):
            notes.append(_preset_shown_note(shown, preset_name))
    if failures:
        return False, ' '.join(failures), restored
    return True, ' '.join(notes), restored


def _preset_shown_note(shown, wanted):
    """The note when the operation shows another preset than the one its values came from."""
    return (f"Cutting values kept. The operation shows preset {shown or 'None'}, not {wanted}. "
            f'Selecting {wanted} in the operation makes Fusion copy the tool.')


def _preset_key(name):
    return ' '.join(str(name or '').split()).casefold()


def _verify_link(op, lib, target, target_json, count_before):
    """'' when the operation now uses the intended tool, else why not."""
    if target is not None:
        count_after = _safe(lambda: lib.count)
        if count_before is not None and count_after != count_before:
            return 'Fusion added a document tool instead of using the existing one.'
        try:
            users = _operations_using(lib, target)
        except Exception:
            users = None                  # fall back to comparing what the operation reads back
        if users is not None:
            mine = str(_safe(lambda: op.operationId, ''))
            if any(str(_safe(lambda: u.operationId, '')) == mine for u in users):
                return ''
            return 'The operation does not use the kept tool after the change.'
    count_after = _safe(lambda: lib.count) if lib is not None else None
    if count_before is not None and count_after is not None and count_after > count_before + 1:
        return (f'Fusion added {count_after - count_before} document tools for one operation; '
                'at most one was expected.')
    tool = _safe(lambda: op.tool)
    back = json.loads(tool.toJson()) if tool else {}
    if not back or not same_tool(back, target_json, ignore_guid=True):
        return 'The operation reads back a different tool than the one set.'
    return ''


def apply_dedupe(cam, rows, decisions):
    """Merge duplicates and renumber near twins as the user decided; verified, reported per operation.

    rows: document_tools.plan_dedupe(...); decisions: see document_tools.resolve_dedupe.
    For each merge, every operation of every removed copy is relinked to the kept tool with
    relink_preserving; a copy is removed (remove_document_tools) only when ALL its operations
    relinked. Tools are found by guid at apply time, never by a stale index, and a pair that is no
    longer identical (document_tools.check_merge) is refused.
    Returns {'ok', 'merges': [{'row', 'keep_guid', 'ok', 'operations': [{'operation',
    'from_guid', 'ok', 'why', 'restored'}], 'removed': [...], 'failed': [{'guid', 'why'}]}],
    'renumbers': [{'row', 'guid', 'number', 'ok', 'why', 'detail'}], 'skipped', 'errors'}
    """
    resolved = document_tools.resolve_dedupe(rows, decisions)
    report = {'merges': [], 'renumbers': [], 'skipped': resolved['skipped'],
              'errors': list(resolved['errors'])}
    for merge in resolved['merges']:
        report['merges'].append(_apply_merge(cam, merge))
    lib = cam.documentToolLibrary
    for item in resolved['renumbers']:
        index, why = _index_of(lib, item['guid'])
        if index is None:
            report['renumbers'].append(dict(item, ok=False, why=why, detail={}))
            continue
        ok, why, detail = renumber_document_tool(cam, index, item['number'])
        report['renumbers'].append(dict(item, ok=ok, why=why, detail=detail))
    report['ok'] = (not report['errors'] and all(m['ok'] for m in report['merges'])
                    and all(r['ok'] for r in report['renumbers']))
    return report


def _apply_merge(cam, merge):
    lib = cam.documentToolLibrary
    entry = {'row': merge['row'], 'keep_guid': merge['keep_guid'], 'operations': [],
             'removed': [], 'failed': [], 'ok': False}
    keep_index, why = _index_of(lib, merge['keep_guid'])
    if keep_index is None:
        entry['failed'].append({'guid': merge['keep_guid'], 'why': why})
        return entry
    keep_json = json.loads(lib.item(keep_index).toJson())
    for guid in merge['remove_guids']:
        index, why = _index_of(lib, guid)
        if index is None:
            entry['failed'].append({'guid': guid, 'why': why})
            continue
        why = document_tools.check_merge(merge['kind'], keep_json,
                                         json.loads(lib.item(index).toJson()))
        if why:
            entry['failed'].append({'guid': guid, 'why': why})
            continue
        try:
            users = _operations_using(lib, lib.item(index))
        except Exception as e:
            entry['failed'].append({'guid': guid, 'why': _logged(
                'Which operations use the tool could not be read.', e, 'Not merged.')})
            continue
        all_ok = True
        for op in users:
            keep_index, why = _index_of(lib, merge['keep_guid'])
            restored = []
            ok = keep_index is not None
            if ok:
                preset = _safe(lambda: op.toolPreset.name, '')
                ok, why, restored = relink_preserving(op, keep_index, preset, cam=cam)
            entry['operations'].append({'operation': _safe(lambda: op.name, ''), 'from_guid': guid,
                                        'ok': ok, 'why': why, 'restored': restored})
            all_ok = all_ok and ok
        if not all_ok:
            entry['failed'].append({'guid': guid, 'why': 'Kept: not every operation could be '
                                                         'moved to the kept tool.'})
            continue
        index, why = _index_of(lib, guid)
        if index is None:
            entry['failed'].append({'guid': guid, 'why': why})
            continue
        removed, failed = remove_document_tools(cam, [index])
        entry['removed'].extend(removed)
        entry['failed'].extend({'guid': f['guid'], 'why': f['why']} for f in failed)
    entry['ok'] = not entry['failed']
    return entry


#: The refusal a document write gives when an operation's tool no longer reads as it did when the
#: preview was made.
TOOL_CHANGED = 'The tool changed after the preview. Select Preview again.'
_GONE = 'The document tool is no longer in the document. Select Preview again.'


def _write_detail():
    return {'path': '', 'attempts': [], 'operations': [], 'removed_old': False,
            'new_index': None, 'notes': [], 'strays_removed': []}


def write_document_tool(cam, index, tool_json):
    """Replace document tool `index` with tool_json, keeping every operation's feeds and speeds.

    Returns (ok, why, detail). The one write path is relink_group over the operations using the
    tool: measured live, DocumentToolLibrary.update / updateTool refuse a createFromJson Tool
    ("Unknown tool id") and leave a stray brace-guid tool, so neither is called. A tool no
    operation uses is refused. detail: see relink_group.
    """
    lib = cam.documentToolLibrary
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < lib.count:
        return False, _GONE, _write_detail()
    tool = lib.item(index)
    guid = json.loads(tool.toJson()).get('guid', '')
    try:
        users = _operations_using(lib, tool)
    except Exception as e:
        return (False, _logged('Which operations use the tool could not be read.', e),
                _write_detail())
    if not users:
        return (False, 'No operation uses this document tool. Tool Sync updates a document tool '
                       'only through the operations that use it.', _write_detail())
    return relink_group(cam, users, tool_json, guid)


def _reads_as(op, tool_json):
    back = _safe(lambda: json.loads(op.tool.toJson()), {})
    return bool(back) and same_tool(back, tool_json, ignore_guid=True)


def relink_group(cam, ops, tool_json, old_guid):
    """Move ops onto ONE document tool filed from tool_json, each keeping its cutting values.

    The first operation is relinked through createFromJson (relink_preserving); the others are
    linked to the entry that filed (_filed_entry: guid diff and content, never a position), never
    through a second createFromJson. When the first relink fails the others are left unchanged.
    An operation operationsByTool does not list under the new entry fails (_check_attached).
    When every operation moved, the old tool is retired BY INDEX (_retire_old: Fusion may file the
    new entry under the old guid); a retire that cannot be verified fails the group. Every unused
    brace-guid tool filed on the way is removed (_remove_strays). tool_json that already reads as
    the old tool every op uses writes nothing and is ok, with a note.
    Returns (ok, why, detail); detail: {'path': 'relink', 'attempts', 'operations': [{'operation',
    'ok', 'why', 'restored'}], 'removed_old', 'new_index', 'notes': [sentence], 'strays_removed'}
    """
    lib = cam.documentToolLibrary
    detail = dict(_write_detail(), path='relink')
    if not ops:
        return False, 'No operation uses this document tool.', detail
    old_index, why = _index_of(lib, old_guid, ops[0])
    if old_index is None:
        return False, why, detail
    old_json = json.loads(lib.item(old_index).toJson())
    if same_tool(old_json, tool_json, ignore_guid=True) and _all_use(lib, old_index, ops):
        # Fusion files no entry for JSON identical to the tool in use, so there is none to find.
        detail['operations'] = [{'operation': operation_name(op), 'ok': True, 'why': '',
                                 'restored': []} for op in ops]
        detail['new_index'] = old_index
        detail['notes'].append('The document tool already reads as written. Nothing was changed.')
        return True, '', detail
    guids_before = _guids(lib)
    rows, linked, stop = [], None, ''
    for n, op in enumerate(ops):
        name = _safe(lambda: op.name, '')
        if stop:
            rows.append({'operation': name, 'ok': False, 'why': stop, 'restored': []})
            continue
        preset = _safe(lambda: op.toolPreset.name, '')
        target = tool_json if n == 0 else linked
        try:
            ok, why, restored = relink_preserving(op, target, preset, cam=cam)
        except Exception as e:
            ok, why, restored = False, _logged('The tool could not be replaced in the operation.',
                                               e), []
        if ok and not _reads_as(op, tool_json):
            ok, why = False, 'The operation reads back a different tool than the one written.'
        if n == 0:
            linked, find_why = _filed_entry(lib, guids_before, tool_json, op)
            if ok and linked is None:
                futil.log(f'Tool sync: the new document tool was not found ({find_why})')
                ok, why = False, 'The new document tool was not found. See the Text Commands window.'
            if not ok:
                stop = 'Not changed: the first operation of this tool could not be updated.'
        elif ok and not same_tool(json.loads(lib.item(linked).toJson()), tool_json,
                                  ignore_guid=True):
            stop = 'Not changed: the new document tool does not read back as written.'
        rows.append({'operation': name, 'ok': ok, 'why': why, 'restored': restored})
    if linked is not None:
        _check_attached(lib, linked, ops, rows)
    detail['operations'], detail['new_index'] = rows, linked
    bad = [r for r in rows if not r['ok']]
    retire_why = ''
    if linked is not None and not bad:
        retire_why = _retire_old(lib, old_guid, old_json, linked, tool_json, detail)
    elif linked is not None:
        detail['notes'].append('The replaced document tool was kept, as the write did not complete.')
    removed, failed = _remove_strays(cam, guids_before)
    detail['strays_removed'] = removed
    if removed:
        n = len(removed)
        detail['notes'].append(f"Removed {n} unused document {'tool' if n == 1 else 'tools'} "
                               'Fusion added during the update: ' + ', '.join(removed) + '.')
    detail['notes'] += [f'An unused document tool Fusion added could not be removed: {w}'
                        for w in failed]
    if bad:
        return False, ' '.join(f"{r['operation']}: {r['why']}" for r in bad), detail
    if retire_why:
        return False, retire_why, detail
    return True, '', detail


def _all_use(lib, index, ops):
    """True when operationsByTool lists every op under document tool `index` (False unread)."""
    try:
        users = {str(_safe(lambda: u.operationId, ''))
                 for u in _operations_using(lib, lib.item(index))}
    except Exception:
        return False
    return all(str(_safe(lambda: op.operationId, '')) in users for op in ops)


def _check_attached(lib, linked, ops, rows):
    """Fail every ok row whose operation operationsByTool does not list under entry `linked`."""
    try:
        users = {str(_safe(lambda: u.operationId, ''))
                 for u in _operations_using(lib, lib.item(linked))}
    except Exception as e:
        users, unread = None, _logged('Which operations use the new document tool could not be '
                                      'read.', e)
    for op, row in zip(ops, rows):
        if not row['ok']:
            continue
        if users is None:
            row.update(ok=False, why=unread)
        elif str(_safe(lambda: op.operationId, '')) not in users:
            row.update(ok=False, why='The operation does not use the new document tool after '
                                     'the change.')


_KEPT = 'The operations use the new document tool, but the replaced document tool was kept.'


def _retire_old(lib, old_guid, old_json, linked, tool_json, detail):
    """Remove the replaced document tool BY INDEX once no operation uses it. Returns '' (removed,
    or kept because other operations use it - a note says so) or why it could not be verified.

    The entry is the one carrying old_guid that is not `linked` and reads exactly as old_json;
    after lib.remove the guid list must be the old one less that index, and entry `linked` must
    still read as tool_json.
    """
    guids = _guids(lib)
    hits = [i for i, g in enumerate(guids) if g == old_guid and i != linked]
    if not hits:
        return ''
    same = [i for i in hits if sync.same_value(json.loads(lib.item(i).toJson()), old_json)]
    if len(same) != 1:
        return f'{_KEPT} ' + ('It no longer reads as it did before the update.' if not same else
                              'Several document tools read as it, so which one to remove is not '
                              'known.')
    index = same[0]
    try:
        users = _operations_using(lib, lib.item(index))
    except Exception as e:
        return f"{_KEPT} {_logged('Which operations use it could not be read.', e)}"
    if users:
        n = len(users)
        detail['notes'].append(f"The replaced document tool was kept: {n} other "
                               f"{'operation uses' if n == 1 else 'operations use'} it.")
        return ''
    try:
        error = '' if lib.remove(index) else 'Fusion did not remove it.'
    except Exception as e:
        error = _logged('Fusion did not remove it.', e)
    after = _guids(lib)
    if after == guids:
        return f"{_KEPT} {error or 'It is still in the document after the removal.'}"
    new_index = linked - 1 if linked > index else linked
    if after != guids[:index] + guids[index + 1:] or not same_tool(
            json.loads(lib.item(new_index).toJson()), tool_json, ignore_guid=True):
        return ('The document tools do not read as expected after the replaced document tool was '
                'removed. Select Refresh and check the document tools.')
    detail['removed_old'], detail['new_index'] = True, new_index
    detail['notes'].append('The replaced document tool was removed.')
    return ''


def tool_changed(ops, plan_json):
    """[operation name] whose tool no longer reads as plan_json, the JSON the preview showed."""
    out = []
    for op in ops:
        back = _safe(lambda: json.loads(op.tool.toJson()))
        if not back or not sync.same_value(back, plan_json):
            out.append(_safe(lambda: op.name, ''))
    return out


def operation_name(op):
    return _safe(lambda: op.name, '')


def operations_on_tool(cam, ops, tool_json):
    """[bool] per op: operationsByTool lists it under a document tool that reads as tool_json
    (guid aside). None when the document tools or their operations cannot be read."""
    lib = cam.documentToolLibrary
    on = set()
    try:
        for i in range(lib.count):
            tool = lib.item(i)
            if same_tool(json.loads(tool.toJson()), tool_json, ignore_guid=True):
                on |= {str(_safe(lambda: u.operationId, '')) for u in _operations_using(lib, tool)}
    except Exception as e:
        futil.log(f'Tool sync: the operations of the new document tool could not be read '
                  f'({type(e).__name__}: {e})')
        return None
    return [str(_safe(lambda: op.operationId, '')) in on for op in ops]


def replace_tool(cam, ops, tool_json, plan_json):
    """Pull: give ops - which used the document tool plan_json at preview time - ONE document tool
    built from tool_json (relink_group). Refuses, changing nothing, when any operation's tool no
    longer reads as plan_json. Returns (ok, why, detail)."""
    if tool_changed(ops, plan_json):
        return False, TOOL_CHANGED, _write_detail()
    return relink_group(cam, ops, tool_json, (plan_json or {}).get('guid', ''))


def write_planned_tool(cam, ops, tool_json, plan_json):
    """Push 'also save to the document tool': write tool_json ONCE over the document tool ops use
    (write_document_tool). Refuses, changing nothing, when any operation's tool no longer reads as
    plan_json. Returns (ok, why, detail)."""
    if not ops:
        return False, 'No operation of this tool is in the document. Select Preview again.', \
            _write_detail()
    if tool_changed(ops, plan_json):
        return False, TOOL_CHANGED, _write_detail()
    index, why = operation_tool_index(cam, ops[0])
    if index is None:
        return False, why, _write_detail()
    return write_document_tool(cam, index, tool_json)


def renumber_document_tool(cam, index, number):
    """Set a document tool's number, length offset and diameter offset (write_document_tool).
    Returns (ok, why, detail)."""
    lib = cam.documentToolLibrary
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < lib.count:
        return False, _GONE, _write_detail()
    before = json.loads(lib.item(index).toJson())
    return write_document_tool(cam, index, document_tools.renumbered(before, number))


def operation_tool_index(cam, op):
    """(index, '') of the document tool an operation uses (by guid), or (None, why)."""
    tool = _safe(lambda: op.tool)
    if tool is None:
        return None, f"Operation {_safe(lambda: op.name, '')} has no tool."
    guid = json.loads(tool.toJson()).get('guid', '')
    return _index_of(cam.documentToolLibrary, guid, op)


def write_operation_tool(cam, op, tool_json, preset_name=None):
    """Write tool_json over the document tool an operation uses - the save-preset write
    (presets.apply_preset_save's result). Returns write_document_tool's (ok, why, detail).

    The saved preset is NOT selected on the operation: measured live, selecting a preset other
    than the one Fusion shows clones the tool. The operation keeps its cutting values (they are
    the ones just saved). When preset_name is given and the operation shows another preset, why
    carries that note while ok stays True.
    """
    index, why = operation_tool_index(cam, op)
    if index is None:
        return False, why, _write_detail()
    ok, why, detail = write_document_tool(cam, index, tool_json)
    shown = _safe(lambda: op.toolPreset.name, '') or ''
    if ok and preset_name and _preset_key(shown) != _preset_key(preset_name):
        why = _preset_shown_note(shown, preset_name)
    return ok, why, detail
