# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Build every command icon in the add-in from one icon set, in one style, for every Fusion theme.

    python3 dev/icons/build_icons.py            # write all icon folders
    python3 dev/icons/build_icons.py --preview OUT.png [--no-write]
                                                # contact sheet on each theme (needs rsvg-convert + Pillow)

THE SET
    Phosphor Icons, duotone weight (MIT, see source/LICENSE-phosphor). Duotone is an outline plus a
    tinted fill, the closest open icon style to Fusion's own flat two-tone toolbar icons. The source
    SVGs this build uses are copied into source/ so the build never needs the network.

THEMES (Fusion's icon "theme tokens")
    Fusion picks the file whose token matches the active UI theme and falls back to -normal:
        -light_gray   Light Gray theme
        -dark_blue    Dark Blue theme
        -dark_gray    Dark Gray theme (undocumented, but Fusion's own surface/offset icon ships it)
        -normal       everything else (Classic) - and the fallback for a token Fusion does not know,
                      so its outline is a mid-tone that still reads on a dark toolbar.
    Each icon is SVG, which Fusion renders crisply at 16/32/64 and on Retina, so no @2x files.

COLOUR BY FAMILY
    The outline is neutral (tuned per theme); the duotone fill carries the family colour, so the
    toolbar groups visually: Design blue, CAM orange, system purple, data green.

BADGES
    Related commands share a base glyph and differ by a corner badge (Add-in Manager vs Reload All),
    the same convention Fusion uses for its own "new X" / "edit X" variants.
"""

import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SOURCE = os.path.join(HERE, 'source')

# Outline colour per theme token. Light themes get a dark outline, dark themes a light one; -normal
# is the mid-tone fallback that must survive either background.
THEMES = {
    'normal': '#66717F',
    'light_gray': '#3B4450',
    'dark_blue': '#DCE3EB',
    'dark_gray': '#E3E3E3',
}
DARK_THEMES = {'dark_blue', 'dark_gray'}

# Family accents (the duotone fill and the badge disc).
DESIGN = '#0696D7'    # Fusion's own blue
CAM = '#F08A24'
SYSTEM = '#8B6CEF'
DATA = '#2FA36B'
NEUTRAL = '#8796A8'
DANGER = '#E5484D'
ON = '#34B36A'

SIZES = (16, 32, 64)

# folder (relative to the add-in root) -> (base glyph, badge glyph or None, accent)
ICONS = {
    'commands/settings/resources': ('gear-six', None, SYSTEM),
    'commands/resources/settings': ('list-checks', None, SYSTEM),
    'commands/resources/default': ('squares-four', None, NEUTRAL),
    'commands/resources/designTools': ('pencil-ruler', None, DESIGN),
    'commands/addHolder/resources': ('custom:holder', 'plus', CAM),
    'commands/addinManager/resources': ('puzzle-piece', None, SYSTEM),
    'commands/addinManager/resources/reloadAll': ('puzzle-piece', 'arrows-clockwise', SYSTEM),
    'commands/addinManager/resources/toggleOn': ('toggle-right', None, ON),
    'commands/addinManager/resources/toggleOff': ('toggle-left', None, NEUTRAL),
    'commands/addinManager/resources/remove': ('trash', None, DANGER),
    'commands/addinManager/resources/start': ('play', None, ON),
    'commands/addinManager/resources/stop': ('stop', None, DANGER),
    'commands/addinManager/resources/restart': ('arrow-clockwise', None, SYSTEM),
    'commands/autoConfigSetup/resources': ('magic-wand', None, CAM),
    'commands/autoNameSetups/resources': ('tag', None, CAM),
    'commands/backupManager/resources': ('clock-counter-clockwise', None, DATA),
    'commands/cleanChamfer/resources': ('custom:chamfer', 'broom', DESIGN),
    # The broom badge alone: composited at runtime onto Fusion's own Chamfer icon (fusion_icons).
    'commands/cleanChamfer/resources/badge': (None, 'broom', DESIGN),
    'commands/colorHoles/resources': ('custom:hole', 'paint-bucket', DESIGN),
    # The paint-bucket badge alone: composited at runtime onto Fusion's own Hole icon.
    'commands/colorHoles/resources/badge': (None, 'paint-bucket', DESIGN),
    'commands/ncPathRemap/resources': ('folder-simple', 'swap', CAM),
    'commands/updateTools/resources': ('wrench', 'arrows-clockwise', CAM),
    'commands/surfaceOffsetTool/resources': ('stack', None, DESIGN),
    'commands/setupSheets/resources/generate': ('clipboard-text', None, CAM),
    'commands/setupSheets/resources/settings': ('sliders-horizontal', None, CAM),
    'commands/updateDocSettings/resources': ('file-text', 'gear-six', NEUTRAL),
    'commands/mcpServer/resources': ('robot', None, SYSTEM),
    'commands/autoUpdate/resources': ('cloud-arrow-down', None, DATA),
}

# A tool holder (side view: retention knob, taper, flange with its V-groove, collet nose, tool stub).
# No open icon set has one, so it is drawn here on Phosphor's 256 grid with Phosphor's 16-unit line.
_HOLDER_OUTLINE = (
    'M112,24h32v20h-32z '                                  # retention knob
    'M104,44h48l20,64h-88z '                               # taper
    'M60,108h136v18l-10,8l10,8v18h-136v-18l10,-8l-10,-8z '  # flange with V-groove
    'M84,160h88l-16,48h-56z '                               # collet nose
    'M118,208h20v32h-20z'                                   # tool stub
)


# A chamfered block (front view): the outline, and the chamfer face as a solid accent band.
_CHAMFER_OUTLINE = 'M40,216V40h112l64,64v112z'
_CHAMFER_FACE = 'M136,40h16l64,64v16z'


def _read_source(name, weight='duotone'):
    path = os.path.join(SOURCE, weight, f'{name}-{weight}.svg')
    with open(path, encoding='utf-8') as f:
        return f.read()


def _inner(svg):
    """The drawable children of a Phosphor SVG (everything between <svg ...> and </svg>)."""
    return re.sub(r'^.*?<svg[^>]*>|</svg>\s*$', '', svg.strip(), flags=re.S)


def _base_layer(name, outline, accent, fill_opacity):
    if name == 'custom:chamfer':
        return (f'<path d="{_CHAMFER_OUTLINE}" fill="{accent}" fill-opacity="{fill_opacity}"/>'
                f'<path d="{_CHAMFER_FACE}" fill="{accent}"/>'
                f'<path d="{_CHAMFER_OUTLINE}" fill="none" stroke="{outline}" stroke-width="16" '
                f'stroke-linejoin="round"/>'
                f'<path d="M144,40l72,72" fill="none" stroke="{outline}" stroke-width="12"/>')
    if name == 'custom:hole':
        # A plate with a counterbored hole, top view: the bore is the accent.
        return (f'<rect x="32" y="32" width="192" height="192" rx="16" fill="{accent}" '
                f'fill-opacity="{fill_opacity}" stroke="{outline}" stroke-width="16"/>'
                f'<circle cx="128" cy="128" r="60" fill="none" stroke="{outline}" stroke-width="12"/>'
                f'<circle cx="128" cy="128" r="34" fill="{accent}" stroke="{outline}" '
                f'stroke-width="12"/>')
    if name == 'custom:holder':
        return (f'<path d="{_HOLDER_OUTLINE}" fill="{accent}" fill-opacity="{fill_opacity}" '
                f'stroke="none"/>'
                f'<path d="{_HOLDER_OUTLINE}" fill="none" stroke="{outline}" stroke-width="16" '
                f'stroke-linejoin="round"/>')
    body = _inner(_read_source(name))
    # Duotone: the tint path carries opacity="0.2"; every other path is the outline.
    body = re.sub(r'<path([^>]*?)\sopacity="0\.2"',
                  rf'<path\1 fill="{accent}" fill-opacity="{fill_opacity}"', body)
    body = re.sub(r'<path(?![^>]*\sfill=)', f'<path fill="{outline}"', body)
    return body


def _badge(name, accent):
    """A filled disc in the lower-right corner carrying a white glyph (Phosphor bold weight)."""
    glyph = _inner(_read_source(name, 'bold'))
    glyph = re.sub(r'<path(?![^>]*\sfill=)', '<path fill="#FFFFFF"', glyph)
    # Disc centre (190,190) r=62; the 256-unit glyph is scaled to ~0.36 and centred in it.
    scale = 0.36
    offset = 190 - 128 * scale
    return (f'<circle cx="190" cy="190" r="62" fill="{accent}"/>'
            f'<g transform="translate({offset:.2f},{offset:.2f}) scale({scale})">{glyph}</g>')


def build_svg(spec, theme, size):
    base, badge, accent = spec
    outline = THEMES[theme]
    fill_opacity = '0.7' if theme in DARK_THEMES else '0.5'
    if base is None:
        # Badge only - an overlay for a base drawn elsewhere (see fusion_icons.native_badged_icon).
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
                f'viewBox="0 0 256 256">{_badge(badge, accent)}</svg>\n')
    layer = _base_layer(base, outline, accent, fill_opacity)
    if badge:
        # Shrink the base toward the upper-left so the badge sits in clear space, as Fusion does.
        layer = f'<g transform="scale(0.82)">{layer}</g>' + _badge(badge, accent)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
            f'viewBox="0 0 256 256">{layer}</svg>\n')


def write_all():
    written = 0
    for folder, spec in ICONS.items():
        out = os.path.join(ROOT, folder)
        os.makedirs(out, exist_ok=True)
        # Clear old icon images so a stale PNG can never shadow the new SVG.
        for entry in os.listdir(out):
            if re.match(r'^\d+x\d+.*\.(png|svg)$', entry):
                os.remove(os.path.join(out, entry))
        for theme in THEMES:
            for size in SIZES:
                with open(os.path.join(out, f'{size}x{size}-{theme}.svg'), 'w', encoding='utf-8') as f:
                    f.write(build_svg(spec, theme, size))
                written += 1
    return written


def preview(path):
    """A contact sheet: every icon at 16 and 32 px on each theme's toolbar colour."""
    from PIL import Image, ImageDraw
    import tempfile
    backgrounds = {'normal': (250, 250, 250), 'light_gray': (236, 236, 236),
                   'dark_blue': (33, 43, 56), 'dark_gray': (46, 46, 46)}
    names = list(ICONS)
    cell = 44
    sheet = Image.new('RGB', (len(names) * cell + 120, len(THEMES) * 2 * cell + 10), 'white')
    draw = ImageDraw.Draw(sheet)
    tmp = tempfile.mkdtemp()
    for row, theme in enumerate(THEMES):
        for k, size in enumerate((16, 32)):
            y = (row * 2 + k) * cell + 5
            draw.rectangle([0, y, sheet.width, y + cell - 1], fill=backgrounds[theme])
            draw.text((4, y + 4), f'{theme} {size}', fill=(128, 128, 128))
            for col, folder in enumerate(names):
                src = os.path.join(tmp, 'i.svg')
                with open(src, 'w') as f:
                    f.write(build_svg(ICONS[folder], theme, size * 2))   # rendered at Retina 2x
                png = os.path.join(tmp, 'i.png')
                subprocess.run(['rsvg-convert', src, '-o', png], check=True)
                im = Image.open(png).convert('RGBA').resize((size, size), Image.LANCZOS)
                x = 120 + col * cell + (cell - size) // 2
                sheet.paste(im, (x, y + (cell - size) // 2), im)
    shutil.rmtree(tmp)
    sheet.save(path)


if __name__ == '__main__':
    if '--no-write' not in sys.argv:
        print(f'wrote {write_all()} icon files into {len(ICONS)} folders')
    if '--preview' in sys.argv:
        out = sys.argv[sys.argv.index('--preview') + 1]
        preview(out)
        print(f'preview: {out}')
