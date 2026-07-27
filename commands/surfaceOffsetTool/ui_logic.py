"""Pure dialog/scoping decision logic (NO adsk imports -- unit-testable offline).

Everything here is dict/str in, dict/str out. It exists so the v2 behaviours that
are easy to get subtly wrong -- which faces a mode actually touches, and what the
thickness fields should show for a given coating preset -- can be tested without
Fusion.

MODE SEMANTICS (v2)
-------------------
AUTOMATIC       : a GLOBAL coating preset (+ the overall part tolerance) is
                  applied to every auto-recognised face, EXCEPT faces that the
                  user put into an explicit tolerance set -- those use their set
                  assignment instead and are removed from the auto pool.
SEMI-AUTOMATIC  : ONLY the faces in explicit sets are touched. Nothing global.

SET ASSIGNMENT (v3)
-------------------
A set's TOLERANCE type and its COATING are independent (see the TOL_* block
below). This module owns the validity rule (assignment_is_empty) and the v2 ->
v3 config migration (migrate_config), so both are testable without Fusion.

PER-FACE NOMINAL (v0.8.0)
-------------------------
A set may declare that it has NO shared nominal and that each face's existing
model geometry is that face's nominal. See the PER-FACE NOMINAL MODE block.
"""

try:
    # Normal in-package import (Fusion runtime).
    from . import coating_data
except ImportError:  # pragma: no cover - offline flat-import fallback for tests
    import coating_data


MODE_AUTOMATIC = "Automatic"
MODE_SEMI = "Semi-automatic"

# --------------------------------------------------------------------------- #
# v3: TOLERANCE and COATING are INDEPENDENT per set.
#
# v2 had a single "Assignment" dropdown (Coating preset OR Asymmetric OR ISO fit)
# with a bolted-on "Also coated with" that only appeared on the tolerance paths.
# v3 splits that into two orthogonal controls -- a tolerance TYPE and a coating
# preset -- so every combination is expressible. The only invalid pair is
# "no tolerance AND no coating", which contributes nothing and is skipped with a
# warning (see assignment_is_empty).
# --------------------------------------------------------------------------- #
TOL_NONE = "None"
TOL_ASYM = "Asymmetric"
TOL_SYM = "Symmetric"          # NEW in v3: nominal +/- a single value
TOL_ISO = "ISO fit"
TOL_TYPES = (TOL_NONE, TOL_ASYM, TOL_SYM, TOL_ISO)

# The sentinel the coating dropdown shows for "no coating on this set".
NO_COATING = "(none)"

# v2 "assign_type" value -> v3 tolerance type. The v2 "Coating preset" choice
# carried NO tolerance of its own, so it maps to TOL_NONE (its coating survives
# in coating_key); the tolerance choices map across and their "also_coating"
# becomes the set's one coating.
LEGACY_ASSIGN_TO_TOL = {
    "Coating preset": TOL_NONE,
    "Asymmetric tolerance": TOL_ASYM,
    "ISO fit": TOL_ISO,
}

# Scope decisions returned by plan_face_scope.
SCOPE_SET = "set"        # face is covered by an explicit tolerance set
SCOPE_GLOBAL = "global"  # face gets the global coating + overall tolerance
SCOPE_NONE = "none"      # face is not touched at all

UM_PER_MM = 1000.0

# --------------------------------------------------------------------------- #
# v6 fix 1: VALUE-COMMIT ROBUSTNESS (the "typed 128, stored 10" killer).
#
# Fusion's ValueCommandInput does NOT reliably push typed text into ``.value``
# before ANOTHER input's event is delivered. Round-5 evidence: the user typed
# 128 into "Nominal" and clicked "Add current set"; the add read nominal=10.000
# (the value the dialog was BUILT with) and no inputChanged had fired for
# 'nominal' at all, so the set stored 10 mm and the run planned a -59 mm offset
# on a 128 mm bore.
#
# Three sources exist for the same field, in decreasing trustworthiness:
#   1. ``.expression`` -- the STRING the user can see in the field. It is
#      updated by the edit control itself, so it reflects typed-but-uncommitted
#      text. Parsed through the units manager it is the visible truth.
#   2. the COMMIT CACHE -- the last value we saw on that input's OWN
#      inputChanged. Only helps when the field was committed at some point, but
#      it survives a later event that reads a stale ``.value``.
#   3. ``.value`` -- correct once Fusion commits, stale before that.
#
# resolve_input_value implements exactly that priority and is pure: the caller
# injects the parse function, so the ordering can be tested without Fusion.
# --------------------------------------------------------------------------- #
VALUE_SRC_EXPRESSION = "expression"
VALUE_SRC_CACHE = "cache"
VALUE_SRC_VALUE = "value"
VALUE_SRC_NONE = "none"


def resolve_input_value(value, expression, cached=None, parse_fn=None):
    """Return ``(chosen_value, source)`` for one ValueCommandInput read.

    Priority: parsed ``expression`` > commit ``cached`` > ``value``.

    ``parse_fn`` takes the raw expression string and returns a float in the
    caller's own unit (mm for the length inputs), or None/raises when the text
    is not parseable -- a half-typed "12." must NOT beat a good cached value.
    A None/unparseable value with no other source yields ``(0.0, VALUE_SRC_NONE)``
    rather than raising: a read helper must never break a run.
    """
    if parse_fn is not None and expression is not None:
        text = str(expression).strip()
        if text:
            try:
                parsed = parse_fn(text)
            except Exception:
                parsed = None
            parsed = _finite_or_none(parsed)
            if parsed is not None:
                return (parsed, VALUE_SRC_EXPRESSION)
    cached_val = _finite_or_none(cached)
    if cached_val is not None:
        return (cached_val, VALUE_SRC_CACHE)
    direct = _finite_or_none(value)
    if direct is not None:
        return (direct, VALUE_SRC_VALUE)
    return (0.0, VALUE_SRC_NONE)


def _finite_or_none(value):
    """float(value) when it is a real finite number, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float('inf'), float('-inf')):
        return None
    return out


def format_value_read(input_id, value, expression, cached, chosen, source,
                      unit='mm'):
    """The one-line forensic record of a value read (v6 fix 1b).

    Every source is printed, not just the winner, so a future "it stored the
    wrong number" report can be settled from the log alone.
    """
    def _num(v):
        n = _finite_or_none(v)
        return 'none' if n is None else '%.4f' % n
    expr = '' if expression is None else str(expression)
    return ("%s read: value=%s expr=%r cache=%s -> using %s %s (%s)"
            % (input_id, _num(value), expr, _num(cached), _num(chosen),
               unit, source))


# --------------------------------------------------------------------------- #
# v6 fix 4: viewport BODY pick for Automatic mode.
#
# The component SelectionCommandInput only accepted browser picks (Occurrences /
# RootComponents), so "click the thing in the viewport" -- which selects a BODY --
# did nothing. Accepting bodies needs one decision: a body in a SINGLE-body
# component IS that component (use the existing occurrence path, nothing else
# changes); a body in a MULTI-body component must scope the auto pool to that
# body alone, or picking one body would silently adjust its siblings too.
# --------------------------------------------------------------------------- #
BODY_PICK_COMPONENT = "component"   # single-body component -> whole component
BODY_PICK_BODY = "body"             # multi-body component -> that body only


def body_pick_scope(body_count):
    """Resolve a viewport body pick to a component scope or a body scope."""
    try:
        count = int(body_count)
    except (TypeError, ValueError):
        return BODY_PICK_BODY          # unknown -> the conservative narrow scope
    return BODY_PICK_COMPONENT if count <= 1 else BODY_PICK_BODY

# --------------------------------------------------------------------------- #
# v4: plan-time nominal-mismatch guard.
#
# Round-3 live test: a set whose nominal still held the DEFAULT 10 mm was applied
# to a 128 mm bore, producing a planned -58.99 mm per-surface offset. Verification
# caught it (the face went RED) but the offset was still ATTEMPTED. The guard
# below refuses that at plan time: a banded set (asym / sym / ISO) whose band mean
# is nowhere near the measured dimension is almost certainly a stale nominal, not
# a genuine 59 mm correction.
#
# THRESHOLD: max(2.0 mm, 10% of the measured dimension). The absolute floor keeps
# small features (a 3 mm pin) from tripping on a legitimate 0.5 mm correction; the
# proportional term keeps large features (a 128 mm bore) from silently accepting a
# 12 mm one. Both are deliberately far above any real coating/tolerance
# compensation, which lives in the micron-to-tenth-of-a-mm range.
# --------------------------------------------------------------------------- #
NOMINAL_MISMATCH_ABS_MM = 2.0
NOMINAL_MISMATCH_FRACTION = 0.10


def nominal_mismatch_limit_mm(measured_dim_mm,
                              abs_mm=NOMINAL_MISMATCH_ABS_MM,
                              fraction=NOMINAL_MISMATCH_FRACTION):
    """The largest |band mean - measured| accepted for ``measured_dim_mm`` (mm)."""
    try:
        meas = abs(float(measured_dim_mm))
    except (TypeError, ValueError):
        return float(abs_mm)
    return max(float(abs_mm), meas * float(fraction))


def nominal_mismatch_reason(tol_type, band_mean_mm, measured_dim_mm,
                            measured=True, perface=False,
                            abs_mm=NOMINAL_MISMATCH_ABS_MM,
                            fraction=NOMINAL_MISMATCH_FRACTION):
    """Return a RED reason string when a set's nominal cannot match the face.

    Returns ``None`` when the target is acceptable (the common case), so callers
    read as ``reason = nominal_mismatch_reason(...)`` / ``if reason:``.

    Only bands (asymmetric / symmetric / ISO) are checked -- a coating-only set
    has no nominal of its own to get wrong. ``measured`` is False for faces whose
    "current dimension" is not a real measurement (planar single faces take the
    assignment's own nominal as their current dim, so the comparison would be
    vacuously zero); those are never flagged. Unmeasurable or non-positive
    dimensions yield no opinion rather than a false positive.

    ``perface`` (v0.8.0) skips the check entirely: in per-face mode the nominal
    IS the measured dimension by construction, so the only thing separating the
    band mean from the measurement is the band's own mean shift -- a legitimate
    correction the guard would misread as a stale nominal on any band wider than
    the threshold.
    """
    if not has_tolerance(tol_type):
        return None
    if perface:
        return None
    if not measured:
        return None
    try:
        mean = float(band_mean_mm)
        meas = float(measured_dim_mm)
    except (TypeError, ValueError):
        return None
    if meas <= 0.0:
        return None
    if abs(mean - meas) <= nominal_mismatch_limit_mm(meas, abs_mm, fraction):
        return None
    return ("nominal mismatch: band mean %.3f vs measured %.3f mm -- check the "
            "set's nominal" % (mean, meas))


# --------------------------------------------------------------------------- #
# v4: saved-set editing (pure list surgery; the Fusion side only supplies dicts).
# --------------------------------------------------------------------------- #

# First entry of the set-selector dropdown: "editing a brand-new set", i.e. Add.
NEW_SET_LABEL = "(new set)"


def set_index_for_label(labels, label):
    """Index of ``label`` in ``labels``, or None for the "(new set)" sentinel.

    The set-selector dropdown lists NEW_SET_LABEL first and then one entry per
    saved set, so the dropdown's selected NAME maps onto the sets list by
    position. Returns None for the sentinel, an unknown label, or an empty list.
    """
    if not labels or not label:
        return None
    try:
        idx = list(labels).index(label)
    except ValueError:
        return None
    return None if idx <= 0 else idx - 1


def update_set_assignment(sets, index, assign, faces=None, tokens=None):
    """Write ``assign`` back onto ``sets[index]``; return True when it landed.

    This is the fix for the round-3 bug: a set snapshotted its assignment at Add
    time and NOTHING could ever change it, so a nominal edited afterwards never
    reached the stored set. ``faces``/``tokens`` are replaced only when a
    non-empty pair is supplied -- an empty face selection means "I am only
    editing the numbers", never "drop this set's faces".
    """
    if index is None or not sets:
        return False
    try:
        idx = int(index)
    except (TypeError, ValueError):
        return False
    if idx < 0 or idx >= len(sets):
        return False
    if not isinstance(assign, dict):
        return False
    sets[idx]["assign"] = dict(assign)
    if faces and tokens:
        sets[idx]["faces"] = list(faces)
        sets[idx]["tokens"] = list(tokens)
    return True


# --------------------------------------------------------------------------- #
# Mode scoping.
# --------------------------------------------------------------------------- #

def plan_face_scope(mode, token, set_tokens):
    """Return SCOPE_SET / SCOPE_GLOBAL / SCOPE_NONE for one face.

    ``set_tokens`` is any container of entityTokens claimed by explicit sets.
    A face claimed by a set NEVER also receives the global coating (that would
    double-compensate it).
    """
    claimed = bool(token) and token in (set_tokens or ())
    if claimed:
        return SCOPE_SET
    if mode == MODE_AUTOMATIC:
        return SCOPE_GLOBAL
    return SCOPE_NONE


def plan_face_scope_multi(mode, tokens, set_tokens):
    """plan_face_scope for a face that has SEVERAL equally valid identities.

    v5 fix 1. A BRepFace can be named by more than one entityToken: the token of
    the occurrence PROXY the user picked it through, and the token of the NATIVE
    face inside the component the auto pass iterates. Worse, the offset features
    a previous run created RECREATE faces, so a token captured in an earlier
    session no longer names anything. Round-4 evidence: 'auto: 73 recognised
    face(s), 0 excluded as set-claimed' while a set held one of those very faces
    -- the bore was then coated by the global pass AND processed by the set.

    Comparing a SET of candidate tokens for the auto-pool face against a SET of
    candidate tokens for the set faces (both re-resolved to the CURRENT model,
    native and proxy) makes the decision independent of which identity either
    side happened to capture. Any single overlap means "claimed".
    """
    claimed_set = set(t for t in (set_tokens or ()) if t)
    for tok in (tokens or ()):
        if tok and tok in claimed_set:
            return SCOPE_SET
    if mode == MODE_AUTOMATIC:
        return SCOPE_GLOBAL
    return SCOPE_NONE


def set_tokens_from_sets(sets):
    """Collect every entityToken claimed by the saved sets (order-preserving)."""
    tokens = []
    seen = set()
    for s in (sets or []):
        for tok in (s.get("tokens") or []):
            if tok and tok not in seen:
                seen.add(tok)
                tokens.append(tok)
    return tokens


def global_applies(mode):
    """True when the run has a global (whole-model) coating pass at all."""
    return mode == MODE_AUTOMATIC


def band_warning_suppressed(tol_type, overall_tol_mm):
    """True when the 'predicted spread exceeds the band' warning is meaningless.

    v2 default: the overall part tolerance is 0, i.e. "the model IS nominal, grant
    no extra slack". A face with NO tolerance of its own then has a ZERO-WIDTH
    band, so any coating-thickness spread trivially "exceeds" it and the warning
    would fire on every single face without telling the user anything new. A face
    with its own explicit tolerance (asym / symmetric / ISO) has a real band, so
    its warning stands -- that is exactly the coating-feasibility check the user
    wants on a tight symmetric band.

    Accepts the v3 tolerance type; the v2 "Coating preset" assign_type is still
    honoured as an alias of TOL_NONE so old callers/tests keep working.
    """
    if tol_type not in (TOL_NONE, None, "", "Coating preset"):
        return False
    try:
        return float(overall_tol_mm or 0.0) <= 0.0
    except (TypeError, ValueError):
        return True


# --------------------------------------------------------------------------- #
# v0.8.0: PER-FACE NOMINAL MODE.
#
# A set states ONE nominal, which is wrong for the common case of "every hole on
# this plate is +0.03/-0 and Type II anodized": the faces share a tolerance and a
# coating but not a size. Per-face mode drops the shared nominal and treats each
# face's EXISTING MODEL GEOMETRY as that face's nominal -- the same thing the
# automatic coating pass already does, but carrying the set's special band and
# coating instead of the global assignment.
#
# CONSEQUENCES, all encoded here so they are testable without Fusion:
#   * the Nominal field means nothing and is hidden; the auto-fill that writes it
#     is suppressed (it would silently repopulate a field the run ignores);
#   * the plan-time nominal-mismatch guard is SKIPPED (nominal == measured by
#     construction -- see nominal_mismatch_reason);
#   * an ISO band is computed at EACH FACE's own measured size, so a 12 mm and a
#     25 mm hole in one H7 set get different absolute limits (tolerance_math's
#     band_from_iso_at owns that);
#   * a PLANE has no measurable controlled dimension, so its per-face base is 0
#     in the existing linear frame and the band's MEAN SHIFT becomes its
#     per-surface offset.
#
# MIGRATION: the flag lives under PERFACE_KEY in a set assignment and in the
# saved config. Sets/configs written before v0.8.0 have no such key, and
# perface_enabled reads a missing key as False -- i.e. every existing set keeps
# its explicit shared nominal.
# --------------------------------------------------------------------------- #

# Assignment / config key holding the per-face flag.
PERFACE_KEY = "nominal_perface"
# What a per-face set shows where a normal set shows "N=12.240".
PERFACE_LABEL = "per-face"
# The linear-frame base a PLANE uses as its per-face nominal (see the block
# above): 0.0, so the band's mean shift alone drives the offset.
PERFACE_PLANE_BASE_MM = 0.0
# The only asymmetric entry mode a per-face set can use (see perface_entry_mode).
PERFACE_ENTRY_MODE = "plus/minus"


def perface_enabled(assign):
    """True when an assignment (or config dict) is in per-face nominal mode.

    A missing key is False -- that IS the migration for every set and config
    written before v0.8.0.
    """
    if not isinstance(assign, dict):
        return False
    return bool(assign.get(PERFACE_KEY, False))


def perface_base_dim_mm(perface, measured_dim_mm, assign_nominal_mm,
                        measured=True):
    """The nominal ONE face runs with (mm).

    ``measured`` is True for a cylinder/cone (its diameter is a real
    measurement) and False for a plane. Normal mode: the assignment's own
    nominal for a plane, the measured diameter otherwise (unchanged v7
    behaviour). Per-face mode: the measurement itself, or PERFACE_PLANE_BASE_MM
    for a plane.
    """
    if perface:
        if measured:
            val = _finite_or_none(measured_dim_mm)
            return PERFACE_PLANE_BASE_MM if val is None else val
        return PERFACE_PLANE_BASE_MM
    if measured:
        val = _finite_or_none(measured_dim_mm)
        return 0.0 if val is None else val
    val = _finite_or_none(assign_nominal_mm)
    return 0.0 if val is None else val


def perface_entry_mode(perface, entry_mode):
    """The asymmetric ENTRY MODE a per-face set is allowed to use.

    SAFETY, not cosmetics. 'min/max' limits are ABSOLUTE dimensions, which only
    mean something against one shared nominal: applied per face they would band
    every face at the SAME absolute mean, so a plane (per-face base 0) would be
    offset by the whole absolute dimension -- and the nominal-mismatch guard
    that used to catch exactly that is deliberately skipped in per-face mode.
    Per-face therefore always reads the limits as OFFSETS from each face's own
    size. Returns ``(entry_mode, overridden)`` so the caller can hide the
    control and log the override rather than silently reinterpreting numbers.
    """
    mode = entry_mode or PERFACE_ENTRY_MODE
    if not perface or mode == PERFACE_ENTRY_MODE:
        return (mode, False)
    return (PERFACE_ENTRY_MODE, True)


def nominal_label(perface, nominal_mm=None):
    """"per-face" or "N=12.240" -- the nominal as a saved-set row shows it."""
    if perface:
        return PERFACE_LABEL
    val = _finite_or_none(nominal_mm)
    return "N=?" if val is None else "N=%.3f" % val


def format_perface_plan(feature_kind, measured_dim_mm, dmin_mm, dmax_mm,
                        target_dim_mm):
    """The per-face log line, e.g.::

        perface: hole d=12.240 -> band [12.240,12.270] target 12.2646

    One per face, because in per-face mode the nominal, the band and the target
    all differ face to face -- the set's stored assignment alone can no longer
    explain an offset the way _assign_detail does for a shared-nominal set.
    """
    def _n(value, fmt):
        val = _finite_or_none(value)
        return "?" if val is None else (fmt % val)

    return ("perface: %s d=%s -> band [%s,%s] target %s"
            % (feature_kind or "face", _n(measured_dim_mm, "%.3f"),
               _n(dmin_mm, "%.3f"), _n(dmax_mm, "%.3f"),
               _n(target_dim_mm, "%.4f")))


# --------------------------------------------------------------------------- #
# v7 item 1: NOMINAL AUTO-FILL FROM THE FACE SELECTION.
#
# The round-5/6 "typed 128, stored 10" saga had a simpler root cause than the
# commit machinery it produced: the user EXPECTED the Nominal field to fill
# itself from the surface they had just picked, so a stale default 10 mm never
# looked like something they had to correct. It now does exactly that.
#
# RULES (all encoded here so they are testable without Fusion):
#   * the fill comes from the FIRST cylinder/cone face in the selection -- those
#     are the only kinds with a measurable diameter to offer, and "first" is
#     stable and explainable ("the surface you picked first wins");
#   * a PLANAR-ONLY selection fills nothing: a plane's controlled dimension is
#     not a property of the face, so there is nothing honest to write;
#   * a new selection ALWAYS overwrites, even a value the user typed. Picking a
#     different surface is a change of nominal CONTEXT, and a silently-kept
#     previous nominal is precisely the failure mode this exists to remove. The
#     overwrite is logged so it can never be invisible.
# --------------------------------------------------------------------------- #

# Face kinds that carry a diameter the Nominal field can be filled from.
AUTOFILL_KINDS = ("cylinder", "cone")


def nominal_autofill_value(face_dims, perface=False):
    """Return ``(nominal_mm, kind)`` to auto-fill, or ``(None, None)``.

    ``face_dims`` is an ordered sequence of ``(kind, diameter_mm)`` pairs, one
    per selected face IN SELECTION ORDER. The caller measures; this decides.
    A non-positive or unmeasurable diameter is skipped rather than written, so a
    degenerate face cannot stamp a 0 mm nominal over a good value.

    ``perface`` (v0.8.0) suppresses the fill entirely: in per-face mode the
    Nominal field is hidden and ignored by the run, so writing the first
    selected face's diameter into it would only mislead.
    """
    if perface:
        return (None, None)
    for entry in (face_dims or ()):
        try:
            kind, dim = entry
        except (TypeError, ValueError):
            continue
        if kind not in AUTOFILL_KINDS:
            continue
        val = _finite_or_none(dim)
        if val is None or val <= 0.0:
            continue
        return (val, kind)
    return (None, None)


def format_nominal_autofill(mm, kind):
    """The log line for an auto-fill (v7 item 1)."""
    val = _finite_or_none(mm)
    return ("nominal auto-filled %.3f mm from selected %s"
            % (0.0 if val is None else val, kind or "surface"))


# --------------------------------------------------------------------------- #
# v7 item 3: WARNING COMPRESSION.
#
# Warnings used to be full sentences of prose, appended ONCE PER FACE, so a run
# over 70 coated faces produced 70 copies of a three-line paragraph in the
# summary box. The numbers -- the only part that differs or matters -- were
# buried. v7 compresses every warning to one line with the symbols and numbers
# first, tags it with the set context that produced it, and collapses identical
# lines to a single row with an "x12" count. The verbose per-face detail that
# already existed in the LOG is untouched.
# --------------------------------------------------------------------------- #

# Severity prefixes a compressed warning line may start with. A context tag is
# inserted AFTER the prefix so the severity still leads the line.
WARN_PREFIXES = ("WARN ", "INFO ", "RED ", "ERR ")


def _short_num(value):
    """Compact number for a warning tag: 0.0300 -> '0.03', 128.0 -> '128'."""
    val = _finite_or_none(value)
    if val is None:
        return "?"
    text = ("%.4f" % val).rstrip('0').rstrip('.')
    return text or "0"


def warning_tag(tol_type, nominal_mm=None, iso_code="", val_a_mm=None,
                val_b_mm=None, val_sym_mm=None, coating_name="",
                perface=False):
    """Compact context tag for a warning line, e.g. ``25 H7+Type II``.

    Empty string when the assignment has nothing distinguishing to say (no band
    and no coating); the caller then emits the warning untagged.

    ``perface`` (v0.8.0) puts PERFACE_LABEL where the nominal would go: a
    per-face set has no one nominal, and printing the stored (ignored) one would
    name a number the run never used.
    """
    tag = ""
    size = PERFACE_LABEL if perface else _short_num(nominal_mm)
    if tol_type == TOL_ISO:
        tag = (iso_code or "ISO").strip()
        if perface:
            tag = "%s@%s" % (tag, PERFACE_LABEL)
    elif tol_type == TOL_SYM:
        tag = "%s+/-%s" % (size, _short_num(val_sym_mm))
    elif tol_type == TOL_ASYM:
        tag = "%s+%s/-%s" % (size, _short_num(val_a_mm),
                             _short_num(val_b_mm))
    name = (coating_name or "").strip()
    if name and name != NO_COATING:
        tag = ("%s+%s" % (tag, name)) if tag else name
    return tag


def tagged_warning(tag, text):
    """Insert ``tag`` into a compressed warning line, after its severity word."""
    body = (text or "").strip()
    if not body:
        return ""
    label = (tag or "").strip()
    if not label:
        return body
    for prefix in WARN_PREFIXES:
        if body.startswith(prefix):
            return "%s%s: %s" % (prefix, label, body[len(prefix):])
    return "%s: %s" % (label, body)


def compress_warnings(warnings, limit=None):
    """De-duplicate warning lines, collapsing repeats to a trailing ``x<n>``.

    Order is first-appearance order (the run order the user watched happen).
    Blank / None entries are dropped. ``limit`` truncates the RESULT, after the
    collapse, so a run with one warning repeated 500 times is one row and not a
    truncated wall.
    """
    order = []
    counts = {}
    for w in (warnings or []):
        if w is None:
            continue
        text = str(w).strip()
        if not text:
            continue
        if text not in counts:
            counts[text] = 0
            order.append(text)
        counts[text] += 1
    out = [(text if counts[text] == 1 else "%s x%d" % (text, counts[text]))
           for text in order]
    if limit is not None:
        try:
            return out[:int(limit)]
        except (TypeError, ValueError):
            return out
    return out


# --------------------------------------------------------------------------- #
# v7 item 2: MAGENTA "applied, but warned" status in the summary legend.
#
# The tolerance-feasibility warnings were text-only, and the user reasonably
# asked whether the YELLOW faces were them (they are not -- yellow is the
# adjacent-dragged review flag). A face that WAS successfully offset but whose
# target carried a feasibility warning is now painted MAGENTA, which no other
# outcome uses, and the counts are reported with an explicit colour legend.
# --------------------------------------------------------------------------- #
STATUS_LEGEND = ("Colours: green = adjusted; MAGENTA = adjusted, but a "
                 "tolerance-feasibility warning applies to it; red = failed or "
                 "refused; yellow = adjacent face that may have been dragged "
                 "along (review); orange = skipped as dense/small.")


def format_status_summary(summary):
    """One-line colour legend of a run's counts (v7 item 2).

    Always shows the four outcome colours -- a ``red=0`` is information, not
    noise -- and appends the non-colour counts only when they are non-zero.
    """
    s = summary if isinstance(summary, dict) else {}

    def n(key):
        try:
            return int(s.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0

    parts = ["green=%d" % n("green"), "magenta-warn=%d" % n("warn"),
             "red=%d" % n("red"), "yellow=%d" % n("yellow")]
    for key, label in (("orange", "orange"), ("guard", "refused"),
                       ("kept_constant", "kept-constant"),
                       ("error", "bad-entry")):
        if n(key):
            parts.append("%s=%d" % (label, n(key)))
    return " ".join(parts)


# --------------------------------------------------------------------------- #
# v3: independent coating x tolerance -- validity + config migration.
# --------------------------------------------------------------------------- #

def coating_key_for_name(name):
    """Preset KEY for a coating dropdown NAME; None for "(none)"/unknown/empty."""
    if not name or name == NO_COATING:
        return None
    try:
        for p in coating_data.list_presets():
            if p["name"] == name:
                return p["key"]
    except Exception:
        return None
    return None


def has_coating(coating_key):
    """True when a set/global assignment actually selects a coating."""
    return bool(coating_key) and coating_key != NO_COATING


def has_tolerance(tol_type):
    """True when a tolerance type contributes a real band."""
    return tol_type in (TOL_ASYM, TOL_SYM, TOL_ISO)


def assignment_is_empty(tol_type, coating_key):
    """True when a set does NOTHING: tolerance None AND coating (none).

    Every other combination is valid: tolerance-only (band, no coating),
    coating-only (the v2 behaviour), or both (coating compensation layered on top
    of mean-targeting the band). The caller warns and skips an empty set rather
    than emitting zero-offset targets.
    """
    return not (has_tolerance(tol_type) or has_coating(coating_key))


def migrate_config(cfg):
    """Migrate a v2 saved config to the v3 tol_type / coating_key pair, in place.

    v2 keys: ``assign_type`` (Coating preset | Asymmetric tolerance | ISO fit)
    plus ``also_coating`` (a display NAME, "(none)" when unused, only meaningful
    on the tolerance paths). v3 keys: ``tol_type`` + ``coating_key``.

      Coating preset       -> tol_type None,       coating_key kept as-is
      Asymmetric tolerance -> tol_type Asymmetric, coating_key = also_coating
      ISO fit              -> tol_type ISO fit,    coating_key = also_coating

    Idempotent: a config with no ``assign_type`` (already v3) is left alone apart
    from filling in missing v3 defaults. Returns the same dict.
    """
    if not isinstance(cfg, dict):
        return cfg
    legacy = cfg.pop("assign_type", None)
    also = cfg.pop("also_coating", None)

    if cfg.get("tol_type") not in TOL_TYPES:
        cfg["tol_type"] = LEGACY_ASSIGN_TO_TOL.get(legacy, TOL_NONE)

    if legacy in ("Asymmetric tolerance", "ISO fit"):
        # The coating that used to ride ALONGSIDE the tolerance becomes THE
        # coating of the set; the (hidden, unused) v2 coating_key is discarded.
        cfg["coating_key"] = coating_key_for_name(also) or NO_COATING
    if not cfg.get("coating_key"):
        cfg["coating_key"] = NO_COATING
    if "val_sym_mm" not in cfg:
        cfg["val_sym_mm"] = 0.05
    # v0.8.0: per-face nominal mode. A config written before it has no key, and
    # the migration is deliberately "off" -- an existing config describes a set
    # editor whose Nominal field WAS meaningful.
    if PERFACE_KEY not in cfg:
        cfg[PERFACE_KEY] = False
    else:
        cfg[PERFACE_KEY] = bool(cfg[PERFACE_KEY])
    return cfg


# --------------------------------------------------------------------------- #
# Coating preset -> thickness/tolerance/fraction field values.
# --------------------------------------------------------------------------- #

def preset_field_values(key, custom_thickness_mm=None, custom_tol_mm=None,
                        custom_fraction=None):
    """Return the values the three thickness fields should SHOW for ``key``.

    Returns ``{"thickness_mm", "tol_mm", "fraction", "editable"}``.

      * A STANDARD preset -> the preset's own numbers, ``editable`` False (the
        fields are read-only mirrors of the preset, per the v2 UX decision to
        drop the "custom ..." prefix rather than hide the fields).
      * A CUSTOM preset (is_custom) -> the user's retained custom values when
        supplied, else the custom template's defaults, ``editable`` True.
      * An unknown/empty key -> the retained custom values (or zeros), editable.
    """
    preset = None
    try:
        if key:
            preset = coating_data.get_preset(key)
    except Exception:
        preset = None

    if preset is None:
        return {
            "thickness_mm": _f(custom_thickness_mm, 0.025),
            "tol_mm": _f(custom_tol_mm, 0.005),
            "fraction": _f(custom_fraction, 0.5),
            "editable": True,
        }

    if preset.get("is_custom"):
        return {
            "thickness_mm": _f(custom_thickness_mm,
                               preset["thickness_um"] / UM_PER_MM),
            "tol_mm": _f(custom_tol_mm,
                         max(preset["thickness_tol_plus_um"],
                             preset["thickness_tol_minus_um"]) / UM_PER_MM),
            "fraction": _f(custom_fraction, preset["buildup_fraction"]),
            "editable": True,
        }

    return {
        "thickness_mm": preset["thickness_um"] / UM_PER_MM,
        "tol_mm": max(preset["thickness_tol_plus_um"],
                      preset["thickness_tol_minus_um"]) / UM_PER_MM,
        "fraction": preset["buildup_fraction"],
        "editable": False,
    }


def _f(value, fallback):
    if value is None:
        return float(fallback)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(fallback)


# --------------------------------------------------------------------------- #
# Run manifest (feeds the "Undo Last Run" button).
# --------------------------------------------------------------------------- #

def run_group_name(when=None, run_index=None):
    """Deterministic timeline-group name: 'Surface Offset YYYY-MM-DD HH:MM:SS'.

    ``when`` may be a datetime (injected by tests) or None for "now". A run index
    is appended when given so two runs inside one second stay distinguishable.
    """
    if when is None:
        import datetime
        when = datetime.datetime.now()
    try:
        stamp = when.strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        stamp = str(when)
    name = 'Surface Offset ' + stamp
    if run_index:
        name = '%s #%d' % (name, run_index)
    return name



# --------------------------------------------------------------------------- #
# v5 fix 3: DIRECT-EDIT param records in the run manifest.
#
# A direct edit changes a parameter on a PRE-EXISTING feature (a hole diameter,
# an extrude distance). Those features are deliberately NOT pulled into the run's
# timeline group (see modify_engine._group_timeline), so deleting the group can
# never put them back -- round-4 report: "Undo is not fully restoring
# dimensions". The manifest therefore has to carry the OLD value so undo can
# write it back explicitly.
# --------------------------------------------------------------------------- #
PARAM_HOLE_DIAMETER = "holeDiameter"
PARAM_EXTRUDE_DISTANCE = "extrudeDistance"
PARAM_KINDS = (PARAM_HOLE_DIAMETER, PARAM_EXTRUDE_DISTANCE)


def make_param_edit(feature_token, param_kind, old_value_cm,
                    old_expression="", feature_type=""):
    """One JSON-serialisable direct-edit record, or None when unusable.

    An edit is only reversible if we can find the feature again (token) and know
    which parameter to write (kind), so both are mandatory. ``old_expression`` is
    preferred on restore because it preserves a user's parametric expression
    ("hole_d + 0.2"); ``old_value_cm`` is the numeric fallback.
    """
    if not feature_token or param_kind not in PARAM_KINDS:
        return None
    try:
        value = float(old_value_cm)
    except (TypeError, ValueError):
        return None
    return {
        "feature_token": feature_token,
        "param_kind": param_kind,
        "old_value_cm": value,
        "old_expression": old_expression or "",
        "feature_type": feature_type or "",
    }


def sanitize_param_edits(edits):
    """Keep only well-formed edit records, newest-wins per (feature, kind).

    Two targets on one feature are already deduped before the edit happens, but a
    feature edited twice in one run must restore to the value it had BEFORE the
    FIRST edit -- so the EARLIEST record wins, not the latest.
    """
    out = []
    seen = set()
    for e in (edits or []):
        if not isinstance(e, dict):
            continue
        rec = make_param_edit(e.get("feature_token"), e.get("param_kind"),
                              e.get("old_value_cm"), e.get("old_expression"),
                              e.get("feature_type"))
        if rec is None:
            continue
        key = (rec["feature_token"], rec["param_kind"])
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return out


# --------------------------------------------------------------------------- #
# v6 fix 6: CREATED-FEATURE TOKENS in the manifest.
#
# _group_timeline can only create a timeline group from TWO OR MORE new features
# ("timeline: 1 new feature(s) -- too few to group"), and undo deleted features
# by GROUP NAME only. A run that batched every face into ONE OffsetFacesFeature
# -- now the common case -- therefore recorded group_name='' and its undo removed
# the backup and the face colours while LEAVING the geometry offset: the user's
# "undo is not fully restoring dimensions".
#
# The manifest now always carries the entityToken of every feature the run
# created, whether or not they were groupable, and undo deletes by token when the
# group path has nothing to act on.
# --------------------------------------------------------------------------- #

def clean_token_list(tokens):
    """De-duplicated, order-preserving list of non-empty token strings."""
    out = []
    seen = set()
    for tok in (tokens or []):
        if not tok:
            continue
        text = str(tok)
        if text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def make_run_manifest(group_name, backup_token=None, colored_tokens=None,
                      appearance_names=None, when=None, param_edits=None,
                      created_feature_tokens=None):
    """Build the JSON-serialisable 'last_run' record persisted to the config."""
    return {
        "group_name": group_name or "",
        "backup_token": backup_token or "",
        "colored_tokens": list(colored_tokens or []),
        "appearance_names": list(appearance_names or []),
        "param_edits": sanitize_param_edits(param_edits),
        "created_feature_tokens": clean_token_list(created_feature_tokens),
        "timestamp": run_group_name(when=when).replace('Surface Offset ', ''),
    }


def manifest_is_usable(manifest):
    """True when a persisted manifest has SOMETHING an undo could act on."""
    if not isinstance(manifest, dict):
        return False
    return bool(manifest.get("group_name")
                or manifest.get("backup_token")
                or manifest.get("colored_tokens")
                or manifest.get("param_edits")
                or manifest.get("created_feature_tokens"))


def manifest_feature_tokens(manifest):
    """The created-feature tokens of a manifest (empty list when absent).

    Manifests written before v6 have no such key; undo must fall back to the
    group path for those rather than raise.
    """
    if not isinstance(manifest, dict):
        return []
    return clean_token_list(manifest.get("created_feature_tokens"))


# --------------------------------------------------------------------------- #
# v5 fix 4: backup copy naming.
# --------------------------------------------------------------------------- #
BACKUP_NAME_SUFFIX = "(No Offset)"


def backup_component_name(source_name, attempt=0):
    """Name for the hidden backup copy: '<source name> (No Offset)'.

    The attribute tag remains the backup's IDENTITY (find_existing_backup reads
    it); the name is purely cosmetic, so a collision is resolved by appending a
    counter rather than by failing. ``attempt`` 0 is the plain form.
    """
    base = (source_name or "Component").strip() or "Component"
    if attempt <= 0:
        return "%s %s" % (base, BACKUP_NAME_SUFFIX)
    return "%s %s %d" % (base, BACKUP_NAME_SUFFIX, attempt + 1)
