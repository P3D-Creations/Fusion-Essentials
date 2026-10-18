# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The Fusion side of tool sync: read and write tool libraries and the document's tools as JSON.

Everything here touches adsk; everything it decides is delegated to the pure modules (matching,
sync, rpm, plan). Tools travel as JSON because that is the one write path that keeps a preset's
typed expressions (measured 2026-10-18; see toolrecord).

EVERY WRITE IS VERIFIED
    updateToolLibrary returning True is not proof: the library is re-read from its url afterwards
    and the written tools are compared. A write whose re-read disagrees is reported as a failure.

THE LIBRARY TREE IS WALKED WITH A BUDGET
    A hub can be large and the walk is a network read; it stops at MAX_FOLDERS and says so.
"""

import json

import adsk.cam
import adsk.core

from ...lib import fusion360utils as futil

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


def save_library(url_text, library_json, written_indices):
    """Write a whole library back from JSON and verify the written tools landed. Returns (ok, why)."""
    libs = tool_libraries()
    url = _url(url_text)
    try:
        lib = adsk.cam.ToolLibrary.createFromJson(json.dumps(library_json))
        if not libs.updateToolLibrary(url, lib):
            return False, 'Fusion reported the library update failed'
    except Exception as e:
        return False, f'the library write raised {type(e).__name__}: {e}'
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


def operation_cutting_values(op):
    """({param: internal value}, {param: expression}) for the cutting parameters an operation holds."""
    values, expressions = {}, {}
    params = op.parameters
    for i in range(params.count):
        p = params.item(i)
        name = p.name
        if not name.startswith('tool_'):
            continue
        if not any(w in name for w in ('feed', 'Speed', 'stepdown', 'stepover', 'coolant',
                                       'rampAngle')):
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


def _select_preset(op, preset_name):
    if not preset_name:
        return
    matches = op.tool.presets.itemsByName(preset_name)
    if not matches:
        raise ValueError(f"preset '{preset_name}' is not on the new tool")
    op.toolPreset = matches[0]


def _verify_relink(op, tool_json, preset_name):
    """'' when the operation reads back tool_json's synced fields and the preset, else why not.
    The guid is not compared: Fusion may give a tool a new id when an operation takes it."""
    tool = _safe(lambda: op.tool)
    back = json.loads(tool.toJson()) if tool else {}
    if not back or not _same_tool(back, tool_json):
        return 'the operation reads back a different tool than was set'
    current = _safe(lambda: op.toolPreset.name, '')
    if preset_name and current != preset_name:
        return f'the operation reads back preset {current!r}, not {preset_name!r}'
    return ''


def _relink_via_tool_json(op, tool_json, preset_name):
    """The second path (unsupported Operation.toolJson): the tool is imported into the document
    tool library, and Fusion no longer selects it, so the newest library entry is selected."""
    cam = get_cam()
    doc_lib = cam.documentToolLibrary
    before = doc_lib.count
    op.toolJson = json.dumps(tool_json)
    if doc_lib.count > before:
        op.tool = doc_lib.item(doc_lib.count - 1)
    _select_preset(op, preset_name)


def relink_operation(op, tool_json, preset_name):
    """Give an operation a tool built from tool_json and its preset by name. Returns (ok, why).

    Tool.createFromJson + op.tool first; when that raises or does not read back, the
    Operation.toolJson path is tried once. Either way the operation is read back.
    """
    first = ''
    try:
        op.tool = adsk.cam.Tool.createFromJson(json.dumps(tool_json))
        _select_preset(op, preset_name)
        first = _verify_relink(op, tool_json, preset_name)
    except Exception as e:
        first = f'{type(e).__name__}: {e}'
    if not first:
        return True, ''
    try:
        _relink_via_tool_json(op, tool_json, preset_name)
        second = _verify_relink(op, tool_json, preset_name)
    except Exception as e:
        second = f'{type(e).__name__}: {e}'
    if not second:
        futil.log(f'Tool sync: {op.name} relinked through toolJson (Tool.createFromJson: {first})')
        return True, ''
    return False, f'relink failed ({first}); toolJson fallback failed ({second})'


def update_document_tool(op, tool_json):
    """Replace an operation's document tool with tool_json (same guid), keeping its preset."""
    preset = op.toolPreset.name if op.toolPreset else ''
    return relink_operation(op, tool_json, preset)
