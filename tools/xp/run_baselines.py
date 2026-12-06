"""Run Engine A and B on one target per fresh project using the real application service."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile
from threading import Event
from time import perf_counter

import numpy as np

from human3d.empirical_desktop import configured_engines
from human3d.reconstruction import BASELINE, ReconstructionService
from human3d.session import Session


def run(fixtures, assets, revision, choices, keep_usd):
    engines = configured_engines(assets)
    for case in sorted(fixtures.glob("*")):
        if not (case / "fixture.json").is_file() or choices and case.name not in choices:
            continue
        for key, name in ((BASELINE, "engine-a"), ("geometry", "engine-b")):
            metadata_file = case / f"{name}.json"
            if metadata_file.exists():
                continue
            start = perf_counter()
            with tempfile.TemporaryDirectory() as directory:
                session = Session(Path(directory) / "project", create=True)
                session.ingest([case / "target.png"])
                service = ReconstructionService(session, engines, revision)
                request = service.request(key)
                try:
                    result = service.generate(request, Event(), lambda event: None)
                except (OSError, ValueError, RuntimeError) as error:
                    records = service.results(include_failures=True)
                    metadata = records[0].metadata if records else {"status": "failed", "error": str(error)}
                else:
                    metadata = result.metadata
                    with np.load(result.file("preview.npz"), allow_pickle=False) as preview:
                        np.savez_compressed(case / f"{name}.npz", **{k: preview[k] for k in ("faces", "target") if k in preview})
                        metadata["target_available"] = "target" in preview
                    if keep_usd:
                        source = next((name for name in metadata["artifacts"] if name.startswith("target.usd")), None)
                        if source is not None:
                            shutil.copyfile(result.file(source), case / f"{name}{Path(source).suffix}")
                metadata["benchmark_wall_seconds"] = perf_counter() - start
                metadata_file.write_text(json.dumps(metadata, indent=2))
                print(f"{case.name} {name} {metadata['status']} {metadata.get('target_available', False)} "
                      f"{metadata['benchmark_wall_seconds']:.2f} s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("assets", type=Path)
    parser.add_argument("revision")
    parser.add_argument("cases", nargs="*")
    parser.add_argument("--keep-usd", action="store_true")
    args = parser.parse_args()
    run(args.fixtures.resolve(), args.assets.resolve(), args.revision, args.cases, args.keep_usd)
