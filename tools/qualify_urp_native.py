"""Actual-model comparison: identical target, grid and native coordinate convention.

This is a numerical parity/telemetry test, not anatomical ground-truth validation.
Run in the existing desktop environment with the installed XP model runtime.
"""
import argparse
import json
from pathlib import Path
import sys
from threading import Event
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import numpy as np
from scipy.spatial import cKDTree

from human3d.session import Session
from human3d.urp.pipeline import URPService, write_manifest
from human3d.xp.backend import LocalPIFuHD
from human3d.xp.highpoly import HighPolyService
from human3d.xp.highpoly_settings import HighPolySettings
from human3d.xp.highpoly_mesh import export


def distances(a, b):
    # Vertex-to-vertex distances are sampling-dependent and not point-to-surface.
    tree = cKDTree(b)
    squared = []
    maxima = []
    total = 0
    for start in range(0, len(a), 65536):
        d, _ = tree.query(a[start:start + 65536])
        squared.append(float(np.dot(d, d)))
        maxima.append(float(d.max(initial=0)))
        total += len(d)
    return {"rms": float(np.sqrt(sum(squared) / total)), "max": max(maxima)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--photo", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--grid", default=128, choices=(128, 256, 512, 1024), type=int)
    parser.add_argument("--device", default="CPU", choices=("AUTO", "CPU", "GPU"))
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    project_path = output / "project"
    if project_path.exists():
        raise FileExistsError("Use a new output directory to avoid warm-cache timing comparisons.")
    project = Session(project_path, create=True)
    project.ingest([str(args.photo.resolve())])
    target, = project.store.load().photos.photos
    backend = LocalPIFuHD(args.runtime.resolve())
    settings = HighPolySettings(grid=args.grid, repair=False, anatomy=False, refine=False)
    base = HighPolyService(project.store.directory, backend, "urp-native-comparison", settings=settings)
    cancel = Event()
    report = {"scope": "native inference parity; not anatomical fidelity",
              "target_sha256": target.digest, "grid": args.grid, "requested_device": args.device,
              "coordinate_frame": "native normalized PIFuHD", "status": "running", "cases": {}}
    receipt = output / "comparison.json"

    def progress(event):
        print(event if isinstance(event, str) else event.metadata["stage"], flush=True)

    def case(name, service, **kwargs):
        tick = perf_counter()
        result = service.generate(target, cancel, progress, **kwargs)
        report["cases"][name] = {
            "result_id": result.id, "elapsed_seconds": perf_counter() - tick,
            "diagnostics": result.metadata["diagnostics"], "artifacts": result.metadata["artifacts"]}
        write_manifest(receipt, report)
        export(result, output / f"{name}.obj")
        return service.mesh(result) if hasattr(service, "mesh") else service.native.mesh(result)

    try:
        a, fa = case("B00", base, raw_only=True)
        b, fb = case("URP-native", URPService.from_highpoly(base, grid=args.grid, requested_device=args.device), native_only=True)
        report["comparison"] = {
            "vertex_counts": [len(a), len(b)], "triangle_counts": [len(fa), len(fb)],
            "exact_vertices": bool(np.array_equal(a, b)), "exact_faces": bool(np.array_equal(fa, fb)),
            "B00_to_URP_vertex_distance": distances(a, b),
            "URP_to_B00_vertex_distance": distances(b, a),
        }
        report["status"] = "complete"
    except BaseException as error:
        report["status"] = "failed"
        report["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        write_manifest(receipt, report)


if __name__ == "__main__":
    main()
