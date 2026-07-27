"""Backup copy (Paste-New-equivalent) with attribute tagging (Fusion-coupled).

Before the FIRST modification the tool makes an UNLINKED duplicate of the target
component (the API equivalent of Paste New -- ``occurrences.addNewComponentCopy``
creates a component with its own definition, per research report topic 6), tags
it with an attribute so later runs detect it and do NOT create duplicates, and
hides it. It exists purely for later comparison.
"""

import adsk.core
import adsk.fusion

from . import sotool_log as slog
from . import ui_logic


ATTR_GROUP = "FE_surfaceOffset"
ATTR_BACKUP_OF = "backupOf"


def _root_component(design):
    try:
        return design.rootComponent
    except Exception:
        slog.log_exc("backup_copy._root_component")
        return None


def entity_token(entity):
    """Best-effort entityToken of a backup occurrence/component ("" on failure)."""
    try:
        return str(entity.entityToken)
    except Exception:
        slog.log_exc("backup_copy.entity_token")
        return ""


def find_existing_backup(design, source_component):
    """Return an existing tagged backup occurrence/component for the source, else None.

    Detection is by the ATTR_GROUP/ATTR_BACKUP_OF attribute carrying the source
    component's id, so a backup made in a previous run is found even though the
    live BRep references differ.
    """
    try:
        src_id = _component_id(source_component)
        attrs = design.findAttributes(ATTR_GROUP, ATTR_BACKUP_OF)
        for attr in attrs:
            try:
                if attr.value == src_id:
                    return attr.parent
            except Exception:
                slog.log_exc("backup_copy.find_existing_backup attr read")
                continue
    except Exception:
        slog.log_exc("backup_copy.find_existing_backup")
    return None


def _component_id(component):
    """A stable identifier for a component (entityToken preferred, id fallback)."""
    for getter in ("entityToken", "id"):
        try:
            val = getattr(component, getter)
            if val:
                return str(val)
        except Exception:
            slog.log_exc("backup_copy._component_id via %s" % getter)
            continue
    try:
        return str(component.name)
    except Exception:
        slog.log_exc("backup_copy._component_id via name")
        return ""


def _name_backup(new_occ, source_component):
    """Rename the backup component to '<source> (No Offset)'. Never raises.

    Fusion rejects a component name that already exists in the document (a second
    backup of a same-named component, or a leftover from a deleted run), so we
    walk ui_logic.backup_component_name's counter forms until one sticks.
    """
    try:
        source_name = source_component.name
    except Exception:
        slog.log_exc("backup_copy._name_backup source name")
        source_name = ""
    comp = None
    try:
        comp = new_occ.component
    except Exception:
        slog.log_exc("backup_copy._name_backup component")
        return ""
    for attempt in range(0, 10):
        want = ui_logic.backup_component_name(source_name, attempt)
        try:
            comp.name = want
        except Exception:
            slog.log_exc("backup_copy._name_backup set name %r" % (want,))
            continue
        try:
            final = comp.name
        except Exception:
            slog.log_exc("backup_copy._name_backup read back name")
            final = want
        if final:
            slog.log("backup: named %r (wanted %r)" % (final, want))
            return final
    try:
        final = comp.name
    except Exception:
        final = ""
    slog.log("backup: could NOT rename the copy, left as %r" % (final,))
    return final


def ensure_backup(source_component, source_occurrence=None):
    """Ensure a single unlinked, hidden, tagged backup of ``source_component``.

    Returns the backup Occurrence (or None on failure). Skips creation if a
    tagged backup already exists in the design (idempotent across runs).

    Robustness notes (research report topic 6):
      * addNewComponentCopy has a known transform bug for NESTED occurrences; we
        always create the copy on the ROOT component's Occurrences collection and
        pass an identity transform, then hide it -- this is the placement the
        forum thread reports as reliable.
      * The tag is written on the NEW component so re-runs detect it via
        findAttributes even after BRep references change.
    """
    try:
        design = adsk.fusion.Design.cast(source_component.parentDesign)
    except Exception:
        slog.log_exc("backup_copy.ensure_backup parentDesign")
        design = None
    if design is None:
        slog.log("backup: no parent design -- cannot create a backup")
        return None

    # Idempotency: do not duplicate an existing backup.
    existing = find_existing_backup(design, source_component)
    if existing is not None:
        slog.log("backup: existing tagged backup found, skipping creation")
        return existing

    root = _root_component(design)
    if root is None:
        return None

    try:
        transform = adsk.core.Matrix3D.create()   # identity -- default placement
        new_occ = root.occurrences.addNewComponentCopy(source_component, transform)
    except Exception:
        slog.log_exc("backup_copy.ensure_backup addNewComponentCopy")
        return None

    # v5 fix 4: name it "<source name> (No Offset)" so the browser says what it
    # is. Cosmetic only -- the attribute tag below stays the backup's identity --
    # so a name Fusion refuses (duplicate) is retried with a counter and then
    # simply left at whatever addNewComponentCopy chose.
    _name_backup(new_occ, source_component)

    # Tag the new component so future runs skip it.
    try:
        new_occ.component.attributes.add(
            ATTR_GROUP, ATTR_BACKUP_OF, _component_id(source_component))
    except Exception:
        slog.log_exc("backup_copy.ensure_backup tagging")

    # Hide it -- it is a comparison artifact, not part of the working model.
    try:
        new_occ.isLightBulbOn = False
    except Exception:
        slog.log_exc("backup_copy.ensure_backup hide")

    slog.log("backup: created hidden tagged copy (token=%s)"
             % entity_token(new_occ)[:16])
    return new_occ


def _delete_occurrences_of(design, component):
    """Delete every occurrence of ``component``. Returns the number deleted.

    A Component is not itself deletable -- its OCCURRENCES are. Tries
    ``allOccurrencesByComponent`` first and falls back to
    ``occurrencesByComponent`` for builds that only expose the latter. Deletes
    newest-first so earlier indices stay valid.
    """
    root = _root_component(design)
    if root is None or component is None:
        return 0
    deleted = 0
    for getter in ("allOccurrencesByComponent", "occurrencesByComponent"):
        try:
            fn = getattr(root, getter, None)
            if fn is None:
                continue
            occs = fn(component)
            if occs is None:
                continue
            for i in reversed(range(occs.count)):
                try:
                    if occs.item(i).deleteMe():
                        deleted += 1
                except Exception:
                    slog.log_exc("backup_copy._delete_occurrences_of deleteMe")
            if deleted:
                return deleted
        except Exception:
            slog.log_exc("backup_copy._delete_occurrences_of %s" % getter)
    return deleted


def _delete_backup_entity(design, ent):
    """Delete one resolved backup entity. Returns the number of things deleted.

    The recorded token can re-resolve to the backup's COMPONENT rather than to
    its Occurrence (live log: ``AttributeError: 'Component' object has no
    attribute 'deleteMe'``), and a Component has no deleteMe at all. So: try a
    direct deleteMe when the entity actually has one (Occurrence), otherwise
    treat the entity as a component and delete its occurrences instead. The
    attribute-sweep fallback in delete_backup is unchanged and still runs when
    this yields nothing.
    """
    if ent is None:
        return 0
    try:
        deleter = getattr(ent, "deleteMe", None)
        if deleter is not None and deleter():
            return 1
    except Exception:
        slog.log_exc("backup_copy._delete_backup_entity deleteMe")

    component = None
    try:
        component = adsk.fusion.Component.cast(ent)
    except Exception:
        slog.log_exc("backup_copy._delete_backup_entity Component.cast")
    if component is None:
        try:
            component = getattr(ent, "component", None)
        except Exception:
            slog.log_exc("backup_copy._delete_backup_entity .component")
    if component is None:
        return 0
    return _delete_occurrences_of(design, component)


def delete_backup(design, token=""):
    """Delete the tagged backup created by a run. Returns (ok, message).

    Tries the recorded occurrence token first; falls back to the attribute tag so
    an undo still works when the token went stale (e.g. after a reopen).
    """
    # 1. By recorded token.
    if token:
        try:
            ents = design.findEntityByToken(token)
        except Exception:
            slog.log_exc("backup_copy.delete_backup findEntityByToken")
            ents = None
        for ent in (ents or []):
            n = _delete_backup_entity(design, ent)
            if n:
                slog.log("undo: deleted %d backup occurrence(s) by token" % n)
                return (True, "")

    # 2. By attribute tag: delete every occurrence of the tagged component.
    deleted = 0
    try:
        attrs = design.findAttributes(ATTR_GROUP, ATTR_BACKUP_OF)
        for attr in attrs:
            parent = None
            try:
                parent = attr.parent
            except Exception:
                slog.log_exc("backup_copy.delete_backup attr.parent")
            if parent is None:
                continue
            deleted += _delete_backup_entity(design, parent)
    except Exception:
        slog.log_exc("backup_copy.delete_backup by attribute")

    if deleted:
        slog.log("undo: deleted %d tagged backup occurrence(s)" % deleted)
        return (True, "")
    return (False, "no tagged backup copy found to delete")
