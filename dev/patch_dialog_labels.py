#!/usr/bin/env python3
"""Relabel Fusion's operation-dialog buttons for Tool Sync: status | apply | restore [app or Contents path].

Without a path, the pre-production app link is used, then the production one. Quit Fusion before
`apply` or `restore`; a running Fusion keeps the old libraries until it restarts.
"""

import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_dialog_labels():
    path = os.path.join(os.path.dirname(HERE), 'commands', 'updateTools', 'dialog_labels.py')
    spec = importlib.util.spec_from_file_location('dialog_labels', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dialog_labels = _load_dialog_labels()

WEBDEPLOY = os.path.expanduser('~/Library/Application Support/Autodesk/webdeploy')
APP_LINKS = (os.path.join(WEBDEPLOY, 'pre-production', 'Autodesk Fusion.app'),
             os.path.join(WEBDEPLOY, 'production', 'Autodesk Fusion.app'))


def _root(argument):
    candidates = [argument] if argument else [p for p in APP_LINKS if os.path.exists(p)]
    for candidate in candidates:
        real = os.path.realpath(candidate)
        contents = real if os.path.basename(real) == 'Contents' else os.path.join(real, 'Contents')
        if os.path.isdir(os.path.join(contents, dialog_labels.LIBRARY_FOLDER)):
            return contents
    sys.exit(f'No Fusion app found at {candidates or APP_LINKS}')


def main(argv):
    if len(argv) < 2 or argv[1] not in ('status', 'apply', 'restore'):
        sys.exit(__doc__)
    root = _root(argv[2] if len(argv) > 2 else None)
    action = {'status': dialog_labels.status, 'apply': dialog_labels.apply,
              'restore': dialog_labels.restore}[argv[1]]
    report = action(root)
    report['build'] = dialog_labels.build_id(root)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main(sys.argv)
