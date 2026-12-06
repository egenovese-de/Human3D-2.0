# SPDX-License-Identifier: GPL-3.0-or-later
"""Render A/B texture evidence using real USDZ imports and the shared camera."""
import json
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_fixtures import camera_at, configure
from evaluate_blender import normalize, rotation


def main(case, output):
    output.mkdir(parents=True, exist_ok=True)
    records = {}
    for method in ("engine-a", "engine-b"):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        source = case / f"{method}.usdz"
        assert bpy.ops.wm.usd_import(filepath=str(source)) == {"FINISHED"}
        scene = bpy.context.scene
        if scene.world is None:
            scene.world = bpy.data.worlds.new("XP world")
        body = bpy.data.objects["Body"]
        scene.frame_set(scene.frame_start)
        bpy.context.view_layer.update()
        evaluated = body.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = bpy.data.meshes.new_from_object(evaluated)
        vertices = np.array([tuple(body.matrix_world @ vertex.co) for vertex in mesh.vertices])
        for obj in tuple(scene.objects):
            obj.hide_render = True
        metadata = json.loads((case / f"{method}.json").read_text())
        yaw = metadata["diagnostics"]["metrics"]["candidate_yaw_degrees"]
        points = normalize(vertices[:, [0, 2, 1]] * (1, 1, -1) @ rotation(yaw).T)
        for vertex, point in zip(mesh.vertices, points[:, [0, 2, 1]] * (1, -1, 1)):
            vertex.co = point
        mesh.update()
        obj = bpy.data.objects.new(f"{method} textured", mesh)
        scene.collection.objects.link(obj)
        camera = configure(scene)
        scene.render.resolution_x = scene.render.resolution_y = 448
        scene.display.shading.color_type = "TEXTURE"
        bindings = [node for mat in mesh.materials if mat and mat.node_tree for node in mat.node_tree.nodes
                    if node.type == "TEX_IMAGE" and node.image and len(node.image.pixels)]
        assert mesh.uv_layers and bindings, "Imported texture binding is unavailable."
        for label, angle in {"front": 0, "side": 90, "rear": 180, "quarter": 45}.items():
            camera_at(camera, angle, center=(0, 0, 0), span=1.30)
            scene.render.filepath = str(output / f"{method}-{label}.png")
            bpy.ops.render.render(write_still=True)
        records[method] = {"asset": source.name, "vertices": len(mesh.vertices), "faces": len(mesh.polygons),
                           "uv_layers": len(mesh.uv_layers), "loaded_texture_bindings": len(bindings)}
    (output / "textured.json").write_text(json.dumps(records, indent=2))


if __name__ == "__main__":
    case, output = (Path(arg).resolve() for arg in sys.argv[sys.argv.index("--") + 1:])
    main(case, output)
