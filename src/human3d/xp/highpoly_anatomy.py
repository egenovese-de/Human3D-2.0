"""Section continuity around photograph-derived anatomical axes."""
import numpy as np
from scipy.ndimage import gaussian_filter, map_coordinates
from scipy.spatial import cKDTree

from .backend import check_cancel
from .highpoly_mesh import stable_step
from .highpoly_repair import displacement_summary, surface, unit


def landmarks(source, digest, isolation, model_path, cancel):
    if model_path is None or not model_path.is_file():
        return {}, {"reason": "MediaPipe pose checkpoint unavailable"}
    from ..vision import PoseLandmarker

    examiner = PoseLandmarker(model_path)
    examiner.cancel_event = cancel
    evidence = examiner.detect(source, digest)
    width, height = evidence.image_size
    left, top, right, bottom = isolation["subject_xyxy"]
    x, y, end, _ = isolation["crop_xyxy"]
    side = end - x
    scores, candidates = [], []
    for pose in evidence.candidates:
        points = np.array([(p.x * width - 0.5, p.y * height - 0.5,
                            (p.visibility or 0) * (p.presence or 0)) for p in pose])
        joints = points[[11, 12, 23, 24]]
        inside = ((joints[:, 0] >= left) & (joints[:, 0] < right)
                  & (joints[:, 1] >= top) & (joints[:, 1] < bottom))
        scores.append(float(np.mean(joints[:, 2] * inside)))
        candidates.append(points)
    ranking = np.argsort(scores)[::-1]
    if not len(ranking) or scores[ranking[0]] <= 0 or (
            len(ranking) > 1 and scores[ranking[0]] - scores[ranking[1]] < 0.15):
        return {}, {"reason": "No unambiguous landmarks for the selected subject", "candidate_scores": scores}
    points = candidates[ranking[0]]
    points[:, 0] = ((points[:, 0] - x + 0.5) / side) * 2 - 1
    points[:, 1] = 1 - ((points[:, 1] - y + 0.5) / side) * 2
    joints = {index: row for index, row in enumerate(points)
              if np.isfinite(row).all() and row[2] > 0}
    return joints, {"model_sha256": evidence.model_digest, "source_sha256": digest,
                    "candidate_scores": scores, "selected_candidate": int(ranking[0]),
                    "points_crop_xy_confidence": {str(i): p.tolist() for i, p in joints.items()}}


def segment_axes(vertices, joints):
    if not joints or not len(vertices):
        return {}, {}
    tree = cKDTree(vertices[:, :2])
    anchors = {}
    local_distance = max(float(np.ptp(vertices[:, 1])) / 40, 1e-6)
    for index, point in joints.items():
        distance, neighbors = tree.query(point[:2], k=min(len(vertices), 48))
        depth = float(np.median(vertices[np.atleast_1d(neighbors), 2]))
        confidence = float(point[2] / (1 + (np.mean(distance) / local_distance) ** 2))
        anchors[index] = (np.array([*point[:2], depth]), confidence)
    axes = {}

    def add(name, first, second, width):
        if first not in anchors or second not in anchors:
            return
        a, conf_a = anchors[first]
        b, conf_b = anchors[second]
        if np.linalg.norm(a - b) > np.finfo(np.float32).eps:
            axes[name] = (a, b, width, float(np.sqrt(conf_a * conf_b)))

    for name, ids in {"shoulder_center": (11, 12), "pelvis_center": (23, 24), "head_center": (7, 8),
                      "feet_center": (27, 28)}.items():
        if all(i in anchors for i in ids):
            a, b = [anchors[i] for i in ids]
            anchors[name] = ((a[0] + b[0]) / 2, min(a[1], b[1]))
    torso_width = (np.linalg.norm(anchors[11][0][:2] - anchors[12][0][:2]) if 11 in anchors and
                   12 in anchors else np.ptp(vertices[:, 0]) / 3)
    torso_width = max(float(torso_width), local_distance)
    if "shoulder_center" in anchors and "pelvis_center" in anchors:
        start, conf_start = anchors["pelvis_center"]
        end, conf_end = anchors["shoulder_center"]
        for name, t in (("gluteal", -0.22), ("abdomen", 0.42), ("chest", 0.75), ("upper_chest", 1.10)):
            anchors[name] = (start + t * (end - start), min(conf_start, conf_end))
        add("pelvis/gluteal", "gluteal", "abdomen", torso_width * 0.65)
        add("abdomen/waist", "pelvis_center", "chest", torso_width * 0.60)
        add("torso/chest", "abdomen", "upper_chest", torso_width * 0.65)
    add("neck/head", "shoulder_center", "head_center", torso_width * 0.46)
    for side, shoulder, elbow, wrist, hand, hip, knee, ankle, toe in (
            ("left", 11, 13, 15, 19, 23, 25, 27, 31),
            ("right", 12, 14, 16, 20, 24, 26, 28, 32)):
        for region, first, second, width in (
                ("shoulder", "shoulder_center", shoulder, 0.28),
                ("upper_arm", shoulder, elbow, 0.32), ("forearm", elbow, wrist, 0.26),
                ("hand", wrist, hand, 0.17), ("thigh", hip, knee, 0.45),
                ("shin", knee, ankle, 0.36), ("foot", ankle, toe, 0.24)):
            add(f"{side}_{region}", first, second, torso_width * width)
    return axes, {str(i): {"xyz": p.tolist(), "confidence": c} for i, (p, c) in anchors.items()}


def sectional_residual(vertices, axis, spacing):
    first, last, width, confidence = axis
    length = np.linalg.norm(last - first)
    direction = (last - first) / length
    u = unit(np.cross(direction, [0, 0, 1]))
    if np.linalg.norm(u) < 0.5:
        u = unit(np.cross(direction, [1, 0, 0]))
    v = np.cross(direction, u)
    candidates = np.flatnonzero(np.all((vertices >= np.minimum(first, last) - width) &
                                        (vertices <= np.maximum(first, last) + width), axis=1))
    offset = vertices[candidates] - first
    t = offset @ direction / length
    a, b = offset @ u, offset @ v
    radius = np.hypot(a, b)
    influence = (np.clip(1 - (radius / width) ** 4, 0, 1)
                 * np.clip((t + 0.2) / 0.25, 0, 1) * np.clip((1.2 - t) / 0.25, 0, 1))
    inside = influence > 0
    candidates, t, a, b, radius, influence = (
        values[inside] for values in (candidates, t, a, b, radius, influence))
    sections, sectors = max(6, int(np.ceil(length / spacing))), 24
    row = np.clip((t + 0.2) / 1.4 * (sections - 1), 0, sections - 1)
    angle = (np.arctan2(b, a) / (2 * np.pi) * sectors + sectors) % sectors
    bins = np.rint(row).astype(int) * sectors + np.rint(angle).astype(int) % sectors
    # Compare the same angular sector along the axis. This preserves separately
    # sampled front/back and left/right contours, without imposing symmetry.
    weight = np.bincount(bins, weights=influence, minlength=sections * sectors).reshape(sections, sectors)
    total = np.bincount(bins, weights=influence * radius, minlength=sections * sectors).reshape(weight.shape)

    def smooth(sigma):
        kwargs = {"sigma": (sigma, 0.75), "mode": ("nearest", "wrap")}
        return gaussian_filter(total, **kwargs) / np.maximum(gaussian_filter(weight, **kwargs), 1e-9)

    fine, broad = smooth(0.65), smooth(2.0)
    padded = np.pad(broad - fine, ((0, 0), (0, 1)), mode="wrap")
    residual = map_coordinates(padded, [row, angle], order=1, mode="nearest")
    radial = unit(a[:, None] * u + b[:, None] * v)
    return candidates, residual, radial, influence * confidence, int(np.count_nonzero(weight))


def reconstruct(vertices, faces, joints, grid, strength, cancel, sweeps=8):
    axes, references = segment_axes(vertices, joints)
    if not axes:
        return vertices, {"outcome": "partial", "reason": "Insufficient matched photographic axes",
                          "landmark_references": references}
    graph = surface(vertices, faces, cancel)
    points = np.asarray(vertices, np.float64)
    total = np.zeros_like(points)
    weights = np.zeros(len(points), np.float32)
    regions = {}
    # Measure cross-section profiles in normalized native units at a scale
    # above the grid spacing so finer sampling does not erase individual relief.
    spacing = max(4 / grid, float(np.ptp(points[:, 1])) / 72)
    for name, axis in axes.items():
        check_cancel(cancel)
        indices, residual, radial, weight, bins = sectional_residual(points, axis, spacing)
        projection = np.sum(radial * graph.normals[indices], axis=1)
        weight *= (~graph.protected[indices]) * (0.5 + 0.5 * abs(projection))
        total[indices] += (residual * weight)[:, None] * radial
        weights[indices] += weight
        regions[name] = {"supported_vertices": int(np.count_nonzero(weight)), "occupied_profile_bins": bins,
                         "axis_xyz": [axis[0].tolist(), axis[1].tolist()], "axis_confidence": axis[3],
                         "mean_abs_contour_residual": float(np.mean(abs(residual))) if len(residual) else None}
    total /= np.maximum(1, weights[:, None])
    # Blend section transitions and preserve boundary/junction positions.
    delta = total
    for _ in range(3):
        delta = (0.6 * delta + 0.4 * graph.mean(delta)) * (~graph.protected[:, None])
    step, numerical = stable_step(points, faces, points + strength * delta, cancel, sweeps)
    return step, {**numerical, "outcome": "complete" if np.any(weights) else "partial",
                  "landmark_references": references, "regions": regions, "section_spacing": spacing,
                  **displacement_summary(points, step)}
