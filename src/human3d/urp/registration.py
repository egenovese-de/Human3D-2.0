"""Coherent weak-perspective cameras; no independent regional transforms."""
import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from ..observations import ObservationRef
from ..xp.backend import check_cancel


def native_projection(crop):
    """Native XYZ to EXIF-oriented source pixel-edge coordinates."""
    left, top, right, bottom = map(float, crop)
    side = right - left
    if not np.isfinite([left, top, right, bottom]).all() or side <= 0 or bottom - top != side:
        raise ValueError("Invalid square native crop")
    return np.array([[side / 2, 0, 0, left + side / 2],
                     [0, -side / 2, 0, top + side / 2]])


def to_native_xy(pixels, crop):
    matrix = native_projection(crop)
    return (np.asarray(pixels, dtype=float) - matrix[:, 3]) / np.diag(matrix[:, :2])


def fit_camera(points, image_xy, confidence):
    """Fit one right-handed scaled-orthographic camera in a y-up image frame.

    Inputs and outputs use row vectors. Scale is positive; Z translation is a
    gauge, never measured. Weights express landmark reliability, not variance.
    """
    p, q, w = map(lambda a: np.asarray(a, dtype=float), (points, image_xy, confidence))
    if p.ndim != 2 or p.shape[1] != 3 or q.shape != (len(p), 2) or w.shape != (len(p),):
        raise ValueError("Invalid camera correspondences")
    known = np.isfinite(p).all(1) & np.isfinite(q).all(1) & np.isfinite(w) & (w > 0)
    ids = np.flatnonzero(known)
    if len(ids) < 4:
        raise ValueError("Fewer than four supported correspondences")
    p, q, w = p[known], q[known], w[known]
    w = w / w.sum()
    root = np.sqrt(w)
    pc, qc = np.average(p, axis=0, weights=w), np.average(q, axis=0, weights=w)
    centered = (p - pc) * root[:, None]
    if np.linalg.matrix_rank(centered) < 3:
        raise ValueError("Coplanar or degenerate reference points: global camera not identifiable")
    affine = np.linalg.lstsq(centered, (q - qc) * root[:, None], rcond=None)[0].T
    u, s, vt = np.linalg.svd(affine, full_matrices=False)
    rows = u @ vt
    rotation = np.vstack((rows, np.cross(rows[0], rows[1])))
    scale = float(s.mean())
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("Degenerate camera scale")
    translation = qc - scale * (rotation @ pc)[:2]

    def project(x):
        rotation = Rotation.from_rotvec(x[:3]).as_matrix()
        scale = np.exp(x[3])
        return scale * (p @ rotation[:2].T) + x[4:6]

    def residual(x):
        return ((project(x) - q) * root[:, None]).ravel()

    x = np.r_[Rotation.from_matrix(rotation).as_rotvec(), np.log(scale), translation]
    result = least_squares(residual, x, method="lm", ftol=1e-10, xtol=1e-10, gtol=1e-10)
    rotation = Rotation.from_rotvec(result.x[:3]).as_matrix()
    scale = float(np.exp(result.x[3]))
    residual_xy = project(result.x) - q
    jacobian_s = np.linalg.svd(result.jac, compute_uv=False)
    return {"rotation": rotation.tolist(), "scale": scale, "translation_xy": result.x[4:6].tolist(),
            "correspondence_ids": ids.tolist(), "residual_xy": residual_xy.tolist(),
            "weighted_rms": float(np.sqrt(np.sum(w * np.sum(residual_xy**2, axis=1)))),
            "jacobian_singular_values": jacobian_s.tolist(), "converged": bool(result.success),
            "evaluations": int(result.nfev), "projection": "scaled orthographic, right-handed, y-up",
            "depth_translation": None, "metric_calibration": False}


def selected_pose(store, view):
    selected = view.get("pose_association", {})
    if selected.get("status") not in ("associated", "provisional"):
        raise ValueError("No associated pose")
    observation = view["pose"]["observation"]
    detection = store.observations.read_detection(
        ObservationRef(view["photo_id"], view["photo_digest"], observation))
    candidate = selected["candidate"]
    pose = detection.visible_pose(candidate)
    if len(pose) != 33:
        raise ValueError("Unsupported landmark layout")
    pixels = np.array([[p.x, p.y] for p in pose]) * detection.image_size
    weights = np.array([(p.visibility or 0.) * (p.presence or 0.)
                        if 0 <= p.x <= 1 and 0 <= p.y <= 1 else 0. for p in pose])
    world = (np.array(detection.world_landmarks[candidate])
             if candidate < len(detection.world_landmarks) else None)
    if world is not None and world.shape != (33, 3):
        world = None
    return pixels, weights, world


def finite_rows(array):
    return [row.tolist() if np.isfinite(row).all() else None for row in array]


def register_views(store, views, cancel):
    """Register a provisional target-pose frame; do not transfer support surfaces.

    Native x/y projection is known from PIFuHD preprocessing. A learned
    target pose can be fitted into that x/y frame with an arbitrary Z gauge.
    No camera calibrated to real metric geometry or native depth is implied.
    """
    check_cancel(cancel)
    target = views[0]
    crop = target.get("native_crop_xyxy")
    record = {"status": "partial", "target_photo_digest": target["photo_digest"],
              "coordinate_frame": "native crop X right, Y up, Z toward camera; normalized scale",
              "native_depth_gauge": "unresolved", "visibility": "not yet estimated",
              "supporting": [], "geometry_transfer_ready": False}
    if crop is None:
        record["reason"] = "Native crop unavailable"
        return record
    matrix = native_projection(crop)
    record["native_to_target_pixel_edges"] = matrix.tolist()
    record["native_projection_source"] = "exact preprocessing crop, not measured camera calibration"
    try:
        pixels, confidence, world = selected_pose(store, target)
        if world is None:
            raise ValueError("Target world landmark prediction unavailable")
        xy = to_native_xy(pixels, crop)
        fit = fit_camera(world, xy, confidence)
        rotation = np.asarray(fit["rotation"])
        shift = [*fit["translation_xy"], 0.]
        joints = fit["scale"] * (world @ rotation.T) + shift
        record["target_pose"] = {"status": "provisional", "fit": fit,
                                 "learned_joints_xyz": finite_rows(joints),
                                 "observed_native_xy": finite_rows(xy),
                                 "depth_gauge": "learned pose origin set to Z=0, not aligned to native depth",
                                 "evidence": "MediaPipe world prediction plus source-frame landmarks"}
    except (OSError, ValueError, KeyError, TypeError, IndexError, np.linalg.LinAlgError) as error:
        record["target_pose"] = {"status": "unavailable", "reason": str(error)}
        for view in views[1:]:
            record["supporting"].append({"photo_digest": view["photo_digest"],
                                        "status": "unregistered", "reason": "No shared target pose"})
        return record
    for view in views[1:]:
        check_cancel(cancel)
        row = {"photo_digest": view["photo_digest"], "status": "unregistered",
               "cross_view_identity": "unverified", "geometry_transfer_ready": False}
        try:
            support_pixels, support_confidence, _ = selected_pose(store, view)
            fit = fit_camera(joints, support_pixels * [1, -1], confidence * support_confidence)
            row.update(status="provisional_global_camera", fit=fit,
                       output_frame="support source pixel edges, x right y up; negate Y for source rows",
                       reason="Same-pose hypothesis only; articulated pose and native depth gauge unresolved")
        except (OSError, ValueError, KeyError, TypeError, IndexError, np.linalg.LinAlgError) as error:
            row["reason"] = str(error)
        record["supporting"].append(row)
    record["status"] = "provisional_pose_frame"
    return record
