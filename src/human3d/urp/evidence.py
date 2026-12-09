"""Source-frame observations for URP; no regional meshes and no registration.

Target mask: native Mask R-CNN inference (deferred to Stage 03).
Supporting masks: MediaPipe pose segmentation, in the same inference as pose.
Neither learned mask nor landmark predictions are measured 3-D anatomy.
"""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage

from .. import vision, vision_worker
from ..observations import ObservationRef, ObservationStore
from ..xp.backend import check_cancel, sha
from ..xp.service import verified


FRAME = "EXIF-oriented source; x right, y down; normalized image edge coordinates"
POSE_GROUP = "MediaPipe pose and optional segmentation, same source and inference"
SCHEMA = 1


def write_json_atomic(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
            temp = Path(out.name)
            json.dump(record, out, sort_keys=True, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def identity(*parts):
    return sha256(json.dumps([SCHEMA, *parts], sort_keys=True).encode()).hexdigest()


def image_size(source):
    with Image.open(source) as image:
        return tuple(ImageOps.exif_transpose(image).size)


@dataclass(frozen=True)
class PhotographicEvidence:
    target_digest: str
    supporting_digests: tuple[str, ...]
    views: tuple[dict, ...]
    status: str = "source-frame observations; native target evidence acquired in Stage 03"


class EvidenceStore:
    def __init__(self, directory):
        self.directory = Path(directory) / "urp-evidence"
        self.observations = ObservationStore(self.directory)

    def pose(self, photo, source, model, supporting, cancel, progress, *, factory=vision.PoseLandmarker):
        check_cancel(cancel)
        size = image_size(source)
        base = {"photo_id": photo.id, "photo_digest": photo.digest, "image_size": list(size),
                "role": "support" if supporting else "target", "frame": FRAME}
        if model is None or not model.is_file():
            return {**base, "pose": {"status": "unavailable", "reason": "MediaPipe pose model missing"}}, None
        try:
            model_digest = sha(model, cancel)
            import importlib.metadata
            versions = {name: importlib.metadata.version(name) for name in ("mediapipe", "Pillow", "numpy")}
            key = identity("pose", photo.digest, model_digest, supporting, versions,
                           sha(Path(vision.__file__)), sha(Path(vision_worker.__file__)))
            pointer = self.directory / "pose-index" / (key + ".json")
            cache = "hit"
            try:
                entry = json.loads(pointer.read_text(encoding="utf-8"))
                ref = ObservationRef(photo.id, photo.digest, entry["detection"])
                detected = self.observations.read_detection(ref)
                if detected.model_digest != model_digest or detected.image_size != size:
                    raise ValueError("Pose cache provenance mismatch.")
            except (OSError, ValueError, KeyError, TypeError):
                cache = "miss"
                progress(f"URP pose observation · {photo.name}")
                examiner = factory(model, segmentation=supporting, timeout=None, retain_partial=True)
                examiner.cancel_event = cancel
                detected = examiner.detect(source, photo.digest)
                check_cancel(cancel)
                if (detected.photo_digest != photo.digest or detected.model_digest != model_digest
                        or detected.image_size != size):
                    raise ValueError("Pose observation provenance mismatch.")
                digest = self.observations.write_detection(detected)
                ref = ObservationRef(photo.id, photo.digest, digest)
                write_json_atomic(pointer, {"detection": digest})
            return {**base, "pose": {"status": "available" if detected.candidates else "no_candidate",
                                    "observation": ref.detection, "model_sha256": model_digest,
                                    "cache": cache, "candidates": len(detected.candidates),
                                    "frame": FRAME, "correlation_group": POSE_GROUP,
                                    "world_landmarks": "learned model-relative estimates, not calibrated"}}, detected
        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as error:
            check_cancel(cancel)
            return {**base, "pose": {"status": "unavailable", "reason": str(error)}}, None

    def mask_geometry(self, mask, threshold, provenance, cancel):
        """Keep native mask raster resolution. Do not triangulate or infer occlusion."""
        check_cancel(cancel)
        with Image.open(BytesIO(mask)) as image:
            probability = np.asarray(image.convert("L"), dtype=np.float32) / 255
        foreground = probability >= threshold
        key = identity("mask-geometry", sha256(mask).hexdigest(), float(threshold),
                       sha(Path(__file__)))
        folder = self.directory / "mask-geometry"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (key + ".npz")
        pointer = path.with_suffix(".json")
        cache = "hit"
        try:
            entry = json.loads(pointer.read_text(encoding="utf-8"))
            if sha(path, cancel) != entry["sha256"]:
                raise ValueError("Mask geometry integrity mismatch.")
            with np.load(path, allow_pickle=False) as data:
                contour, gap = data["contour"], data["negative_space"]
                if any(a.shape != foreground.shape or a.dtype != np.bool_ for a in (contour, gap)):
                    raise ValueError("Mask geometry shape mismatch.")
        except (OSError, ValueError, KeyError, TypeError):
            cache = "miss"
            # Boundary lies inside foreground; bracketed background is
            # projected negative space, never a depth or anatomy estimate.
            contour = foreground & ~ndimage.binary_erosion(foreground, border_value=0)
            horizontal = (np.maximum.accumulate(foreground, axis=1)
                          & np.maximum.accumulate(foreground[:, ::-1], axis=1)[:, ::-1])
            vertical = (np.maximum.accumulate(foreground, axis=0)
                        & np.maximum.accumulate(foreground[::-1, :], axis=0)[::-1, :])
            gap = (horizontal | vertical) & ~foreground
            temp = None
            try:
                with NamedTemporaryFile(dir=folder, delete=False) as stream:
                    temp = Path(stream.name)
                    np.savez_compressed(stream, contour=contour, negative_space=gap)
                    stream.flush()
                    os.fsync(stream.fileno())
                check_cancel(cancel)
                digest = sha(temp, cancel)
                os.replace(temp, path)
                entry = {"sha256": digest}
                write_json_atomic(pointer, entry)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
        return {**provenance, "status": "available" if foreground.any() else "empty",
                "threshold": float(threshold), "frame": FRAME,
                "shape_yx": list(foreground.shape), "foreground_pixels": int(foreground.sum()),
                "contour_pixels": int(contour.sum()), "negative_space_pixels": int(gap.sum()),
                "frame_contact": bool(foreground[0].any() or foreground[-1].any()
                                      or foreground[:, 0].any() or foreground[:, -1].any()),
                "negative_space_semantics": "background bracketed by foreground on rows or columns; not measured depth",
                "geometry_artifact": path.relative_to(self.directory).as_posix(),
                "geometry_sha256": entry["sha256"], "cache": cache}

    def support_mask(self, view, detection, cancel):
        # Do not silently match an arbitrary person across photos.
        if detection is None or len(detection.candidates) != 1:
            return {"status": "unassociated", "reason": "Exactly one pose candidate required for provisional support association"}
        if not detection.masks or detection.masks[0] is None:
            return {"status": "unavailable", "reason": "Pose model returned no usable segmentation"}
        with Image.open(BytesIO(detection.masks[0])) as image:
            if image.size != detection.image_size:
                raise ValueError("Supporting mask does not match the oriented source frame.")
        return self.mask_geometry(detection.masks[0], .5, {
            "source": "MediaPipe pose segmentation", "association": "single candidate; cross-view identity unverified",
            "model_sha256": detection.model_digest, "observation": view["pose"]["observation"],
            "candidate": 0, "correlation_group": POSE_GROUP}, cancel)

    def native_mask(self, result, cancel):
        info = result.metadata
        backend = info["diagnostics"].get("backend", {})
        isolation = backend.get("subject_isolation", {})
        if "subject-mask.png" not in info["artifacts"]:
            return {"status": "unavailable", "reason": "Native inference returned no subject mask"}
        mask = verified(result, "subject-mask.png").read_bytes()
        oriented = info["diagnostics"].get("preprocessing", {}).get("oriented_wh")
        with Image.open(BytesIO(mask)) as image:
            if oriented is not None and list(image.size) != oriented:
                raise ValueError("Native mask does not match the oriented source frame.")
        return self.mask_geometry(mask, isolation.get("mask_threshold", .5), {
            "source": "native inference subject mask", "native_result": result.id,
            "artifact": "subject-mask.png", "artifact_sha256": info["artifacts"]["subject-mask.png"]["sha256"],
            "model_sha256": backend.get("weights", {}).get("maskrcnn_resnet50_fpn_coco-bf2d0c1e.pth"),
            "mask_source": isolation.get("mask_source", "unknown"),
            "correlation_group": "native target reconstruction inputs"}, cancel)


def associate_target_pose(detection, isolation):
    """Select a pose using source-frame torso containment, not native 3-D vertices."""
    if detection is None or not detection.candidates:
        return {"status": "unavailable", "reason": "No pose candidates"}
    box = isolation.get("subject_xyxy")
    if box is None:
        return {"status": "unassociated", "reason": "Native subject bounds unavailable"}
    width, height = detection.image_size
    left, top, right, bottom = box
    scores = []
    for pose in detection.candidates:
        values = []
        for i in (11, 12, 23, 24):
            if i >= len(pose):
                continue
            p = pose[i]
            x, y = p.x * width, p.y * height
            conf = (p.visibility or 0.) * (p.presence or 0.)
            values.append(conf if left <= x < right and top <= y < bottom else 0.)
        scores.append(float(sum(values) / 4))
    order = np.argsort(scores)[::-1]
    if scores[order[0]] <= 0 or (len(order) > 1 and scores[order[0]] - scores[order[1]] < .15):
        return {"status": "unassociated", "candidate_scores": scores, "reason": "No unambiguous torso association"}
    return {"status": "associated", "candidate": int(order[0]), "candidate_scores": scores,
            "method": "confidence-weighted torso containment in native detector subject bounds"}
