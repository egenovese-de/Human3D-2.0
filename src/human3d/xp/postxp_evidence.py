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
    runtime = getattr(highpoly.provider, "root", None)
    packages = []
    if runtime:
        venv = Path(runtime) / "python"
        for path in (*venv.glob("lib/python*/site-packages"), venv / "Lib" / "site-packages"):
            packages.extend(p.name for p in path.glob("*.dist-info")
                            if p.name.split("-", 1)[0].lower() in {"numpy", "pillow", "torch", "torchvision",
                                                                   "geffnet", "onnxruntime"})
    identity = [target.digest, crop, model, sha(Path(highpoly_predict.__file__)), sorted(packages)]
    if name == "S1" and mask is not None:
        identity.append(sha256(mask).hexdigest())
    if name == "S2":
        identity.append(highpoly.settings.normal_fov)

    cache_status = "hit"

    def build():
        nonlocal cache_status
        cache_status = "miss"
        progress(f"Predicting {name} surface normals")
        if not (job / "photo-crop.png").is_file():
            prepare_frames(source, crop, mask, job)
        vectors, metadata = prediction(kind, job, highpoly.provider, highpoly.settings, cancel)
        if vectors is None:
            raise RuntimeError(metadata["reason"])
        return {"normals": vectors, "metadata": json.dumps(metadata)}

    cache, data = cached(directory, name, identity, ("normals", "metadata"), build, cancel)
    return data["normals"], {"cache_asset": cache.name, "cache_status": cache_status,
                             **json.loads(data["metadata"].item())}
