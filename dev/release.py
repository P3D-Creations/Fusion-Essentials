# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Build (and optionally publish) a Fusion-Essentials release that the installers and updater use.

    python3 dev/release.py                 # build dist/Fusion-Essentials-P3D.zip only (dry run)
    python3 dev/release.py --publish       # also tag v<version> and create the GitHub release

The version is the manifest's "version" - bump it first. The zip holds one folder,
Fusion-Essentials-P3D/, with the entry .py/.manifest already named to match, built from the
COMMITTED tree (git archive), so uncommitted edits never ship. Developer-only folders (tests, dev,
research, .claude) are left out. The installers download the asset by this exact name from the
"latest" release, and the add-in's updater compares its own manifest version with the release tag.
"""

import io
import json
import os
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = 'Fusion-Essentials-P3D'
ENTRY = 'Fusion-Essentials'
REPO = 'P3D-Creations/Fusion-Essentials'
EXCLUDE_PREFIXES = ('tests/', 'dev/', 'research/', '.claude/', '.codex/', '.github/', 'plans/')


def run(*args, capture=True):
    return subprocess.run(args, cwd=ROOT, check=True, capture_output=capture, text=True).stdout


def version():
    with open(os.path.join(ROOT, f'{ENTRY}.manifest'), encoding='utf-8-sig') as f:
        value = json.load(f).get('version', '')
    if not value:
        sys.exit('The manifest has no "version" - set one before releasing.')
    return value


def build():
    if run('git', 'status', '--porcelain', '--untracked-files=no').strip():
        print('Note: uncommitted changes are NOT included - the zip is built from HEAD.')
    archive = subprocess.run(['git', 'archive', '--format=zip', 'HEAD'], cwd=ROOT, check=True,
                             capture_output=True).stdout
    os.makedirs(os.path.join(ROOT, 'dist'), exist_ok=True)
    out = os.path.join(ROOT, 'dist', f'{NAME}.zip')
    with zipfile.ZipFile(io.BytesIO(archive)) as source, \
            zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            path = item.filename
            if item.is_dir() or path.startswith(EXCLUDE_PREFIXES):
                continue
            if path in (f'{ENTRY}.py', f'{ENTRY}.manifest'):
                path = NAME + os.path.splitext(path)[1]
            info = zipfile.ZipInfo(f'{NAME}/{path}', date_time=item.date_time)
            info.external_attr = item.external_attr
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, source.read(item))
    return out


def publish(zip_path, tag):
    if run('git', 'tag', '--list', tag).strip():
        sys.exit(f'{tag} already exists - bump the manifest version first.')
    run('git', 'tag', '-a', tag, '-m', f'Fusion-Essentials {tag}', capture=False)
    run('git', 'push', 'origin', tag, capture=False)
    run('gh', 'release', 'create', tag, zip_path, '--repo', REPO, '--title', f'Fusion-Essentials {tag}',
        '--generate-notes', capture=False)


if __name__ == '__main__':
    tag = 'v' + version()
    path = build()
    print(f'Built {path} for {tag}')
    if '--publish' in sys.argv:
        publish(path, tag)
        print(f'Published {tag}: https://github.com/{REPO}/releases/tag/{tag}')
    else:
        print('Dry run - add --publish to tag and create the GitHub release.')
