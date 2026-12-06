"""Export an experimental M8 rest mesh through Human3D's existing USD path."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np

from human3d.alignment import Alignment, Camera
from human3d.fitting import Fit
from human3d.bootstrap import freeze_neutral
from human3d.frozen_body import load_frozen_body
from human3d.native_rig import validate_rebind
from human3d.usd_export import export_body

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "xp1"))
from verify_usd import verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("benchmark_mesh", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        digest = freeze_neutral(args.runtime / "makehuman", root, with_morphs=True)
        body = load_frozen_body(root / (digest + ".json"))
    with np.load(args.benchmark_mesh) as mesh:
        vertices = mesh["neutral"]
    validate_rebind(body, vertices)
    fitted = body | {"mesh": body["mesh"] | {"vertices": vertices.tolist()}}
    destination = args.output / "canonical.usd"
    export_body(destination, fitted, Fit({}, 0., 0.), Alignment(Camera(0, 1, 0, 1), 0., {}))
    report = verify(destination, body, vertices)
    report["source"] = args.benchmark_mesh.name
    (args.output / "usd-binding.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
