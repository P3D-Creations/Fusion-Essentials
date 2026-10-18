# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""How a document tool and a library tool are recognised as "the same tool". Pure - no adsk.

EVERY MATCH IS RETURNED - NONE IS GUESSED
    The old Update Tools built {description: tool} dictionaries, so two library tools sharing a
    description silently collapsed to whichever came last and an operation could be relinked to the
    wrong tool. Here a lookup returns EVERY candidate. The caller decides what a count means:
    pulling a tool into a document needs exactly one (more is shown to the user to choose), while
    pushing changes upstream applies to all of them unless the user clears one.

METHODS
    product_id   the vendor's product id (case- and space-insensitive) - the default
    guid         the tool's own id. Fusion gives a tool copied into a document a NEW guid, so a
                 document tool never shares one with its library original; guid only pairs two
                 copies of the same library entry (library -> library)
    description  the tool's name ("Description" in Fusion), case- and space-insensitive
    geometry     tool type plus the cutting geometry within GEOMETRY_TOLERANCE_MM, ignoring length
                 below holder (a length-below-holder change is exactly what a sync carries, not an identity)
                 and tip/shoulder diameter (Fusion fills tip-diameter = DC when a library saves,
                 while the document copy keeps 0, so they would split one tool into two)
    number       the tool number
    An empty key never matches anything: two tools with no product id are not the same tool.
"""

from . import toolrecord

METHODS = ('product_id', 'description', 'geometry', 'number', 'guid')
DEFAULT_METHOD = 'product_id'
METHOD_LABELS = {
    'guid': 'Library ID',
    'product_id': 'Product ID',
    'description': 'Description',
    'geometry': 'Geometry',
    'number': 'Tool number',
}


def method_from_label(label, options=()):
    """The method a Settings dropdown value names: a current label, else the method at the same
    position in the stored options list (a list stored with earlier labels), else DEFAULT_METHOD."""
    by_label = {text: key for key, text in METHOD_LABELS.items()}
    if label in by_label:
        return by_label[label]
    options = list(options or ())
    if label in options and len(options) == len(METHODS):
        return METHODS[options.index(label)]
    return DEFAULT_METHOD

GEOMETRY_TOLERANCE_MM = 0.001
#: The geometry that identifies a cutter. LB (length below holder) is deliberately absent.
_GEOMETRY_IDENTITY = ('DC', 'NOF', 'RE', 'LCF', 'OAL', 'SFDM', 'TA', 'SIG', 'NT', 'TP')


def _text(value):
    return ' '.join(str(value or '').split()).casefold()


def key(tool_json, method):
    """The comparable key for one method, or None when this tool has nothing to match on."""
    if method == 'guid':
        return tool_json.get('guid') or None
    if method == 'product_id':
        return _text(tool_json.get('product-id')) or None
    if method == 'description':
        return _text(tool_json.get('description')) or None
    if method == 'number':
        number = toolrecord.post(tool_json).get('number')
        return number if isinstance(number, int) else None
    if method == 'geometry':
        if not tool_json.get('type'):
            return None
        return (tool_json.get('type'), toolrecord.geometry_mm(tool_json))
    raise ValueError(f'unknown match method {method!r}; expected one of {METHODS}')


def _same_geometry(a, b):
    (type_a, geo_a), (type_b, geo_b) = a, b
    if type_a != type_b:
        return False
    for name in _GEOMETRY_IDENTITY:
        va, vb = geo_a.get(name), geo_b.get(name)
        if va is None and vb is None:
            continue
        if va is None or vb is None:
            return False
        tolerance = GEOMETRY_TOLERANCE_MM if name in toolrecord.LENGTH_KEYS else 1e-6
        if abs(float(va) - float(vb)) > tolerance:
            return False
    return True


def find(source_json, candidates, method):
    """Every candidate that matches source_json by 'method'.

    candidates: iterable of (ref, tool_json). Returns the matching refs in the order given.
    """
    wanted = key(source_json, method)
    if wanted is None:
        return []
    out = []
    for ref, tool_json in candidates:
        other = key(tool_json, method)
        if other is None:
            continue
        if (method == 'geometry' and _same_geometry(wanted, other)) or \
                (method != 'geometry' and other == wanted):
            out.append(ref)
    return out
