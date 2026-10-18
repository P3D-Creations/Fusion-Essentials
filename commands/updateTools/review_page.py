# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The review screen: before/after rows as HTML for the Tool Sync palette. Pure - no adsk.

One page per plan. Each row shows the tool before and after (a drawing of each when the renderer
can draw it, always the key facts), every field change, every rpm clamp, and a tick box the user
can clear to leave that row alone. Ambiguous pull rows show their candidates as radio buttons.
Clicking Apply sends {rows: [{id, enabled, chosen}]} back to the add-in, which writes exactly the
rows' planned 'after' JSON - the page never carries tool data back, only decisions.

The page is self-contained (inline CSS/JS, no network) and follows the system dark/light scheme.
"""

import html
import json

_CSS = """
:root { --bg:#f6f7f9; --fg:#1f2328; --muted:#6a737d; --card:#fff; --line:#d8dde3; --add:#1a7f37;
        --del:#b42318; --warn:#9a6700; --accent:#0969da; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#262c36; --fg:#e6e9ee; --muted:#a3acb8; --card:#30373f; --line:#4a525c;
          --add:#4cc27a; --del:#ff7b72; --warn:#e3b341; --accent:#6cb6ff; } }
html, body { margin:0; background:var(--bg); color:var(--fg); font:13px/1.4 -apple-system,
  "Segoe UI", Helvetica, Arial, sans-serif; }
#wrap { padding:10px 12px 70px; }
h1 { font-size:15px; margin:0 0 6px; } .sub { color:var(--muted); margin-bottom:10px; }
.row { background:var(--card); border:1px solid var(--line); border-radius:6px; padding:8px 10px;
  margin-bottom:10px; }
.row.off { opacity:.5; }
.head { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.head b { font-size:14px; } .tag { font-size:11px; color:var(--muted); }
.tag.warn { color:var(--warn); } .tag.bad { color:var(--del); }
.pair { display:grid; grid-template-columns:1fr 1fr; gap:10px; margin-top:8px; }
.side { border:1px solid var(--line); border-radius:4px; padding:6px; }
.side h4 { margin:0 0 4px; font-size:12px; color:var(--muted); }
.side svg { max-height:150px; width:auto; display:block; margin:0 auto 4px; }
.facts { color:var(--muted); font-size:11px; white-space:pre-wrap; }
table.ch { width:100%; border-collapse:collapse; margin-top:8px; font-size:12px; }
table.ch td, table.ch th { border-top:1px solid var(--line); padding:3px 6px; text-align:left;
  vertical-align:top; word-break:break-word; }
table.ch th { color:var(--muted); font-weight:normal; }
.del { color:var(--del); } .add { color:var(--add); }
.cands label { display:block; margin:2px 0; }
#bar { position:fixed; left:0; right:0; bottom:0; background:var(--card); border-top:1px solid
  var(--line); padding:8px 12px; display:flex; gap:10px; align-items:center; }
button { padding:6px 14px; border-radius:4px; border:1px solid var(--line); background:var(--bg);
  color:var(--fg); cursor:pointer; } button.primary { background:var(--accent); color:#fff;
  border-color:var(--accent); } button:disabled { opacity:.5; cursor:default; }
#msg { color:var(--muted); margin-left:auto; }
"""

_JS = """
function decisions() {
  const rows = [];
  document.querySelectorAll('.row').forEach(r => {
    const on = r.querySelector('.enable'); const pick = r.querySelector('input[type=radio]:checked');
    rows.push({id: r.dataset.id, enabled: on ? on.checked : true, chosen: pick ? pick.value : null});
  });
  return rows;
}
function send(action) {
  const payload = JSON.stringify({action: action, rows: decisions()});
  if (window.adsk && adsk.fusionSendData) { adsk.fusionSendData(action, payload); }
  else { document.getElementById('msg').textContent = 'not inside Fusion'; }
}
document.addEventListener('change', e => {
  if (e.target.classList.contains('enable')) e.target.closest('.row').classList.toggle('off', !e.target.checked);
});
window.fusionJavaScriptHandler = { handle: function(action, data) {
  if (action === 'status') { document.getElementById('msg').textContent = data; }
  if (action === 'done') { document.querySelectorAll('button').forEach(b => b.disabled = true);
                           document.getElementById('msg').textContent = data; }
  return 'ok'; } };
"""


def _esc(text):
    return html.escape('' if text is None else str(text))


def _facts(summary):
    if not summary:
        return ''
    parts = []
    if summary.get('diameter_mm') is not None:
        parts.append(f"D {summary['diameter_mm']:.3f} mm")
    if summary.get('flutes'):
        parts.append(f"{summary['flutes']} fl")
    if summary.get('lbh_mm') is not None:
        parts.append(f"LBH {summary['lbh_mm']:.2f} mm")
    if summary.get('holder'):
        parts.append(f"holder {summary['holder']}")
    if summary.get('number') is not None:
        parts.append(f"T{summary['number']}")
    if summary.get('presets'):
        parts.append('presets: ' + ', '.join(summary['presets']))
    return ' | '.join(parts)


def _side(title, summary, svg):
    return (f'<div class="side"><h4>{_esc(title)}</h4>{svg or ""}'
            f'<div class="facts">{_esc(summary.get("name") if summary else "")}\n'
            f'{_esc(_facts(summary))}</div></div>')


def _changes_table(changes, rpm_changes):
    if not changes and not rpm_changes:
        return '<div class="tag">No changes - already in sync.</div>'
    out = ['<table class="ch"><tr><th>Field</th><th>Before</th><th>After</th></tr>']
    for c in changes:
        out.append(f'<tr><td>{_esc(c["field"])}</td><td class="del">{_esc(c["before"])}</td>'
                   f'<td class="add">{_esc(c["after"])}</td></tr>')
    for c in rpm_changes:
        out.append(f'<tr><td>rpm clamp: {_esc(c["name"])}</td>'
                   f'<td class="del">{c["rpm_before"]:.0f} rpm, feed {_esc(_num(c["feed_before"]))}</td>'
                   f'<td class="add">{c["rpm_after"]:.0f} rpm, feed {_esc(_num(c["feed_after"]))} '
                   f'(x{c["scale"]:.3f}, chip load held)</td></tr>')
        for field, (before, after) in (c.get('expressions') or {}).items():
            out.append(f'<tr><td>&nbsp;&nbsp;{_esc(field)}</td><td class="del">{_esc(before)}</td>'
                       f'<td class="add">{_esc(after)}</td></tr>')
    out.append('</table>')
    return ''.join(out)


def _num(value):
    return f'{value:.4g}' if isinstance(value, (int, float)) else '?'


def render(title, subtitle, rows, apply_label='Apply'):
    """The page. rows: [{'id', 'title', 'tags': [(text, kind)], 'before': {summary, svg},
    'after': {summary, svg} or None, 'changes', 'rpm_changes', 'candidates': [(value, label)],
    'enabled', 'note'}]"""
    body = [f'<h1>{_esc(title)}</h1><div class="sub">{_esc(subtitle)}</div>']
    for row in rows:
        enabled = row.get('enabled', True)
        tags = ''.join(f'<span class="tag {kind}">{_esc(text)}</span>'
                       for text, kind in row.get('tags', []))
        body.append(f'<div class="row{"" if enabled else " off"}" data-id="{_esc(row["id"])}">'
                    f'<div class="head"><label><input type="checkbox" class="enable"'
                    f'{" checked" if enabled else ""}> <b>{_esc(row["title"])}</b></label>{tags}</div>')
        if row.get('note'):
            body.append(f'<div class="tag warn">{_esc(row["note"])}</div>')
        if row.get('candidates'):
            body.append('<div class="cands">Several library tools match - pick one:')
            for value, label in row['candidates']:
                body.append(f'<label><input type="radio" name="pick-{_esc(row["id"])}" '
                            f'value="{_esc(value)}"> {_esc(label)}</label>')
            body.append('</div>')
        before, after = row.get('before') or {}, row.get('after')
        if after is not None:
            body.append('<div class="pair">' + _side('Before', before.get('summary'), before.get('svg'))
                        + _side('After', after.get('summary'), after.get('svg')) + '</div>')
            body.append(_changes_table(row.get('changes') or [], row.get('rpm_changes') or []))
        elif before:
            body.append('<div class="pair">' + _side('Current', before.get('summary'), before.get('svg'))
                        + '</div>')
        body.append('</div>')
    page = (f'<!doctype html><html><head><meta charset="utf-8"><title>{_esc(title)}</title>'
            f'<style>{_CSS}</style></head><body><div id="wrap">{"".join(body)}</div>'
            f'<div id="bar"><button class="primary" onclick="send(\'apply\')">{_esc(apply_label)}'
            f'</button><button onclick="send(\'cancel\')">Cancel</button><span id="msg"></span></div>'
            f'<script>{_JS}</script></body></html>')
    return page


def decisions_from(payload_text):
    """{row_id: (enabled, chosen)} from the page's Apply message."""
    data = json.loads(payload_text or '{}')
    return {str(r.get('id')): (bool(r.get('enabled', True)), r.get('chosen'))
            for r in data.get('rows') or []}
