"""Atomic, independently inspectable HighPoly stages for Generate Experimental XP."""
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import numpy as np
from PIL import Image, ImageOps

from ..originals import OriginalStore
from ..project_store import sync_directory
from ..reconstruction import Result, utc_now, write_json
from .backend import check_cancel, sha
from .highpoly_mesh import mapped_mesh, preview, usable
from .highpoly_settings import HighPolySettings, logical_cpus
from .pifuhd import COMMIT, PIFU_HASH, SEGMENTER_HASH
from .service import FORMATS, verified

ENGINE_ID = "highpoly"
RAW, REPAIRED, ANATOMICAL, REFINED = (
    "Raw HighPoly", "Repaired HighPoly", "Anatomical HighPoly", "Refined HighPoly",
)
SCHEMA = 1
CACHE_VERSION = 1
# Released worker fingerprints, recorded for both LF and CRLF checkouts.
# Changes after 9441007 only affect diagnostics and temporary-file cleanup.
PRE_RUNTIME_FIX_HASHES = {
    "highpoly_inference.py": (
        "9b8d80669b8bfa4d2bc3dca89a0b0661fc8c0e720cd1d4a6f2dd4114dc974ced",
        "268c9cad90abda462d0e66a9cc8a4d7caf887457a6e85546de5d9347f77d7eb8"),
    "pifuhd.py": (
        "0ec96583ee1479bb078582f69bcfaa03e4f16f65b255e9cb844c0c3506203f96",
        "efe436f897bf0624bd72b14b1730596ba765fb34725a995fce922b4ccaba426d"),
}
# Earlier samplers are geometrically equivalent only at isovalue 0.5.
PRE_ISOVALUE_SAMPLER = {
    "highpoly_field.py": (
        "79293bcf9101366ad02954883c8cfe08caca9c08c6184a093cf17e3233b8b11b",
        "0e6663225221a97eff80c1d78d037cf33d22459759efd3a3daa99a92eff05bb5"),
    "highpoly_inference.py": (
        "b097818106eb57d4155606ff41dd1476358bbf05e68fe3ad3c68b3c2c4d82eeb",
        "c543121b3b3e7fdeee7501a77ce943c973542c95da6d5ae1c7e60bbad48424b1"),
}
LEGACY_EXTRACTOR_HASHES = {
    "highpoly_inference.py": (
        "f56234affb7f06e11e548790700412d0970abc6556ffcc0abbdc6546db29e6c7",
        "f49794f55cb9e54c6e14b4985eee2f8c1bd1cbb2f7446feb11f7ecc82e362ac8"),
    "pifuhd.py": (
        "c1fa6886c1c0d4152092666b8a7b83b5b137273104c5cd20eb23e218a39becf6",
        "e2d2a587cdd5187c470d1f9af7f838823fbeae355ff8463663830e4018087260"),
}


def implementation_hashes():
    hashes = {}
    for name in ("highpoly_field.py", "highpoly_inference.py", "pifuhd.py"):
        source = Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
        hashes[name] = sha256(source).hexdigest(), sha256(source.replace(b"\n", b"\r\n")).hexdigest()
    return hashes


def prepare(source, destination):
    with Image.open(source) as image:
        if image.format not in FORMATS or getattr(image, "n_frames", 1) != 1:
            raise ValueError("HighPoly requires a supported single-frame photograph.")
        details = {"original_wh": list(image.size), "source_format": image.format,
                   "exif_orientation": int(image.getexif().get(274, 1))}
        frame = ImageOps.exif_transpose(image).convert("RGBA")
        rgb = Image.new("RGB", frame.size, (127,) * 3)
        rgb.paste(frame, mask=frame.getchannel("A"))
        rgb.save(destination)
        details.update(oriented_wh=list(rgb.size), model_preprocessing="EXIF and alpha compositing")
    return details


@dataclass(frozen=True)
class HighPolyService:
    directory: Path
    provider: object
    revision: str
    settings: HighPolySettings = HighPolySettings()
    pose_model: Path | None = None

    @property
    def results_directory(self):
        return self.directory / "highpoly-results"

    def results(self):
        results = []
        for record in self.results_directory.glob("*/result.json"):
            if record.parent.name.startswith("."):
                continue
            try:
                info = json.loads(record.read_text(encoding="utf-8"))
                request = info["request"]
                if (info["schema_version"] == SCHEMA and info["status"] == "complete"
                        and request["id"] == record.parent.name and request["engine"] == ENGINE_ID):
                    results.append(Result(record.parent, info))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return sorted(results, key=lambda result: (result.metadata["finished_at"], result.id), reverse=True)

    def raw_key(self, digest, mask_digest, implementation, *, legacy_extractor=False):
        settings = asdict(self.settings)
        for key in ("mask", "repair", "repair_connectivity", "repair_denoise", "repair_self_intersections",
                    "deformation_sweeps", "anatomy", "refine",
                    "repair_strength", "anatomy_strength", "photo_strength", "photo_raster",
                    "normal_fov", "photo_solver_tolerance", "photo_solver_iterations"):
            del settings[key]
        settings["threads"] = settings["threads"] or logical_cpus()
        if legacy_extractor:
            del settings["isovalue"]
        identity = [CACHE_VERSION, digest, mask_digest, COMMIT, PIFU_HASH, SEGMENTER_HASH,
                    type(self.provider).__module__, type(self.provider).__qualname__, implementation, settings]
        runtime = getattr(self.provider, "root", None)
        if runtime is not None:
            venv = Path(runtime) / "python"
            packages = [*venv.glob("lib/python*/site-packages"), venv / "Lib" / "site-packages"]
            dependency_metadata = sorted({
                metadata.name for folder in packages for metadata in folder.glob("*.dist-info")
                if metadata.name.split("-", 1)[0].lower() in
                {"torch", "torchvision", "numpy", "pillow", "scikit_image", "scipy"}
            })
            if dependency_metadata:
                identity.append(dependency_metadata)
        return sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def raw_keys(self, digest, mask_digest):
        current = implementation_hashes()
        yield self.raw_key(digest, mask_digest, {name: pair[0] for name, pair in current.items()})
        for line_ending in (0, 1):
            released = {name: pair[line_ending] for name, pair in (current | PRE_RUNTIME_FIX_HASHES).items()}
            yield self.raw_key(digest, mask_digest, released)
            if self.settings.isovalue == 0.5:
                previous = released | {name: pair[line_ending] for name, pair in PRE_ISOVALUE_SAMPLER.items()}
                yield self.raw_key(digest, mask_digest, previous)
                legacy = previous | {name: pair[line_ending] for name, pair in LEGACY_EXTRACTOR_HASHES.items()}
                yield self.raw_key(digest, mask_digest, legacy, legacy_extractor=True)

    def find_raw(self, *keys):
        for result in self.results():
            info = result.metadata
            if info.get("raw_cache_key") in keys and info.get("stage") == RAW:
                return result
        return None

    def publish(self, target, attempt, stage, mesh, details, files, parent, key, started, cancel, *, reuse=None):
        vertices, faces = mesh
        identity = uuid4().hex
        with TemporaryDirectory(prefix=".publish-", dir=self.results_directory) as work:
            folder = Path(work) / "stage"
            folder.mkdir()
            # Identical immutable geometry can share its existing disk storage while
            # each publication retains independent source and attempt metadata.
            names = ("vertices.npy", "faces.npy", "preview.npz")
            if reuse is not None:
                try:
                    for name in names:
                        source = verified(reuse, name)
                        try:
                            os.link(source, folder / name)
                        except OSError:
                            shutil.copyfile(source, folder / name)
                    counts = reuse.metadata["diagnostics"]
                    preview_vertices, preview_triangles = counts["preview_vertices"], counts["preview_triangles"]
                except (OSError, ValueError, KeyError):
                    for name in names:
                        (folder / name).unlink(missing_ok=True)
                    reuse = None
            if reuse is None:
                np.save(folder / "vertices.npy", vertices)
                np.save(folder / "faces.npy", faces)
                points, triangles = preview(vertices, faces)
                np.savez(folder / "preview.npz", vertices=points, faces=triangles)
                preview_vertices, preview_triangles = len(points), len(triangles)
            for path in files:
                check_cancel(cancel)
                shutil.copyfile(path, folder / path.name)
            for path in folder.iterdir():
                with path.open("rb+") as stream:
                    os.fsync(stream.fileno())
            artifacts = {path.name: {"sha256": sha(path, cancel), "bytes": path.stat().st_size}
                         for path in folder.iterdir()}
            metadata = {
                "schema_version": SCHEMA, "status": "complete", "error": None,
                "request": {"id": identity, "engine": ENGINE_ID, "application_revision": self.revision,
                            "photos": {"target": target.id, "photos": [asdict(target)]}},
                "finished_at": utc_now(), "duration_seconds": perf_counter() - started,
                "stage": stage, "attempt": attempt, "parent": parent,
                "raw_cache_key": key, "artifacts": artifacts, "settings": asdict(self.settings),
                "diagnostics": {**details, "vertices": len(vertices), "triangles": len(faces),
                                "preview_vertices": preview_vertices, "preview_triangles": preview_triangles},
            }
            write_json(folder / "result.json", metadata)
            sync_directory(folder)
            check_cancel(cancel)
            destination = self.results_directory / identity
            # Windows scanners may briefly retain a newly flushed file.
            # Retry the same atomic publication, never remove an existing
            # result or fall back to a partially copied directory.
            deadline=perf_counter()+3.
            while True:
                check_cancel(cancel)
                try:
                    os.replace(folder,destination)
                    break
                except PermissionError as error:
                    if (os.name!="nt" or getattr(error,"winerror",None) not in (5,32,33)
                            or destination.exists() or perf_counter()>=deadline):
                        raise
                    cancel.wait(.05)
            sync_directory(self.results_directory)
        return Result(destination, metadata)

    def generate(self, target, cancel, progress, *, raw_only=False):
        self.results_directory.mkdir(exist_ok=True)
        attempt = uuid4().hex
        source = OriginalStore(self.directory).path(target.digest)
        if sha(source, cancel) != target.digest:
            raise ValueError("The original target image failed its integrity check.")
        with TemporaryDirectory(prefix=".attempt-", dir=self.results_directory) as temporary:
            job = Path(temporary)
            alternate = job / "alternate-mask.png"
            if self.settings.mask:
                shutil.copyfile(self.settings.mask, alternate)
            mask_digest = sha(alternate, cancel) if alternate.exists() else None
            key, *compatible = self.raw_keys(target.digest, mask_digest)
            raw = self.find_raw(key, *compatible)
            if raw is not None:
                try:
                    for name in raw.metadata["artifacts"]:
                        path = raw.file(name)
                        if sha(path, cancel) != raw.metadata["artifacts"][name]["sha256"]:
                            raise ValueError(f"Cached HighPoly artifact changed: {name}")
                except (OSError, ValueError):
                    raw = None
            if raw is None:
                started = perf_counter()
                progress("Preparing original photograph")
                processing = prepare(source, job / "input.png")
                options = {**asdict(self.settings), "threads": self.settings.threads or logical_cpus()}
                write_json(job / "highpoly.json", options)
                processing["prepared_sha256"] = sha(job / "input.png", cancel)
                backend = self.provider.reconstruct(job, cancel, progress)
                originals = [job / name for name in ("native-vertices.npy", "native-faces.npy")]
                with ExitStack() as mappings:
                    native = []
                    for path in originals:
                        array = np.load(path, mmap_mode="r", allow_pickle=False)
                        mappings.callback(array._mmap.close)
                        native.append(array)
                    vertices, faces, excluded = usable(*native)
                    raw = self.publish(target, attempt, RAW, (vertices, faces),
                                       {**excluded, "preprocessing": processing, "backend": backend},
                                       originals + [path for path in (job / "subject-mask.png", job / "worker.log")
                                                    if path.exists()],
                                       None, key, started, cancel)
            progress(raw)
            return raw if raw_only else self.process(target, source, raw, attempt, key, job, cancel, progress)

    def process(self, target, source, raw, attempt, key, job, cancel, progress):
        with mapped_mesh(raw) as (vertices, faces):
            return self._process(target, source, raw, attempt, key, job, cancel, progress, vertices, faces)

    def _process(self, target, source, raw, attempt, key, job, cancel, progress, vertices, faces):
        from .highpoly_anatomy import landmarks, reconstruct
        from .highpoly_photo import crop_evidence, projected_gap_diagnostics, refine
        from .highpoly_repair import repair

        last = raw
        isolation = raw.metadata["diagnostics"]["backend"]["subject_isolation"]
        mask = verified(raw, "subject-mask.png") if "subject-mask.png" in raw.metadata["artifacts"] else None
        failures = {}
        last_requested = None

        def run_stage(stage, description, compute):
            nonlocal last, vertices, faces, last_requested
            last_requested = stage
            check_cancel(cancel)
            started = perf_counter()
            progress(description)
            try:
                new_points, triangles, details, artifacts = compute()
                points, triangles, exclusions = usable(new_points, triangles)
                details = {**exclusions, **details, "previous_stage_failures": dict(failures)}
                published = self.publish(target, attempt, stage, (points, triangles), details,
                                         artifacts, last.id, key, started, cancel)
            except (OSError, ValueError, RuntimeError, MemoryError) as error:
                check_cancel(cancel)
                failures[stage] = f"{type(error).__name__}: {error}"
                progress(f"{stage} failed. Retained {last.metadata['stage']}.")
            else:
                last, vertices, faces = published, points, triangles
                progress(last)

        def repaired():
            points, triangles, details = repair(vertices, faces, self.settings.repair_strength, cancel,
                                                connectivity=self.settings.repair_connectivity,
                                                denoise=self.settings.repair_denoise,
                                                intersections=self.settings.repair_self_intersections,
                                                sweeps=self.settings.deformation_sweeps)
            if mask is not None:
                size, probability, observed = crop_evidence(source, mask, isolation, job / "photo-crop.png",
                                                            self.settings.photo_raster)
                details["projected_contact_candidates"] = projected_gap_diagnostics(
                    points, triangles, size, probability, observed, self.settings.mask_threshold, cancel)
            return points, triangles, details, ()

        if self.settings.repair:
            run_stage(REPAIRED, "Diagnosing and repairing the native triangle surface", repaired)
        joints, pose_evidence = {}, {}
        if self.settings.anatomy or self.settings.refine:
            progress("Matching independent photographic landmarks to the selected target")
            pose_started = perf_counter()
            try:
                joints, pose_evidence = landmarks(source, target.digest, isolation, self.pose_model, cancel)
            except (OSError, ValueError, RuntimeError) as error:
                check_cancel(cancel)
                pose_evidence = {"reason": str(error)}
            pose_evidence["seconds"] = perf_counter() - pose_started

        def anatomical():
            points, details = reconstruct(vertices, faces, joints, self.settings.grid,
                                          self.settings.anatomy_strength, cancel, self.settings.deformation_sweeps)
            return points, faces, {**details, "pose_evidence": pose_evidence}, ()

        if self.settings.anatomy:
            run_stage(ANATOMICAL, "Reconstructing regional section contours in native pose", anatomical)

        def refined():
            points, details, artifacts = refine(vertices, faces, source, mask, isolation, joints,
                                                self.provider, self.settings, job, cancel, progress)
            return points, faces, {**details, "pose_evidence": pose_evidence}, artifacts

        if self.settings.refine:
            run_stage(REFINED, "Preparing photographic evidence", refined)
        if last_requested in failures:
            raise RuntimeError(f"{last_requested} failed. {last.metadata['stage']} is still available. "
                               f"{failures[last_requested]}")
        return last

    @staticmethod
    def mesh(result):
        """Read an owned mesh for callers that need arrays beyond a mapping scope."""
        return tuple(np.load(verified(result, name), allow_pickle=False)
                     for name in ("vertices.npy", "faces.npy"))
