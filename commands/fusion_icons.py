# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Borrow one of Fusion's OWN toolbar icons, from the running install, by its resource name.

Some commands do the same kind of thing as a native Fusion tool and read best wearing that tool's
icon (Surface Offset wears Surface > Offset). Autodesk's artwork is not ours to redistribute, so it is
never copied into this repository: the icon folder is located inside the installed Fusion each time
the add-in starts. Fusion updates move that folder (the install path carries a build hash), which is
why it is resolved at runtime and never stored.

When the folder cannot be found - a new Fusion layout, another OS's layout not seen yet - the
caller's bundled icon is used instead, so a missing native icon never costs the command its button.
"""

import os

# Inside an install, Fusion's own command icons live under <app>/<this>/<resource name>.
_FUSION_UI_RESOURCES = os.path.join('Applications', 'Fusion', 'Fusion', 'UI', 'FusionUI', 'Resources')


def _install_roots():
    """Candidate install roots, derived from where the running adsk package was loaded from."""
    # adsk is a namespace package (no __file__ of its own), so locate it through adsk.core.
    try:
        import adsk.core
        here = os.path.dirname(os.path.abspath(adsk.core.__file__))
    except Exception:
        return []
    roots = []
    # macOS: <...>/Autodesk Fusion.app/Contents/Api/Python/packages/adsk -> <...>/Contents/Libraries
    # Windows: <...>/webdeploy/<channel>/<hash>/Api/Python/packages/adsk -> <...>/<hash>
    probe = here
    for _ in range(6):
        probe = os.path.dirname(probe)
        roots.append(os.path.join(probe, 'Libraries'))
        roots.append(probe)
    return roots


def native_icon_folder(resource_name, fallback):
    """Fusion's own icon folder for 'resource_name' (e.g. 'surface/offset'), else 'fallback'."""
    parts = resource_name.split('/')
    for root in _install_roots():
        folder = os.path.join(root, _FUSION_UI_RESOURCES, *parts)
        try:
            if os.path.isdir(folder) and any(n.startswith('16x16') for n in os.listdir(folder)):
                return folder + os.sep
        except OSError:
            continue
    return fallback


# ---------------------------------------------------------------------------------------------
# Native icon + our badge, composited at startup
# ---------------------------------------------------------------------------------------------
#: Fusion's theme tokens, and the native file each falls back to when a theme has no SVG of its own.
_THEMES = ('normal', 'light_gray', 'dark_blue', 'dark_gray')
_SIZES = (16, 32, 64)
#: How much of the canvas the native icon keeps, so the badge sits in its lower-right corner.
_BASE_SCALE = 0.82


def _native_svg(folder, theme):
    """Fusion's 32px SVG for 'theme' in 'folder' (falling back to a neighbouring theme), or ''."""
    # Nearest neighbour first: a dark theme borrows the other dark theme's drawing, a light one the
    # plain or light drawing - never light art on a dark toolbar if a dark one exists.
    neighbours = {'normal': ['32x32.svg', '32x32-light_gray.svg'],
                  'light_gray': ['32x32.svg', '32x32-normal.svg'],
                  'dark_blue': ['32x32-dark_gray.svg', '32x32-dark.svg', '32x32.svg'],
                  'dark_gray': ['32x32-dark_blue.svg', '32x32-dark.svg', '32x32.svg']}
    names = [f'32x32-{theme}.svg'] + neighbours.get(theme, ['32x32.svg'])
    for name in names:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            with open(path, encoding='utf-8') as f:
                return f.read()
    return ''


def _inner(svg):
    import re
    return re.sub(r'^.*?<svg[^>]*>|</svg>\s*$', '', svg.strip(), flags=re.S)


def _view_box(svg):
    """(x, y, width) of an SVG's viewBox, else its width attribute, else 32."""
    import re
    match = re.search(r'viewBox="\s*([-\d.]+)[ ,]+([-\d.]+)[ ,]+([\d.]+)', svg)
    if match:
        return float(match.group(1)), float(match.group(2)), float(match.group(3))
    width = re.search(r'\swidth="([\d.]+)', svg)
    return 0.0, 0.0, float(width.group(1)) if width else 32.0


def compose_badged(native_svg, overlay_svg, size):
    """One SVG: the native icon shrunk toward the top-left, our badge (256 grid) over its corner.

    Ids inside the native drawing (clip paths, gradients) are prefixed so they cannot collide with
    anything in the overlay.
    """
    import re
    x, y, width = _view_box(native_svg)
    body = _inner(native_svg)
    # Only a real id attribute: data-id= and other hyphenated names are left alone.
    body = re.sub(r'(?<![\w:-])id="([^"]+)"', r'id="fe_n_\1"', body)
    body = re.sub(r'url\(#([^)]+)\)', r'url(#fe_n_\1)', body)
    body = re.sub(r'href="#([^"]+)"', r'href="#fe_n_\1"', body)
    scale = 256.0 / (width or 32.0) * _BASE_SCALE
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
            f'viewBox="0 0 256 256"><g transform="scale({scale:.4f}) translate({-x:g},{-y:g})">'
            f'{body}</g>{_inner(overlay_svg)}</svg>\n')


def native_badged_icon(resource_name, overlay_folder, cache_dir, fallback):
    """Fusion's own icon for 'resource_name' with our badge over it, written to 'cache_dir'.

    The composite is built from the RUNNING install each start (so it follows Fusion updates and no
    Autodesk artwork is ever stored in this repo) into a per-user cache folder. Any problem - the
    native icon not found, an unreadable file - returns 'fallback', the bundled icon.
    """
    native = native_icon_folder(resource_name, '')
    if not native:
        return fallback
    try:
        os.makedirs(cache_dir, exist_ok=True)
        for theme in _THEMES:
            base = _native_svg(native, theme)
            overlay_path = os.path.join(overlay_folder, f'32x32-{theme}.svg')
            if not base or not os.path.isfile(overlay_path):
                return fallback
            with open(overlay_path, encoding='utf-8') as f:
                overlay = f.read()
            for size in _SIZES:
                with open(os.path.join(cache_dir, f'{size}x{size}-{theme}.svg'), 'w',
                          encoding='utf-8') as f:
                    f.write(compose_badged(base, overlay, size))
    except (OSError, UnicodeDecodeError, ValueError):
        return fallback
    return cache_dir.rstrip('/\\') + os.sep
