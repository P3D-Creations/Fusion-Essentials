"""Load the Backup Manager's adsk-free modules for testing, outside Fusion.

commands/backupManager/ is a package inside the add-in, and its pure modules use relative imports
(``from . import paths``). Importing one by file path alone would break those. This installs a
synthetic package whose __path__ points at the real directory, so the normal import machinery
resolves the relative imports to the real sibling modules.

Only the adsk-free modules are loadable this way - entry/scheduler/doc_export/restore import adsk and
belong to the live add-in, not to this suite.
"""

import importlib.util
import os
import sys
import types

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BACKUP_DIR = os.path.join(REPO_ROOT, 'commands', 'backupManager')

#: Deliberately not 'backupManager' - a distinct name so this synthetic package can never be
#: confused with, or shadow, the real one Fusion imports.
_PKG = 'febackup'

#: Modules with no adsk dependency. Anything absent from this list is a live add-in module.
PURE_MODULES = ('paths', 'recovery_index', 'retention', 'save_policy', 'config_snapshot')


def load(name):
    """Import one Backup Manager module by name and return it, caching like a normal import."""
    if name not in PURE_MODULES:
        raise ValueError(
            f'{name!r} is not one of the adsk-free modules {PURE_MODULES} - it cannot be loaded '
            'outside Fusion'
        )

    if _PKG not in sys.modules:
        package = types.ModuleType(_PKG)
        package.__path__ = [BACKUP_DIR]
        sys.modules[_PKG] = package

    full_name = f'{_PKG}.{name}'
    if full_name in sys.modules:
        return sys.modules[full_name]

    spec = importlib.util.spec_from_file_location(full_name, os.path.join(BACKUP_DIR, f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module
