"""Run the pinned XP desktop provider on benchmark targets with one or several processes."""
import argparse
import json
from pathlib import Path
import subprocess

from human3d.xp.backend import ASSETS, LocalPIFuHD, sha
from human3d.xp.mesh import inspect, read_native
from human3d.xp.pifuhd import __file__ as worker
from human3d.xp.service import prepare


def run(root, fixtures, cold):
    provider = LocalPIFuHD(root)
    if issue := provider.availability():
        raise RuntimeError(issue)
    for name, (_, digest, _) in ASSETS.items():
        if sha(root / name) != digest:
            raise ValueError(f"XP model integrity failure: {name}")
    cases = sorted(manifest.parent for manifest in fixtures.glob("*/fixture.json"))
    if not cases:
        raise ValueError("No benchmark fixtures were found.")
    for case in cases:
        for name in ("native.obj", "backend.json", "backend-error.txt", "xp-validation.json"):
            (case / name).unlink(missing_ok=True)
        target, prepared = case / "target.png", case / "input.png"
        details = prepare(target, prepared)
        details.update(input_sha256=sha(target), prepared_png_sha256=sha(prepared))
        (case / "xp-preprocessing.json").write_text(json.dumps(details, indent=2))
    command = [str(provider.python), "-u", str(worker), str(root)]
    try:
        statuses = ([subprocess.run([*command, str(case)]).returncode for case in cases]
                    if cold else [subprocess.run([*command, *map(str, cases)]).returncode])
        for case in cases:
            native = case / "native.obj"
            if native.is_file():
                _, _, _, report = inspect(*read_native(native))
                report["native_obj_sha256"] = sha(native)
                (case / "xp-validation.json").write_text(json.dumps(report, indent=2))
        return int(any(statuses))
    finally:
        for case in cases:
            (case / "input.png").unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--cold", action="store_true")
    args = parser.parse_args()
    raise SystemExit(run(args.runtime.resolve(), args.fixtures.resolve(), args.cold))
