# SPDX-License-Identifier: GPL-3.0-or-later
"""Run in Blender with the CC0 Human Base Meshes 1.3.0 blend open."""
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils import Vector

SUBJECTS = {
    "female": ("GEO-body_female_realistic", 1.64, (1.0, 1.0)),
    "male": ("GEO-body_male_realistic", 1.79, (1.0, 1.0)),
    "heavy": ("GEO-body_female_realistic", 1.70, (1.33, 1.55)),
}
VIEWS = {"front": 0, "quarter": 45, "profile": 90, "articulated": 20}
SIZE = 640
SPAN = 2.12


def camera_at(camera, yaw, *, center=(0, 0, 0.88), span=SPAN):
    target = Vector(center)
    angle = math.radians(yaw)
    camera.location = target + Vector((4 * math.sin(angle), -4 * math.cos(angle), 0))
    camera.rotation_euler = (target - camera.location).to_track_quat("-Z", "Y").to_euler()
    camera.data.ortho_scale = span


def configure(scene):
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = scene.render.resolution_y = SIZE
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.studio_light = "paint.sl"
    scene.display.shading.color_type = "MATERIAL"
    scene.display.shading.show_shadows = True
    scene.display.shading.show_cavity = True
    scene.display.shading.cavity_type = "BOTH"
    scene.display.shading.background_type = "WORLD"
    scene.world.color = (0.20, 0.22, 0.25)
    scene.view_settings.view_transform = "Standard"
    camera = bpy.data.objects.new("XP camera", bpy.data.cameras.new("XP orthographic"))
    camera.data.type = "ORTHO"
    scene.collection.objects.link(camera)
    scene.camera = camera
    return camera


def material(name, color):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*color, 1)
    return mat


def reference(vertices, faces, height, shape, articulated):
    points = vertices.copy()
    points[:, 0] -= (points[:, 0].max() + points[:, 0].min()) / 2
    points[:, 1] -= (points[:, 1].max() + points[:, 1].min()) / 2
    points[:, 2] -= points[:, 2].min()
    points *= height / points[:, 2].max()
    z = points[:, 2] / height
    torso = np.exp(-((z - .59) / .16) ** 2)
    points[:, 0] *= 1 + (shape[0] - 1) * torso
    points[:, 1] *= 1 + (shape[1] - 1) * torso
    if shape[0] > 1:
        points[:, 2] += height * .045 * np.sin(np.pi * z)
    if articulated:
        # Smooth, asymmetric synthetic wrist/forearm and knee displacement.
        arm = np.clip((-points[:, 0] / height - .128) / .116, 0, 1)
        arm = arm * arm * (3 - 2 * arm) * (z > .49)
        points[:, 1] -= height * .14 * arm
        points[:, 2] += height * .19 * arm
        leg = np.clip((.46 - z) / .26, 0, 1) * (points[:, 0] > 0)
        points[:, 1] += height * .09 * leg**2
    return points


def main(bundle, output):
    output.mkdir(parents=True, exist_ok=True)
    scene = bpy.context.scene
    camera = configure(scene)
    for obj in tuple(scene.objects):
        if obj != camera:
            obj.hide_render = True
    skin = material("Synthetic skin", (0.63, 0.40, 0.26))
    shirt = material("Synthetic training shirt", (0.10, 0.31, 0.47))
    pants = material("Synthetic fitted trousers", (0.09, 0.12, 0.19))
    for subject, (name, height, shape) in SUBJECTS.items():
        source = bpy.data.objects[name].data
        vertices = np.array([vertex.co[:] for vertex in source.vertices])
        source.calc_loop_triangles()
        faces = np.array([triangle.vertices[:] for triangle in source.loop_triangles])
        for view, yaw in VIEWS.items():
            case = output / f"{subject}-{view}"
            case.mkdir(exist_ok=True)
            points = reference(vertices, faces, height, shape, view == "articulated")
            mesh = bpy.data.meshes.new("Ground truth")
            mesh.from_pydata(points.tolist(), [], faces.tolist())
            mesh.update()
            obj = bpy.data.objects.new("Ground truth", mesh)
            scene.collection.objects.link(obj)
            for mat in (skin, shirt, pants):
                mesh.materials.append(mat)
            for polygon, indices in zip(mesh.polygons, faces):
                x, _, z = points[indices].mean(axis=0) / height
                polygon.material_index = 2 if z < .54 else 1 if z < .81 and abs(x) < .20 else 0
                polygon.use_smooth = True
            camera_at(camera, yaw)
            bpy.context.view_layer.update()
            scene.render.filepath = str(case / "target.png")
            bpy.ops.render.render(write_still=True)
            np.savez_compressed(case / "ground_truth.npz", vertices=points, faces=faces)
            meta = {"subject": subject, "source_object": name, "source_bundle_sha256": bundle,
                    "asset_license": "CC0", "pose": view, "height_m": height, "shape_factors": shape,
                    "yaw_deg": yaw, "resolution": SIZE, "ortho_span_m": SPAN,
                    "camera_to_world": [list(row) for row in camera.matrix_world],
                    "target_sha256": hashlib.sha256((case / "target.png").read_bytes()).hexdigest()}
            (case / "fixture.json").write_text(json.dumps(meta, indent=2))
            bpy.data.objects.remove(obj, do_unlink=True)
            bpy.data.meshes.remove(mesh)


if __name__ == "__main__":
    bundle, output = sys.argv[sys.argv.index("--") + 1:]
    main(bundle, Path(output).resolve())
