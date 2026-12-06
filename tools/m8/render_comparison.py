# SPDX-License-Identifier: GPL-3.0-or-later
"""Render front and profile comparisons directly from the saved benchmark meshes."""
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils import Vector


def render(source, output):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    data = np.load(source)
    height = float(np.ptp(data["source"][:, 1]))
    for column, (key, title) in enumerate((
        ("source", "Reference"), ("native", "Native modifiers"), ("regional", "Regional fit")
    )):
        vertices = data[key][:, (0, 2, 1)] * (1., -1., 1.)
        faces = data["source_faces" if key == "source" else "faces"]
        mesh = bpy.data.meshes.new(key)
        mesh.from_pydata(vertices.tolist(), [], faces.tolist())
        mesh.update()
        for row, view in enumerate(("front", "profile")):
            x, z = (column - 1) * .80 * height, (.10 - row * 1.18) * height
            obj = bpy.data.objects.new(f"{title} {view}", mesh)
            scene.collection.objects.link(obj)
            obj.location = (x, 0., z)
            obj.rotation_euler.z = row * np.pi / 2
            label = bpy.data.curves.new(view, "FONT")
            label.body = f"{title} / {view}"
            label.align_x = "CENTER"
            label.size = .052 * height
            text = bpy.data.objects.new(label.body, label)
            scene.collection.objects.link(text)
            text.location = (x, -.2 * height, z - .09 * height)
            text.rotation_euler.x = np.pi / 2
    camera = bpy.data.objects.new("Orthographic", bpy.data.cameras.new("Orthographic"))
    scene.collection.objects.link(camera)
    camera.location = (0., -5 * height, -.03 * height)
    camera.rotation_euler = Vector((0, 1, 0)).to_track_quat("-Z", "Y").to_euler()
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = 2.45 * height
    scene.camera = camera
    scene.render.engine = "BLENDER_WORKBENCH"
    shading = scene.display.shading
    shading.light = "STUDIO"
    shading.color_type = "SINGLE"
    shading.single_color = (.63, .67, .72)
    shading.show_cavity = True
    scene.render.resolution_x = 960
    scene.render.resolution_y = 960
    scene.render.resolution_percentage = 100
    scene.render.filepath = str(output.resolve())
    bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    source, output = map(Path, sys.argv[sys.argv.index("--") + 1:])
    render(source, output)
