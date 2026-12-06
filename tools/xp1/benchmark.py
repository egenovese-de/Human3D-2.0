"""Replay original XP benchmark evidence without running inference again."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4

import numpy as np

from human3d.hybrid.engine import ENGINE_ID, HybridEngine
from human3d.reconstruction import ReconstructionService, sha_file, utc_now, write_json
from human3d.session import Session
from human3d.xp.backend import LocalPIFuHD
from human3d.xp.service import XPService


def import_reference(case, session, provider):
    snapshot = session.store.load()
    photo = next(photo for photo in snapshot.photos.photos if photo.id == snapshot.photos.target)
    prepare = json.loads((case / "xp-preprocessing.json").read_text())
    provenance = json.loads((case / "backend.json").read_text())
    validation = json.loads((case / "xp-validation.json").read_text())
    source = case / "native.obj"
    if prepare["input_sha256"] != photo.digest or validation["native_obj_sha256"] != sha_file(source):
        raise ValueError(f"{case.name}: the original XP reference failed its digest check.")
    identity = uuid4().hex
    target = XPService(session.store.directory, provider, "archived-xp").results_directory / identity
    target.mkdir(parents=True)
    shutil.copyfile(source, target / source.name)
    write_json(target / "result.json", {
        "schema_version": 1, "status": "complete", "finished_at": utc_now(),
        "request": {"id": identity, "engine": "xp", "photos": {"target": photo.id, "photos": [asdict(photo)]}},
        "diagnostics": {"backend": provenance, "preprocessing": prepare},
        "artifacts": {"native.obj": {"sha256": sha_file(source), "bytes": source.stat().st_size}},
    })


def oracle_reference(case):
    fixture = json.loads((case / "fixture.json").read_text())
    backend = json.loads((case / "backend.json").read_text())
    camera = np.asarray(fixture["camera_to_world"])
    side = fixture["resolution"]
    pixels_per_unit = side / fixture["ortho_span_m"]
    x0, y0, x1, y1 = backend["subject_isolation"]["crop_xyxy"]
    with np.load(case / "ground_truth.npz") as source:
        points = (source["vertices"] - camera[:3, 3]) @ camera[:3, :3]
        faces = source["faces"]
    points[:, 0] = points[:, 0] * pixels_per_unit + side / 2 - (x0 + x1) / 2
    points[:, 1] = points[:, 1] * pixels_per_unit - side / 2 + (y0 + y1) / 2
    points[:, 2] = (points[:, 2] - np.median(points[:, 2])) * pixels_per_unit
    return 2 * points / (x1 - x0), faces


def run(case, runtime, output, revision, *, confidence=True, volume_weight=.30, canonical_proxy=False, oracle=False):
    provider = LocalPIFuHD(output / "unavailable-xp-runtime")
    with TemporaryDirectory() as temporary:
        session = Session(Path(temporary) / "project", create=True)
        session.ingest([case / "target.png"])
        import_reference(case, session, provider)
        engine = HybridEngine(runtime, provider)
        engine.confidence, engine.volume_weight = confidence, volume_weight
        engine.canonical_proxy = canonical_proxy
        if oracle:
            engine.control_reference = oracle_reference(case)
        service = ReconstructionService(session, {ENGINE_ID: engine}, revision)
        request = service.request(ENGINE_ID)
        try:
            result = service.generate(request, Event(), lambda event: None)
        except (RuntimeError, ValueError, OSError) as error:
            attempts = service.results(include_failures=True)
            record = attempts[0].metadata if attempts else {"error": str(error), "status": "failed"}
        else:
            record = result.metadata
            for name in result.metadata["artifacts"]:
                shutil.copyfile(result.file(name), output / name)
        write_json(output / "result.json", record)
        print(case.name, record["status"], record.get("error"), flush=True)
        return record["status"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--case", action="append")
    parser.add_argument("--revision", default="local")
    parser.add_argument("--ablation", choices=["default", "unweighted", "surface-only", "canonical-proxy", "oracle"], default="default")
    args = parser.parse_args()
    for case in sorted(path.parent for path in args.fixtures.glob("*/fixture.json")):
        if not args.case or case.name in args.case:
            folder = args.output / case.name
            folder.mkdir(parents=True, exist_ok=True)
            run(case.resolve(), args.runtime.resolve(), folder.resolve(), args.revision,
                confidence=args.ablation != "unweighted", volume_weight=0. if args.ablation == "surface-only" else .30,
                canonical_proxy=args.ablation == "canonical-proxy", oracle=args.ablation == "oracle")
