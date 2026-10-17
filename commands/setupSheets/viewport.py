"""Viewport image capture with automatic camera framing.

For each setup:
1. Ensure we are in the Manufacturing (CAM) workspace.
2. Activate the setup so its geometry is shown.
3. Orient the camera to an isometric view aligned with the setup's WCS.
4. Optionally toggle in-process stock visibility.
5. Save the viewport as a PNG.

Viewport diagnostic information is written to %TEMP%/SetupSheets_viewport.txt
on every run so that camera/orientation issues can be debugged.
"""

from __future__ import annotations

import math
import os
import time
import tempfile
from typing import TYPE_CHECKING

import adsk.cam  # type: ignore
import adsk.core  # type: ignore

if TYPE_CHECKING:
    from .sheet_data import SheetData


# ---------------------------------------------------------------------------
# Viewport diagnostic log
# ---------------------------------------------------------------------------

_vp_log: list[str] = []


def _vlog(msg: str) -> None:
    _vp_log.append(msg)


def _vp_flush_log() -> None:
    path = os.path.join(tempfile.gettempdir(), "SetupSheets_viewport.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(_vp_log))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def capture_setup_images(
    cam: adsk.cam.CAM,
    sheet_data: "SheetData",
    settings: dict,
    viewport: adsk.core.Viewport,
    progress_callback=None,
) -> dict[str, str]:
    """Capture and save an image for each setup.

    Returns a mapping of ``setup.name -> image_path``.

    *progress_callback*, when provided, is called as
    ``progress_callback(current_index, total, setup_name)`` before each
    setup is processed.  This lets the caller update a progress dialog.
    """
    _vp_log.clear()
    _vlog("=== SetupSheets Viewport Capture ===")

    width = settings.get("image_width", 1920)
    height = settings.get("image_height", 1080)
    show_stock = settings.get("show_in_process_stock", False)
    _debug_logging = settings.get("debug_logging", False)

    vault = settings.get("obsidian_vault_path", "")
    img_folder = settings.get("obsidian_image_folder", "Setup Sheets/images")
    if vault and os.path.isdir(vault):
        out_dir = os.path.join(vault, img_folder)
    else:
        out_dir = os.path.join(tempfile.gettempdir(), "SetupSheets")
    os.makedirs(out_dir, exist_ok=True)

    app = adsk.core.Application.get()

    # Ensure we are in the Manufacturing workspace.
    _ensure_cam_workspace(app)

    image_paths: dict[str, str] = {}

    total_setups = len(sheet_data.setups)
    for idx, setup_info in enumerate(sheet_data.setups):
        # Notify caller of progress.
        if progress_callback:
            try:
                progress_callback(idx, total_setups, setup_info.name)
            except Exception:
                pass

        # Use original_name (Fusion API name) for lookup, display name for logging.
        api_name = setup_info.original_name or setup_info.name
        _vlog(f"\n--- Setup: {setup_info.name} (api: {api_name}) ---")
        setup_obj = _find_setup_by_name(cam, api_name)
        if setup_obj is None:
            _vlog("  setup_obj NOT FOUND — skipping")
            continue

        # 1. Activate the setup.
        _activate_setup(cam, setup_obj, app)

        # 2. Toggle in-process stock.
        _set_stock_visibility(app, show_stock)
        _flush(2)

        # 3. Orient camera.
        _orient_and_fit(viewport, setup_obj, cam)
        _flush(4)

        # 4. Save image.
        safe_name = _safe_filename(
            f"{sheet_data.document_name}_{setup_info.name}"
        )
        img_path = os.path.join(out_dir, f"{safe_name}.png")
        viewport.saveAsImageFile(img_path, width, height)
        image_paths[setup_info.name] = img_path
        _vlog(f"  Saved: {img_path}")

    if _debug_logging:
        _vp_flush_log()
    return image_paths


# ---------------------------------------------------------------------------
# Workspace management
# ---------------------------------------------------------------------------

_CAM_WORKSPACE_ID = "CAMEnvironment"


def _ensure_cam_workspace(app: adsk.core.Application) -> None:
    """Switch to the Manufacturing (CAM) workspace if not already there."""
    try:
        ui = app.userInterface
        ws = ui.workspaces.itemById(_CAM_WORKSPACE_ID)
        if ws:
            _vlog(f"  CAM workspace active: {ws.isActive}")
            if not ws.isActive:
                ws.activate()
                _flush(20)
                _vlog("  Activated CAM workspace")
    except Exception as e:
        _vlog(f"  ensure_cam_workspace ERROR: {e}")


# ---------------------------------------------------------------------------
# Setup activation
# ---------------------------------------------------------------------------

def _activate_setup(
    cam: adsk.cam.CAM,
    setup: adsk.cam.Setup,
    app: adsk.core.Application,
) -> None:
    """Reliably activate a setup so only its geometry is shown.

    Uses *both* ``cam.activeSetup`` assignment and ``setup.activate()``
    to maximise compatibility across Fusion 360 versions.  The property
    assignment updates internal CAM state while ``activate()`` triggers
    the full UI sync (component visibility, fixture visibility, and
    view-cube alignment).
    """
    _vlog(f"  Activating setup: {setup.name}")

    # Log current state.
    try:
        _vlog(f"    cam.activeSetup before: {cam.activeSetup.name if cam.activeSetup else 'None'}")
    except Exception:
        _vlog("    cam.activeSetup before: ERROR")

    # Step 1 — set the property (widely available, updates internal state).
    try:
        cam.activeSetup = setup
        _flush(6)
        _vlog("    cam.activeSetup = setup OK")
    except Exception as e:
        _vlog(f"    cam.activeSetup = setup ERROR: {e}")

    # Step 2 — call activate() for full UI sync (fixture/viewcube).
    try:
        setup.activate()
        _flush(16)
        _vlog("    setup.activate() OK")
    except Exception as e:
        _vlog(f"    setup.activate() ERROR: {e}")

    # Extra settle time for large assemblies.
    _flush(10)

    # Verify.
    try:
        current = cam.activeSetup
        _vlog(f"    cam.activeSetup after: {current.name if current else 'None'}")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Camera orientation
# ---------------------------------------------------------------------------

def _orient_and_fit(viewport: adsk.core.Viewport, setup=None, cam=None) -> None:
    """Set the camera to a standard isometric view and fit to geometry.

    Strategy:
    1. Read the setup's WCS transform (origin + orientation).
    2. Build a camera looking at the stock bounding box centre from a
       direction 45° above and 45° to the right of the WCS front view.
    3. Fall back to global ViewOrientations enum values.
    4. Always call viewport.fit() at the end.
    """
    oriented = False

    # --- Attempt 1: WCS-oriented camera ------------------------------------
    if setup is not None:
        oriented = _orient_from_wcs_params(viewport, setup)

    # --- Attempt 2: ViewOrientations enum ----------------------------------
    if not oriented:
        oriented = _orient_via_enum(viewport)

    # Let the viewport settle before fitting.
    _flush(4)

    # Always fit to visible geometry — call twice for reliability.
    for attempt in range(2):
        try:
            viewport.fit()
            _flush(6)
            _vlog(f"    viewport.fit() attempt {attempt + 1} OK")
        except Exception as e:
            _vlog(f"    viewport.fit() attempt {attempt + 1} ERROR: {e}")


def _orient_via_enum(viewport: adsk.core.Viewport) -> bool:
    """Try setting the camera via ViewOrientations enum."""
    for orient_name in (
        "IsoTopRightViewOrientation",
        "IsoTopLeftViewOrientation",
        "FrontViewOrientation",
        "TopViewOrientation",
    ):
        try:
            orient_val = getattr(adsk.core.ViewOrientations, orient_name, None)
            if orient_val is None:
                continue
            camera = viewport.camera
            camera.isSmoothTransition = False
            camera.isFitView = False
            camera.viewOrientation = orient_val
            viewport.camera = camera
            _flush(6)
            _vlog(f"    ViewOrientation {orient_name} set OK")
            return True
        except Exception as e:
            _vlog(f"    ViewOrientation {orient_name} ERROR: {e}")
            continue
    return False


def _orient_from_wcs_params(viewport: adsk.core.Viewport, setup) -> bool:
    """Orient the camera 45° above and 45° to the right of the setup's WCS.

    The view is kept *level* so that the WCS XY plane appears horizontal.

    Strategy (in priority order):
    1. ``setup.workCoordinateSystem`` — ``Matrix3D`` decoded via
       ``getAsCoordinateSystem()`` (returns a tuple in Python!) or
       ``asArray()`` with correct column-major extraction.
    2. Setup parameters ``wcs_orientation_axisX/Y/Z``.
    3. Operation parameters ``view_orientation_axisX/Y/Z``.
    4. Global identity axes as fallback.
    """
    _vlog("    Attempting WCS-oriented camera...")

    x_ax = y_ax = z_ax = None
    origin = None

    # --- Step 1: setup.workCoordinateSystem (Matrix3D) ---------------------
    try:
        wcs = getattr(setup, "workCoordinateSystem", None)
        if wcs is not None:
            _vlog(f"      setup.workCoordinateSystem type={type(wcs).__name__}")
            mat = None
            if hasattr(wcs, "getAsCoordinateSystem") or hasattr(wcs, "asArray"):
                mat = wcs
            elif hasattr(wcs, "transform"):
                mat = wcs.transform
            elif hasattr(wcs, "getMatrix"):
                mat = wcs.getMatrix()

            if mat is not None:
                # --- Approach 1a: getAsCoordinateSystem() ---
                # In the Fusion *Python* API, output parameters are returned
                # as a tuple — the passed-in objects are NOT modified in place.
                if hasattr(mat, "getAsCoordinateSystem"):
                    try:
                        result = mat.getAsCoordinateSystem(
                            adsk.core.Point3D.create(0, 0, 0),
                            adsk.core.Vector3D.create(1, 0, 0),
                            adsk.core.Vector3D.create(0, 1, 0),
                            adsk.core.Vector3D.create(0, 0, 1),
                        )
                        # result is (bool, Point3D, Vector3D, Vector3D, Vector3D)
                        if result and len(result) >= 5 and result[0]:
                            origin = result[1]
                            x_ax = result[2]
                            y_ax = result[3]
                            z_ax = result[4]
                            _vlog(f"      WCS origin (getAsCS): ({origin.x:.3f}, {origin.y:.3f}, {origin.z:.3f})")
                            _vlog(f"      WCS X (getAsCS): ({x_ax.x:.4f}, {x_ax.y:.4f}, {x_ax.z:.4f})")
                            _vlog(f"      WCS Y (getAsCS): ({y_ax.x:.4f}, {y_ax.y:.4f}, {y_ax.z:.4f})")
                            _vlog(f"      WCS Z (getAsCS): ({z_ax.x:.4f}, {z_ax.y:.4f}, {z_ax.z:.4f})")
                        else:
                            _vlog(f"      getAsCoordinateSystem returned: {result}")
                    except Exception as e1:
                        _vlog(f"      getAsCoordinateSystem ERROR: {e1}")

                # --- Approach 1b: asArray() with column-major extraction ---
                # Fallback if getAsCoordinateSystem didn't yield results.
                if (x_ax is None or y_ax is None or z_ax is None) and hasattr(mat, "asArray"):
                    try:
                        m = mat.asArray()
                        _vlog(f"      WCS asArray[0:16]: {[f'{v:.4f}' for v in m]}")
                        # Fusion Matrix3D.asArray() is row-major:
                        #   [r00, r01, r02, tx,
                        #    r10, r11, r12, ty,
                        #    r20, r21, r22, tz,
                        #    0,   0,   0,   1 ]
                        # Columns are the basis vectors:
                        x_ax = adsk.core.Vector3D.create(m[0], m[4], m[8])
                        y_ax = adsk.core.Vector3D.create(m[1], m[5], m[9])
                        z_ax = adsk.core.Vector3D.create(m[2], m[6], m[10])
                        origin = adsk.core.Point3D.create(m[3], m[7], m[11])
                        _vlog(f"      WCS origin (asArray): ({origin.x:.3f}, {origin.y:.3f}, {origin.z:.3f})")
                        _vlog(f"      WCS X (asArray col): ({x_ax.x:.4f}, {x_ax.y:.4f}, {x_ax.z:.4f})")
                        _vlog(f"      WCS Y (asArray col): ({y_ax.x:.4f}, {y_ax.y:.4f}, {y_ax.z:.4f})")
                        _vlog(f"      WCS Z (asArray col): ({z_ax.x:.4f}, {z_ax.y:.4f}, {z_ax.z:.4f})")
                    except Exception as e2:
                        _vlog(f"      asArray ERROR: {e2}")
        else:
            _vlog("      setup.workCoordinateSystem is None — will try parameters")
    except Exception as e:
        _vlog(f"      workCoordinateSystem ERROR: {e}")

    # --- Step 2: Setup parameters wcs_orientation_axisX/Y/Z ----------------
    if x_ax is None or y_ax is None or z_ax is None:
        _vlog("      Trying setup parameters for WCS axes...")
        try:
            sp = setup.parameters
            if sp is not None:
                sx = _read_wcs_axis_from_param(sp, "wcs_orientation_axisX", "setup X")
                sy = _read_wcs_axis_from_param(sp, "wcs_orientation_axisY", "setup Y")
                sz = _read_wcs_axis_from_param(sp, "wcs_orientation_axisZ", "setup Z")
                if sx: x_ax = sx
                if sy: y_ax = sy
                if sz: z_ax = sz
        except Exception as e:
            _vlog(f"      Setup param axis ERROR: {e}")

    # --- Step 3: Operation parameters view_orientation_axisX/Y/Z -----------
    if x_ax is None or y_ax is None or z_ax is None:
        ops = None
        try:
            all_ops = getattr(setup, "allOperations", None)
            if all_ops and all_ops.count > 0:
                ops = [all_ops.item(i) for i in range(all_ops.count)]
        except Exception:
            pass
        if ops:
            op = ops[0]
            _vlog(f"      Reading WCS axes from op '{getattr(op, 'name', '?')}'")
            if x_ax is None:
                x_ax = _read_wcs_axis_from_param(
                    op.parameters, "view_orientation_axisX", "op X"
                )
            if y_ax is None:
                y_ax = _read_wcs_axis_from_param(
                    op.parameters, "view_orientation_axisY", "op Y"
                )
            if z_ax is None:
                z_ax = _read_wcs_axis_from_param(
                    op.parameters, "view_orientation_axisZ", "op Z"
                )

    # --- Step 4: Default to global axes ------------------------------------
    if x_ax is None: x_ax = adsk.core.Vector3D.create(1, 0, 0)
    if y_ax is None: y_ax = adsk.core.Vector3D.create(0, 1, 0)
    if z_ax is None: z_ax = adsk.core.Vector3D.create(0, 0, 1)

    _vlog(f"      Final WCS X: ({x_ax.x:.4f}, {x_ax.y:.4f}, {x_ax.z:.4f})")
    _vlog(f"      Final WCS Y: ({y_ax.x:.4f}, {y_ax.y:.4f}, {y_ax.z:.4f})")
    _vlog(f"      Final WCS Z: ({z_ax.x:.4f}, {z_ax.y:.4f}, {z_ax.z:.4f})")

    # --- Compute camera target (stock centre or WCS origin) ----------------
    if origin is None:
        origin = adsk.core.Point3D.create(0, 0, 0)
    try:
        bb = setup.stockBoundingBox
        if bb:
            origin = adsk.core.Point3D.create(
                (bb.minPoint.x + bb.maxPoint.x) / 2,
                (bb.minPoint.y + bb.maxPoint.y) / 2,
                (bb.minPoint.z + bb.maxPoint.z) / 2,
            )
            _vlog(f"      Target (stock centre): ({origin.x:.3f}, {origin.y:.3f}, {origin.z:.3f})")
    except Exception:
        _vlog(f"      Using WCS origin as target: ({origin.x:.3f}, {origin.y:.3f}, {origin.z:.3f})")

    # --- Build eye direction: true isometric, 45° right of WCS front ------
    # In the WCS local frame, the "front" view looks along -Y.
    # Azimuth 45° rotates from -Y toward +X (right-hand side).
    # Elevation = arctan(1/√2) ≈ 35.264° — the true isometric angle.
    azimuth = math.radians(45)
    elevation = math.atan(1.0 / math.sqrt(2.0))  # ≈ 35.264°
    lx = math.cos(elevation) * math.sin(azimuth)
    ly = -math.cos(elevation) * math.cos(azimuth)
    lz = math.sin(elevation)

    # Transform the local direction into model space using WCS axes.
    eye_dir = adsk.core.Vector3D.create(
        lx * x_ax.x + ly * y_ax.x + lz * z_ax.x,
        lx * x_ax.y + ly * y_ax.y + lz * z_ax.y,
        lx * x_ax.z + ly * y_ax.z + lz * z_ax.z,
    )
    eye_dir.normalize()
    _vlog(f"      Eye dir (model): ({eye_dir.x:.4f}, {eye_dir.y:.4f}, {eye_dir.z:.4f})")

    # --- Compute a level up-vector via cross products ----------------------
    # We want the camera to be level relative to the WCS XY plane.
    # 1. "right" on screen = view_dir × wcs_z  (horizontal in WCS XY)
    # 2. "up" on screen    = right × view_dir   (perpendicular to both)
    # This guarantees the WCS XY plane projects as a horizontal line.
    wcs_z_model = adsk.core.Vector3D.create(z_ax.x, z_ax.y, z_ax.z)
    view_dir = adsk.core.Vector3D.create(-eye_dir.x, -eye_dir.y, -eye_dir.z)

    right = view_dir.crossProduct(wcs_z_model)
    right.normalize()
    up_vec = right.crossProduct(view_dir)
    up_vec.normalize()
    _vlog(f"      Camera right (model): ({right.x:.4f}, {right.y:.4f}, {right.z:.4f})")
    _vlog(f"      Camera up   (model): ({up_vec.x:.4f}, {up_vec.y:.4f}, {up_vec.z:.4f})")

    # --- Apply camera orientation (fit() will adjust zoom afterward) -------
    camera = viewport.camera
    camera.isSmoothTransition = False
    camera.isFitView = False          # let viewport.fit() handle extent

    dist = 100.0  # arbitrary; viewport.fit() will correct the zoom
    camera.eye = adsk.core.Point3D.create(
        origin.x + eye_dir.x * dist,
        origin.y + eye_dir.y * dist,
        origin.z + eye_dir.z * dist,
    )
    camera.target = origin
    camera.upVector = up_vec
    viewport.camera = camera
    _flush(6)
    _vlog("      WCS camera set OK")
    return True


def _read_wcs_axis_from_param(params, param_name: str, label: str):
    """Read a WCS axis vector from a parameters collection.

    Handles the CadObjectParameterValue → BaseVector chain that Fusion 360
    uses for wcs_orientation_axisX/Y/Z parameters.  BaseVector is a SWIG
    wrapper around std::vector<Base> containing 3 numeric elements.
    """
    try:
        p = params.itemByName(param_name)
        if p is None:
            return None
        val = p.value
        if val is None:
            return None

        # Try the recursive _extract_vector first (handles many types).
        vec = _extract_vector_from(val)
        if vec:
            _vlog(f"      {label}: ({vec.x:.4f}, {vec.y:.4f}, {vec.z:.4f})")
            return vec

        _vlog(f"      {label}: could not decode type={type(val).__name__}")
        return None
    except Exception as e:
        _vlog(f"      {label}: ERROR {e}")
        return None


def _extract_vector_from(obj, depth=0):
    """Recursively extract a Vector3D from Fusion API objects.

    Handles: Vector3D, Point3D, ConstructionAxis, ConstructionPlane,
    CadObjectParameterValue, BaseVector (SWIG std::vector<Base>),
    and general iterables.
    """
    if obj is None or depth > 5:
        return None

    # Direct xyz (Vector3D, Point3D)
    if hasattr(obj, "x") and hasattr(obj, "y") and hasattr(obj, "z"):
        try:
            return adsk.core.Vector3D.create(float(obj.x), float(obj.y), float(obj.z))
        except Exception:
            pass

    # Cast to Vector3D
    try:
        v3 = adsk.core.Vector3D.cast(obj)
        if v3 and hasattr(v3, "x"):
            return v3
    except Exception:
        pass

    # Geometry chains: .direction, .normal
    for attr in ("direction", "normal"):
        try:
            v = getattr(obj, attr, None)
            if v is not None:
                result = _extract_vector_from(v, depth + 1)
                if result:
                    return result
        except Exception:
            pass

    # .geometry intermediate
    try:
        geom = getattr(obj, "geometry", None)
        if geom is not None and geom is not obj:
            result = _extract_vector_from(geom, depth + 1)
            if result:
                return result
    except Exception:
        pass

    # .value (CadObjectParameterValue → inner object)
    try:
        inner = getattr(obj, "value", None)
        if inner is not None and inner is not obj:
            result = _extract_vector_from(inner, depth + 1)
            if result:
                return result
    except Exception:
        pass

    # BaseVector / SWIG std::vector — has .size() and indexing via []
    # or iteration. Contains Base objects whose .value gives the float.
    if hasattr(obj, "size"):
        try:
            sz = int(obj.size())
            if sz >= 3:
                coords = []
                for i in range(3):
                    item = obj[i] if hasattr(obj, "__getitem__") else None
                    if item is None:
                        break
                    # Each item may be a Base wrapper — unwrap .value
                    if hasattr(item, "value"):
                        coords.append(float(item.value))
                    else:
                        coords.append(float(item))
                if len(coords) == 3:
                    return adsk.core.Vector3D.create(coords[0], coords[1], coords[2])
        except Exception:
            pass

    # Iterable with .count / .item (Fusion ObjectCollection)
    if hasattr(obj, "count") and hasattr(obj, "item"):
        try:
            cnt = int(obj.count)
            if cnt >= 3:
                coords = []
                for i in range(3):
                    item = obj.item(i)
                    if hasattr(item, "value"):
                        coords.append(float(item.value))
                    else:
                        coords.append(float(item))
                if len(coords) == 3:
                    return adsk.core.Vector3D.create(coords[0], coords[1], coords[2])
        except Exception:
            pass

    # Python iterable fallback
    try:
        items = list(obj)
        if len(items) >= 3:
            return adsk.core.Vector3D.create(
                float(items[0]), float(items[1]), float(items[2])
            )
    except Exception:
        pass

    return None


# ---------------------------------------------------------------------------
# In-process stock toggle
# ---------------------------------------------------------------------------

_IPS_CMD_IDS = [
    "CAMDisplayStockSimulationCmd",
    "CAMDisplayInProcessStockCmd",
    "DisplayInProcessStock",
]


def _set_stock_visibility(app: adsk.core.Application, visible: bool) -> None:
    """Toggle in-process stock display.

    Uses the setup's visibilityManager when available, falling back to
    command-definition execution.
    """
    _vlog(f"  Setting stock visibility: {visible}")

    # Approach 1: use the active setup's visibilityManager.
    try:
        cam_product = adsk.cam.CAM.cast(app.activeProduct)
        if cam_product and cam_product.activeSetup:
            vm = getattr(cam_product.activeSetup, "visibilityManager", None)
            if vm is not None:
                # Try setStockVisibility or similar methods.
                for method_name in ("setInProcessStockVisible",
                                    "setStockVisible",
                                    "showInProcessStock"):
                    fn = getattr(vm, method_name, None)
                    if fn and callable(fn):
                        fn(visible)
                        _flush(3)
                        _vlog(f"    {method_name}({visible}) OK")
                        return
                # Try property-based setting.
                for prop_name in ("isInProcessStockVisible",
                                  "isStockVisible"):
                    if hasattr(vm, prop_name):
                        try:
                            setattr(vm, prop_name, visible)
                            _flush(3)
                            _vlog(f"    vm.{prop_name} = {visible} OK")
                            return
                        except Exception:
                            pass
                _vlog(f"    visibilityManager attrs: "
                      f"{[a for a in dir(vm) if not a.startswith('_')]}")
    except Exception as e:
        _vlog(f"    visibilityManager approach ERROR: {e}")

    # Approach 2: command-definition toggle (only if we want stock ON).
    if visible:
        ui = app.userInterface
        for cmd_id in _IPS_CMD_IDS:
            try:
                cmd_def = ui.commandDefinitions.itemById(cmd_id)
                if cmd_def:
                    cmd_def.execute()
                    _flush(3)
                    _vlog(f"    Executed command {cmd_id}")
                    return
            except Exception:
                continue
    _vlog("    Stock visibility: no method succeeded")


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _flush(n: int = 1) -> None:
    """Pump the Fusion event loop *n* times to let the viewport settle."""
    for _ in range(n):
        adsk.doEvents()
        time.sleep(0.12)


def _find_setup_by_name(cam: adsk.cam.CAM, name: str):
    """Find a setup object by display name."""
    for i in range(cam.setups.count):
        s = cam.setups.item(i)
        if s.name == name:
            return s
    return None


def _safe_filename(name: str) -> str:
    """Strip characters that are invalid in file names."""
    keep = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_- ")
    return "".join(c if c in keep else "_" for c in name).strip()
