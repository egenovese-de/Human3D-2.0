"""URP0: isolated orchestration and native-only executable reference.

The native checkpoint is not a completed unified reconstruction.
Legacy HighPoly is used only as a raw inference/persistence adapter.
"""
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from uuid import uuid4
import json
import os

from ..originals import OriginalStore
from ..xp.backend import Cancelled, check_cancel, sha
from ..xp.highpoly import HighPolyService, RAW
from ..xp.highpoly_settings import HighPolySettings

NATIVE_STAGE = "URP Native Geometry"
STAGES = (
    "Input and compute initialization", "Photographic evidence extraction",
    "Native geometry reconstruction", "Spatial registration",
    "Independent anatomical representation", "Geometric evidence fusion",
    "Unified geometry reconstruction", "Surface and topology completion",
    "Persistence and publication",
)


@dataclass(frozen=True)
class ReconstructionContext:
    run_id: str
    requested_device: str
    effective_device: str
    grid: int
    coordinate_frame: str = "PIFuHD native normalized coordinates; absolute scale unknown"


@dataclass(frozen=True)
class PhotographicEvidence:
    target_digest: str
    supporting_digests: tuple[str, ...]
    status: str = "input inventory only; native segmentation acquired during Stage 03"


class URPNativeStore(HighPolyService):
    """Reuse the raw adapter and artifact schema, never the legacy result store."""

    @property
    def results_directory(self):
        return self.directory / "urp-native-results"

    def find_raw(self, *keys):
        return next((r for r in self.results()
                     if r.metadata.get("raw_cache_key") in keys
                     and r.metadata.get("stage") == NATIVE_STAGE), None)

    def publish(self, target, attempt, stage, mesh, details, files, parent,
                key, started, cancel, *, reuse=None):
        if stage != RAW:
            raise RuntimeError("URP native adapter cannot publish legacy post-processing.")
        return super().publish(
            target, attempt, NATIVE_STAGE, mesh,
            {**details, "pipeline": "URP", "outcome": "partial",
             "effective_device": "cpu",
             "warnings": {"URP": "Native-only checkpoint; unified reconstruction not yet implemented."}},
            files, parent, key, started, cancel, reuse=reuse,
        )


def resolve_device(requested):
    if requested not in ("AUTO", "CPU", "GPU"):
        raise ValueError(f"Unknown URP device: {requested}")
    if requested == "GPU":
        raise RuntimeError("URP GPU execution is not implemented at this checkpoint.")
    # The existing isolated PIFuHD runtime is explicitly CPU-only.
    return "cpu"


def write_manifest(path, record):
    """Atomic replacement: interrupted writes cannot corrupt the last checkpoint."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(record, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class URPService:
    native: URPNativeStore
    supporting: tuple = ()
    requested_device: str = "AUTO"

    @classmethod
    def from_highpoly(cls, base, *, grid=1024, supporting=(), requested_device="AUTO"):
        settings = HighPolySettings(grid=grid, repair=False, anatomy=False, refine=False)
        native = URPNativeStore(base.directory, base.provider, base.revision,
                                settings=settings, pose_model=base.pose_model)
        return cls(native, tuple(supporting), requested_device)

    def generate(self, target, cancel, progress):
        from dataclasses import asdict
        run_id = uuid4().hex
        path = self.native.directory / "urp-runs" / run_id / "run.json"
        started = perf_counter()
        record = {
            "schema_version": 1, "pipeline": "URP", "run_id": run_id,
            "application_revision": self.native.revision,
            "target": target.digest, "supporting": [p.digest for p in self.supporting],
            "requested_device": self.requested_device, "status": "running",
            "stages": [{"id": i, "name": name, "status": "not_implemented"}
                       for i, name in enumerate(STAGES, 1)],
        }

        def save():
            record["elapsed_seconds"] = perf_counter() - started
            write_manifest(path, record)

        def begin(i):
            check_cancel(cancel)
            stage = record["stages"][i - 1]
            stage["status"] = "running"
            progress(f"URP {i:02d} · {stage['name']}")
            save()
            return perf_counter()

        def end(i, tick, status="complete"):
            record["stages"][i - 1].update(status=status, seconds=perf_counter() - tick)
            save()

        current = 1
        try:
            tick = begin(current)
            context = ReconstructionContext(run_id, self.requested_device,
                                            resolve_device(self.requested_device),
                                            self.native.settings.grid)
            record["context"] = asdict(context)
            originals = OriginalStore(self.native.directory)
            for photo in (target, *self.supporting):
                check_cancel(cancel)
                if sha(originals.path(photo.digest), cancel) != photo.digest:
                    raise ValueError(f"Original photograph failed integrity check: {photo.digest}")
            end(current, tick)
            current = 2
            tick = begin(current)
            evidence = PhotographicEvidence(target.digest, tuple(p.digest for p in self.supporting))
            record["evidence"] = asdict(evidence)
            end(current, tick, "inventory_only")
            current = 3
            tick = begin(current)
            result = self.native.generate(target, cancel, progress, raw_only=True)
            record["native_result"] = result.id
            record["native_stage"] = result.metadata["stage"]
            record["native_artifacts"] = result.metadata["artifacts"]
            record["native_diagnostics"] = result.metadata["diagnostics"]
            end(current, tick)
            current = 9
            tick = begin(current)
            record["status"] = "partial_native_only"
            record["unimplemented"] = [4, 5, 6, 7, 8]
            end(current, tick, "native_publication_only")
            return result
        except Exception as error:
            record["status"] = "cancelled" if isinstance(error, Cancelled) else "failed"
            stage = record["stages"][current - 1]
            if stage["status"] == "running":
                stage["status"] = record["status"]
            record["error"] = {"type": type(error).__name__, "message": str(error)}
            save()
            raise
