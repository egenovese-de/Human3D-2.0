# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated Blender worker: exact visible rays and directional Shrinkwrap.

Invoked only by Blender in background mode. No file import/export transforms.
"""
import sys
from pathlib import Path

import numpy as np


def mesh_object(name, vertices, faces, bpy):
    mesh = bpy.data.meshes.new(name)
    mesh.vertices.add(len(vertices))
    mesh.loops.add(3 * len(faces))
    mesh.polygons.add(len(faces))
    mesh.vertices.foreach_set("co", np.ascontiguousarray(vertices, dtype=np.float32).ravel())
    mesh.polygons.foreach_set("loop_start", np.arange(len(faces), dtype=np.int32) * 3)
    # Blender 4.5 derives polygon sizes from the loop offsets.
    mesh.polygons.foreach_set("vertices", np.ascontiguousarray(faces, dtype=np.int32).ravel())
    mesh.update(calc_edges=True)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def verify_topology(mesh, faces, count):
    if len(mesh.vertices) != count or len(mesh.polygons) != len(faces) or len(mesh.loops) != 3 * len(faces):
        raise RuntimeError("Blender changed native mesh cardinality.")
    indices = np.empty(3 * len(faces), np.int32)
    mesh.loops.foreach_get("vertex_index", indices)
    starts = np.empty(len(faces), np.int32)
    mesh.polygons.foreach_get("loop_start", starts)
    if not np.array_equal(indices.reshape(-1, 3), faces) or not np.array_equal(starts, np.arange(len(faces)) * 3):
        raise RuntimeError("Blender changed native triangle identity or winding.")


def main(folder):
    import bpy
    from mathutils.bvhtree import BVHTree

    bpy.ops.wm.read_factory_settings(use_empty=True)
    with np.load(folder / "input.npz", allow_pickle=False) as data:
        camera, raw, faces = data["camera"], data["raw"], data["faces"]
        chart, triangles, candidates = data["chart"], data["triangles"], data["candidates"]
    raw_obj = mesh_object("Raw reference", raw, faces, bpy)
    target = mesh_object("Independent photographic chart", chart, triangles, bpy)
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    raw_tree = BVHTree.FromObject(raw_obj, depsgraph)
    chart_tree = BVHTree.FromObject(target, depsgraph)
    visible = np.zeros(len(raw), bool)
    core = visible.copy()
    # Numeric float32 self-ray offset only; never a geometric displacement bound.
    epsilon = 8 * np.finfo(np.float32).eps * max(1., float(np.max(np.abs(raw))))
    top = float(chart[:, 2].max()) + max(1., float(np.ptp(chart[:, 2])))
    for index in candidates:
        x, y, z = map(float, raw[index])
        # A closer native sheet on the same camera ray must not be attracted.
        if raw_tree.ray_cast((x, y, z + epsilon), (0., 0., 1.))[0] is not None:
            continue
        visible[index] = True
        x, y = map(float, camera[index, :2])
        # The chart must contain a real triangle at this projection, not merely
        # a finite raster sample or a nearby unrelated surface.
        if chart_tree.ray_cast((x, y, top), (0., 0., -1.))[0] is not None:
            core[index] = True
    del raw_tree, chart_tree
    if not core.any():
        np.savez(folder / "output.npz", core=core, visible=visible, delta=np.empty(0, np.float32),
                 version=np.asarray(bpy.app.version_string))
        return
    if np.array_equal(camera, raw):
        native = raw_obj
    else:
        native = mesh_object("Current native mesh", camera, faces, bpy)
        raw_mesh = raw_obj.data
        bpy.data.objects.remove(raw_obj, do_unlink=True)
        bpy.data.meshes.remove(raw_mesh)
    verify_topology(native.data, faces, len(camera))
    group = native.vertex_groups.new(name="Photographically observed native vertices")
    group.add(np.flatnonzero(core).tolist(), 1., "REPLACE")
    modifier = native.modifiers.new(name="Photographic camera-axis projection", type="SHRINKWRAP")
    modifier.target = target
    modifier.vertex_group = group.name
    modifier.wrap_method = "PROJECT"
    modifier.wrap_mode = "ON_SURFACE"
    modifier.use_project_x = False
    modifier.use_project_y = False
    modifier.use_project_z = True
    modifier.use_positive_direction = True
    modifier.use_negative_direction = True
    modifier.cull_face = "OFF"
    modifier.project_limit = 0.
    modifier.offset = 0.
    modifier.subsurf_levels = 0
    bpy.context.view_layer.update()
    evaluated = native.evaluated_get(bpy.context.evaluated_depsgraph_get())
    verify_topology(evaluated.data, faces, len(camera))
    output = np.empty(camera.size, np.float32)
    evaluated.data.vertices.foreach_get("co", output)
    output = output.reshape(camera.shape)
    if not np.isfinite(output).all() or not np.array_equal(output[~core], camera[~core]):
        raise RuntimeError("Blender changed an unselected vertex or returned non-finite geometry.")
    np.savez(folder / "output.npz", core=core, visible=visible, delta=output[core, 2].astype(np.float64) - camera[core, 2],
             version=np.asarray(bpy.app.version_string))


if __name__ == "__main__":
    main(Path(sys.argv[sys.argv.index("--") + 1]))
