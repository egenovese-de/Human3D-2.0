"""Single-target input preparation, mesh validation and atomic XP publication."""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import numpy as np
from PIL import Image, ImageOps

from ..originals import OriginalStore
from ..project_store import sync_directory
from ..reconstruction import Result, utc_now, write_json
from .backend import Provider, check_cancel, sha
from .mesh import inspect, read_native, write_obj

ENGINE_ID = "xp"
FORMATS = {"JPEG", "PNG", "WEBP", "BMP", "TIFF"}
SCHEMA = 1


def prepare(source, destination):
    with Image.open(source) as image:
        if image.format not in FORMATS or getattr(image, "n_frames", 1) != 1:
            raise ValueError("XP requires a single-frame JPEG, PNG, WebP, BMP or TIFF image.")
        if min(image.size) < 64 or image.width * image.height > 64_000_000:
            raise ValueError("XP accepts images of at least 64 × 64 pixels and at most 64 megapixels.")
        details = {"original_wh": list(image.size), "source_format": image.format}
        image.verify()
    with Image.open(source) as image:
        details["exif_orientation"] = int(image.getexif().get(274, 1))
        frame = ImageOps.exif_transpose(image)
        # Flatten alpha onto neutral gray. RGB conversion and PNG output discard EXIF.
        rgba = frame.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, (127, 127, 127))
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        details["oriented_wh"] = list(rgb.size)
        rgb.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        details.update(processed_wh=list(rgb.size), resampling="Lanczos",
                       exif_transposed=True, alpha_background="RGB 127", output="RGB PNG")
        rgb.save(destination)
    return details


@dataclass(frozen=True)
class XPService:
    directory: Path
    provider: Provider
    revision: str

    @property
    def results_directory(self):
        return self.directory / "xp-results"

    def results(self):
        results = []
        for record in self.results_directory.glob("*/result.json"):
            if record.parent.name.startswith("."):
                continue
            try:
                metadata = json.loads(record.read_text(encoding="utf-8"))
                request = metadata["request"]
                if (metadata["schema_version"] == SCHEMA and metadata["status"] == "complete"
                        and request["id"] == record.parent.name and request["engine"] == ENGINE_ID):
                    results.append(Result(record.parent, metadata))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return sorted(results, key=lambda result: (result.metadata["finished_at"], result.id), reverse=True)

    def generate(self, target, cancel, progress):
        start = perf_counter()
        stamp = utc_now()
        identity = uuid4().hex
        self.results_directory.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix=".attempt-", dir=self.results_directory) as temporary:
            output = Path(temporary) / "publish"
            output.mkdir()
            check_cancel(cancel)
            progress("Validating target image")
            source = OriginalStore(self.directory).path(target.digest)
            if sha(source, cancel) != target.digest:
                raise ValueError("The original target image failed its integrity check.")
            job = Path(temporary) / "job"
            job.mkdir()
            prepared = job / "input.png"
            processing = prepare(source, prepared)
            prepared_hash = sha(prepared, cancel)
            preprocessing_seconds = perf_counter() - start
            provider_started = perf_counter()
            provenance = self.provider.reconstruct(job, cancel, progress)
            provider_seconds = perf_counter() - provider_started
            check_cancel(cancel)
            progress("Validating mesh")
            validation_started = perf_counter()
            native = output / "native.obj"
            shutil.move(job / "native.obj", native)
            vertices, faces, normals, mesh = inspect(*read_native(native))
            validation_seconds = perf_counter() - validation_started
            progress("Preparing viewport and OBJ")
            export_started = perf_counter()
            write_obj(output / "inspection.obj", vertices, faces, normals)
            np.savez_compressed(output / "preview.npz", vertices=vertices, faces=faces)
            warnings = ["Absolute scale is unknown. The unobserved surface is inferred."]
            for key, label in (("boundary_edges", "boundary edges"), ("nonmanifold_edges", "non-manifold edges")):
                if mesh[key]:
                    warnings.append(f"Mesh has {mesh[key]} {label}.")
            if mesh["component_count"] > 1:
                warnings.append(f"Mesh contains {mesh['component_count']} connected components.")
            if mesh["raw_faces"] != mesh["faces"]:
                warnings.append(f"Removed {mesh['raw_faces'] - mesh['faces']} invalid or degenerate faces.")
            stages = {
                "Validating target image": preprocessing_seconds,
                **provenance["timings_seconds"],
                "Validating mesh": validation_seconds,
                "Preparing viewport and OBJ": perf_counter() - export_started,
            }
            artifacts = {path.name: {"sha256": sha(path, cancel), "bytes": path.stat().st_size}
                         for path in output.iterdir()}
            metadata = {
                "schema_version": SCHEMA, "status": "complete", "error": None,
                "request": {"id": identity, "engine": ENGINE_ID, "application_revision": self.revision,
                            "started_at": stamp, "photos": {"target": target.id, "photos": [asdict(target)]}},
                "finished_at": utc_now(), "duration_seconds": perf_counter() - start, "artifacts": artifacts,
                "diagnostics": {
                    "executed_engine": ENGINE_ID, "warnings": warnings, "metrics": mesh,
                    "stages": [{"stage": stage, "outcome": "complete", "seconds": seconds}
                               for stage, seconds in stages.items()],
                    "preprocessing": {**processing, "input_sha256": target.digest,
                                      "prepared_png_sha256": prepared_hash},
                    "backend": {**provenance, "provider_wall_seconds": provider_seconds},
                },
            }
            write_json(output / "result.json", metadata)
            check_cancel(cancel)
            destination = self.results_directory / identity
            os.replace(output, destination)
            sync_directory(self.results_directory)
        return Result(destination, metadata)


def verified(result, name):
    path = result.file(name)
    if sha(path) != result.metadata["artifacts"][name]["sha256"]:
        raise ValueError(f"Stored XP artifact failed its integrity check: {name}")
    return path


def export_obj(result, destination):
    if destination.suffix.lower() != ".obj":
        raise ValueError("Use the .obj file extension.")
    source = verified(result, "inspection.obj")
    temporary = None
    try:
        with source.open("rb") as stream, NamedTemporaryFile(dir=destination.parent, delete=False) as out:
            temporary = Path(out.name)
            shutil.copyfileobj(stream, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
