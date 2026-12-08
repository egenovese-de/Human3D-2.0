"""Oriented photo observations and pose-aware registration for postXP."""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .backend import check_cancel, sha
from .highpoly_photo import project
from .postxp_evidence import cached

AXES = np.array([1., -1., -1.])
REGIONS = ("head/face", "neck", "chest", "abdomen/waist", "pelvis/gluteal") + tuple(
    f"{side} {part}" for side in ("left", "right")
    for part in ("shoulder", "upper arm", "elbow", "forearm", "wrist", "hand", "thigh", "knee", "lower leg", "ankle", "foot")
)
UNASSIGNED = "unassigned visible surface"
# Anchor sets align rotations as well as origins. Sets have regional alternatives
# for partial photographs. Missing anchors never fabricate a transformation.
ANCHORS = {
    "head/face": (0, 2, 5, 7, 8, 9, 10),
    "neck": (7, 8, 11, 12),
    "chest": (11, 12, 23, 24),
    "abdomen/waist": (11, 12, 23, 24),
    "pelvis/gluteal": (11, 12, 23, 24),
}
for index, side in enumerate(("left", "right")):
    ANCHORS.update({
        f"{side} shoulder": (11, 12, 13 + index, 23 + index),
        f"{side} elbow": tuple(i + index for i in (11, 13, 15, 17)),
        f"{side} wrist": tuple(i + index for i in (13, 15, 19, 21)),
        f"{side} ankle": tuple(i + index for i in (25, 27, 29, 31)),
        f"{side} upper arm": tuple(i + index for i in (11, 13, 15)) + (12 - index,),
        f"{side} forearm": tuple(i + index for i in (13, 15, 17, 19, 21)),
        f"{side} hand": tuple(i + index for i in (15, 17, 19, 21)),
        f"{side} thigh": tuple(i + index for i in (23, 25, 27)) + (24 - index,),
        f"{side} knee": tuple(i + index for i in (23, 25, 27)),
        f"{side} lower leg": tuple(i + index for i in (25, 27, 29, 31)),
        f"{side} foot": tuple(i + index for i in (27, 29, 31)),
    })


@dataclass(frozen=True)
class View:
    photo: object
    source: Path
    isolation: dict
    mask: bytes | None
    points: np.ndarray
    world: np.ndarray
    issue: str | None = None

    def crop_points(self):
        x, y, end, _ = self.isolation["crop_xyxy"]
        pixels = self.points * self.isolation["source_wh"]
        return ((pixels - [x, y]) / (end - x) * 2 - 1) * AXES[:2]

    def joints(self, origin_z=0.):
        xy = self.crop_points()
        world = self.world * AXES
        known = np.isfinite(xy).all(1) & np.isfinite(world).all(1)
        if known.sum() < 2:
            return np.column_stack((xy, np.full(len(xy), np.nan)))
        centered_xy = xy[known] - xy[known].mean(0)
        centered_world = world[known, :2] - world[known, :2].mean(0)
        span = np.linalg.norm(centered_world)
        if not span:
            return np.column_stack((xy, np.full(len(xy), np.nan)))
        scale = np.linalg.norm(centered_xy) / span
        z = world[:, 2] * scale
        return np.column_stack((xy, z + origin_z))

    def raster(self, size):
        crop = self.isolation["crop_xyxy"]
        with Image.open(self.source) as original:
            frame = ImageOps.exif_transpose(original).convert("RGBA")
            im = Image.new("RGB", frame.size, (127,) * 3)
            im.paste(frame, mask=frame.getchannel("A"))
        rgb = np.asarray(im.crop(crop).resize((size, size), Image.Resampling.BILINEAR))
        photo_frame = Image.new("L", im.size, 255)
        coverage = photo_frame
        if self.mask is not None:
            with Image.open(BytesIO(self.mask)) as mask:
                coverage = mask.convert("L")
        foreground = np.asarray(coverage.crop(crop).resize((size, size), Image.Resampling.NEAREST))
        foreground = (foreground != 0) & (foreground >= self.isolation["mask_threshold"] * 255)
        # Reuse the face-seeded color convention used by the appearance path.
        # This is material evidence only. Color alone never proves skin.
        chroma = rgb / np.maximum(rgb.sum(2, keepdims=True), 1)
        face = self.crop_points()[[0, 2, 5, 9, 10]]
        face = face[np.isfinite(face).all(1)]
        coords = np.rint(project(face, size)).astype(int)
        coords = coords[((coords >= 0) & (coords < size)).all(1)]
        cols, rows = coords.T
        seeds = chroma[rows, cols][foreground[rows, cols]]
        skin = np.zeros_like(foreground)
        covered = np.zeros_like(foreground)
        if len(seeds) >= 2:
            center = np.median(seeds, axis=0)
            spread = np.max(np.linalg.norm(seeds - center, axis=1))
            if spread <= .11:
                distance = np.linalg.norm(chroma - center, axis=2)
                skin = foreground & (rgb.max(2) >= 36) & (distance < .07)
                covered = foreground & (distance > max(.11, spread))
        inside = np.asarray(photo_frame.crop(crop).resize((size, size), Image.Resampling.NEAREST)) != 0
        return foreground, skin, covered, inside


def view_evidence(directory, source, photo, settings, pose_model, cancel, *, isolation=None, mask=None):
    if sha(source, cancel) != photo.digest:
        raise ValueError(f"{photo.name} failed the original photograph integrity check.")
    with Image.open(source) as image:
        width, height = ImageOps.exif_transpose(image).size
    model_id = sha(pose_model, cancel) if pose_model and pose_model.is_file() else None
    selection = isolation.get("subject_xyxy") if isolation else None
    identity = [photo.digest, model_id, selection, isolation is None, sha(Path(__file__))]

    def detect():
        points = np.full((33, 2), np.nan)
        world = np.full((33, 3), np.nan)
        segmentation = b""
        reason = "Pose model unavailable"
        if model_id:
            from ..vision import PoseLandmarker
            try:
                detector = PoseLandmarker(pose_model, segmentation=isolation is None, timeout=None, retain_partial=True)
                detector.cancel_event = cancel
                observation = detector.detect(source, photo.digest)
                scores = []
                for pose in observation.candidates:
                    usable = [(point.x * width, point.y * height, (point.visibility or 0) * (point.presence or 0))
                              for point in pose if point.observed]
                    if selection is not None:
                        left, top, right, bottom = selection
                        usable = [(x, y, score) for x, y, score in usable if left <= x < right and top <= y < bottom]
                    scores.append(sum(score for _, _, score in usable))
                reason = "No distinct subject correspondences in the frame"
                if scores and max(scores) > 0 and scores.count(max(scores)) == 1:
                    candidate = int(np.argmax(scores))
                    if selection is not None or len(scores) == 1:
                        for index, landmark in enumerate(observation.visible_pose(candidate)):
                            if landmark.observed:
                                points[index] = landmark.x, landmark.y
                                if candidate < len(observation.world_landmarks):
                                    world[index] = observation.world_landmarks[candidate][index]
                        if observation.masks and observation.masks[candidate]:
                            segmentation = observation.masks[candidate]
                        reason = ""
                    else:
                        reason = "Multiple possible subjects in a supporting photograph"
            except (OSError, ValueError, RuntimeError) as error:
                check_cancel(cancel)
                reason = str(error)
        return {"points": points, "world": world, "mask": np.frombuffer(segmentation, np.uint8), "reason": reason}

    _, data = cached(directory, "view", identity, ("points", "world", "mask", "reason"), detect, cancel)
    if isolation is None:
        mask = data["mask"].tobytes() or None
        bounds = (0, 0, width, height)
        if mask:
            with Image.open(BytesIO(mask)) as image:
                bounds = image.getbbox() or bounds
        left, top, right, bottom = bounds
        side = max(32, int(np.ceil(max(right - left, bottom - top) * (1 + settings.padding))))
        x, y = (left + right - side) // 2, (top + bottom - side) // 2
        isolation = {"crop_xyxy": [x, y, x + side, y + side], "subject_xyxy": list(bounds),
                     "source_wh": [width, height], "mask_threshold": settings.mask_threshold}
    return View(photo, source, isolation, mask, data["points"], data["world"], data["reason"].item() or None)


def segments(joints):
    def midpoint(indices):
        points = joints[list(indices)]
        usable = np.isfinite(points).all(1)
        return points[usable].mean(0) if usable.any() else np.full(joints.shape[1], np.nan)

    shoulders = midpoint((11, 12))
    head = midpoint((0, 2, 5, 7, 8))
    hips = midpoint((23, 24))
    upper = shoulders * .70 + hips * .30
    lower = shoulders * .25 + hips * .75
    result = {
        "head/face": (head, head + (head - shoulders) * .32) if np.isfinite(shoulders).all() else (head, head),
        "neck": (head * .55 + shoulders * .45, shoulders),
        "chest": (shoulders, upper),
        "abdomen/waist": (upper, lower),
        "pelvis/gluteal": (lower, hips),
    }
    for i, side in enumerate(("left", "right")):
        shoulder, elbow, wrist, hip, knee, ankle, heel, tip = joints[
            [index + i for index in (11, 13, 15, 23, 25, 27, 29, 31)]]
        result.update({
            f"{side} shoulder": (shoulder, shoulder * .84 + elbow * .16),
            f"{side} upper arm": (shoulder * .8 + elbow * .2, elbow * .88 + shoulder * .12),
            f"{side} elbow": (shoulder * .12 + elbow * .88, elbow * .88 + wrist * .12),
            f"{side} wrist": (wrist * .9 + elbow * .1, wrist),
            f"{side} ankle": (knee * .1 + ankle * .9, ankle),
            f"{side} forearm": (elbow * .87 + wrist * .13, wrist * .89 + elbow * .11),
            f"{side} hand": (wrist, midpoint((17 + i, 19 + i, 21 + i))),
            f"{side} thigh": (hip, hip * .22 + knee * .78),
            f"{side} knee": (hip * .18 + knee * .82, knee * .82 + ankle * .18),
            f"{side} lower leg": (knee * .78 + ankle * .22, knee * .11 + ankle * .89),
            f"{side} foot": (midpoint((27 + i, 29 + i)), tip),
        })
    return {name: pair for name, pair in result.items() if np.isfinite(pair).all()}


def label_points(points, parts):
    """Assign the closest supported segment. Unassigned is an explicit region."""
    labels = np.full(len(points), len(REGIONS), dtype=np.int16)
    best = np.full(len(points), np.inf)
    for name, (start, end) in parts.items():
        axis = end - start
        square = axis @ axis
        offset = points - start
        t = np.clip(offset @ axis / square, 0, 1) if square > 0 else np.zeros(len(points))
        distance = np.linalg.norm(offset - t[:, None] * axis, axis=1)
        # Segment proximity describes attribution, never whether to publish a surface.
        radius = max(np.sqrt(square) * .85, .045)
        if name in ("chest", "abdomen/waist", "pelvis/gluteal", "head/face"):
            radius *= 2
        better = (distance < best) & (distance <= radius)
        labels[better] = REGIONS.index(name)
        best[better] = distance[better]
    return labels


@dataclass(frozen=True)
class Similarity:
    rotation: np.ndarray
    scale: float
    offset: np.ndarray
    rms: float
    count: int

    def apply(self, points):
        return points @ self.rotation.T * self.scale + self.offset

    def inverse(self, points):
        return ((points - self.offset) / self.scale) @ self.rotation


def register(region, target_joints, support_joints):
    if region not in ANCHORS:
        return None
    ids = list(ANCHORS[region])
    a, b = target_joints[ids], support_joints[ids]
    known = np.isfinite(a).all(1) & np.isfinite(b).all(1)
    if known.sum() < 3:
        return None
    a, b = a[known], b[known]
    center_a, center_b = a.mean(0), b.mean(0)
    x, y = a - center_a, b - center_b
    if min(np.linalg.matrix_rank(x), np.linalg.matrix_rank(y)) < 2:
        return None
    u, singular, v = np.linalg.svd(x.T @ y)
    correction = np.ones(3)
    correction[-1] = np.sign(np.linalg.det(u @ v))
    rotation = (u @ np.diag(correction) @ v).T
    scale = float(singular @ correction / np.sum(x * x))
    if not np.isfinite(scale) or scale <= 0:
        return None
    offset = center_b - (center_a @ rotation.T) * scale
    rms = float(np.sqrt(np.mean(np.sum((a @ rotation.T * scale + offset - b) ** 2, axis=1))))
    return Similarity(rotation, scale, offset, rms, int(known.sum()))


def view_identity(view):
    return [view.photo.digest, view.isolation, sha256(view.mask).hexdigest() if view.mask else None,
            sha256(view.points.tobytes() + view.world.tobytes()).hexdigest()]
