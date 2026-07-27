"""Face / feature classification (Fusion-coupled).

Given individual faces (semi-automatic mode) or a whole component (automatic
mode) this module answers the questions the rest of the tool needs:

  * geometry kind          -- cylinder / cone / plane / torus / other
  * inside vs outside       -- material side of a face (the coating-direction
                               driver). Cylinders reuse colorHoles'
                               ``is_cylinder_inward`` VERBATIM; cones use the
                               analogous normal-vs-axis test; planes default to
                               'outside' (documented; verification guards the
                               sign, see modify_engine / measure_verify).
  * feature-kind guess      -- hole / boss / pocket / wall / chamfer / fillet,
                               from the creating feature when reachable else a
                               geometric heuristic.
  * creating-feature link   -- face -> the HoleFeature / ExtrudeFeature /
                               FilletFeature / ChamferFeature that made it, found
                               by the entityToken membership sweep the API
                               research report mandates (BRepFace has NO
                               createdBy property).
  * dense / small detection -- ORANGE-flag: faces below an area threshold or in
                               clusters larger than a face-count threshold.
  * adjacency (tangent)     -- YELLOW-flag candidates. Uses cleanChamfer's
                               hand-rolled point-sampling tangency test, NOT
                               ``tangentiallyConnectedFaces`` (benchmarked slow,
                               ~0.3 s/face, by this codebase's own author).

IMPORTANT -- SIGN POLICY
------------------------
This module NEVER computes an offset sign. It only reports geometric facts
(inside/outside, geometry kind). All direction/sign math lives in
tolerance_math; the mapping into the OffsetFacesFeature normal-frame lives in
exactly one place in modify_engine (``normal_sign``). Do not add sign math here.
"""

import adsk.core
import adsk.fusion
import math

from . import sotool_log as slog

from adsk.core import Cylinder, Cone, Plane, Torus, Vector3D


# --------------------------------------------------------------------------- #
# Thresholds (defaults; the dialog overrides these for auto mode).
# --------------------------------------------------------------------------- #
# Faces smaller than this area (cm^2) are considered "small" for the ORANGE flag.
DEFAULT_SMALL_FACE_AREA_CM2 = 0.02      # ~2 mm^2
# A cluster (a face plus its edge-neighbours) larger than this is "dense".
DEFAULT_DENSE_CLUSTER_COUNT = 12

# Feature Python type -> coarse feature-kind label used by the direct-edit path.
_FEATURE_KIND_BY_TYPE = {
    "adsk::fusion::HoleFeature": "hole",
    "adsk::fusion::ExtrudeFeature": "extrude",
    "adsk::fusion::FilletFeature": "fillet",
    "adsk::fusion::ChamferFeature": "chamfer",
    "adsk::fusion::RevolveFeature": "revolve",
}


# --------------------------------------------------------------------------- #
# Geometry kind + material-side classification.
# --------------------------------------------------------------------------- #

def geometry_kind(face):
    """Return 'cylinder' | 'cone' | 'plane' | 'torus' | 'other'."""
    try:
        geom = face.geometry
    except Exception:
        slog.log_exc("classify.geometry_kind")
        return "other"
    if Cylinder.cast(geom):
        return "cylinder"
    if Cone.cast(geom):
        return "cone"
    if Plane.cast(geom):
        return "plane"
    if Torus.cast(geom):
        return "torus"
    return "other"


def is_cylinder_inward(face):
    """True if a cylindrical face's normal points TOWARD its axis (a hole/bore).

    Copied VERBATIM from colorHoles.is_cylinder_inward -- this is the codebase's
    proven inside/outside classifier and must not be re-derived. A hole's face
    normal points inward (toward the axis); a boss/shaft's points outward.
    """
    cylinder = Cylinder.cast(face.geometry)
    if cylinder:
        res, origin, axis, radius = cylinder.getData()
        _, normal = face.evaluator.getNormalAtPoint(face.pointOnFace)
        # Vector from the point on the face toward the axis origin.
        vec = face.pointOnFace.vectorTo(origin)
        # Positive dot => normal points toward the axis => inward-facing (hole).
        return (normal.dotProduct(vec) > 0)
    return False


def is_cone_inward(face):
    """True if a conical face's normal points toward its axis (an inner cone).

    Analogous to is_cylinder_inward but for cones: compare the face normal at a
    point against the vector from that point to the nearest point on the axis.
    """
    cone = Cone.cast(face.geometry)
    if not cone:
        return False
    try:
        # Property access (not getData): live testing showed getData missing on
        # some geometry classes in Fusion 2704 pre-production builds.
        origin, axis = cone.origin, cone.axis
        pt = face.pointOnFace
        _, normal = face.evaluator.getNormalAtPoint(pt)
        # Component of (origin - pt) perpendicular to the axis == toward-axis dir.
        axis.normalize()
        v = pt.vectorTo(origin)                    # pt -> apex/origin
        along = axis.copy()
        along.scaleBy(v.dotProduct(axis))
        toward_axis = v.copy()
        toward_axis.subtract(along)                # remove the axial component
        if toward_axis.length < 1e-9:
            return False
        return normal.dotProduct(toward_axis) > 0
    except Exception:
        slog.log_exc("classify.is_cone_inward")
        return False


def feature_side(face, plane_default="outside"):
    """Return 'inside' | 'outside' for a face's material side.

    Cylinders / cones use the normal-vs-axis test. Planes are genuinely
    ambiguous from geometry alone (a pocket floor and an outer wall both have a
    normal pointing away from material), so they default to ``plane_default``
    ('outside'); the offset SIGN for planes is additionally guarded by
    verification in measure_verify, which fails a wrong-direction result and
    lets the cascade recover. Other geometries default to 'outside' too.

    v3 AUDIT (geometry-normal hazard): this function reads NO normal for planes,
    so it never had the ``Plane.normal`` vs face-normal sign hazard that broke
    measure_verify. The two functions that DO read a normal (is_cylinder_inward,
    is_cone_inward) both use ``face.evaluator.getNormalAtPoint`` and are correct.
    Do not introduce ``surface.normal`` anywhere in this module.
    """
    kind = geometry_kind(face)
    if kind == "cylinder":
        return "inside" if is_cylinder_inward(face) else "outside"
    if kind == "cone":
        return "inside" if is_cone_inward(face) else "outside"
    return plane_default


# --------------------------------------------------------------------------- #
# Creating-feature link (entityToken membership sweep -- no createdBy in the API)
# --------------------------------------------------------------------------- #

def _feature_kind_from_type(feature):
    try:
        return _FEATURE_KIND_BY_TYPE.get(feature.objectType, "other")
    except Exception:
        slog.log_exc("classify._feature_kind_from_type")
        return "other"


def build_feature_face_index(component):
    """Build a {face_entityToken -> feature} map for one component's timeline.

    The API exposes no BRepFace.createdBy, so we sweep every feature's ``.faces``
    once and index the resulting faces by entityToken (research report topic 3,
    workaround 2). This is O(features x faces) but is done ONCE per command
    invocation, never per face-select event. Robust to features whose ``.faces``
    raises (rolled/suppressed) -- those are skipped.
    """
    index = {}
    try:
        feats = component.features
    except Exception:
        slog.log_exc("classify.build_feature_face_index features")
        return index
    try:
        count = feats.count
    except Exception:
        slog.log_exc("classify.build_feature_face_index count")
        return index
    for i in range(count):
        try:
            feat = feats.item(i)
            ffaces = feat.faces
            if ffaces is None:
                continue
            for j in range(ffaces.count):
                try:
                    tok = ffaces.item(j).entityToken
                except Exception:
                    continue
                # Keep the FIRST feature that claims a face (its creator); later
                # features that merely touch it don't overwrite.
                if tok not in index:
                    index[tok] = feat
        except Exception:
            # Rolled-back / suppressed / non-face feature -- skip quietly.
            continue
    return index


def _native_object(face):
    """Return a face's nativeObject (occurrence proxy -> native), or None."""
    try:
        return getattr(face, "nativeObject", None)
    except Exception:
        slog.log_exc("classify._native_object")
        return None


def creating_feature(face, feature_face_index):
    """Return the feature that created ``face`` (via the token index) or None.

    B5: the index is built from native ``feature.faces`` tokens, but a viewport
    selection in an assembly context is an OCCURRENCE PROXY whose entityToken
    differs from the native face's -- the lookup would silently miss and disable
    the direct-edit path. Try the proxy token first, then the native token.
    """
    if not feature_face_index:
        return None
    for f in (face, _native_object(face)):
        if f is None:
            continue
        try:
            tok = f.entityToken
        except Exception:
            continue
        feat = feature_face_index.get(tok)
        if feat is not None:
            return feat
    return None


# --------------------------------------------------------------------------- #
# Feature-kind guess (used for reporting + subset-splitting boundaries).
# --------------------------------------------------------------------------- #

def feature_kind_guess(face, feature=None):
    """Best-effort feature-kind label: hole/boss/pocket/wall/chamfer/fillet/other.

    Prefers the creating feature's type (authoritative for fillet/chamfer/hole);
    falls back to a geometric heuristic from the face geometry + material side.
    """
    if feature is not None:
        ftype = _feature_kind_from_type(feature)
        if ftype in ("fillet", "chamfer", "hole"):
            return ftype
    kind = geometry_kind(face)
    side = feature_side(face)
    if kind == "cylinder":
        return "hole" if side == "inside" else "boss"
    if kind == "cone":
        # A small conical face is most often a chamfer or countersink.
        return "chamfer"
    if kind == "torus":
        return "fillet"
    if kind == "plane":
        return "pocket" if side == "inside" else "wall"
    return "other"


# --------------------------------------------------------------------------- #
# Dense / small-face detection (ORANGE flag).
# --------------------------------------------------------------------------- #

def face_area_cm2(face):
    try:
        return float(face.area)
    except Exception:
        slog.log_exc("classify.face_area_cm2")
        return 0.0


def is_small_face(face, area_threshold=DEFAULT_SMALL_FACE_AREA_CM2):
    """True if the face area is below the small-face threshold (cm^2)."""
    return face_area_cm2(face) < area_threshold


def edge_neighbours(face):
    """Return the faces sharing an edge with ``face`` (cheap topological adjacency).

    Uses ``edge.faces`` directly (0-2 faces per edge) -- the cheap primitive the
    research report and cleanChamfer both rely on. No tangency test here.
    """
    out = []
    seen = set()
    try:
        me = face.entityToken
    except Exception:
        slog.log_exc("classify.edge_neighbours entityToken")
        me = None
    try:
        edges = face.edges
        for i in range(edges.count):
            efaces = edges.item(i).faces
            for k in range(efaces.count):
                nf = efaces.item(k)
                try:
                    tok = nf.entityToken
                except Exception:
                    continue
                if tok == me or tok in seen:
                    continue
                seen.add(tok)
                out.append(nf)
    except Exception:
        slog.log_exc("classify.edge_neighbours edge sweep")
    return out


def is_dense_cluster(face, count_threshold=DEFAULT_DENSE_CLUSTER_COUNT):
    """True if the face plus its immediate edge-neighbours exceed the threshold.

    A lightweight one-ring density measure -- avoids an expensive full flood
    fill while still catching knurls / fine lettering / dense fillet webs that
    should be skipped and flagged ORANGE.
    """
    return (1 + len(edge_neighbours(face))) > count_threshold


# --------------------------------------------------------------------------- #
# Tangent adjacency (YELLOW flag) -- cleanChamfer's proven point-sampling test.
# --------------------------------------------------------------------------- #

def _vectors_parallel(v1, v2, tol=1e-6):
    try:
        return abs(v1.angleTo(v2)) < tol
    except Exception:
        return False


def are_faces_tangent(face1, face2, edge, permissive=False):
    """True if face1 and face2 are tangent across ``edge``.

    Adapted from cleanChamfer.are_faces_tangent: sample 11 points along the
    shared edge and compare both faces' normals at each; tangent iff every
    sample's normals are parallel within tol (1e-6 strict / 1e-2 permissive).
    Preferred over BRepFace.tangentiallyConnectedFaces for performance, per the
    research report (~0.3 s/face for the API version).
    """
    try:
        pts_n = 11
        length = edge.length
        _, start_geom, _end_geom = edge.evaluator.getParameterExtents()
        parameters = []
        for i in range(pts_n):
            _, param = edge.evaluator.getParameterAtLength(
                start_geom, length * i / (pts_n - 1))
            parameters.append(param)
        parameters[0] += 1e-6
        parameters[-1] -= 1e-6
        good, points = edge.evaluator.getPointsAtParameters(parameters)
        good1, normals1 = face1.evaluator.getNormalsAtPoints(points)
        good2, normals2 = face2.evaluator.getNormalsAtPoints(points)
        if not (good and good1 and good2):
            return False
        tol = 1e-2 if permissive else 1e-6
        for i in range(pts_n):
            if not _vectors_parallel(normals1[i], normals2[i], tol=tol):
                return False
        return True
    except Exception:
        return False


def tangent_neighbours(face, permissive=False):
    """Return the faces tangentially adjacent to ``face`` (YELLOW candidates)."""
    out = []
    seen = set()
    try:
        me = face.entityToken
        edges = face.edges
        for i in range(edges.count):
            edge = edges.item(i)
            efaces = edge.faces
            for k in range(efaces.count):
                nf = efaces.item(k)
                try:
                    tok = nf.entityToken
                except Exception:
                    continue
                if tok == me or tok in seen:
                    continue
                if are_faces_tangent(face, nf, edge, permissive=permissive):
                    seen.add(tok)
                    out.append(nf)
    except Exception:
        slog.log_exc("classify.tangent_neighbours")
    return out


def yellow_faces_for(modified_faces, target_tokens, permissive=False):
    """Faces tangentially adjacent to any modified face that were NOT targets.

    ``modified_faces``  : the faces the cascade actually changed (GREEN).
    ``target_tokens``   : set of entityTokens explicitly targeted (excluded).
    Returns a {token -> face} dict of YELLOW candidates (possibly dragged along).
    """
    out = {}
    tset = set(target_tokens or [])
    for f in modified_faces:
        for nf in tangent_neighbours(f, permissive=permissive):
            try:
                tok = nf.entityToken
            except Exception:
                continue
            if tok in tset or tok in out:
                continue
            out[tok] = nf
    return out


# --------------------------------------------------------------------------- #
# Whole-face classification record + automatic-mode gathering.
# --------------------------------------------------------------------------- #

def classify_face(face, feature_face_index=None,
                  small_area_cm2=DEFAULT_SMALL_FACE_AREA_CM2,
                  dense_count=DEFAULT_DENSE_CLUSTER_COUNT):
    """Return a classification dict for one face (never raises)."""
    rec = {
        "face": face,
        "token": None,
        "kind": "other",
        "side": "outside",
        "feature": None,
        "feature_kind": "other",
        "small": False,
        "dense": False,
    }
    try:
        rec["token"] = face.entityToken
    except Exception:
        slog.log_exc("classify.classify_face entityToken")
    try:
        rec["kind"] = geometry_kind(face)
        rec["side"] = feature_side(face)
        feat = creating_feature(face, feature_face_index) if feature_face_index else None
        rec["feature"] = feat
        rec["feature_kind"] = feature_kind_guess(face, feat)
        rec["small"] = is_small_face(face, small_area_cm2)
        rec["dense"] = is_dense_cluster(face, dense_count)
    except Exception:
        slog.log_exc("classify.classify_face")
    return rec


def gather_component_faces(component):
    """Yield every solid BRepFace of every solid body in ``component``.

    Used by automatic mode to enumerate candidate faces for recognition.
    """
    faces = []
    try:
        bodies = component.bRepBodies
    except Exception:
        return faces
    for b in range(bodies.count):
        try:
            body = bodies.item(b)
            if not body.isSolid:
                continue
            bfaces = body.faces
            for i in range(bfaces.count):
                faces.append(bfaces.item(i))
        except Exception:
            continue
    return faces


def auto_recognise(component,
                   small_area_cm2=DEFAULT_SMALL_FACE_AREA_CM2,
                   dense_count=DEFAULT_DENSE_CLUSTER_COUNT,
                   include_chamfer_fillet=True):
    """Classify every face of a component for automatic mode.

    Returns a list of classify_face records. Cylindrical/conical/planar faces
    become adjustable candidates; chamfer/fillet inclusion is governed by
    ``include_chamfer_fillet`` (the dialog's Ignore option maps to False).
    Dense/small faces are still returned (flagged) so the caller can ORANGE
    them rather than silently drop them.
    """
    index = build_feature_face_index(component)
    out = []
    for face in gather_component_faces(component):
        rec = classify_face(face, index, small_area_cm2, dense_count)
        if not include_chamfer_fillet and rec["feature_kind"] in ("chamfer", "fillet"):
            rec["skip_reason"] = "chamfer_fillet_ignored"
        out.append(rec)
    return out
