"""Native mesh extraction and subject registration inside the XP CPU worker."""
from dataclasses import asdict
import gc
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from human3d.xp.highpoly_field import evaluate
from human3d.xp.highpoly_settings import available_ram


def isolate(model, image, settings, output):
    mask = None
    track = {"source_wh": list(image.size), "model_sizes": [512, 1024],
             "projection": "orthographic, crop-relative", "person_score": None}
    box = settings.crop
    if settings.mask:
        with Image.open(output / "alternate-mask.png") as source:
            mask = source.convert("L")
        if mask.size != image.size:
            raise ValueError("The alternate mask must match the EXIF-oriented source dimensions.")
        track["mask_source"] = "explicit"
    elif box is None:
        frame = image.copy()
        frame.thumbnail((settings.detector_size,) * 2, Image.Resampling.LANCZOS)
        tensor = model.torch.from_numpy(np.array(frame)).permute(2, 0, 1).float() / 255
        model.segmenter.transform.max_size = settings.detector_size
        model.segmenter.roi_heads.score_thresh = min(settings.confidence, 0.05)
        prediction = model.segmenter([tensor])[0]
        scores = prediction["scores"]
        candidates = model.torch.where((prediction["labels"] == 1) & (scores >= settings.confidence))[0]
        track["detector_frame_wh"] = list(frame.size)
        track["candidate_scores"] = scores[candidates].tolist()
        track["candidate_boxes"] = (prediction["boxes"][candidates].numpy() *
                                    np.tile(np.array(image.size) / frame.size, 2)).tolist()
        index = settings.subject_index
        if index is None and len(candidates):
            if len(candidates) > 1 and float(scores[candidates[0]] - scores[candidates[1]]) <= settings.ambiguity_margin:
                raise ValueError(f"Ambiguous target: candidate scores {track['candidate_scores']}, "
                                 f"source boxes {track['candidate_boxes']}. Set subject_index, crop or mask.")
            index = 0
        if index is not None:
            if index >= len(candidates):
                raise ValueError("The selected HighPoly detection is unavailable.")
            selected = int(candidates[index])
            mask = Image.fromarray((prediction["masks"][selected, 0].numpy() * 255).astype(np.uint8))
            mask = mask.resize(image.size, Image.Resampling.BILINEAR)
            track.update(mask_source="detector", person_score=float(scores[selected]), subject_index=index)
        elif not settings.unmasked_fallback:
            raise ValueError("No subject found. Provide a crop/mask or explicitly enable unmasked_fallback.")
    if mask is not None and box is None:
        threshold = max(1, round(255 * settings.mask_threshold))
        box = mask.point(lambda value: 255 if value >= threshold else 0).getbbox()
        if box is None:
            raise ValueError("The selected subject mask is empty at the configured threshold.")
    box = box or (0, 0, *image.size)
    left, top, right, bottom = box
    side = max(32, int(np.ceil(max(right - left, bottom - top) * (1 + settings.padding))))
    x, y = (left + right - side) // 2, (top + bottom - side) // 2
    square = (x, y, x + side, y + side)
    clipped = (max(0, x), max(0, y), min(image.width, x + side), min(image.height, y + side))
    if clipped[2] <= clipped[0] or clipped[3] <= clipped[1]:
        raise ValueError("The configured crop does not intersect the source photograph.")
    crop = Image.new("RGB", (side, side), (127,) * 3)
    crop.paste(image.crop(clipped), (clipped[0] - x, clipped[1] - y),
               mask.crop(clipped) if mask is not None else None)
    if mask is not None:
        mask.save(output / "subject-mask.png")
    track.update(crop_xyxy=list(square), subject_xyxy=list(box), mask_threshold=settings.mask_threshold,
                 padding=settings.padding, person_score_threshold=settings.confidence,
                 mask_source=track.get("mask_source", "unmasked"))
    return crop, track


def run(model, path, output, settings, timed, status):
    ram = available_ram()
    grid = settings.grid
    gib = 2 ** 30
    if shutil.disk_usage(output).free < grid ** 3 * 4:
        raise OSError("Insufficient temporary disk space for the requested HighPoly field.")
    if ram is not None and ram < max(3 * gib, grid ** 3 + 2 * gib):
        raise MemoryError("Insufficient available memory for the requested HighPoly grid and CPU model.")
    batch = settings.batch or (4096 if ram is not None and ram < 4 * gib else 8192)
    torch = model.torch
    timings = {}
    with TemporaryDirectory(prefix="field-", dir=output) as temporary:
        field = np.memmap(Path(temporary) / "occupancy.float32", mode="w+", dtype=np.float32,
                          shape=(grid,) * 3)
        try:
            with Image.open(path) as source, torch.inference_mode():
                crop, isolation = timed(timings, "Isolating subject", isolate,
                                        model, source.convert("RGB"), settings, output)
                del model.segmenter
                timed(timings, "Encoding image", model.features, crop)
                calibration = torch.eye(4)[None]
                calibration[0, 1, 1] = -1

                def query(coords):
                    nonlocal batch
                    while True:
                        try:
                            parts = []
                            for start in range(0, coords.shape[1], batch):
                                points = np.ascontiguousarray(coords[:, start:start + batch])
                                model.net.query(torch.from_numpy(points)[None], calibration)
                                parts.append(model.net.get_preds()[0][0].numpy())
                            return np.concatenate(parts) if len(parts) > 1 else parts[0]
                        except (MemoryError, RuntimeError) as error:
                            if batch <= 1 or (isinstance(error, RuntimeError)
                                              and not any(term in str(error).lower() for term in
                                                          ("allocate memory", "out of memory", "not enough memory"))):
                                raise
                        batch = max(1, batch // 2)
                        status(f"Reduced query batch to {batch} after an allocation failure")

                count = timed(timings, "Reconstructing volume", evaluate, grid, field, query, batch,
                              settings.coarse, settings.tolerance, settings.margin, status,
                              isovalue=settings.isovalue)
            del model.net
            gc.collect()
            transform = np.diag([2 / grid, -2 / grid, 2 / grid, 1])
            transform[:3, 3] = [-1, 1, -1]
            vertices, faces = timed(timings, "Extracting mesh", model.extract, field, transform, settings.isovalue)
        finally:
            # A failed solver frame can retain a view in its traceback. Windows
            # requires the owned mapping closed before unlinking the field.
            field._mmap.close()
    np.save(output / "native-vertices.npy", vertices)
    np.save(output / "native-faces.npy", faces)
    return {
        "subject_isolation": isolation, "grid_resolution": grid, "iso_level": settings.isovalue,
        "sampling": {key: asdict(settings)[key] for key in ("coarse", "tolerance", "margin")},
        "queries": count, "batch": batch, "available_ram_at_start_bytes": ram,
        "timings_seconds": timings, "native_axes": "+X image right, +Y image up, +Z toward camera",
        "metric_scale": "unknown", "appearance": "geometry only",
    }
