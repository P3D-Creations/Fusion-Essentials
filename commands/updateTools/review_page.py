# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The review screen for the Tool Sync palette. Pure - no adsk.

LAYOUT - one strip per tool
    [ the tool being swapped: drawing, facts ] | [ candidate 1 ] [ candidate 2 ] ...
    The left card is the document tool (pull) or the document tool with the operation's values in
    its preset (push). A vertical divider, then one card per library tool that matched. Cards wrap
    onto new lines when the palette is narrow; every text cell wraps, nothing is clipped.

CONTROLS
    Pull   the left card carries the "what to sync" checkboxes for this tool; every candidate has a
           radio button, plus "None" (leave this tool alone / match it by hand later). One choice
           per tool. A page-level choice says whether the swap applies to every operation using the
           tool or only the operations the user selected.
    Push   every candidate carries its own "Sync to this tool" checkbox and its own "what to sync"
           checkboxes - any subset of candidates, each with its own groups.
    Every candidate lists the field changes it would receive, one line per field, tagged by group;
    unticking a group hides its lines, so the preview always shows what the write will do. RPM
    clamps are listed under the candidate they apply to.

MESSAGES
    Apply sends decisions only - ids, ticks, picks - never tool data:
      {"action":"apply", "scope":"all"|"selected",
       "rows":[{"id", "groups":[...], "chosen":"ref"|"none"|null,
                "candidates":[{"ref", "enabled", "groups":[...]}]}]}
"""

import html
import json

_CSS = """
:root { --bg:#f6f7f9; --fg:#1f2328; --muted:#6a737d; --card:#fff; --line:#d8dde3; --add:#1a7f37;
        --del:#b42318; --warn:#9a6700; --bad:#b42318; --accent:#0969da; --pick:#e7f0fb; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#262c36; --fg:#e6e9ee; --muted:#a3acb8; --card:#30373f; --line:#4a525c;
          --add:#4cc27a; --del:#ff7b72; --warn:#e3b341; --bad:#ff7b72; --accent:#6cb6ff;
          --pick:#2d4560; } }
* { box-sizing:border-box; }
html, body { margin:0; background:var(--bg); color:var(--fg); font:13px/1.4 -apple-system,
  "Segoe UI", Helvetica, Arial, sans-serif; overflow-wrap:anywhere; }
#wrap { padding:10px 12px 76px; }
h1 { font-size:15px; margin:0 0 4px; } .sub { color:var(--muted); margin-bottom:8px; }
.scope { margin:0 0 10px; padding:6px 8px; background:var(--card); border:1px solid var(--line);
  border-radius:6px; } .scope label { margin-right:14px; }
.strip { display:flex; gap:10px; align-items:stretch; background:var(--card); border:1px solid
  var(--line); border-radius:6px; padding:8px; margin-bottom:10px; }
.left { flex:0 0 250px; max-width:250px; }
.divider { flex:0 0 1px; background:var(--line); }
.cands { flex:1 1 auto; display:flex; flex-wrap:wrap; gap:8px; align-content:flex-start; }
.cand { flex:1 1 260px; max-width:420px; border:1px solid var(--line); border-radius:5px;
  padding:6px 8px; }
.cand.picked, .cand.on { background:var(--pick); border-color:var(--accent); }
.cand.dim { opacity:.55; }
.title { font-weight:600; font-size:13px; margin-bottom:2px; }
.tag { display:inline-block; font-size:11px; color:var(--muted); margin-right:8px; }
.tag.warn { color:var(--warn); } .tag.bad { color:var(--bad); }
.thumb { text-align:center; margin:4px 0; } .thumb svg { max-height:140px; width:auto; max-width:100%; }
.thumb .nosvg { color:var(--muted); font-size:11px; padding:18px 0; border:1px dashed var(--line);
  border-radius:4px; }
.facts { color:var(--muted); font-size:11px; }
.groups { margin-top:6px; font-size:12px; } .groups label { display:inline-block; margin:1px 10px 1px 0; }
.ctl { margin-top:4px; font-size:12px; } .ctl label { margin-right:10px; }
table.ch { width:100%; border-collapse:collapse; margin-top:6px; font-size:11.5px; }
table.ch td { border-top:1px solid var(--line); padding:2px 4px; vertical-align:top; }
table.ch td.f { color:var(--muted); width:34%; }
.del { color:var(--del); } .add { color:var(--add); }
tr.hid { display:none; }
.none { color:var(--muted); font-size:12px; padding:10px 0; }
#bar { position:fixed; left:0; right:0; bottom:0; background:var(--card); border-top:1px solid
  var(--line); padding:8px 12px; display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
button { padding:6px 14px; border-radius:4px; border:1px solid var(--line); background:var(--bg);
  color:var(--fg); cursor:pointer; } button.primary { background:var(--accent); color:#fff;
  border-color:var(--accent); } button:disabled { opacity:.5; cursor:default; }
#msg { color:var(--muted); flex:1 1 200px; }
"""

_JS = """
function groupsOf(scope) {
  return Array.from(scope.querySelectorAll('input.g:checked')).map(b => b.value);
}
function refresh() {
  document.querySelectorAll('.strip').forEach(strip => {
    const kind = strip.dataset.kind;
    const pick = strip.querySelector('input.pick:checked');
    strip.querySelectorAll('.cand').forEach(c => {
      if (kind === 'pull') {
        const picked = pick && pick.value === c.dataset.ref;
        c.classList.toggle('picked', !!picked);
        c.classList.toggle('dim', !!pick && !picked);
        const groups = groupsOf(strip.querySelector('.left'));
        c.querySelectorAll('tr[data-group]').forEach(tr => tr.classList.toggle('hid', !groups.includes(tr.dataset.group)));
      } else {
        const on = c.querySelector('input.use');
        c.classList.toggle('on', !!(on && on.checked));
        c.classList.toggle('dim', !!(on && !on.checked));
        const groups = groupsOf(c);
        c.querySelectorAll('tr[data-group]').forEach(tr => tr.classList.toggle('hid', !groups.includes(tr.dataset.group)));
      }
    });
  });
}
function decisions() {
  const rows = [];
  document.querySelectorAll('.strip').forEach(strip => {
    const pick = strip.querySelector('input.pick:checked');
    const row = {id: strip.dataset.id, groups: groupsOf(strip.querySelector('.left')),
                 chosen: pick ? pick.value : null, candidates: []};
    strip.querySelectorAll('.cand').forEach(c => {
      const on = c.querySelector('input.use');
      row.candidates.push({ref: c.dataset.ref, enabled: on ? on.checked : false, groups: groupsOf(c)});
    });
    rows.push(row);
  });
  const scope = document.querySelector('input[name=scope]:checked');
  return {rows: rows, scope: scope ? scope.value : 'all'};
}
function send(action) {
  const d = decisions(); d.action = action;
  const payload = JSON.stringify(d);
  if (window.adsk && adsk.fusionSendData) { adsk.fusionSendData(action, payload); }
  else { document.getElementById('msg').textContent = 'not inside Fusion'; }
}
function setAll(on) {
  document.querySelectorAll('input.use').forEach(b => { b.checked = on; });
  refresh();
}
document.addEventListener('change', refresh);
window.fusionJavaScriptHandler = { handle: function(action, data) {
  const m = document.getElementById('msg');
  if (action === 'status') { m.textContent = data; }
  if (action === 'done') { document.querySelectorAll('button, input').forEach(b => b.disabled = true);
                           m.textContent = data; }
  return 'ok'; } };
refresh();
"""


def _esc(text):
    return html.escape('' if text is None else str(text))


def _facts(summary):
    if not summary:
        return ''
    parts = []
    if summary.get('type'):
        parts.append(summary['type'])
    if summary.get('diameter_mm') is not None:
        parts.append(f"D {summary['diameter_mm']:.3f} mm")
    if summary.get('flutes'):
        parts.append(f"{summary['flutes']} fl")
    if summary.get('flute_length_mm') is not None:
        parts.append(f"LOC {summary['flute_length_mm']:.2f}")
    if summary.get('lbh_mm') is not None:
        parts.append(f"LBH {summary['lbh_mm']:.2f}")
    if summary.get('holder'):
        parts.append(f"holder {summary['holder']}")
    if summary.get('number') is not None:
        parts.append(f"T{summary['number']}")
    if summary.get('product_id'):
        parts.append(f"PID {summary['product_id']}")
    if summary.get('presets'):
        parts.append('presets: ' + ', '.join(summary['presets']))
    return ' | '.join(parts)


def _thumb(svg):
    return f'<div class="thumb">{svg}</div>' if svg else \
        '<div class="thumb"><div class="nosvg">no drawing</div></div>'


def _tags(tags):
    return ''.join(f'<span class="tag {kind}">{_esc(text)}</span>' for text, kind in (tags or []))


def _group_boxes(groups, name):
    """groups: [(key, label, checked)]"""
    return '<div class="groups">' + ''.join(
        f'<label><input type="checkbox" class="g" name="{_esc(name)}" value="{_esc(key)}"'
        f'{" checked" if checked else ""}> {_esc(label)}</label>' for key, label, checked in groups
    ) + '</div>'


def _changes(changes, rpm_changes):
    if not changes and not rpm_changes:
        return '<div class="none">No field changes.</div>'
    out = ['<table class="ch">']
    for c in changes:
        out.append(f'<tr data-group="{_esc(c["group"])}"><td class="f">{_esc(c["field"])}</td>'
                   f'<td><span class="del">{_esc(_num(c["before"]))}</span> &rarr; '
                   f'<span class="add">{_esc(_num(c["after"]))}</span></td></tr>')
    for c in rpm_changes:
        out.append(f'<tr><td class="f">rpm clamp: {_esc(c["name"])}</td><td>'
                   f'<span class="del">{c["rpm_before"]:.0f} rpm, feed {_esc(_num(c["feed_before"]))}</span>'
                   f' &rarr; <span class="add">{c["rpm_after"]:.0f} rpm, feed {_esc(_num(c["feed_after"]))}'
                   f'</span> (x{c["scale"]:.3f}, chip load held)</td></tr>')
        for field, (before, after) in (c.get('expressions') or {}).items():
            out.append(f'<tr><td class="f">&nbsp;&nbsp;{_esc(field)}</td><td><span class="del">'
                       f'{_esc(before)}</span> &rarr; <span class="add">{_esc(after)}</span></td></tr>')
    out.append('</table>')
    return ''.join(out)


def _num(value):
    if isinstance(value, float):
        return f'{value:.6g}'
    return value


def _card(card):
    return (f'<div class="title">{_esc(card.get("title"))}</div>{_tags(card.get("tags"))}'
            f'{_thumb(card.get("svg"))}<div class="facts">{_esc(_facts(card.get("summary")))}</div>')


def render(kind, title, subtitle, rows, apply_label='Apply', scope_choice=None):
    """The page.

    kind:  'pull' or 'push'
    rows:  [{'id', 'left': card, 'groups': [(key, label, checked)] (pull), 'note',
             'candidates': [{'ref', card..., 'changes', 'rpm_changes', 'enabled', 'groups'}]}]
    scope_choice: None, or ('all'|'selected', n_selected) to offer the page-level scope (pull)
    """
    body = [f'<h1>{_esc(title)}</h1><div class="sub">{_esc(subtitle)}</div>']
    if kind == 'pull' and scope_choice:
        default, count = scope_choice
        body.append('<div class="scope">Replace the tool in: '
                    f'<label><input type="radio" name="scope" value="all"{" checked" if default == "all" else ""}>'
                    ' every operation that uses it</label>'
                    f'<label><input type="radio" name="scope" value="selected"{" checked" if default == "selected" else ""}>'
                    f' only the {count} selected operation(s)</label></div>')
    for row in rows:
        rid = _esc(row['id'])
        body.append(f'<div class="strip" data-id="{rid}" data-kind="{kind}"><div class="left">'
                    f'{_card(row["left"])}')
        if kind == 'pull':
            body.append(_group_boxes(row.get('groups') or [], f'g-{rid}'))
        if row.get('note'):
            body.append(f'<div class="tag warn">{_esc(row["note"])}</div>')
        body.append('</div><div class="divider"></div><div class="cands">')
        candidates = row.get('candidates') or []
        if not candidates:
            body.append('<div class="none">No matching tool in the chosen libraries.</div>')
        for cand in candidates:
            ref = _esc(cand['ref'])
            body.append(f'<div class="cand" data-ref="{ref}">')
            if kind == 'pull':
                checked = ' checked' if str(row.get('chosen')) == str(cand['ref']) else ''
                body.append(f'<div class="ctl"><label><input type="radio" class="pick" name="pick-{rid}" '
                            f'value="{ref}"{checked}> Use this tool</label></div>')
            else:
                body.append(f'<div class="ctl"><label><input type="checkbox" class="use"'
                            f'{" checked" if cand.get("enabled", True) else ""}> Sync to this tool</label></div>')
            body.append(_card(cand))
            if kind == 'push':
                body.append(_group_boxes(cand.get('groups') or [], f'g-{rid}-{ref}'))
            body.append(_changes(cand.get('changes') or [], cand.get('rpm_changes') or []))
            body.append('</div>')
        if kind == 'pull':
            none_checked = ' checked' if row.get('chosen') in (None, 'none') else ''
            body.append(f'<div class="cand"><div class="ctl"><label><input type="radio" class="pick" '
                        f'name="pick-{rid}" value="none"{none_checked}> None - leave this tool as it is'
                        '</label></div></div>')
        body.append('</div></div>')
    buttons = f'<button class="primary" onclick="send(\'apply\')">{_esc(apply_label)}</button>'
    if kind == 'push':
        buttons += ('<button onclick="setAll(true)">Tick all</button>'
                    '<button onclick="setAll(false)">Untick all</button>')
    buttons += '<button onclick="send(\'cancel\')">Cancel</button>'
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{_esc(title)}</title>'
            f'<style>{_CSS}</style></head><body><div id="wrap">{"".join(body)}</div>'
            f'<div id="bar">{buttons}<span id="msg"></span></div><script>{_JS}</script></body></html>')


def decisions_from(payload_text):
    """({row_id: {'groups': [...], 'chosen': str|None, 'candidates': {ref: (enabled, groups)}}},
    scope) from the page's Apply message."""
    data = json.loads(payload_text or '{}')
    rows = {}
    for r in data.get('rows') or []:
        rows[str(r.get('id'))] = {
            'groups': list(r.get('groups') or []),
            'chosen': r.get('chosen'),
            'candidates': {str(c.get('ref')): (bool(c.get('enabled')), list(c.get('groups') or []))
                           for c in r.get('candidates') or []},
        }
    return rows, data.get('scope') or 'all'
