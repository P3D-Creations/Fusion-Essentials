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

TWO MODES
    COUNT   keep the newest N versions of each document, whatever their age.
    TIERED  "Auto": grandfather-father-son thinning by AGE, so recent work is dense and old work is
            sparse but never gone. Four configurable knobs, each a band of age:
                keep_all_days   every copy younger than this is kept, no thinning at all (3)
                month_copies    copies kept in the keep_all_days..30 day band (8)
                year_copies     copies kept in the 30..365 day band (2)
                forever_copies  copies kept beyond 365 days, forever (4)
            Within a band the band is cut into 'budget' equal-width slices of age and the NEWEST
            copy of each occupied slice survives. That is what makes it thinning rather than
            truncation: ten copies taken in one busy hour collapse to one, while ten copies spread
            over ten days keep their spread.

THE SAFETY RULES, AND WHY EACH EXISTS
    - KEEP_ALL (0) means indefinite; nothing is ever pruned.
    - The newest MIN_ALWAYS_KEPT (3) archives of a lineage survive EVERY age rule. History must
      never be emptied by the calendar: if the newest copy turns out to be corrupt the user needs a
      previous one to fall back to, and one fallback is not enough to survive a bad file.
    - The newest archive of a lineage is never pruned, whatever the limit says. A limit of 1 that
      also deleted the last copy would silently turn a backup feature into a delete feature.
    - The OLDEST archive in the forever band is always kept - "forever" that can drop the historical
      anchor is not forever.
    - Archives whose lineage is unknown are never pruned. An unidentified archive cannot be grouped,
      so it cannot be shown to be redundant, so it stays - the cost is disk, the alternative is
      losing the one file nobody could identify.
    - An archive with no timestamp cannot be aged, so the tiered policy keeps it rather than
      guessing which band it belongs to.
    - Ties in timestamp are broken by archive path so the plan is deterministic; an arbitrary
      ordering would make "which one got deleted" unreproducible.

EVERY DECISION CARRIES ITS REASON
    The plan returns a RetentionDecision per archive, so the caller logs WHY each file went - a
    delete with no stated reason is indistinguishable from a bug.
"""

from collections import namedtuple
from datetime import datetime

#: Sentinel for "keep every version forever" - what a user picks for indefinite.
KEEP_ALL = 0

#: Sentinel for the age-tiered (grandfather-father-son) policy, selected as 'auto' in the settings.
KEEP_TIERED = 'tiered'

#: Band edges, in days. Calendar months/years vary; retention does not need them to.
MONTH_DAYS = 30.0
YEAR_DAYS = 365.0

#: The floor no age rule may cross: this many newest copies of a document always survive. Three,
#: not one, because the reason to reach for a backup is usually that the newest file is bad.
MIN_ALWAYS_KEPT = 3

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

RetentionPlan = namedtuple('RetentionPlan', 'keep prune bytes_reclaimed reason decisions')
RetentionPlan.__new__.__defaults__ = ((),)
RetentionPlan.__doc__ = """The decision: which archives stay, which go, and why.

keep / prune     lists of ArchivedAutosave
bytes_reclaimed  total size of everything in 'prune'
reason           one line describing the policy that produced this plan
decisions        one RetentionDecision per archive, so every delete can be logged with its reason
"""

RetentionDecision = namedtuple('RetentionDecision', 'archive_path keep reason')
RetentionDecision.__doc__ = """Why one archive was kept or pruned.

archive_path  the archive the decision is about
keep          True if it stays
reason        a single ASCII line naming the rule that decided it
"""

TieredPolicy = namedtuple(
    'TieredPolicy', 'keep_all_days month_copies year_copies forever_copies always_keep')
TieredPolicy.__doc__ = """The four age knobs of the tiered policy, plus the safety floor.

keep_all_days   nothing younger than this many days is ever thinned
month_copies    copies kept in the keep_all_days..30 day band
year_copies     copies kept in the 30..365 day band
forever_copies  copies kept beyond 365 days
always_keep     newest copies of a document that survive every age rule (never below MIN_ALWAYS_KEPT)
"""

#: Sensible out-of-the-box thinning: a dense 3 days, ~2/week for the first month, ~1/6 months for
#: the first year, then 4 milestones kept forever.
DEFAULT_TIERED_POLICY = TieredPolicy(
    keep_all_days=3.0, month_copies=8, year_copies=2, forever_copies=4,
    always_keep=MIN_ALWAYS_KEPT)


def normalize_keep_versions(value):
    """Coerce a settings value to KEEP_ALL, KEEP_TIERED, or a positive integer limit.

    Falling back to KEEP_ALL rather than a number is deliberate: if the setting cannot be read, the
    safe failure is to delete nothing.
    """
    if value is None:
        return KEEP_ALL
    text = str(value).strip().lower()
    if text in ('', 'all', 'indefinite', 'indefinitely', 'keep all', 'unlimited', 'forever'):
        return KEEP_ALL
    if text in ('auto', 'tiered', 'auto (tiered)', 'automatic'):
        return KEEP_TIERED
    try:
        number = int(float(text))
    except (TypeError, ValueError):
        return KEEP_ALL
    return number if number > 0 else KEEP_ALL


def normalize_tiered_policy(value) -> TieredPolicy:
    """Coerce a TieredPolicy, a dict, or None into a usable TieredPolicy.

    Each knob falls back to its default INDEPENDENTLY: one unreadable value must not silently
    re-tune the other three. always_keep is clamped up to MIN_ALWAYS_KEPT - the safety floor is not
    something a settings value is allowed to lower.
    """
    if value is None:
        source = {}
    elif isinstance(value, TieredPolicy):
        source = value._asdict()
    elif isinstance(value, dict):
        source = value
    else:
        source = {}

    default = DEFAULT_TIERED_POLICY
    return TieredPolicy(
        keep_all_days=_positive_float(source.get('keep_all_days'), default.keep_all_days),
        month_copies=_budget(source.get('month_copies'), default.month_copies),
        year_copies=_budget(source.get('year_copies'), default.year_copies),
        forever_copies=_budget(source.get('forever_copies'), default.forever_copies),
        always_keep=max(MIN_ALWAYS_KEPT,
                        _budget(source.get('always_keep'), default.always_keep)),
    )


def _positive_float(value, fallback) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    return number if number >= 0 else float(fallback)


def _budget(value, fallback) -> int:
    """A per-band copy budget: a non-negative int, or the default when the value is unusable.

    Zero is legal and means "keep nothing in this band" - the safety floor and the never-prune rules
    still apply on top, so a zero band can still leave copies standing.
    """
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return int(fallback)
    return number if number >= 0 else int(fallback)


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


def plan_retention(entries, keep_versions, policy=None, now=None) -> RetentionPlan:
    """Decide which archived autosaves to keep and which to prune.

    keep_versions is KEEP_ALL (keep everything), KEEP_TIERED / 'auto' (age-tiered thinning, tuned by
    'policy'), or a number of versions to retain PER DOCUMENT. 'now' is the reference time for the
    tiered mode and is injectable so the decision is testable without waiting for the calendar.

    Returns the full partition - the caller shows it, then deletes exactly plan.prune, logging each
    delete with its matching decision reason.
    """
    limit = normalize_keep_versions(keep_versions)
    entries = list(entries)

    if limit == KEEP_ALL:
        return RetentionPlan(
            keep=sorted(entries, key=_sort_key, reverse=True),
            prune=[],
            bytes_reclaimed=0,
            reason='keeping every archived autosave indefinitely - nothing is pruned',
            decisions=tuple(RetentionDecision(entry.archive_path, True,
                                              'retention is set to keep everything')
                            for entry in sorted(entries, key=_sort_key, reverse=True)),
        )

    if limit == KEEP_TIERED:
        return _plan_tiered(entries, normalize_tiered_policy(policy), now or datetime.now())

    keep, prune, decisions = [], [], []
    for lineage, group in group_by_document(entries).items():
        if lineage is None:
            # Unidentifiable: cannot be shown redundant, so it is never pruned.
            keep.extend(group)
            decisions.extend(_decide(item, True, 'no document identity - cannot be shown redundant')
                             for item in group)
            continue
        for rank, item in enumerate(group):
            if rank < limit:
                keep.append(item)
                decisions.append(_decide(
                    item, True, f'version {rank + 1} of the newest {limit} kept per document'))
            else:
                prune.append(item)
                decisions.append(_decide(
                    item, False,
                    f'version {rank + 1} of this document - older than the newest {limit} kept'))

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
        decisions=tuple(decisions),
    )


def _plan_tiered(entries, policy, now) -> RetentionPlan:
    """The age-tiered plan: dense recent history, thinned old history, a floor under both."""
    keep, prune, decisions = [], [], []
    for lineage, group in group_by_document(entries).items():
        if lineage is None:
            keep.extend(group)
            decisions.extend(_decide(item, True, 'no document identity - cannot be shown redundant')
                             for item in group)
            continue
        for item, kept, reason in _tier_group(group, policy, now):
            (keep if kept else prune).append(item)
            decisions.append(_decide(item, kept, reason))

    keep.sort(key=_sort_key, reverse=True)
    prune.sort(key=_sort_key, reverse=True)
    unidentified = len(group_by_document(entries).get(None, []))
    note = f'; {unidentified} archive(s) with no document identity were kept regardless' \
        if unidentified else ''
    return RetentionPlan(
        keep=keep,
        prune=prune,
        bytes_reclaimed=sum(entry.size_bytes or 0 for entry in prune),
        reason=(f'auto (tiered): every copy for {_days(policy.keep_all_days)} days, then '
                f'{policy.month_copies} per month, then {policy.year_copies} per year, then '
                f'{policy.forever_copies} forever; the newest {policy.always_keep} always '
                f'survive{note}'),
        decisions=tuple(decisions),
    )


def _tier_group(group, policy, now):
    """Decide one document's archives (newest first). Yields (entry, keep, reason) for each.

    Order of authority, strongest first: the always-keep floor, then "cannot be aged", then the age
    band. A rule that comes later can only prune what no earlier rule already saved.
    """
    results = {}                        # index in group -> (keep, reason)
    bands = {'month': [], 'year': [], 'forever': []}

    for index, entry in enumerate(group):
        if index < policy.always_keep:
            results[index] = (True, f'one of the newest {policy.always_keep} copies of this '
                                    'document - always kept, whatever its age')
            continue
        age = _age_days(entry, now)
        if age is None:
            results[index] = (True, 'no timestamp - its age cannot be established, so it is kept')
            continue
        if age <= policy.keep_all_days:
            results[index] = (True, f'{_days(age)} days old - inside the {_days(policy.keep_all_days)}'
                                    ' day keep-everything window')
        elif age <= MONTH_DAYS:
            bands['month'].append((index, age))
        elif age <= YEAR_DAYS:
            bands['year'].append((index, age))
        else:
            bands['forever'].append((index, age))

    _thin(results, bands['month'], policy.keep_all_days, MONTH_DAYS, policy.month_copies,
          'month', keep_oldest=False)
    _thin(results, bands['year'], MONTH_DAYS, YEAR_DAYS, policy.year_copies,
          'year', keep_oldest=False)
    _thin(results, bands['forever'], YEAR_DAYS, _band_end(bands['forever']), policy.forever_copies,
          'forever', keep_oldest=True)

    for index, entry in enumerate(group):
        kept, reason = results[index]
        yield entry, kept, reason


def _thin(results, band, band_start, band_end, budget, label, keep_oldest):
    """Cut one age band into 'budget' equal slices; the newest archive in each slice survives.

    'band' is [(index, age_days)] in newest-first order. Writing straight into 'results' keeps the
    caller's index space intact so decisions stay aligned with the input order.
    """
    if not band:
        return
    if budget <= 0:
        for index, age in band:
            results[index] = (False, f'{_days(age)} days old - the {label} tier keeps no copies')
        if keep_oldest:
            index, age = band[-1]
            results[index] = (True, f'{_days(age)} days old - the oldest archived copy of this '
                                    'document is always kept')
        return

    span = max(band_end - band_start, 0.0)
    width = span / budget if span > 0 else 0.0
    survivor = {}                       # slice index -> (entry index, age)
    for index, age in band:             # newest first, so the first hit on a slice is its survivor
        slot = 0 if width <= 0 else int((age - band_start) / width)
        slot = min(max(slot, 0), budget - 1)
        if slot in survivor:
            kept_index, kept_age = survivor[slot]
            results[index] = (False, f'{_days(age)} days old - the {label} tier keeps '
                                     f'{budget} copy(ies); slice {slot + 1} is already represented '
                                     f'by a newer copy ({_days(kept_age)} days old)')
        else:
            survivor[slot] = (index, age)
            results[index] = (True, f'{_days(age)} days old - newest copy in slice {slot + 1} of '
                                    f'{budget} in the {label} tier')

    if keep_oldest:
        index, age = band[-1]
        if not results[index][0]:
            results[index] = (True, f'{_days(age)} days old - the oldest archived copy of this '
                                    'document is always kept')


def _band_end(band) -> float:
    """The open-ended forever band needs a finite end to slice: the oldest archive it holds."""
    if not band:
        return YEAR_DAYS
    return max(YEAR_DAYS, max(age for _index, age in band))


def _age_days(entry, now):
    """Age in days, or None when the archive carries no timestamp to age it by."""
    if not entry.saved_time:
        return None
    try:
        seconds = (now - entry.saved_time).total_seconds()
    except TypeError:
        return None
    return max(0.0, seconds / 86400.0)      # a clock-skewed future stamp is treated as brand new


def _days(value) -> str:
    """Format a day count for a reason line: whole numbers stay whole, fractions get one decimal."""
    return f'{value:.0f}' if float(value).is_integer() else f'{value:.1f}'


def _decide(entry, keep, reason) -> RetentionDecision:
    return RetentionDecision(archive_path=entry.archive_path, keep=keep, reason=reason)


def _sort_key(entry):
    """Newest first, deterministic on ties.

    A missing timestamp sorts oldest (it is the least trustworthy record), and the archive path
    breaks exact ties so two archives from the same second always prune in the same order.
    """
    return (entry.saved_time or datetime.min, entry.archive_path or '')
