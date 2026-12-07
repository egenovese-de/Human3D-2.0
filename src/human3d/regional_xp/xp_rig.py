"""Fit MakeHuman's body bone hierarchy to landmarks in native XP coordinates."""
import json

import numpy as np
from scipy.sparse import coo_matrix, diags
from scipy.spatial import cKDTree

from ..bootstrap import ASSETS
from ..reconstruction import sha_file
from ..vision import MODEL_SHA256, PoseLandmarker
from .desktop_pose import section_depth


def fit_skeleton(assets, session, target, info, xp, faces, execution):
    skeleton = assets / "makehuman" / "default.mhskel"
    if sha_file(skeleton) != ASSETS[skeleton.name]:
        raise ValueError("The MakeHuman skeleton failed its integrity check.")
    # Only the skeletal hierarchy is read. The asset's vertex locators and
    # weight references are specific to its original mesh.
    hierarchy = json.loads(skeleton.read_text(encoding="utf-8"))["bones"]
    current = session.read_observation(target.id)
    if current is None or current[0].model_digest != MODEL_SHA256:
        model = assets / "pose.task"
        if sha_file(model) != MODEL_SHA256:
            raise ValueError("The target pose model failed its integrity check.")
        detector = PoseLandmarker(model, segmentation=True)
        detector.cancel_event = execution.cancel
        session.detect_photo(target.id, detector)
        execution.checkpoint()
        current = session.read_observation(target.id)
    if current is None:
        raise ValueError("No landmark observation is available for rigging.")
    detection, correction = current
    if correction is None and len(detection.candidates) != 1:
        raise ValueError("The selected XP subject has no unambiguous landmark observation.")
    pose = detection.visible_pose(correction.candidate if correction is not None else 0)

    raw = info["backend"]["subject_isolation"]
    x0, y0, x1, y1 = raw["crop_xyxy"]
    width, height = raw["source_wh"]
    triangles = xp[faces]
    near = cKDTree(xp[:, :2])
    lifted = {}
    fallback = []
    for index in (7, 8, 11, 12, 13, 14, 15, 16, 19, 20, 23, 24, 25, 26, 27, 28, 31, 32):
        execution.checkpoint()
        mark = pose[index]
        # Landmark coordinates and crop metadata both refer to the oriented image.
        u = 2 * (mark.x * width - x0) / (x1 - x0) - 1
        v = 1 - 2 * (mark.y * height - y0) / (y1 - y0)
        if not np.isfinite((u, v)).all():
            raise ValueError(f"Landmark {index} has no finite coordinate for rigging.")
        if not mark.observed:
            fallback.append(index)
        _, neighbors = near.query((u, v), k=min(16, len(xp)))
        prior = float(np.median(xp[neighbors, 2]))
        depth = section_depth(triangles, (u, v, prior))
        lifted[index] = np.asarray((u, v, prior if depth is None else depth))

    joints = body_segments(lifted, xp)
    bones = {name: {"parent": hierarchy[name]["parent"]} for name in joints}
    return bones, joints, fallback


def body_segments(points, surface):
    """Place the articulated body chains without consulting MakeHuman vertices."""
    hips = (points[23] + points[24]) / 2
    shoulders = (points[11] + points[12]) / 2
    ears = (points[7] + points[8]) / 2
    neck_end = ears * .72 + shoulders * .28
    crown = ears.copy()
    head_radius = max(np.linalg.norm(points[7] - points[8]),
                      .16 * np.linalg.norm(points[11] - points[12]))
    near_head = (np.abs(surface[:, 0] - ears[0]) <= head_radius)
    crown_heights = surface[near_head, 1]
    crown[1] = min(crown_heights.max(), ears[1] + head_radius) if len(crown_heights) else ears[1] + head_radius
    segments = {"root": (hips, hips + .12 * (shoulders - hips))}
    spine = np.linspace(hips, shoulders, 6)
    neck = np.linspace(shoulders, neck_end, 4)
    for i, name in enumerate(("spine05", "spine04", "spine03", "spine02", "spine01")):
        segments[name] = (spine[i], spine[i + 1])
    for i, name in enumerate(("neck01", "neck02", "neck03")):
        segments[name] = (neck[i], neck[i + 1])
    segments["head"] = (neck_end, crown)
    for s, side in enumerate(("L", "R")):
        shoulder, elbow, wrist, palm, hip, knee, ankle, toe = (
            points[index + s] for index in (11, 13, 15, 19, 23, 25, 27, 31))
        collar = shoulders + .75 * (shoulder - shoulders)
        segments.update({
            f"pelvis.{side}": (hips, hip),
            f"clavicle.{side}": (shoulders, collar),
            f"shoulder01.{side}": (collar, shoulder),
            f"wrist.{side}": (wrist, palm),
            f"foot.{side}": (ankle, toe),
        })
        for name, a, b in (("upperarm", shoulder, elbow), ("lowerarm", elbow, wrist),
                           ("upperleg", hip, knee), ("lowerleg", knee, ankle)):
            middle = (a + b) / 2
            segments[f"{name}01.{side}"] = (a, middle)
            segments[f"{name}02.{side}"] = (middle, b)
    return segments


def bind_weights(vertices, polygons, segments):
    """Compute body weights on the new quad connectivity and diffuse locally."""
    names = tuple(segments)
    distances = []
    for head, tail in segments.values():
        axis = tail - head
        delta = vertices - head
        fraction = (delta @ axis / (axis @ axis)).clip(0, 1) if axis.any() else 0.
        offsets = delta - np.asarray(fraction)[..., None] * axis
        distances.append(np.einsum("ij,ij->i", offsets, offsets))
    distance = np.stack(distances, axis=1)
    edges = np.sort(np.stack((polygons, np.roll(polygons, -1, axis=1)), axis=-1).reshape(-1, 2), axis=1)
    a, b = np.unique(edges[edges[:, 0] != edges[:, 1]], axis=0).T
    lengths = np.linalg.norm(vertices[a] - vertices[b], axis=1)
    scale = np.median(lengths)
    # Closest segments initialize the body regions. Mesh diffusion smooths the
    # transition along the new surface rather than across intervening space.
    scores = (scale ** 2 + distance) ** -2
    scores /= scores.sum(axis=1, keepdims=True)
    adjacency = coo_matrix((np.ones(2 * len(a)), (np.r_[a, b], np.r_[b, a])),
                           shape=(len(vertices), len(vertices))).tocsr()
    average = diags(1 / adjacency.sum(axis=1).A1) @ adjacency
    for _ in range(5):
        scores = (scores + average @ scores) / 2
    strongest = np.argsort(scores, axis=1, kind="stable")[:, -4:]
    weights = np.take_along_axis(scores, strongest, axis=1)
    weights /= weights.sum(axis=1, keepdims=True)
    return [{names[i]: float(w) for i, w in zip(row, values)} for row, values in zip(strongest, weights)]
