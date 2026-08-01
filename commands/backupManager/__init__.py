"""Backup Manager: snapshot/restore Fusion's own configuration, and archive autosave recovery files.

Split so the parts that can be reasoned about without Fusion running are testable without Fusion
running. Modules that import ``adsk`` are marked (*) - everything else is pure Python over paths,
XML, JSON and policy, and is covered by tests/unit/test_backup_*.py.

    paths.py           where Fusion keeps each kind of config, and what belongs in a snapshot
    config_snapshot.py take/restore a snapshot of those files
    recovery_index.py  parse Fusion's CrashRecovery manifest + the ._xx sidecars into identities
    retention.py       which archived autosaves to keep, which to prune
    save_policy.py     decide whether a document is due a forced save (the decision only)
    entry.py        (*) command registration, settings, event wiring, and the Fusion-side actions
    scheduler.py    (*) the periodic worker thread and its main-thread hand-off
    doc_export.py   (*) local .f3d export mirroring the cloud folder structure
    restore.py      (*) putting an archived autosave back, with identity confirmation first
"""
