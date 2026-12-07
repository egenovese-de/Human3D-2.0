"""Automatic registration and reusable per-project evidence for postXP."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import numpy as np
from PIL import Image, ImageOps

from .backend import check_cancel, sha
from .highpoly_anatomy import landmarks
from .highpoly_photo import prediction

PREDICTORS = {"S1": "pifu", "S2": "normal", "S3": "metric"}
CACHE_VERSION = 1


def cached(directory, kind, identity, names, build, cancel):
    directory.mkdir(exist_ok=True, parents=True)
    key = sha256(json.dumps([CACHE_VERSION, kind, identity], sort_keys=True).encode()).hexdigest()
    path = directory / f"{kind}-{key}.npz"
    check_cancel(cancel)
    if path.is_file():
        try:
            with np.load(path, allow_pickle=False) as data:
                return path, {name: data[name] for name in names}
        except (OSError, ValueError, KeyError, BadZipFile):
            pass
    values = {name: np.asarray(value) for name, value in build().items()}
    check_cancel(cancel)
    with TemporaryDirectory(prefix=".evidence-", dir=directory) as work:
        candidate = Path(work) / path.name
        np.savez_compressed(candidate, **values)
        check_cancel(cancel)
        os.replace(candidate, path)
    return path, values


def torso_polygon(source, digest, isolation, vertices, pose_model, cancel):
    left, top, right, bottom = isolation["crop_xyxy"]
    side = right - left
    width, height = isolation["source_wh"]
    try:
        joints, pose = landmarks(source, digest, isolation, pose_model, cancel)
    except (OSError, RuntimeError, ValueError) as error:
        check_cancel(cancel)
        joints, pose = {}, {"reason": str(error)}
    if all(index in joints for index in (11, 12, 23, 24)):
        shoulder_left, shoulder_right, hip_left, hip_right = (
            np.array([left, top]) + (joints[index][:2] * [1, -1] + 1) * (side / 2)
            for index in (11, 12, 23, 24))
        shoulders = (shoulder_left + shoulder_right) / 2
        hips = (hip_left + hip_right) / 2
        axis = hips - shoulders
        if np.linalg.norm(axis) > 0:
            across = np.array([axis[1], -axis[0]]) / np.linalg.norm(axis)
            shoulder_span = abs((shoulder_right - shoulder_left) @ across)
            hip_span = abs((hip_right - hip_left) @ across)
            # Width margins include the outer torso beyond the tracked joints.
            upper = max(shoulder_span * .50, hip_span * .55, np.linalg.norm(axis) * .17)
            lower = max(hip_span * .75, shoulder_span * .49, upper * .7)
            points = [shoulders - across * upper, shoulders + across * upper,
                      hips + across * lower, hips - across * lower]
            return np.asarray(points).tolist(), {"method": "shoulder and hip landmarks", "pose": pose}

    xy0 = vertices[:, :2].min(axis=0)
    xy1 = vertices[:, :2].max(axis=0)
    x0 = max(0, left + (xy0[0] + 1) * side / 2)
    x1 = min(width, left + (xy1[0] + 1) * side / 2)
    y0 = max(0, top + (1 - xy1[1]) * side / 2)
    y1 = min(height, top + (1 - xy0[1]) * side / 2)
    # A proportional window keeps reconstruction available when a pose model
    # cannot track the torso. It is approximate for close-cropped photographs.
    center = (x0 + x1) / 2
    half = min((x1 - x0) / 2, (y1 - y0) * .13)
    upper, lower = y0 + (y1 - y0) * .17, y0 + (y1 - y0) * .49
    return [[center - half, upper], [center + half, upper],
            [center + half, lower], [center - half, lower]], {
                "method": "projected subject proportions", "pose": pose}


def prepare_frames(source, crop, mask, job):
    with Image.open(source) as image:
        oriented = ImageOps.exif_transpose(image).convert("RGBA")
        photo = Image.new("RGB", oriented.size, (127,) * 3)
        photo.paste(oriented, mask=oriented.getchannel("A"))
    left, top, right, bottom = crop
    clipped = max(0, left), max(0, top), min(photo.width, right), min(photo.height, bottom)
    frame = Image.new("RGB", (right - left, bottom - top), (127,) * 3)
    frame.paste(photo.crop(clipped), (clipped[0] - left, clipped[1] - top))
    frame.save(job / "photo-crop.png")
    if mask is not None:
        with Image.open(BytesIO(mask)) as image:
            frame = Image.composite(frame, Image.new("RGB", frame.size, (127,) * 3),
                                    image.convert("L").crop(crop))
    frame.save(job / "pifu-crop.png")


def normal_evidence(directory, source, target, isolation, mask, job, name, highpoly, cancel, progress):
    from . import highpoly_predict
    from .pifuhd import PIFU_HASH

    kind = PREDICTORS[name]
    model = {"S1": PIFU_HASH, "S2": highpoly_predict.NORMAL_SHA, "S3": highpoly_predict.METRIC_SHA}[name]
    crop = isolation["crop_xyxy"]
    identity = [target.digest, crop, model, sha(Path(highpoly_predict.__file__))]
    if name == "S1" and mask is not None:
        identity.append(sha256(mask).hexdigest())
    if name == "S2":
        identity.append(highpoly.settings.normal_fov)

    def build():
        progress(f"Predicting {name} surface normals")
        if not (job / "photo-crop.png").is_file():
            prepare_frames(source, crop, mask, job)
        vectors, metadata = prediction(kind, job, highpoly.provider, highpoly.settings, cancel)
        if vectors is None:
            raise RuntimeError(metadata["reason"])
        return {"normals": vectors, "metadata": json.dumps(metadata)}

    cache, data = cached(directory, name, identity, ("normals", "metadata"), build, cancel)
    return data["normals"], {"cache_asset": cache.name, **json.loads(data["metadata"].item())}
