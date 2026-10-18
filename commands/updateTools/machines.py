# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Which machine a tool library belongs to, from where it lives. Pure - no adsk.

Libraries are organised by machine folder (seen live):
    hub://<Hub>/<Machine>/[<sub folders>/]<Library>.hub      e.g. hub://P3D Creations/Kern/Fraisa.hub
    cloud://<Machine>/[...]/<Library>
so the MACHINE is the first folder under the hub (or under the cloud root). A library sitting
directly in a root (local libraries, a cloud library at the top level) has no machine and no cap.

Each machine's limits are stored as settings rows keyed RPM_KEY_PREFIX + machine id, so the shared
Settings dialog can show and edit them; the machine id is the folder's url (stable, unique), the
row label is the folder's name.
"""

RPM_KEY_PREFIX = 'rpm_cap::'


def machine_of(url):
    """(machine_id, display_name) for a library url, or None when it sits in no machine folder."""
    text = str(url or '')
    scheme, sep, rest = text.partition('://')
    if not sep:
        return None
    parts = [p for p in rest.split('/') if p]
    if scheme == 'hub':
        # hub://<Hub>/<Machine>/.../<Library>: needs a machine folder AND a library below it.
        if len(parts) >= 3:
            return f'hub://{parts[0]}/{parts[1]}', parts[1]
        return None
    if scheme == 'cloud':
        if len(parts) >= 2:
            return f'cloud://{parts[0]}', parts[0]
        return None
    return None


def rpm_key(machine_id):
    return RPM_KEY_PREFIX + machine_id


def rpm_cap(settings, machine_id):
    """The machine's rpm cap from a settings dict (0 / missing / bad -> None: no cap)."""
    row = settings.get(rpm_key(machine_id)) if isinstance(settings, dict) else None
    value = row.get('default') if isinstance(row, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def rpm_row(display_name):
    """A new settings row for a machine (0 = no cap)."""
    return {'type': 'number', 'label': f'{display_name} max RPM', 'default': 0, 'min': 0,
            'max': 200000}
