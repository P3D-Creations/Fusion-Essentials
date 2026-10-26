# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""How a document tool and a library tool are recognised as "the same tool". Pure - no adsk.

EVERY CANDIDATE IS SCORED, NONE IS GUESSED
    score_pair weighs the evidence two tools share (product id, vendor, cutting geometry within a
    tolerance, description, holder and spindle taper, tool number, preset names, and the guid
    between two library copies) into a score, a tier and the reasons. A blank field is no
    evidence, never a mismatch. rank lists every candidate at tier 'low' or better, best first;
    choose / shared decide what is pre-selected (research/tool-matching-design.md, sections 4-6
    and 11). This module is the only place the ranking lives.

TIERS
    certain   product id and geometry agree (or two library copies share a guid)
    likely    product id, or geometry with a matching description, plus enough support
    possible  one pillar only: geometry alone, or a matching description alone
    low       a pair that would rank higher, but the vendors differ: never selected by default
    no        not listed

METHODS (the "Match tools by" filter)
    auto         every tool is a candidate (the default)
    product_id   the vendor's product id (case- and space-insensitive)
    guid         the tool's own id. Fusion gives a tool copied into a document a NEW guid, so a
                 document tool never shares one with its library original
    description  the tool's name ("Description" in Fusion), case- and space-insensitive
    geometry     tool type plus the cutting geometry, ignoring length below holder
    number       the tool number
    A method other than auto only narrows the candidates; the tiers still apply.
"""

import difflib
import re
from fractions import Fraction

from . import toolrecord

METHODS = ('auto', 'product_id', 'description', 'geometry', 'number', 'guid')
#: The methods as Settings stored them before 'auto' existed, in their dropdown order.
LEGACY_METHODS = ('product_id', 'description', 'geometry', 'number', 'guid')
DEFAULT_METHOD = 'auto'
METHOD_LABELS = {
    'auto': 'Automatic',
    'guid': 'Library ID',
    'product_id': 'Product ID',
    'description': 'Description',
    'geometry': 'Geometry',
    'number': 'Tool number',
}


def method_from_label(label, options=()):
    """The method a Settings dropdown value names: a current label, else the method at the same
    position in the stored options list (a list stored with earlier labels or without
    Automatic), else DEFAULT_METHOD."""
    by_label = {text: key for key, text in METHOD_LABELS.items()}
    if label in by_label:
        return by_label[label]
    options = list(options or ())
    for order in (METHODS, LEGACY_METHODS):
        if label in options and len(options) == len(order):
            return order[options.index(label)]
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
    """Every candidate that matches source_json by 'method' (not 'auto').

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


# ---------------------------------------------------------------------------------------------
# The scored matcher
# ---------------------------------------------------------------------------------------------
#: Every knob of the scorer in one place (design spec section 10).
MATCH_CONFIG = {
    'points': {'product_id': 40, 'product_id_differs': -25, 'vendor': 8, 'vendor_similar': 4,
               'vendor_differs': -10, 'geometry': 30, 'geometry_field_differs': -15,
               'type_and_flutes': 4, 'name': 20, 'name_size_differs': -10,
               'coating_differs': -5, 'holder': 5, 'taper': 3, 'taper_differs': -3,
               'number': 3, 'preset': 2},
    'thresholds': {'certain': 70, 'likely': 55, 'possible': 30},
    'margin': 8,
    'strong_name': 0.9,
    'length_tol_mm': 0.002,          # both tools in one unit
    'dc_tol_mixed_mm': 0.0127,       # an inch tool against a mm tool: 0.0005 in of rounding
    'length_tol_mixed_mm': 0.02,
    'angle_tol': 0.01,
    'vendor_ratio': 0.85,
    'vendor_suffixes': frozenset({'tool', 'tools', 'inc', 'llc', 'co', 'corp', 'corporation',
                                  'company', 'ltd', 'gmbh', 'ag', 'sa', 'srl', 'bv'}),
    'vendor_aliases': {'sgs': 'kyocera', 'mcmastercarr': 'mcmaster'},
    # words a longer vendor name may add and still name the same vendor ('Datron Dynamics')
    'vendor_descriptors': frozenset({'dynamics', 'group', 'usa', 'inc', 'llc', 'gmbh', 'ltd', 'co',
                                     'company', 'tools', 'tool', 'materials', 'solutions',
                                     'cutting', 'carbide'}),
    'junk_ids': frozenset({'na', 'none', 'unknown', 'tbd', 'null', 'nil', 'xxx', 'default'}),
}

#: Tiers from best to worst; a tier's position is its rank.
TIERS = ('certain', 'likely', 'possible', 'low', 'no')
_RANK = {tier: len(TIERS) - n for n, tier in enumerate(TIERS)}
_ANGLE_KEYS = frozenset({'TA', 'SIG'})
_STOP_WORDS = frozenset({'end', 'mill', 'mills', 'endmill', 'carbide', 'flute', 'flutes', 'fl',
                         'for', 'the', 'with', 'and', 'x', 'mm', 'in', 'inch', 'tool', 'cutter',
                         'bit', 'a', 'of'})
_COATINGS = frozenset({'zrn', 'tialn', 'altin', 'ticn', 'tin', 'uncoated', 'dlc', 'alcrn',
                       'diamond', 'crn'})
_FRACTION = re.compile(r'(?<![\d.])(\d+)\s*/\s*(\d+)(?![\d.])')
_MM_SIZE = re.compile(r'(?<![\d.])(\d*\.?\d+)\s*mm\b')
_INCH_SIZE = re.compile(r'(?<![\d.])(\d*\.\d+)\s*(in\b|"|inch\b)?')
_FLUTES = re.compile(r'(?<![\d.])(\d+)\s*(?:fl|flutes?|f)\b')


def tier_at_least(tier, floor):
    """True when 'tier' ranks at or above 'floor'."""
    return _RANK.get(tier, 0) >= _RANK.get(floor, 0)


def _compact(value):
    return re.sub(r'[\W_]+', '', str(value or '').casefold())


def product_id(tool_json):
    """The normalised product id, or None when blank or a placeholder ('n/a', '000', the
    description itself)."""
    raw = _compact(tool_json.get('product-id'))
    if len(raw) < 3 or set(raw) == {'0'} or raw in MATCH_CONFIG['junk_ids']:
        return None
    if raw == _compact(tool_json.get('description')):
        return None
    return raw


def _vendor_variants(value):
    """One token tuple per part of a vendor name ('Kyocera/SGS' -> two), corporate suffixes
    dropped and aliases applied."""
    out = []
    for part in re.split(r'[/,&+]', str(value or '')):
        tokens = re.findall(r'[a-z0-9]+', part.casefold())
        kept = [t for t in tokens if t not in MATCH_CONFIG['vendor_suffixes']] or tokens
        if not kept:
            continue
        joined = ''.join(kept)
        alias = MATCH_CONFIG['vendor_aliases'].get(joined)
        out.append((alias,) if alias else tuple(kept))
    return out


def _typo_distance(a, b):
    """Edit distance counting a swap of two neighbours as one edit (optimal string alignment)."""
    rows = [list(range(len(b) + 1))]
    for i, ca in enumerate(a, 1):
        row = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            row[j] = min(rows[-1][j] + 1, row[j - 1] + 1, rows[-1][j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                row[j] = min(row[j], rows[-2][j - 2] + 1)
        rows.append(row)
    return rows[-1][-1]


def _words_within(short, long):
    """(every word of short is in long, the set of long's other words)."""
    return set(short) <= set(long), set(long) - set(short)


def compare_vendors(a, b):
    """'equal' | 'similar' | 'different' | 'missing' for two vendor names. Equal: the same after
    case, punctuation, corporate suffixes and aliases, or one name's words inside the other's
    with only descriptor words added ('Datron' / 'DATRON Dynamics'); similar: other added words
    ('Union Tool' / 'Union Butterfield') or a typo ('Fraisa' / 'Friasa')."""
    va, vb = _vendor_variants(a), _vendor_variants(b)
    if not va or not vb:
        return 'missing'
    similar = False
    for x in va:
        for y in vb:
            jx, jy = ''.join(x), ''.join(y)
            if jx == jy:
                return 'equal'
            for within, extra in (_words_within(x, y), _words_within(y, x)):
                if within and extra <= MATCH_CONFIG['vendor_descriptors']:
                    return 'equal'
                similar = similar or within
            if difflib.SequenceMatcher(None, jx, jy).ratio() >= MATCH_CONFIG['vendor_ratio'] or \
                    (min(len(jx), len(jy)) >= 5 and _typo_distance(jx, jy) <= 1):
                similar = True
    return 'similar' if similar else 'different'


_TAPERS = (
    (re.compile(r'hsk\W*([a-f])?\W*(\d{2,3})\W*([a-f])?(?![a-z])'), 'hsk'),
    (re.compile(r'\b(?:cat|ct)\W*(\d{2})\b'), 'cat'),
    (re.compile(r'\bbt\W*(\d{2})\b'), 'bt'),
    (re.compile(r'\bsk\W*(\d{2})\b'), 'sk'),
    (re.compile(r'\bvdi\W*(\d{2})\b'), 'vdi'),
    (re.compile(r'\b(?:capto\W*)?c([3-8])\b'), 'capto-c'),
    (re.compile(r'\ber\W*(\d{2})\b'), 'er'),
)


def taper_of(text):
    """The spindle interface a holder name carries, as one token ('hsk-e40', 'cat40', 'bt30',
    'vdi40', 'capto-c4', 'sk40'); an ER collet ('er16') only when no taper is named; else None."""
    lowered = str(text or '').casefold()
    for pattern, family in _TAPERS:
        found = pattern.search(lowered)
        if not found:
            continue
        if family == 'hsk':
            form = found.group(1) or found.group(3) or ''
            return f'hsk-{form}{found.group(2)}' if form else f'hsk{found.group(2)}'
        return f'{family}{found.group(1)}'
    return None


def _name_facts(description):
    """{'text', 'tokens', 'sizes' (mm, rounded), 'coatings'} of a tool description. A decimal
    without a unit is read as inches only below 1 ('.1875'); '6.35' alone is no size."""
    text = str(description or '').casefold()
    sizes = set()
    for num, den in _FRACTION.findall(text):
        if int(den):
            sizes.add(round(float(Fraction(int(num), int(den))) * toolrecord.INCH, 2))
    for value in _MM_SIZE.findall(text):
        sizes.add(round(float(value), 2))
    rest = _MM_SIZE.sub(' ', _FRACTION.sub(' ', text))
    for value, unit in _INCH_SIZE.findall(rest):
        if unit or float(value) < 1:
            sizes.add(round(float(value) * toolrecord.INCH, 2))
    rest = _FLUTES.sub(' ', _INCH_SIZE.sub(' ', rest))
    words = set(re.findall(r'[a-z0-9]+', rest))
    return {'text': ' '.join(re.findall(r'[a-z0-9./]+', text)),
            'tokens': {w for w in words if w not in _STOP_WORDS and w not in _COATINGS},
            'sizes': sizes, 'coatings': words & _COATINGS}


def _name_similarity(a, b):
    """0..1: equal text, one name's words inside the other's (2 words or more), token overlap or
    a character ratio, whichever is highest."""
    if a['text'] == b['text']:
        return 1.0
    ta, tb = a['tokens'], b['tokens']
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(small) >= 2 and small <= big:
        return 1.0
    jaccard = len(ta & tb) / len(ta | tb) if ta | tb else 0.0
    return max(jaccard, difflib.SequenceMatcher(None, a['text'], b['text']).ratio())


def _facts(tool_json):
    """What the scorer compares, read from the tool JSON once."""
    summary = toolrecord.summarize(tool_json)
    return {'json': tool_json, 'guid': tool_json.get('guid') or '',
            'type': _text(tool_json.get('type')), 'pid': product_id(tool_json),
            'pid_raw': str(tool_json.get('product-id') or '').strip(),
            'vendor': str(tool_json.get('vendor') or '').strip(),
            'geometry': toolrecord.geometry_mm(tool_json),
            'factor': toolrecord.unit_factor(tool_json),
            'name': _name_facts(tool_json.get('description')),
            'description': str(tool_json.get('description') or '').strip(),
            'holder': _text(summary['holder']), 'holder_text': summary['holder'],
            'holder_guid': summary['holder_guid'], 'taper': taper_of(summary['holder']),
            'number': summary['number'],
            'presets': {_text(p) for p in summary['presets'] if _text(p) not in ('', 'default preset')}}


def _reason(code, sign, **args):
    return {'code': code, 'sign': sign, 'args': args}


def _geometry(a, b):
    """(points, vetoed, geo_equal, compared fields, reasons) for the cutting geometry."""
    cfg, points, reasons = MATCH_CONFIG, 0, []
    if a['type'] and b['type'] and a['type'] != b['type']:
        return 0, True, False, [], [_reason('type_differs', '-', a=a['type'], b=b['type'])]
    mixed = a['factor'] != b['factor']
    compared, differs = [], []
    for name in _GEOMETRY_IDENTITY:
        va, vb = a['geometry'].get(name), b['geometry'].get(name)
        if va is None or vb is None:
            continue
        if name in toolrecord.LENGTH_KEYS:
            tol = (cfg['dc_tol_mixed_mm'] if name == 'DC' else cfg['length_tol_mixed_mm']) \
                if mixed else cfg['length_tol_mm']
        else:
            tol = cfg['angle_tol'] if name in _ANGLE_KEYS else 1e-6
        compared.append(name)
        if abs(float(va) - float(vb)) > tol:
            if name == 'DC':
                return 0, True, False, compared, [_reason('diameter_differs', '-', a=va, b=vb)]
            differs.append(name)
    for name in differs:
        points += cfg['points']['geometry_field_differs']
        reasons.append(_reason('field_differs', '-', field=name, a=a['geometry'][name],
                               b=b['geometry'][name]))
    geo_equal = (not differs and bool(a['type']) and bool(b['type']) and 'DC' in compared
                 and len(compared) >= 3)
    if geo_equal:
        points += cfg['points']['geometry']
        reasons.append(_reason('geometry_equal', '+', fields=compared, mixed_units=mixed))
    elif not differs and compared:
        reasons.append(_reason('geometry_partial', '.', fields=compared))
    if a['type'] and a['type'] == b['type'] and a['geometry'].get('NOF') is not None \
            and a['geometry'].get('NOF') == b['geometry'].get('NOF'):
        points += cfg['points']['type_and_flutes']
    return points, False, geo_equal, compared, reasons


def score_pair(doc_json, lib_json, ctx=None):
    """{'score' 0..100, 'tier', 'vetoed', 'vendor', 'reasons': [{'code', 'sign', 'args'}]}.
    ctx: {'library_pair': a shared guid is a library copy, 'same_machine': the tool number
    counts}. _facts dicts stand in for the JSON, so an Index reads each tool once."""
    ctx = ctx or {}
    a = doc_json if 'pid_raw' in doc_json else _facts(doc_json)
    b = lib_json if 'pid_raw' in lib_json else _facts(lib_json)
    pts = MATCH_CONFIG['points']
    if ctx.get('library_pair') and a['guid'] and a['guid'] == b['guid']:
        # LIVE CHECK: a tool copied from the master library into a machine library keeps its guid;
        # if Fusion gives the copy a new one, the chain falls back to product id + geometry.
        return {'score': 100, 'tier': 'certain', 'vetoed': False, 'vendor': 'equal',
                'reasons': [_reason('same_library_copy', '+')]}
    score, reasons = 0, []
    id_equal = id_differs = False
    if a['pid'] and b['pid']:
        if a['pid'] == b['pid']:
            id_equal, score = True, score + pts['product_id']
            reasons.append(_reason('product_id_equal', '+', value=b['pid_raw']))
        elif min(len(a['pid']), len(b['pid'])) >= 4 and (a['pid'] in b['pid'] or b['pid'] in a['pid']):
            reasons.append(_reason('product_id_related', '~', a=a['pid_raw'], b=b['pid_raw']))
        else:
            id_differs, score = True, score + pts['product_id_differs']
            reasons.append(_reason('product_id_differs', '-', a=a['pid_raw'], b=b['pid_raw']))
    else:
        reasons.append(_reason('product_id_missing', '.'))
    vendor = compare_vendors(a['vendor'], b['vendor'])
    score += {'equal': pts['vendor'], 'similar': pts['vendor_similar'],
              'different': pts['vendor_differs']}.get(vendor, 0)
    reasons.append(_reason('vendor_' + vendor, {'equal': '+', 'similar': '~', 'different': '-'}
                           .get(vendor, '.'), a=a['vendor'], b=b['vendor']))
    geo_points, vetoed, geo_equal, compared, geo_reasons = _geometry(a, b)
    score += geo_points
    reasons += geo_reasons
    sim = 0.0
    if a['description'] and b['description']:
        sim = _name_similarity(a['name'], b['name'])
        score += round(pts['name'] * sim)
        if sim >= 1.0:
            reasons.append(_reason('name_equal' if a['name']['text'] == b['name']['text']
                                   else 'name_contains', '+', a=a['description'], b=b['description']))
        else:
            reasons.append(_reason('name_differs', '~', a=a['description'], b=b['description']))
        ca, cb = a['name']['coatings'], b['name']['coatings']
        if ca and cb and not ca & cb:
            score += pts['coating_differs']
            reasons.append(_reason('coating_differs', '-', a=sorted(ca), b=sorted(cb)))
        sa, sb = a['name']['sizes'], b['name']['sizes']
        if 'DC' not in compared and sa and sb and not sa & sb:
            score += pts['name_size_differs']
            reasons.append(_reason('name_size_differs', '-', a=sorted(sa), b=sorted(sb)))
    if a['holder'] and b['holder']:
        if a['holder'] == b['holder'] or (a['holder_guid'] and a['holder_guid'] == b['holder_guid']):
            score += pts['holder']
            reasons.append(_reason('holder_equal', '+', value=b['holder_text']))
        else:
            reasons.append(_reason('holder_differs', '~', a=a['holder_text'], b=b['holder_text']))
    if a['taper'] and b['taper']:
        same = a['taper'] == b['taper']
        score += pts['taper'] if same else pts['taper_differs']
        reasons.append(_reason('taper_equal' if same else 'taper_differs', '+' if same else '-',
                               a=a['taper'], b=b['taper']))
    if ctx.get('same_machine') and isinstance(a['number'], int) and a['number'] \
            and a['number'] == b['number']:
        score += pts['number']
        reasons.append(_reason('number_equal', '+', value=a['number']))
    if a['presets'] & b['presets']:
        score += pts['preset']
        reasons.append(_reason('preset_shared', '+', names=sorted(a['presets'] & b['presets'])))
    score = max(0, min(100, score))
    strong_name = sim >= MATCH_CONFIG['strong_name']
    th = MATCH_CONFIG['thresholds']
    if vetoed:
        tier = 'no'
    elif score >= th['certain'] and id_equal and (
            geo_equal or (not compared and vendor == 'equal')):
        tier = 'certain'
    elif score >= th['likely'] and (id_equal or geo_equal) and not id_differs:
        tier = 'likely'
    elif score >= th['possible'] and (id_equal or geo_equal or strong_name):
        tier = 'possible'
    else:
        tier = 'no'
    if geo_equal and not id_equal and not strong_name and tier != 'no':
        reasons.append(_reason('geometry_only', '.'))
        if tier_at_least(tier, 'likely'):
            tier = 'possible'       # geometry alone is never enough to select a tool
    if vendor == 'similar' and tier == 'certain':
        tier = 'likely'
    if vendor == 'different' and tier != 'no':
        tier = 'low'
    return {'score': score, 'tier': tier, 'vetoed': vetoed, 'vendor': vendor, 'reasons': reasons}


# ---------------------------------------------------------------------------------------------
# Ranking many tools: an index so each document tool is scored only against plausible ones
# ---------------------------------------------------------------------------------------------
_DC_BUCKET_MM = 0.05


class Index:
    """A library's tools read once, bucketed by product id, guid, diameter and name word."""

    def __init__(self, tools):
        self.tools = list(tools or ())
        self.facts, self.by_pid, self.by_guid, self.by_dc, self.by_word = {}, {}, {}, {}, {}
        for n, (_ref, tool_json) in enumerate(self.tools):
            f = _facts(tool_json)
            self.facts[n] = f
            if f['pid']:
                self.by_pid.setdefault(f['pid'], []).append(n)
            if f['guid']:
                self.by_guid.setdefault(f['guid'], []).append(n)
            dc = f['geometry'].get('DC')
            if dc is not None:
                self.by_dc.setdefault(int(round(dc / _DC_BUCKET_MM)), []).append(n)
            for word in f['name']['tokens']:
                self.by_word.setdefault(word, []).append(n)

    def candidates(self, f):
        """Positions of the tools that could share a pillar with facts f."""
        found = set(self.by_pid.get(f['pid'], ())) | set(self.by_guid.get(f['guid'], ()))
        dc = f['geometry'].get('DC')
        if dc is not None:
            bucket = int(round(dc / _DC_BUCKET_MM))
            for b in (bucket - 1, bucket, bucket + 1):
                found.update(self.by_dc.get(b, ()))
        words = f['name']['tokens']
        if words:
            counts = {}
            for word in words:
                for n in self.by_word.get(word, ()):
                    counts[n] = counts.get(n, 0) + 1
            need = min(2, len(words))
            found.update(n for n, c in counts.items() if c >= need)
        return found


def _ref_key(ref):
    return (0, ref, '') if isinstance(ref, int) else (1, 0, str(ref))


def rank(doc_json, library_tools, method=DEFAULT_METHOD, ctx=None):
    """[{'ref', 'score', 'tier', 'vetoed', 'vendor', 'reasons'}] of every library tool at tier
    'low' or better, best first (score, then ref). library_tools: [(ref, tool_json)] or an
    Index; method narrows the candidates as find() would."""
    index = library_tools if isinstance(library_tools, Index) else Index(library_tools)
    doc = _facts(doc_json)
    positions = index.candidates(doc)
    if method != 'auto':
        allowed = set(find(doc_json, index.tools, method))      # find refuses an unknown method
        positions = {n for n, (ref, _json) in enumerate(index.tools) if ref in allowed}
    out = []
    for n in positions:
        result = score_pair(doc, index.facts[n], ctx)
        if result['tier'] != 'no':
            out.append(dict(result, ref=index.tools[n][0]))
    out.sort(key=lambda c: (-_RANK[c['tier']], -c['score'], _ref_key(c['ref'])))
    return out


def rank_all(doc_json, library_tools, ctx=None):
    """Every tool scored and ordered best-first (score, then ref), with NO candidate pre-filter
    and NO tier floor - for Replace Tool, where the user deliberately picks a DIFFERENT tool, so a
    dissimilar tool must still be offered. rank() is the same-tool matcher and excludes these."""
    index = library_tools if isinstance(library_tools, Index) else Index(library_tools)
    doc = _facts(doc_json)
    out = [dict(score_pair(doc, index.facts[n], ctx), ref=index.tools[n][0])
           for n in range(len(index.tools))]
    out.sort(key=lambda c: (-_RANK[c['tier']], -c['score'], _ref_key(c['ref'])))
    return out


# ---------------------------------------------------------------------------------------------
# What is selected before the user looks (design spec section 6, decisions in section 11)
# ---------------------------------------------------------------------------------------------
DEFAULT_PREFS = {'auto_select': True, 'threshold': 'certain'}


def choose(candidates, prefs=None):
    """The ref to pre-select among ONE library's ranked candidates, or None: auto-select is on,
    exactly one candidate reaches the threshold tier (certain or likely), and every other
    candidate scores at least MARGIN below it."""
    prefs = dict(DEFAULT_PREFS, **(prefs or {}))
    if not prefs['auto_select'] or prefs['threshold'] not in ('certain', 'likely'):
        return None
    eligible = [c for c in candidates if tier_at_least(c['tier'], prefs['threshold'])]
    if len(eligible) != 1:
        return None
    best = eligible[0]
    if any(c is not best and best['score'] - c['score'] < MATCH_CONFIG['margin']
           for c in candidates):
        return None
    return best['ref']


def shared(picks):
    """{pick: [owners]} for every pick two or more owners made: such a pick is revoked, since two
    document tools cannot both be the same library tool. picks: [(owner, pick or None)]."""
    owners = {}
    for owner, pick in picks:
        if pick is not None:
            owners.setdefault(pick, []).append(owner)
    return {pick: who for pick, who in owners.items() if len(who) > 1}


def master_copy(lib_json, masters):
    """({'url', 'index', 'json', 'found': 1}, '') for the one master-library tool that is a
    'certain' copy of a machine-library tool (same guid, or product id and geometry agreeing), or
    (None, 'none' | 'several'). masters: [{'url', 'tools': [(index, json)] or Index}]."""
    found = []
    for master in masters or ():
        tools = master['tools']
        for cand in rank(lib_json, tools, 'auto', {'library_pair': True}):
            if cand['tier'] == 'certain':
                lookup = tools.tools if isinstance(tools, Index) else tools
                found.append({'url': master['url'], 'index': cand['ref'],
                              'json': dict(lookup)[cand['ref']]})
    if len(found) != 1:
        return None, 'several' if found else 'none'
    return dict(found[0], found=1), ''


# ---------------------------------------------------------------------------------------------
# The closest preset: which preset of a replacement tool is nearest the one the operation uses
# (Replace Tool). Pure - no adsk. Two presets of comparable tools share the toolrecord JSON
# layout and the tool's own units, so no conversion is needed between them.
# ---------------------------------------------------------------------------------------------
#: Numeric preset keys the closeness score weighs, with their weight. A pair scores by how near the
#: two values are (full weight when equal, tapering to zero at a two-fold difference).
_PRESET_NUMERIC = {'n': 10, 'v_f': 10, 'f_z': 8, 'stepdown': 6, 'stepover': 6, 'v_c': 4, 'f_n': 3,
                   'ramp-angle': 2}
#: Use-flags: scored only when at least one preset turns one on, so two presets that both leave it
#: off are not credited for agreeing about an absent field.
_PRESET_FLAGS = {'use-stepdown': 2, 'use-stepover': 2}
_PRESET_COOLANT_WEIGHT = 3
_PRESET_MATERIAL_WEIGHT = 4
_PRESET_NAME_WEIGHT = 8


def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _nearness(a, b):
    """1.0 when two numbers are equal, 0.0 when they differ by the larger one's magnitude or more
    (one zero against a non-zero included); linear between."""
    hi = max(abs(a), abs(b))
    if hi < 1e-12:
        return 1.0
    return max(0.0, 1.0 - abs(a - b) / hi)


def _material_text(preset):
    """The preset's material as comparable text ('' when none): a dict carries category and query,
    a string is taken as is."""
    material = (preset or {}).get('material')
    if isinstance(material, dict):
        return _text(' '.join(str(material.get(k, '')) for k in ('category', 'query')))
    return _text(material)


def preset_closeness(source, candidate):
    """(score, [detail]) for how near preset `candidate` is to preset `source`.

    Each shared field adds to the score: a numeric field by _nearness, a use-flag / coolant /
    material / name by agreement (1.0) or not (0.0). A field only one preset holds is no evidence
    and is left out. detail rows are {'key', 'a', 'b', 'near'} for the page to show why.
    """
    source, candidate = source or {}, candidate or {}
    score, detail = 0.0, []
    for key, weight in _PRESET_NUMERIC.items():
        a, b = source.get(key), candidate.get(key)
        if _is_num(a) and _is_num(b):
            near = _nearness(float(a), float(b))
            score += weight * near
            detail.append({'key': key, 'a': a, 'b': b, 'near': near})
    for key, weight in _PRESET_FLAGS.items():
        a, b = bool(source.get(key)), bool(candidate.get(key))
        if a or b:
            near = 1.0 if a == b else 0.0
            score += weight * near
            detail.append({'key': key, 'a': a, 'b': b, 'near': near})
    for key, weight, a_text, b_text in (
            ('tool-coolant', _PRESET_COOLANT_WEIGHT, _text(source.get('tool-coolant')),
             _text(candidate.get('tool-coolant'))),
            ('material', _PRESET_MATERIAL_WEIGHT, _material_text(source),
             _material_text(candidate))):
        if a_text and b_text:
            near = 1.0 if a_text == b_text else 0.0
            score += weight * near
            detail.append({'key': key, 'a': source.get(key), 'b': candidate.get(key), 'near': near})
    a_name, b_name = _text(source.get('name')), _text(candidate.get('name'))
    if a_name and b_name:
        near = 1.0 if a_name == b_name else difflib.SequenceMatcher(None, a_name, b_name).ratio()
        score += _PRESET_NAME_WEIGHT * near
        detail.append({'key': 'name', 'a': source.get('name'), 'b': candidate.get('name'),
                       'near': near})
    return round(score, 6), detail


def closest_preset(source_preset, candidate_presets):
    """Which preset of a replacement tool is nearest the one in use.

    source_preset: the preset the operation uses now (a JSON dict), or None.
    candidate_presets: [preset JSON] of the replacement tool, in its stored order.
    Returns {'best': the index of the nearest candidate or None (no candidates),
             'ranking': [{'index', 'name', 'score', 'detail'}] best first, ties in stored order}.
    With no source the scores are zero and the first candidate wins, so the page always has one
    preselected when the tool has any preset.
    """
    ranking = []
    for index, cand in enumerate(candidate_presets or ()):
        score, detail = preset_closeness(source_preset, cand)
        ranking.append({'index': index, 'name': (cand or {}).get('name', ''), 'score': score,
                        'detail': detail})
    ranking.sort(key=lambda r: (-r['score'], r['index']))
    return {'best': ranking[0]['index'] if ranking else None, 'ranking': ranking}
