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

import json

import adsk.cam
import adsk.core

from ...lib import fusion360utils as futil
from . import document_tools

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
                notes.append(f'{scope}: stopped early at {path} (walk budget)')
                return
            budget[0] -= 1
            try:
                assets = list(libs.childAssetURLs(url))
                folders = list(libs.childFolderURLs(url))
            except Exception as e:
                notes.append(f'{scope}: could not read {path} ({e})')
                return
            for asset in assets:
                leaf = asset.leafName
                found.append((asset.toString(), f'{path}/{leaf}' if path else leaf))
            for folder in folders:
                leaf = folder.leafName
                walk(folder, depth + 1, f'{path}/{leaf}' if path else leaf)

        walk(root, 0, scope)
    return found, notes


def load_library(url_text):
    """(ToolLibrary, library_json) for a url, or (None, None) when it does not load."""
    try:
        lib = tool_libraries().toolLibraryAtURL(_url(url_text))
        if lib is None:
            return None, None
        return lib, json.loads(lib.toJson())
    except Exception as e:
        futil.log(f'Tool sync: could not load {url_text} ({e})')
        return None, None


def library_tools(library_json):
    """[(index, tool_json)] for a library's JSON."""
    return list(enumerate(library_json.get('data') or []))


def is_hub_url(url_text):
    return str(url_text or '').lower().startswith('hub://')


def hub_location(url_text):
    """(folder url, library name) of a hub library url: 'hub://H/zDev/FE Test.hub' ->
    ('hub://H/zDev', 'FE Test') - where importToolLibrary re-creates it under the same url."""
    folder, _, leaf = str(url_text).rpartition('/')
    name = leaf[:-4] if leaf.lower().endswith('.hub') else leaf
    return folder, name


HUB_REPLACE_NOTE = ('hub library: saved by replacing it (deleted and re-imported at the same '
                    'address) - its hub version history is likely reset')


def write_note(url_text):
    """The one note a push / audit row shows for its target library ('' unless it is a hub)."""
    return HUB_REPLACE_NOTE if is_hub_url(url_text) else ''


def save_library(url_text, library_json, written_indices):
    """Write a whole library back from JSON and verify the written tools landed. Returns (ok, why).

    Cloud and local libraries: updateToolLibrary. Hub libraries: replaced (_save_hub_library),
    because updateToolLibrary answers True there and changes nothing (measured live).
    """
    if is_hub_url(url_text):
        return _save_hub_library(url_text, library_json, written_indices)
    libs = tool_libraries()
    url = _url(url_text)
    try:
        lib = adsk.cam.ToolLibrary.createFromJson(json.dumps(library_json))
        if not libs.updateToolLibrary(url, lib):
            return False, 'Fusion reported the library update failed'
    except Exception as e:
        return False, f'the library write raised {type(e).__name__}: {e}'
    return _verify_saved(url_text, library_json, written_indices)


def _import_hub(libs, url_text, library_json):
    """Re-create a hub library at url_text from JSON. Returns (ok, why)."""
    folder, name = hub_location(url_text)
    try:
        lib = adsk.cam.ToolLibrary.createFromJson(json.dumps(library_json))
        new_url = libs.importToolLibrary(lib, _url(folder), name)
    except Exception as e:
        return False, f'importToolLibrary raised {type(e).__name__}: {e}'
    if new_url is None:
        return False, 'importToolLibrary returned no url'
    landed = _safe(lambda: new_url.toString(), str(new_url))
    if landed != url_text:
        return False, f'importToolLibrary created {landed!r}, not {url_text!r}'
    return True, ''


def _delete_hub(libs, url_text):
    """(gone, why): deleteAsset, then confirm the library no longer loads."""
    try:
        answered = libs.deleteAsset(_url(url_text))
    except Exception as e:
        answered, error = False, f'deleteAsset raised {type(e).__name__}: {e}'
    else:
        error = '' if answered else 'Fusion refused to delete it (deleteAsset returned False)'
    gone = load_library(url_text)[1] is None
    if gone:
        return True, ''
    return False, error or 'deleteAsset returned True but the library still loads'


def _save_hub_library(url_text, library_json, written_indices):
    """Replace a hub library: snapshot, deleteAsset, importToolLibrary under the same name, verify.

    On a failed import or verification the snapshot is re-imported, and the message says both
    outcomes - including the worst case, a library deleted and not restored.
    """
    libs = tool_libraries()
    _, snapshot = load_library(url_text)
    if snapshot is None:
        return False, 'the hub library could not be read before replacing it - nothing was changed'
    gone, why = _delete_hub(libs, url_text)
    if not gone:
        return False, f'the hub library could not be replaced: {why} - nothing was changed'
    ok, why = _import_hub(libs, url_text, library_json)
    if ok:
        ok, why = _verify_saved(url_text, library_json, written_indices)
    if ok:
        return True, ''
    restored, restore_why = _restore_hub(libs, url_text, snapshot)
    if restored:
        return False, (f'the hub library write failed ({why}); the library was restored from the '
                       'copy read just before the write')
    return False, (f'the hub library write failed ({why}) AND restoring it failed '
                   f'({restore_why}): {url_text} WAS DELETED AND IS NOT RESTORED - its tools '
                   'are not in the hub any more; re-create it from a backup or the document')


def _restore_hub(libs, url_text, snapshot):
    """Put the snapshot back at url_text (removing whatever the failed write left). (ok, why)."""
    if load_library(url_text)[1] is not None:
        gone, why = _delete_hub(libs, url_text)
        if not gone:
            return False, f'the failed write could not be removed: {why}'
    ok, why = _import_hub(libs, url_text, snapshot)
    if not ok:
        return False, why
    snap = snapshot.get('data') or []
    return _verify_saved(url_text, snapshot, range(len(snap)))


def _verify_saved(url_text, library_json, written_indices):
    """Re-read a written library and compare the written tools. Returns (ok, why)."""
    _, stored = load_library(url_text)
    if stored is None:
        return False, 'the library could not be re-read after writing'
    stored_tools = stored.get('data') or []
    wanted = library_json.get('data') or []
    if len(stored_tools) != len(wanted):
        return False, (f'the re-read library holds {len(stored_tools)} tools, expected '
                       f'{len(wanted)} - the write did not land as sent')
    for index in written_indices:
        if not _same_tool(stored_tools[index], wanted[index]):
            return False, (f'tool {index} ({wanted[index].get("description", "")!r}) re-read '
                           'differently from what was written')
    return True, ''


def _same_tool(a, b):
    """Compare the fields a sync can change; Fusion re-derives some values on save."""
    def view(t):
        presets = [{k: v for k, v in p.items() if k in ('name', 'n', 'v_f', 'expressions')}
                   for p in ((t.get('start-values') or {}).get('presets') or [])]
        return (t.get('description'), t.get('vendor'), t.get('product-id'),
                (t.get('holder') or {}).get('description'),
                {k: round(v, 5) if isinstance(v, float) else v
                 for k, v in (t.get('geometry') or {}).items()},
                (t.get('post-process') or {}).get('number'),
                [(p.get('name'), round(p.get('n') or 0, 1), round(p.get('v_f') or 0, 4),
                  p.get('expressions')) for p in presets])
    return view(a) == view(b)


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
    imported into the document tool library and Fusion no longer selects it, so the newest library
    entry is linked. No preset is selected (see relink_preserving)."""
    cam = get_cam()
    doc_lib = cam.documentToolLibrary
    before = doc_lib.count
    op.toolJson = json.dumps(tool_json)
    if doc_lib.count > before:
        op.tool = doc_lib.item(doc_lib.count - 1)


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


def _index_of(lib, guid):
    """(index, '') of the one document tool with this guid, or (None, why)."""
    hits = [i for i, g in enumerate(_guids(lib)) if g == guid]
    if len(hits) == 1:
        return hits[0], ''
    if not hits:
        return None, f'tool {guid!r} is no longer in the document'
    return None, f'{len(hits)} document tools share guid {guid!r} - refusing to guess'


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
            fail(i, '', f'index {i} is not in the document tool library ({len(before)} tools)')
            continue
        guid = guids_before[i]
        if not guid or guids_before.count(guid) != 1:
            fail(i, guid, 'the tool has no unique guid, so its removal could not be verified')
            continue
        try:
            users = _operations_using(lib, lib.item(i))
        except Exception as e:
            fail(i, guid, f'could not read which operations use it ({type(e).__name__}: {e})')
            continue
        if users:
            fail(i, guid, f'used by {len(users)} operation(s): '
                          + ', '.join(_safe(lambda: op.name, '?') for op in users))
            continue
        targets[i] = guid
    for i in sorted(targets, reverse=True):
        guid = targets[i]
        try:
            current = json.loads(lib.item(i).toJson()).get('guid', '')
            if current != guid:
                reported[guid] = f'index {i} now holds {current!r}, not this tool - not removed'
                continue
            if not lib.remove(i):
                reported[guid] = 'Fusion reported the removal failed'
        except Exception as e:
            reported[guid] = f'remove raised {type(e).__name__}: {e}'
    check = document_tools.verify_removal(guids_before, _guids(lib), list(targets.values()),
                                          protected)
    index_of_target = {g: i for i, g in targets.items()}
    for guid in check['removed']:
        removed.append({'index': index_of_target[guid], 'guid': guid, 'name': names.get(guid, '')})
    for guid in check['still_there']:
        fail(index_of_target[guid], guid, reported.get(guid)
             or 'Fusion reported success but the tool is still in the library')
    for guid in check['lost']:
        fail(guids_before.index(guid) if guid in guids_before else None, guid,
             'this tool was not meant to be removed but is gone from the library', lost=True)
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
        text = f"{m['param']} was {m['before']!r}, now {m['after']!r}"
        if m['param'] in errors:
            text += f" (writing {expressions0.get(m['param'])!r} raised {errors[m['param']]})"
        parts.append(text)
    return False, 'cutting parameters could not be restored: ' + '; '.join(parts), restored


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
                return False, f'document tool index {tool_index_or_json} does not exist', []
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
        failures.append(f'setting the tool raised {type(e).__name__}: {e}')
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
            notes.append(f"values preserved; preset shown as {shown or '(none)'!r} instead of "
                         f'{preset_name!r} - selecting it would make Fusion clone the tool')
    if failures:
        return False, '; '.join(failures), restored
    return True, '; '.join(notes), restored


def _preset_key(name):
    return ' '.join(str(name or '').split()).casefold()


def _verify_link(op, lib, target, target_json, count_before):
    """'' when the operation now uses the intended tool, else why not."""
    if target is not None:
        count_after = _safe(lambda: lib.count)
        if count_before is not None and count_after != count_before:
            return ('Fusion added a document tool instead of linking the existing one '
                    f'({count_before} -> {count_after} tools)')
        try:
            users = _operations_using(lib, target)
        except Exception:
            users = None                  # fall back to comparing what the operation reads back
        if users is not None:
            mine = str(_safe(lambda: op.operationId, ''))
            if any(str(_safe(lambda: u.operationId, '')) == mine for u in users):
                return ''
            return "the operation is not among the kept tool's users after the relink"
    count_after = _safe(lambda: lib.count) if lib is not None else None
    if count_before is not None and count_after is not None and count_after > count_before + 1:
        return (f'Fusion filed {count_after - count_before} document tools for one relink '
                '(a clone) - expected at most one')
    tool = _safe(lambda: op.tool)
    back = json.loads(tool.toJson()) if tool else {}
    if not back or not _same_tool(back, target_json):
        return 'the operation reads back a different tool than was set'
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
            entry['failed'].append({'guid': guid, 'why': 'could not read which operations use it '
                                                         f'({type(e).__name__}: {e})'})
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
            entry['failed'].append({'guid': guid, 'why': 'kept: not every operation could be '
                                                         'relinked to the kept tool'})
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


def write_document_tool(cam, index, tool_json):
    """Replace document tool `index` with tool_json, keeping every operation's feeds and speeds.

    Returns (ok, why, detail). Three paths, tried in order, each verified by re-reading the library
    tool and every operation's tool (_same_tool against tool_json):
      1. DocumentToolLibrary.update(Tool.createFromJson(json), False) - applies the change to the
         document tool and every operation using it; False = do not override operations' feeds
         and speeds (live: the method exists beside updateTool).
      2. DocumentToolLibrary.updateTool(Tool.createFromJson(json)).
      3. When operations use the tool: relink the first one to tool_json with relink_preserving
         (the pull path) and the rest to the document tool that relink filed (when it filed
         exactly one), then remove the old copy when it is left unused while a new copy exists.
    Every using operation's cutting values are captured first and restored / verified on every
    path. detail: {'path': 'update'|'updateTool'|'relink'|'', 'attempts': [str], 'operations':
    [{'operation', 'ok', 'why', 'restored'}], 'removed_old': bool}
    """
    lib = cam.documentToolLibrary
    detail = {'path': '', 'attempts': [], 'operations': [], 'removed_old': False}
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < lib.count:
        return False, f'document tool index {index!r} does not exist ({lib.count} tools)', detail
    tool = lib.item(index)
    guid = json.loads(tool.toJson()).get('guid', '')
    try:
        users = _operations_using(lib, tool)
    except Exception as e:
        return False, f'could not read which operations use it ({type(e).__name__}: {e})', detail
    captured = [(op, operation_cutting_values(op)) for op in users]
    count_before = lib.count

    def operation_has_it(op):
        back = _safe(lambda: json.loads(op.tool.toJson()), {})
        return bool(back) and _same_tool(back, tool_json)

    def in_place(label, write):
        """True when `write` landed on the library tool and every operation followed."""
        try:
            write()
        except Exception as e:
            detail['attempts'].append(f'{label} raised {type(e).__name__}: {e}')
            return False
        where, why = _index_of(lib, guid)
        if where is None and lib.count == count_before:
            where = index                      # the tool may carry a new guid after the write
        if where is None:
            detail['attempts'].append(f'{label}: {why}')
            return False
        if not _same_tool(json.loads(lib.item(where).toJson()), tool_json):
            detail['attempts'].append(f'{label}: the library tool re-read differently from what '
                                      'was written')
            return False
        rows, good = [], True
        for op, (values0, expressions0) in captured:
            ok, why, restored = _restore_cutting(op, values0, expressions0)
            if not operation_has_it(op):
                ok, why = False, '; '.join(filter(None, [
                    why, 'the operation reads back a different tool than was written']))
            rows.append({'operation': _safe(lambda: op.name, ''), 'ok': ok, 'why': why,
                         'restored': restored})
            good = good and ok
        detail['operations'] = rows
        if not good:
            detail['attempts'].append(f'{label}: the library tool changed but not every '
                                      'operation followed with its cutting values')
        return good

    if in_place('update', lambda: lib.update(adsk.cam.Tool.createFromJson(json.dumps(tool_json)),
                                             False)):
        detail['path'] = 'update'
        return True, '', detail
    if in_place('updateTool', lambda: lib.updateTool(
            adsk.cam.Tool.createFromJson(json.dumps(tool_json)))):
        detail['path'] = 'updateTool'
        return True, '', detail
    if not users:
        return False, 'the document tool could not be written: ' + '; '.join(
            detail['attempts']), detail

    count_before = lib.count
    rows, good, linked = [], True, None
    for op, (values0, expressions0) in captured:
        preset = _safe(lambda: op.toolPreset.name, '')
        if linked is None:
            ok, why, restored = relink_preserving(op, tool_json, preset, cam=cam)
            if ok and lib.count == count_before + 1 and _same_tool(
                    json.loads(lib.item(lib.count - 1).toJson()), tool_json):
                linked = lib.count - 1
        else:
            ok, why, restored = relink_preserving(op, linked, preset, cam=cam)
        # relink_preserving keeps the values it found; a failed in-place path above may already
        # have moved them, so the values captured BEFORE any path are restored and verified too.
        first_ok, first_why, first_restored = _restore_cutting(op, values0, expressions0)
        restored = restored + first_restored
        if not first_ok:
            ok, why = False, '; '.join(filter(None, [why, first_why]))
        if ok and not operation_has_it(op):
            ok, why = False, 'the operation reads back a different tool than was written'
        rows.append({'operation': _safe(lambda: op.name, ''), 'ok': ok, 'why': why,
                     'restored': restored})
        good = good and ok
    detail['operations'] = rows
    detail['path'] = 'relink'
    if not good:
        return False, 'writing the tool by relink failed: ' + '; '.join(
            f"{r['operation']}: {r['why']}" for r in rows if not r['ok']), detail
    old, _why = _index_of(lib, guid)
    if old is not None and lib.count > count_before:
        try:
            still_used = bool(_operations_using(lib, lib.item(old)))
        except Exception:
            still_used = True
        if not still_used:
            removed, failed = remove_document_tools(cam, [old])
            detail['removed_old'] = bool(removed)
            if failed:
                detail['attempts'].append('the old copy could not be removed: '
                                          + '; '.join(f['why'] for f in failed))
    return True, '', detail


def renumber_document_tool(cam, index, number):
    """Set a document tool's number, length offset and diameter offset (write_document_tool).
    Returns (ok, why, detail)."""
    lib = cam.documentToolLibrary
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < lib.count:
        return False, f'document tool index {index!r} does not exist ({lib.count} tools)', {
            'path': '', 'attempts': [], 'operations': [], 'removed_old': False}
    before = json.loads(lib.item(index).toJson())
    return write_document_tool(cam, index, document_tools.renumbered(before, number))


def operation_tool_index(cam, op):
    """(index, '') of the document tool an operation uses (by guid), or (None, why)."""
    tool = _safe(lambda: op.tool)
    if tool is None:
        return None, f"operation {_safe(lambda: op.name, '')!r} has no tool"
    guid = json.loads(tool.toJson()).get('guid', '')
    return _index_of(cam.documentToolLibrary, guid)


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
        return False, why, {'path': '', 'attempts': [], 'operations': [], 'removed_old': False}
    ok, why, detail = write_document_tool(cam, index, tool_json)
    shown = _safe(lambda: op.toolPreset.name, '') or ''
    if ok and preset_name and _preset_key(shown) != _preset_key(preset_name):
        why = (f"values preserved; the operation shows preset {shown or '(none)'!r}, not the "
               f'saved {preset_name!r} - selecting it would make Fusion clone the tool')
    return ok, why, detail
