# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Which archived autosaves to keep, and which to prune.

Pure: takes records, returns a plan. Deleting is the caller's job, and it deletes ONLY what the plan
names - so the "what should go" decision is fully testable and can be shown to the user before a
single file is removed.

RETENTION IS PER DOCUMENT, NOT PER ARCHIVE
    "Keep 5 versions" means five per document lineage, not five in total. A busy day on one part
    must never evict the only archived copy of a different part. Grouping is by lineage URN because
    that is the only stable document identity - names repeat (see recovery_index.py).

THE SAFETY RULES, AND WHY EACH EXISTS
    - KEEP_ALL (0) means indefinite; nothing is ever pruned. This is the default.
    - The newest archive of a lineage is never pruned, whatever the limit says. A limit of 1 that
      also deleted the last copy would silently turn a backup feature into a delete feature.
    - Archives whose lineage is unknown are never pruned. An unidentified archive cannot be grouped,
      so it cannot be shown to be redundant, so it stays - the cost is disk, the alternative is
      losing the one file nobody could identify.
    - Ties in timestamp are broken by archive path so the plan is deterministic; an arbitrary
      ordering would make "which one got deleted" unreproducible.
"""

from collections import namedtuple
from datetime import datetime

#: Sentinel for "keep every version forever" - the default, and what a user picks for indefinite.
KEEP_ALL = 0

ArchivedAutosave = namedtuple(
    'ArchivedAutosave',
    'archive_path lineage_urn document_name saved_time version_number size_bytes',
)
ArchivedAutosave.__doc__ = """One autosave already copied into the backup location.

archive_path    where the copy lives (the thing a prune would delete)
lineage_urn     the document it belongs to, or None when identity could not be established
document_name   display name at archive time, for the UI only - never used for grouping
saved_time      datetime the autosave was taken, or None
version_number  the cloud version the document was on, or None
size_bytes      size on disk, for reporting how much a prune would reclaim
"""

RetentionPlan = namedtuple('RetentionPlan', 'keep prune bytes_reclaimed reason')
RetentionPlan.__doc__ = """The decision: which archives stay, which go, and why.

keep / prune     lists of ArchivedAutosave
bytes_reclaimed  total size of everything in 'prune'
reason           one line describing the policy that produced this plan
"""


def normalize_keep_versions(value) -> int:
    """Coerce a settings value to a version limit; anything unusable means KEEP_ALL.

    Falling back to KEEP_ALL rather than a number is deliberate: if the setting cannot be read, the
    safe failure is to delete nothing.
    """
    if value is None:
        return KEEP_ALL
    text = str(value).strip().lower()
    if text in ('', 'all', 'indefinite', 'indefinitely', 'keep all', 'unlimited', 'forever'):
        return KEEP_ALL
    try:
        number = int(float(text))
    except (TypeError, ValueError):
        return KEEP_ALL
    return number if number > 0 else KEEP_ALL


def group_by_document(entries) -> dict:
    """Group archives by lineage URN, newest first within each group.

    Archives with no lineage are collected under the None key so the caller can report them; they
    are never candidates for pruning.
    """
    groups = {}
    for entry in entries:
        groups.setdefault(entry.lineage_urn or None, []).append(entry)
    for group in groups.values():
        group.sort(key=_sort_key, reverse=True)
    return groups


def plan_retention(entries, keep_versions) -> RetentionPlan:
    """Decide which archived autosaves to keep and which to prune.

    keep_versions is the number of versions to retain PER DOCUMENT; KEEP_ALL keeps everything.
    Returns the full partition - the caller shows it, then deletes exactly plan.prune.
    """
    limit = normalize_keep_versions(keep_versions)
    entries = list(entries)

    if limit == KEEP_ALL:
        return RetentionPlan(
            keep=sorted(entries, key=_sort_key, reverse=True),
            prune=[],
            bytes_reclaimed=0,
            reason='keeping every archived autosave indefinitely - nothing is pruned',
        )

    keep, prune = [], []
    for lineage, group in group_by_document(entries).items():
        if lineage is None:
            # Unidentifiable: cannot be shown redundant, so it is never pruned.
            keep.extend(group)
            continue
        keep.extend(group[:limit])
        prune.extend(group[limit:])

    keep.sort(key=_sort_key, reverse=True)
    prune.sort(key=_sort_key, reverse=True)
    reclaimed = sum(entry.size_bytes or 0 for entry in prune)

    unidentified = len(group_by_document(entries).get(None, []))
    note = ''
    if unidentified:
        note = f'; {unidentified} archive(s) with no document identity were kept regardless'
    return RetentionPlan(
        keep=keep,
        prune=prune,
        bytes_reclaimed=reclaimed,
        reason=f'keeping the newest {limit} version(s) of each document{note}',
    )


def _sort_key(entry):
    """Newest first, deterministic on ties.

    A missing timestamp sorts oldest (it is the least trustworthy record), and the archive path
    breaks exact ties so two archives from the same second always prune in the same order.
    """
    return (entry.saved_time or datetime.min, entry.archive_path or '')
