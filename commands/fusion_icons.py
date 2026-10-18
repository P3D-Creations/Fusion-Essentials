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
    try:
        import adsk
        here = os.path.dirname(os.path.abspath(adsk.__file__))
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
        if os.path.isdir(folder) and any(n.startswith('16x16') for n in os.listdir(folder)):
            return folder + os.sep
    return fallback
