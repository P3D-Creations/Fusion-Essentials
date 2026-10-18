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
    4. Windows can refuse to rename a running add-in's folder. Then a full copy goes to
       '.previous' and the folder's CONTENTS are swapped entry by entry, each by rename; any failure
       moves every entry back, so the folder is never part old, part new. Should putting them back
       fail too, the error names both failures and where each copy is.

ONE AT A TIME
    A check, a stage and an install each hold one lock file (exclusive), so a startup check and a
    button click can never unpack into the same '.staging' together.
"""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile

UPDATE_REPO = 'P3D-Creations/Fusion-Essentials'
API_LATEST = 'https://api.github.com/repos/{repo}/releases/latest'
USER_AGENT = 'Fusion-Essentials-updater'
TIMEOUT_S = 20
#: The asset dev/release.py publishes; any other asset is ignored.
RELEASE_ASSET = 'Fusion-Essentials-P3D.zip'
#: Entry names a release can carry: the release asset's, then the source tree's.
ENTRY_NAMES = ('Fusion-Essentials-P3D', 'Fusion-Essentials')
#: A lock file older than this is left over from a crash, and is taken over.
LOCK_STALE_S = 30 * 60


class InstallError(Exception):
    """An install that did not complete; the message says what state the add-in folder is in."""


#: Every rename of the install goes through here, so a test can fail one the way Windows does.
_rename = os.replace


# --------------------------------------------------------------------------------------------- #
# Versions
# --------------------------------------------------------------------------------------------- #
_VERSION = re.compile(r'^\s*[vV]?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$')


def parse_version(text):
    """'v1.2.3-rc1+build' -> ((1, 2, 3), 'rc1'); a release has pre-release ''. None if unreadable."""
    match = _VERSION.match(str(text or ''))
    if not match:
        return None
    return tuple(int(n) for n in match.group(1).split('.')), match.group(2) or ''


def _order_key(parsed, width):
    numbers, pre = parsed
    padded = numbers + (0,) * (width - len(numbers))
    if not pre:
        return padded, (1,)                      # a release sorts after its own pre-releases
    parts = tuple((0, int(p)) if p.isdigit() else (1, p.lower())
                  for p in re.findall(r'\d+|[A-Za-z]+', pre))
    return padded, (0, parts)


def is_newer(remote, local):
    """Whether 'remote' is strictly newer than 'local' (missing parts count as 0; 1.2.3-rc1 is
    older than 1.2.3). An unreadable 'local' is unknown, so any release is newer; an unreadable
    'remote' raises ValueError, since nothing can be said about it."""
    r = parse_version(remote)
    if r is None:
        raise ValueError(f'the release version {remote!r} is not a version number')
    l = parse_version(local)
    if l is None:
        return True
    width = max(len(r[0]), len(l[0]))
    return _order_key(r, width) > _order_key(l, width)


def find_manifest(root, names=None):
    """The add-in's .manifest in 'root' by exact name, or ''.

    'names' are tried in order; by default the folder's own name, then ENTRY_NAMES.
    """
    if names is None:
        names = (os.path.basename(os.path.normpath(root)),) + ENTRY_NAMES
    for name in names:
        path = os.path.join(root, name + '.manifest')
        if os.path.isfile(path):
            return path
    return ''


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
    urls = [a.get('browser_download_url') for a in data.get('assets') or []
            if isinstance(a, dict) and a.get('name') == RELEASE_ASSET]
    if len(urls) > 1:
        raise ValueError(f'release {tag} has {len(urls)} assets named {RELEASE_ASSET}')
    zip_url = (urls[0] if urls else '') or data.get('zipball_url') or ''
    if not zip_url:
        raise ValueError(f'release {tag} has no {RELEASE_ASSET} asset and no source zip')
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
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as e:
        raise ValueError(f'the download is not a zip archive ({e})')
    with archive:
        damaged = archive.testzip()
        if damaged is not None:
            raise ValueError(f'the update archive is damaged: {damaged!r} fails its checksum')
        for member in archive.infolist():
            target = os.path.abspath(os.path.join(root, member.filename))
            if target != root and not target.startswith(root + os.sep):
                raise ValueError(f'unsafe path in update archive: {member.filename!r}')
        archive.extractall(root)


def find_addin_root(tree):
    """The folder in an unpacked release that holds the add-in (commands/ beside a .manifest)."""
    for current, dirs, _files in os.walk(tree):
        if 'commands' in dirs and find_manifest(current, ENTRY_NAMES):
            return current
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != '__MACOSX']
    return ''


def match_entry_names(addin_root, folder_name):
    """Rename the entry <name>.py/.manifest to <folder_name>.py/.manifest (Fusion requires it)."""
    manifest = find_manifest(addin_root, (folder_name,) + ENTRY_NAMES)
    if not manifest:
        raise ValueError(f'no {" or ".join(n + ".manifest" for n in ENTRY_NAMES)} in {addin_root}')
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
    """Replace the install with its prepared '.staging' twin; keep the replaced one as '.previous'.

    Returns the '.previous' path. Raises InstallError whose message says what state the add-in
    folder was left in, naming the folder.
    """
    install_dir = os.path.abspath(install_dir.rstrip('/\\'))
    staging, previous = install_dir + '.staging', install_dir + '.previous'
    if not os.path.isdir(staging):
        raise InstallError(f'Nothing is staged at {staging}. Nothing was changed.')
    if os.path.lexists(previous):
        try:
            shutil.rmtree(previous)
        except OSError as e:
            raise InstallError(f'The backup folder {previous} could not be cleared ({e}). Nothing '
                               'was changed.')
    try:
        _rename(install_dir, previous)
    except PermissionError:
        return _swap_contents(install_dir, staging, previous)
    except OSError as e:
        raise InstallError(f'{install_dir} could not be moved aside ({e}). Nothing was changed.')
    try:
        _rename(staging, install_dir)
    except OSError as e:
        try:
            _rename(previous, install_dir)
        except OSError as back:
            raise InstallError(
                f'The new version could not be moved into place ({e}), and putting the installed '
                f'version back also failed ({back}). The add-in folder {install_dir} is missing; '
                f'the installed version is at {previous}. Rename it back to restore it.')
        raise InstallError(f'The new version could not be moved into place ({e}). The installed '
                           f'version was put back at {install_dir}.')
    return previous


def _swap_contents(install_dir, staging, previous):
    """Swap the entries inside a folder that cannot be renamed; all or nothing. Returns 'previous'.

    A full copy goes to 'previous' first. Every live entry moves to '.outgoing' and every staged
    entry moves in, each by rename, so entries the release dropped are gone. On a failure every
    moved entry goes back; a failed put-back raises with both errors and where each copy is.
    """
    try:
        shutil.copytree(install_dir, previous, symlinks=True,
                        ignore=shutil.ignore_patterns('__pycache__'))
    except (OSError, shutil.Error) as e:
        shutil.rmtree(previous, ignore_errors=True)
        raise InstallError(f'{install_dir} is in use and a backup copy of it could not be made '
                           f'({e}). Nothing was changed.')
    outgoing = install_dir + '.outgoing'
    shutil.rmtree(outgoing, ignore_errors=True)
    moved_out, moved_in = [], []
    try:
        os.makedirs(outgoing)
        for name in sorted(os.listdir(install_dir)):
            _rename(os.path.join(install_dir, name), os.path.join(outgoing, name))
            moved_out.append(name)
        for name in sorted(os.listdir(staging)):
            _rename(os.path.join(staging, name), os.path.join(install_dir, name))
            moved_in.append(name)
    except OSError as e:
        try:
            for name in reversed(moved_in):
                _rename(os.path.join(install_dir, name), os.path.join(staging, name))
            for name in reversed(moved_out):
                _rename(os.path.join(outgoing, name), os.path.join(install_dir, name))
        except OSError as back:
            raise InstallError(
                f'The new version could not be moved into {install_dir} ({e}), and putting the '
                f'installed files back also failed ({back}). That folder may be incomplete. A full '
                f'copy of the installed version is at {previous}; the files moved out are in '
                f'{outgoing}.')
        shutil.rmtree(outgoing, ignore_errors=True)
        raise InstallError(f'The new version could not be moved into {install_dir} ({e}). The '
                           'installed files were put back, so nothing was changed.')
    shutil.rmtree(outgoing, ignore_errors=True)
    shutil.rmtree(staging, ignore_errors=True)
    return previous


# --------------------------------------------------------------------------------------------- #
# The lock and the state file
# --------------------------------------------------------------------------------------------- #
@contextlib.contextmanager
def exclusive(lock_path, stale_after=LOCK_STALE_S):
    """Hold 'lock_path' for one check or install; yields False when someone else holds it.

    Created with O_EXCL, so two threads, or two loaded copies of the add-in, cannot both hold it.
    A lock file older than 'stale_after' seconds is left from a crash and is taken over.
    """
    held = _acquire(lock_path, stale_after)
    try:
        yield held
    finally:
        if held:
            try:
                os.remove(lock_path)
            except OSError:
                pass


def _acquire(lock_path, stale_after):
    for _attempt in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(lock_path)
            except OSError:
                continue                        # released between the two calls; try again
            if age < stale_after:
                return False
            try:
                os.remove(lock_path)
            except OSError:
                return False
            continue
        with os.fdopen(fd, 'w') as f:
            f.write(str(os.getpid()))
        return True
    return False


_STATE_LOCK = threading.Lock()


def load_state(path):
    """The JSON state file as a dict; {} when it is missing or unreadable."""
    try:
        with open(path, encoding='utf-8') as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path, **changes):
    """Merge 'changes' into the state file: one lock, temp file, then replace. Returns '' when
    written, else the reason it was not (the file on disk is then unchanged)."""
    with _STATE_LOCK:
        state = load_state(path)
        state.update(changes)
        temp = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'
        try:
            with open(temp, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
            os.replace(temp, path)
        except (OSError, TypeError, ValueError) as e:
            try:
                os.remove(temp)
            except OSError:
                pass
            return f'{path} could not be written ({e})'
    return ''


def is_due(state, every_s, now):
    """Whether a startup check is due. A missing, unreadable or future last_check counts as never."""
    try:
        last = float(state.get('last_check'))
    except (TypeError, ValueError):
        return True
    if last != last or last > now:              # NaN, or a clock that was set back
        return True
    return now - last >= every_s
