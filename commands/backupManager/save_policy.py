# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Decide whether a document is due a forced save. The decision only - nothing here saves anything.

Pure: takes an observed document state and a clock reading, returns an action and the reason for it.
Keeping the decision separate from the act is what makes the watchdog's behaviour testable, and it
means every skip carries an explanation the log can print.

THE RULE THAT MATTERS MOST
    Never save an unchanged document. Fusion's own modified indicator (Document.isModified) is the
    authority - if it says clean, this module returns SKIP no matter how long it has been. Saving a
    clean document would still mint a cloud version, so "harmlessly redundant" is not a thing here:
    it would pollute version history with empty versions.

WHAT "WENT TOO LONG WITHOUT SAVING" MEANS
    The clock restarts on EITHER a real save or an autosave - both are checkpoints the user would
    not want to lose work behind. The reference time is the most recent of the two; when neither is
    known (a document opened before the add-in started watching), the moment the watchdog first
    observed it dirty is used, which is the earliest defensible answer and never over-reports.

"AT THE NEXT AVAILABLE OPPORTUNITY"
    A save cannot run while the user is inside a command - it would either fail or commit a
    half-finished edit. When a document is due but Fusion is busy, the action is DEFER, not SAVE.
    DEFER is not a failure; the caller re-asks later and the answer becomes SAVE once Fusion is
    clear. Deferral is reported so a permanently-open dialog cannot silently disable the watchdog.

WHAT IT REFUSES
    A document that has never been saved has no name and no folder, so Document.save() cannot create
    it - that needs saveAs with a destination the user chooses. Rather than pick one, the decision is
    REFUSE with a reason, and the UI asks.
"""

from collections import namedtuple

#: Save it now.
ACTION_SAVE = 'save'
#: Nothing to do - either not due yet, unchanged, or the watchdog is off.
ACTION_SKIP = 'skip'
#: Due, but Fusion is busy; ask again shortly.
ACTION_DEFER = 'defer'
#: Due, but cannot be done without a decision only the user can make.
ACTION_REFUSE = 'refuse'

DocumentState = namedtuple(
    'DocumentState',
    'key name is_modified is_saved last_saved_at last_autosaved_at first_seen_dirty_at',
)
DocumentState.__doc__ = """What the watchdog observed about one open document.

key                 stable per-document handle (Document.creationId survives an unsaved document)
name                display name, for the reason text
is_modified         Fusion's own dirty flag - the authority on whether a save is warranted at all
is_saved            whether the document exists in the cloud yet; False means save() cannot work
last_saved_at       monotonic seconds of the last observed save, or None if never observed
last_autosaved_at   monotonic seconds of the last observed autosave, or None
first_seen_dirty_at monotonic seconds when this document was first observed modified, or None
"""

SaveDecision = namedtuple('SaveDecision', 'action reason seconds_since_checkpoint')
SaveDecision.__doc__ = """The verdict for one document.

action                    ACTION_SAVE / SKIP / DEFER / REFUSE
reason                    one line, suitable for the log and the UI
seconds_since_checkpoint  how long since the last save/autosave, or None when unknowable
"""


def normalize_max_minutes(value) -> float:
    """Coerce a settings value to a threshold in minutes; 0 or unusable means the watchdog is off.

    Off-on-bad-value is deliberate. A misread setting must not start forcing saves on a cadence the
    user never asked for.
    """
    if value is None:
        return 0.0
    text = str(value).strip().lower()
    if text in ('', 'off', 'never', 'disabled', '0'):
        return 0.0
    try:
        minutes = float(text)
    except (TypeError, ValueError):
        return 0.0
    return minutes if minutes > 0 else 0.0


def seconds_since_checkpoint(state, now):
    """Seconds since the most recent save or autosave, or since the doc was first seen dirty.

    Returns None when there is no reference point at all - the caller treats that as "not yet
    measurable" rather than "infinitely overdue", so a freshly-observed document is never saved on
    the strength of a missing timestamp.
    """
    checkpoints = [t for t in (state.last_saved_at, state.last_autosaved_at) if t is not None]
    if checkpoints:
        return max(0.0, now - max(checkpoints))
    if state.first_seen_dirty_at is not None:
        return max(0.0, now - state.first_seen_dirty_at)
    return None


def decide(state, now, max_minutes, fusion_busy=False, busy_detail='') -> SaveDecision:
    """Decide what to do about one document right now.

    'now' and the state's timestamps must share a clock (monotonic seconds). 'fusion_busy' is the
    caller's read of whether a command or dialog is open; when in doubt it should be True, since a
    deferred save costs a delay and a save into a running command costs correctness.
    """
    threshold = normalize_max_minutes(max_minutes)
    elapsed = seconds_since_checkpoint(state, now)

    if threshold <= 0:
        return SaveDecision(ACTION_SKIP, 'forced save is turned off', elapsed)

    # The document's own status indicator is the authority; an unchanged document is never saved,
    # however long it has been sitting there.
    if not state.is_modified:
        return SaveDecision(
            ACTION_SKIP,
            f'{state.name!r} has no unsaved changes - Fusion reports it unmodified',
            elapsed,
        )

    if elapsed is None:
        return SaveDecision(
            ACTION_SKIP,
            f'{state.name!r} is modified but has no save or autosave time to measure from yet',
            None,
        )

    if elapsed < threshold * 60.0:
        remaining = threshold * 60.0 - elapsed
        return SaveDecision(
            ACTION_SKIP,
            f'{state.name!r} is modified but only {int(elapsed)}s since its last checkpoint '
            f'({int(remaining)}s until due)',
            elapsed,
        )

    if not state.is_saved:
        return SaveDecision(
            ACTION_REFUSE,
            f'{state.name!r} is overdue by {int(elapsed - threshold * 60.0)}s but has never been '
            'saved - it needs a name and a folder, which a forced save must not choose for you',
            elapsed,
        )

    if fusion_busy:
        detail = f' ({busy_detail})' if busy_detail else ''
        return SaveDecision(
            ACTION_DEFER,
            f'{state.name!r} is due a forced save after {int(elapsed)}s but Fusion is busy{detail} - '
            'will retry at the next opportunity',
            elapsed,
        )

    return SaveDecision(
        ACTION_SAVE,
        f'{state.name!r} has been modified for {int(elapsed)}s with no save or autosave '
        f'(limit {threshold:g} min) - forcing a save',
        elapsed,
    )


def verify_saved(before_modified: bool, after_modified: bool, save_returned: bool) -> tuple:
    """Judge whether a save that reported success actually did anything. Returns (ok, message).

    Document.save() returning True is NOT proof a version was created - this repo has a live-observed
    case where a document open as another document's reference reported success and saved nothing.
    The only trustworthy evidence is that the modified flag cleared, so that is what is checked, and
    a save that leaves the document dirty is reported as a FAILURE rather than a success.
    """
    if not save_returned:
        return False, 'Document.save() returned false - no version was created'
    if before_modified and after_modified:
        return False, (
            'Document.save() returned true but the document is still modified - no version was '
            'created (this happens for a document open only as another document reference)'
        )
    return True, 'save confirmed - the document is no longer modified'
