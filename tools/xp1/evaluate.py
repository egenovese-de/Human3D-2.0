# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender measurements and diagnostic views using the original XP protocol."""
import argparse
import json
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "xp"))
from evaluate_blender import bvh, evaluate, load_mesh, normalize, render, rotation, triangulate
from make_fixtures import configure, material


BASELINES = ("engine-a", "engine-b", "xp")
STAGES = {"initial": "initial_posed", "native-fit": "native_posed", "coarse-ffd": "ffd_4_posed",
          "fine-ffd": "ffd_6_posed", "hybrid": "target"}


def crossings(vertices, triangles):
    tree = bvh(vertices, triangles)
    return sum(a < b and not set(triangles[a]).intersection(triangles[b]) for a, b in tree.overlap(tree))


def loader(output, case, method):
    if method in BASELINES:
        return load_mesh(case, method)
    result = output / case.name
    with np.load(result / "hybrid-stages.npz") as data:
        if not (result / "result.json").exists():
            raise ValueError("No matching Hybrid result.")
        meta = json.loads((result / "result.json").read_text())
        return data[STAGES[method]] @ rotation(float(data["yaw"])).T, triangulate(data["faces"]), meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("renders", type=Path)
    parser.add_argument("--case", action="append")
    parser.add_argument("--no-renders", action="store_true")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    if scene.world is None:
        scene.world = bpy.data.worlds.new("Hybrid validation")
    camera = configure(scene)
    scene.render.resolution_x = scene.render.resolution_y = 448
    clay = material("Uniform clay", (.62, .68, .74))
    for case in sorted(path.parent for path in args.fixtures.glob("*/fixture.json")):
        if args.case and case.name not in args.case:
            continue
        directory = (args.renders / case.name).resolve()
        source = args.output.resolve()
        rows = evaluate(case, directory, scene, camera, clay, not args.no_renders,
                        methods=(*BASELINES, *STAGES), loader=lambda case_, method: loader(source, case_, method))
        intersections = {}
        for variant in ("xp", *STAGES):
            if rows[variant]["status"] == "complete":
                points, faces, _ = loader(source, case, variant)
                intersections[variant] = crossings(points, faces)
        if rows["hybrid"]["status"] == "complete" and not args.no_renders:
            points, faces, _ = loader(source, case, "hybrid")
            render(scene, camera, clay, directory, "hybrid-flat", normalize(points), faces,
                   {"target": 0, "rear": 180}, closeup=True, smooth=False)
            render(scene, camera, clay, directory, "hybrid-wire", normalize(points), faces,
                   {"target": 0}, closeup=False, wire=True)
            points, faces, _ = loader(source, case, "xp")
            render(scene, camera, clay, directory, "xp-flat", normalize(points), faces,
                   {"target": 0}, closeup=True, smooth=False)
            render(scene, camera, clay, directory, "xp-wire", normalize(points), faces,
                   {"target": 0}, closeup=False, wire=True)
        (directory / "nonadjacent-bvh-overlaps.json").write_text(json.dumps(intersections, indent=2))


if __name__ == "__main__":
    main()
