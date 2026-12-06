# SPDX-License-Identifier: GPL-3.0-or-later
"""Import the exported XP OBJ and verify world orientation and geometry in Blender."""
import json
from pathlib import Path
import sys

import bpy
import numpy as np


def qualify(source, output):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    expected, expected_faces = [], []
    for line in source.read_text(encoding="ascii").splitlines():
        terms = line.split()
        if terms and terms[0] == "v":
            expected.append(list(map(float, terms[1:])))
        elif terms and terms[0] == "f":
            expected_faces.append([int(field.split("/")[0]) - 1 for field in terms[1:]])
    assert bpy.ops.wm.obj_import(filepath=str(source), forward_axis="NEGATIVE_Z", up_axis="Y") == {"FINISHED"}
    mesh_object, = (obj for obj in bpy.context.scene.objects if obj.type == "MESH")
    mesh = mesh_object.data
    actual = np.asarray([tuple(mesh_object.matrix_world @ vertex.co) for vertex in mesh.vertices])
    expected = np.asarray(expected)
    # OBJ Y-up, +Z is the subject front. Blender uses Z-up and -Y front.
    expected = expected[:, [0, 2, 1]] * (1, -1, 1)
    assert actual.shape == expected.shape and len(mesh.polygons) == len(expected_faces)
    max_error = float(np.abs(actual - expected).max())
    assert max_error < 2e-6, (actual[:2], expected[:2], max_error)
    assert all(list(face.vertices) == reference for face, reference in zip(mesh.polygons, expected_faces))
    report = {"blender": bpy.app.version_string, "vertices": len(mesh.vertices), "faces": len(mesh.polygons),
              "orientation": "OBJ +Y up, +Z front to Blender +Z up, -Y front",
              "maximum_coordinate_error_native_units": max_error, "connectivity_preserved": True,
              "world_bounds": [actual.min(axis=0).tolist(), actual.max(axis=0).tolist()],
              "materials": len(mesh.materials), "uv_layers": len(mesh.uv_layers),
              "texture_images": len([image for image in bpy.data.images if image.filepath])}
    scene = output.with_suffix(".blend")
    bpy.ops.wm.save_as_mainfile(filepath=str(scene))
    bpy.ops.wm.open_mainfile(filepath=str(scene))
    restored, = (obj for obj in bpy.context.scene.objects if obj.type == "MESH")
    assert len(restored.data.vertices) == report["vertices"]
    report["saved_and_reopened"] = True
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    src, dst = map(lambda value: Path(value).resolve(), sys.argv[sys.argv.index("--") + 1:])
    qualify(src, dst)
