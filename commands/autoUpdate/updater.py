# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Find, download, and install a newer Fusion-Essentials release. Pure Python - no adsk - so tested.

THE SOURCE OF TRUTH
    GitHub releases of UPDATE_REPO. A release's tag (v1.2.3) is compared with the "version" in the
    installed .manifest; the download is the release's .zip asset when it has one, else GitHub's
    source zipball for the tag. dev/release.py builds and publishes releases in that shape.

WHAT IS NEVER UPDATED
    A git checkout (a developer's working copy) and an install reached through a symlink. Swapping
    files under either would destroy work or update the wrong tree, so both are refused with the
    reason, and the add-in only reports that a newer release exists.

HOW AN INSTALL HAPPENS (and why it is safe to do while Fusion runs)
    1. The zip is unpacked into '<install>.staging' beside the install - never over the live tree -
       with every member checked to stay inside the staging folder (no zip-slip).
    2. The add-in's root is found in the unpacked tree (the folder holding commands/ and a
       .manifest), and its entry .py/.manifest are renamed to match the install folder's name,
       which is what Fusion requires of a scanned add-in folder.
    3. The live folder is renamed to '<install>.previous' (replacing an older one) and staging is
       renamed into place. Two renames on one volume: the add-in is never half-old, half-new.
       Python has already loaded the running code, so the swap takes effect at the next start (or
       a Reload All). '.previous' is kept so a bad release can be rolled back by hand.
"""

import io
import json
import os
import re
import shutil
import subprocess
import zipfile

UPDATE_REPO = 'P3D-Creations/Fusion-Essentials'
API_LATEST = 'https://api.github.com/repos/{repo}/releases/latest'
USER_AGENT = 'Fusion-Essentials-updater'
TIMEOUT_S = 20


# --------------------------------------------------------------------------------------------- #
# Versions
# --------------------------------------------------------------------------------------------- #
def parse_version(text):
    """'v1.2.3' / '1.2' / '2026.10.17-beta' -> (1, 2, 3) etc. Non-numeric parts are dropped."""
    numbers = re.findall(r'\d+', str(text or '').split('-')[0].split('+')[0])
    return tuple(int(n) for n in numbers) or (0,)


def is_newer(remote, local):
    """Whether version 'remote' is strictly newer than 'local' (missing parts count as 0)."""
    r, l = list(parse_version(remote)), list(parse_version(local))
    width = max(len(r), len(l))
    return r + [0] * (width - len(r)) > l + [0] * (width - len(l))


def find_manifest(root):
    """The add-in's .manifest file in 'root', or '' when there is none."""
    try:
        names = sorted(n for n in os.listdir(root) if n.endswith('.manifest'))
    except OSError:
        return ''
    return os.path.join(root, names[0]) if names else ''


def installed_version(root):
    manifest = find_manifest(root)
    if not manifest:
        return ''
    try:
        with open(manifest, encoding='utf-8-sig') as f:
            return str(json.load(f).get('version') or '')
    except (OSError, ValueError):
        return ''


# --------------------------------------------------------------------------------------------- #
# Network
# --------------------------------------------------------------------------------------------- #
def http_get(url, accept='application/octet-stream'):
    """GET 'url' and return the bytes. urllib first; curl as the fallback.

    Fusion's embedded Python does not always find the system's CA certificates, so an SSL failure in
    urllib falls back to the OS's own curl (present on macOS and on Windows 10+), which uses the
    system trust store.
    """
    headers = {'User-Agent': USER_AGENT, 'Accept': accept}
    try:
        import urllib.request
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return response.read()
    except Exception as first:
        curl = shutil.which('curl')
        if not curl:
            raise
        args = [curl, '-fsSL', '--max-time', str(TIMEOUT_S * 6)]
        for key, value in headers.items():
            args += ['-H', f'{key}: {value}']
        args.append(url)
        done = subprocess.run(args, capture_output=True, timeout=TIMEOUT_S * 7)
        if done.returncode != 0:
            raise RuntimeError(f'{first}; curl: {done.stderr.decode(errors="replace").strip()}')
        return done.stdout


def latest_release(repo=UPDATE_REPO, get=http_get):
    """{'version', 'zip_url', 'page', 'notes'} for the latest published release, or None if none."""
    try:
        raw = get(API_LATEST.format(repo=repo), accept='application/vnd.github+json')
    except Exception as e:
        if '404' in str(e):
            return None                     # the repo has no releases yet
        raise
    data = json.loads(raw.decode('utf-8'))
    tag = data.get('tag_name') or ''
    if not tag:
        return None
    assets = [a for a in data.get('assets') or [] if str(a.get('name', '')).lower().endswith('.zip')]
    zip_url = assets[0]['browser_download_url'] if assets else data.get('zipball_url')
    return {'version': tag.lstrip('vV'), 'zip_url': zip_url, 'page': data.get('html_url', ''),
            'notes': (data.get('body') or '').strip()}


# --------------------------------------------------------------------------------------------- #
# Installing
# --------------------------------------------------------------------------------------------- #
def self_update_blocker(install_dir):
    """Why this install must not be replaced in place, or '' when it can be."""
    if os.path.islink(install_dir.rstrip('/\\')):
        return f'{install_dir} is a symlink (a development setup) - update it with git instead.'
    if os.path.exists(os.path.join(install_dir, '.git')):
        return f'{install_dir} is a git checkout - update it with git pull instead.'
    parent = os.path.dirname(os.path.abspath(install_dir.rstrip('/\\')))
    if not os.access(parent, os.W_OK):
        return f'{parent} is not writable, so the add-in cannot replace itself.'
    return ''


def safe_extract(zip_bytes, dest):
    """Unpack a zip into 'dest', refusing any member that would land outside it."""
    root = os.path.abspath(dest)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        for member in archive.infolist():
            target = os.path.abspath(os.path.join(root, member.filename))
            if target != root and not target.startswith(root + os.sep):
                raise ValueError(f'unsafe path in update archive: {member.filename!r}')
        archive.extractall(root)


def find_addin_root(tree):
    """The folder in an unpacked release that holds the add-in (commands/ beside a .manifest)."""
    for current, dirs, _files in os.walk(tree):
        if 'commands' in dirs and find_manifest(current):
            return current
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != '__MACOSX']
    return ''


def match_entry_names(addin_root, folder_name):
    """Rename the entry <name>.py/.manifest to <folder_name>.py/.manifest (Fusion requires it)."""
    manifest = find_manifest(addin_root)
    if not manifest:
        raise ValueError(f'no .manifest in {addin_root}')
    old = os.path.splitext(os.path.basename(manifest))[0]
    if old == folder_name:
        return
    for ext in ('.py', '.manifest'):
        source = os.path.join(addin_root, old + ext)
        if os.path.exists(source):
            os.replace(source, os.path.join(addin_root, folder_name + ext))


def stage(zip_bytes, install_dir):
    """Unpack a release beside the install and prepare it. Returns the staged add-in folder."""
    install_dir = os.path.abspath(install_dir.rstrip('/\\'))
    staging = install_dir + '.staging'
    if os.path.exists(staging):
        shutil.rmtree(staging)
    unpack = staging + '.unpack'
    if os.path.exists(unpack):
        shutil.rmtree(unpack)
    os.makedirs(unpack)
    try:
        safe_extract(zip_bytes, unpack)
        root = find_addin_root(unpack)
        if not root:
            raise ValueError('the update archive does not contain the add-in')
        os.replace(root, staging)
    finally:
        shutil.rmtree(unpack, ignore_errors=True)
    match_entry_names(staging, os.path.basename(install_dir))
    return staging


def swap_in(install_dir):
    """Replace the install with its prepared '.staging' twin; keep the old one as '.previous'."""
    install_dir = os.path.abspath(install_dir.rstrip('/\\'))
    staging, previous = install_dir + '.staging', install_dir + '.previous'
    if not os.path.isdir(staging):
        raise ValueError(f'nothing staged at {staging}')
    if os.path.exists(previous):
        shutil.rmtree(previous)
    try:
        os.replace(install_dir, previous)
    except PermissionError:
        # Windows can refuse to rename the folder of a running add-in. Keep a copy of the old
        # files, then copy the new ones over the live tree instead (a file Fusion holds open is
        # the only thing that can stop this, and it raises rather than half-copying silently).
        shutil.copytree(install_dir, previous, ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(staging, install_dir, dirs_exist_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
        return previous
    try:
        os.replace(staging, install_dir)
    except Exception:
        os.replace(previous, install_dir)          # put the working copy back
        raise
    return previous
