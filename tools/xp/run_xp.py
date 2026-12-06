"""Run the pinned XP desktop provider on benchmark targets with one or several processes."""
import argparse
from pathlib import Path
import subprocess

from human3d.xp.backend import LocalPIFuHD
from human3d.xp.pifuhd import __file__ as worker
from human3d.xp.service import prepare


def run(root, fixtures, cold):
    provider = LocalPIFuHD(root)
    if issue := provider.availability():
        raise RuntimeError(issue)
    cases = sorted(manifest.parent for manifest in fixtures.glob("*/fixture.json"))
    for case in cases:
        for name in ("native.obj", "backend.json", "backend-error.txt"):
            (case / name).unlink(missing_ok=True)
        prepare(case / "target.png", case / "input.png")
    command = [str(provider.python), "-u", str(worker), str(root)]
    try:
        if cold:
            statuses = [subprocess.run([*command, str(case)]).returncode for case in cases]
            return int(any(statuses))
        return subprocess.run([*command, *map(str, cases)]).returncode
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
