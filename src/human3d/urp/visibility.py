"""Visibility and target-frame observations without regional mesh generation."""
from dataclasses import dataclass
from pathlib import Path
import numpy as np
from PIL import Image
from scipy import ndimage

from ..xp.backend import check_cancel
from ..xp.highpoly_photo import project, rasterize
from ..xp.service import verified


@dataclass
class TargetEvidence:
    size: int
    probability: np.ndarray | None
    observed: np.ndarray
    foreground: np.ndarray | None
    front: np.ndarray
    back: np.ndarray
    normals: np.ndarray | None
    crop: tuple
    grid: int

    def summary(self):
        return {"raster_size": self.size, "observed_pixels": int(self.observed.sum()),
                "mask_available": self.foreground is not None,
                "projected_pixels": int(np.isfinite(self.front).sum()),
                "front_normal_available": self.normals is not None,
                "visibility_source": "native triangle z-buffer, positive Z toward camera",
                "normal_source": "PIFuHD front prediction; correlated with native initialization",
                "support_geometry_transfer": "not enabled"}

    def persist(self, path):
        arrays = {"observed": self.observed, "front_depth": self.front,
                  "back_depth": self.back}
        if self.probability is not None:
            arrays["subject_probability"] = self.probability
            arrays["foreground"] = self.foreground
        np.savez_compressed(path, **arrays)


def build_target(raw, vertices, faces, grid, cancel):
    backend = raw.metadata["diagnostics"].get("backend", {})
    isolation = backend.get("subject_isolation", {})
    crop = isolation.get("crop_xyxy")
    if crop is None:
        raise ValueError("Native crop unavailable.")
    left, top, right, bottom = map(int, crop)
    side = right - left
    if side <= 0 or bottom - top != side:
        raise ValueError("Native crop is not square.")
    size = max(2, min(grid, side))
    wh = raw.metadata["diagnostics"].get("preprocessing", {}).get("oriented_wh")
    if wh is None:
        wh = isolation.get("source_wh")
    if wh is None:
        raise ValueError("Oriented source size unavailable.")
    x = left + (np.arange(size) + .5) * side / size
    y = top + (np.arange(size) + .5) * side / size
    observed = ((x >= 0) & (x < wh[0]))[None, :] & ((y >= 0) & (y < wh[1]))[:, None]
    probability = foreground = None
    if "subject-mask.png" in raw.metadata["artifacts"]:
        with Image.open(verified(raw, "subject-mask.png")) as source:
            if tuple(source.size) != tuple(wh):
                raise ValueError("Native mask and source coordinates disagree.")
            probability = np.asarray(source.convert("L").crop(tuple(crop)).resize(
                (size, size), Image.Resampling.BILINEAR), dtype=np.float32) / 255.
        foreground = (probability >= isolation.get("mask_threshold", .5)) & observed
    check_cancel(cancel)
    front = rasterize(vertices, faces, size, cancel)
    back = -rasterize(vertices * [1, 1, -1], faces, size, cancel)
    normals = None
    name = backend.get("native_normals", {}).get("front", {}).get("artifact")
    if name and name in raw.metadata["artifacts"]:
        array = np.load(verified(raw, name), allow_pickle=False)
        if array.ndim == 4 and array.shape[:2] == (1, 3):
            array = np.moveaxis(array[0], 0, -1)
        if array.ndim == 3 and array.shape[2] == 3 and np.isfinite(array).all():
            normals = array
    return TargetEvidence(size, probability, observed, foreground, front, back, normals, tuple(crop), grid)


def sample(array, xy, *, order=1, cval=0):
    return ndimage.map_coordinates(array, [xy[:, 1], xy[:, 0]], order=order,
                                   mode="constant", cval=cval, prefilter=False)


def vertex_visibility(vertices, evidence):
    xy = project(vertices, evidence.size)
    # Pixel-edge convention: a vertex at crop edge is outside sampled centers.
    ij = np.rint(xy).astype(np.int64)
    inside = ((ij >= 0) & (ij < evidence.size)).all(1)
    clipped = np.clip(ij, 0, evidence.size - 1)
    x, y = clipped.T
    valid = inside & evidence.observed[y, x]
    front, back = evidence.front[y, x], evidence.back[y, x]
    tolerance = 2 * max(2 / evidence.grid, 2 / evidence.size)
    visible = valid & np.isfinite(front) & (np.abs(front - vertices[:, 2]) <= tolerance)
    posterior = valid & np.isfinite(back) & (np.abs(back - vertices[:, 2]) <= tolerance)
    return xy, valid, visible, posterior


def signed_distance(mask):
    field = ndimage.distance_transform_edt(~mask) - ndimage.distance_transform_edt(mask)
    return field - .5 * np.sign(field)


def silhouette_constraints(vertices, evidence):
    xy, valid, visible, posterior = vertex_visibility(vertices, evidence)
    delta = np.zeros((len(vertices), 2), dtype=float)
    weight = np.zeros(len(vertices), dtype=float)
    mask = evidence.foreground
    predicted = np.isfinite(evidence.front)
    if mask is None or not mask.any() or not (evidence.observed & ~mask).any() or not predicted.any():
        return delta, weight, {"status": "unavailable", "reason": "No informative foreground/background mask"}
    field = signed_distance(mask)
    gy, gx = np.gradient(field)
    distance = sample(field, xy)
    gradient = np.column_stack((sample(gx, xy), sample(gy, xy)))
    length = np.linalg.norm(gradient, axis=1)
    good = valid & (visible | posterior) & (length > 1e-8)
    rim = np.abs(sample(signed_distance(predicted), xy))
    # Do not constrain cropped boundaries or match remote unrelated contours.
    # These are continuous weights, not a reconstruction acceptance gate.
    known_distance = sample(ndimage.distance_transform_edt(evidence.observed), xy)
    weight[good] = np.exp(-.5 * (rim[good] / 2.)**2) * np.minimum(1., known_distance[good] / 3)
    weight /= 1 + (distance / max(2., evidence.size * .04))**2
    delta[good] = (-distance[good, None] * gradient[good] / length[good, None]) * [2/evidence.size, -2/evidence.size]
    union = (predicted | mask) & evidence.observed
    intersection = predicted & mask & evidence.observed
    return delta, weight, {"status": "available", "silhouette_iou": float(intersection.sum()/max(1,union.sum())),
                           "constrained_vertices": int(np.count_nonzero(weight > 1e-8)),
                           "mean_abs_contour_residual_px": float(np.average(abs(distance), weights=weight)) if weight.sum() else None}


def normal_observations(vertices, evidence):
    xy, valid, visible, _ = vertex_visibility(vertices, evidence)
    vectors = np.zeros((len(vertices), 3), dtype=float)
    weight = np.zeros(len(vertices), dtype=float)
    if evidence.normals is None or evidence.foreground is None:
        return vectors, weight
    height, width = evidence.normals.shape[:2]
    xy_model = (xy + .5) * [width/evidence.size, height/evidence.size] - .5
    vectors[:] = np.column_stack([sample(evidence.normals[:, :, i], xy_model) for i in range(3)])
    norm = np.linalg.norm(vectors, axis=1)
    good = valid & visible & (norm > 1e-5) & (sample(evidence.foreground.astype(np.float32), xy) > .9)
    vectors[good] /= norm[good, None]
    vectors[~good] = 0
    weight[good] = 1.
    return vectors, weight
