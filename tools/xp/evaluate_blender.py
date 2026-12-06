# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure and render actual single-view meshes using Blender triangle BVHs."""
import argparse
import json
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_fixtures import camera_at, configure, material


def rotation(yaw):
    c, s = np.cos(np.deg2rad(yaw)), np.sin(np.deg2rad(yaw))
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def normalize(vertices):
    low, high = vertices.min(axis=0), vertices.max(axis=0)
    return (vertices - (low + high) / 2) / (high[1] - low[1])


def triangulate(faces):
    return np.concatenate([faces[:, [0, k, k + 1]] for k in range(1, faces.shape[1] - 1)])


def samples(vertices, triangles, seed):
    rng = np.random.default_rng(seed)
    tri = vertices[triangles]
    areas = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    draws = tri[rng.choice(len(triangles), 6000, p=areas / areas.sum())]
    uv = rng.random((len(draws), 2))
    uv = np.where(uv.sum(axis=1, keepdims=True) > 1, 1 - uv, uv)
    return draws[:, 0] + np.einsum("ni,nij->nj", uv, draws[:, 1:] - draws[:, :1])


def bvh(vertices, faces):
    return BVHTree.FromPolygons(vertices.tolist(), faces.tolist(), all_triangles=True)


def visible(tree, points):
    visible_points = []
    for x, y, z in points:
        first_hit = tree.ray_cast((x, y, 4), (0, 0, -1), 8)[0]
        visible_points.append(first_hit is not None and abs(first_hit[2] - z) < 1e-4)
    return np.asarray(visible_points)


def distances(tree, points):
    return np.array([tree.find_nearest(point.tolist())[3] for point in points])


def summary(values):
    if not len(values):
        return None
    return {"mean": float(values.mean()), "median": float(np.median(values)),
            "p95": float(np.percentile(values, 95)), "samples": len(values)}


def silhouette(tree, *, center=(0, 0), span=1.3, size=144):
    x = center[0] + (np.arange(size) + .5 - size / 2) * span / size
    y = center[1] + (size / 2 - np.arange(size) - .5) * span / size
    return np.array([tree.ray_cast((a, b, 4), (0, 0, -1), 8)[0] is not None
                     for b in y for a in x], dtype=bool).reshape(size, size)


def contour(mask):
    return np.argwhere(mask & ~(np.roll(mask, 1, 0) & np.roll(mask, -1, 0)
                               & np.roll(mask, 1, 1) & np.roll(mask, -1, 1)))


def projected_error(reference, prediction, *, scale):
    first, second = contour(reference), contour(prediction)
    contour_error = None
    if len(first) and len(second):
        delta = first[:, None, :] - second
        distances_sq = (delta**2).sum(axis=2)
        contour_error = summary(np.sqrt(np.r_[distances_sq.min(axis=1),
                                               distances_sq.min(axis=0)]) * scale)
    return {"iou": float(np.count_nonzero(reference & prediction) / max(1, np.count_nonzero(reference | prediction))),
            "contour_distance": contour_error}


def section(vertices, triangles, level):
    # Evaluate the perimeter of the largest closed polygon in a horizontal slice.
    edges = vertices[triangles[:, [0, 1, 1, 2, 2, 0]]].reshape(-1, 3, 2, 3)
    a, b = edges[:, :, 0], edges[:, :, 1]
    crossing = ((a[:, :, 1] <= level) != (b[:, :, 1] <= level))
    a, b = a[crossing], b[crossing]
    slope = (level - a[:, 1]) / (b[:, 1] - a[:, 1])
    points = (a + slope[:, None] * (b - a))[:, [0, 2]]
    if not len(points) or len(points) % 2:
        return None
    _, indexing = np.unique(points.round(6), axis=0, return_inverse=True)
    links = {int(index): [] for index in indexing}
    for i, (start, end) in enumerate(indexing.reshape(-1, 2)):
        length = float(np.linalg.norm(points[2 * i] - points[2 * i + 1]))
        links[int(start)].append((int(end), length))
        links[int(end)].append((int(start), length))
    pending = set(links)
    perimeters = []
    while pending:
        stack = [pending.pop()]
        perimeter = 0.0
        closed = True
        while stack:
            node = stack.pop()
            closed &= len(links[node]) == 2
            for other, distance in links[node]:
                perimeter += distance
                if other in pending:
                    pending.remove(other)
                    stack.append(other)
        if closed:
            perimeters.append(perimeter / 2)
    return max(perimeters, default=None)


def structural(vertices, triangles):
    edges = np.sort(triangles[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    return {"vertices": len(vertices), "triangles": len(triangles),
            "finite": bool(np.isfinite(vertices).all()),
            "indices_in_bounds": bool(triangles.min() >= 0 and triangles.max() < len(vertices)),
            "boundary_edges": int((counts == 1).sum()), "nonmanifold_edges": int((counts > 2).sum())}


def load_mesh(case, method):
    if method == "xp":
        with (case / "native.obj").open() as stream:
            vertices, faces = [], []
            for line in stream:
                tokens = line.split()
                if tokens[0] == "v":
                    vertices.append([float(x) for x in tokens[1:]])
                elif tokens[0] == "f":
                    faces.append([int(x) - 1 for x in tokens[1:]])
        return np.asarray(vertices), np.asarray(faces), json.loads((case / "backend.json").read_text())
    with np.load(case / (method + ".npz")) as data:
        if "target" not in data:
            raise ValueError("No posed target result")
        metadata = json.loads((case / (method + ".json")).read_text())
        estimated_yaw = metadata["diagnostics"]["metrics"]["candidate_yaw_degrees"]
        if estimated_yaw is None:
            raise ValueError("No estimated target yaw")
        return data["target"] @ rotation(estimated_yaw).T, triangulate(data["faces"]), metadata


def export_obj(path, vertices, faces):
    with path.open("w", encoding="ascii") as stream:
        np.savetxt(stream, vertices, fmt="v %.9g %.9g %.9g")
        np.savetxt(stream, faces + 1, fmt="f %d %d %d")


def render(scene, camera, clay, directory, method, points, faces, views, *, closeup, smooth=True, wire=False):
    source = directory / (method + "-aligned.obj")
    export_obj(source, points, faces)
    bpy.ops.wm.obj_import(filepath=str(source), forward_axis="NEGATIVE_Z", up_axis="Y")
    obj, = bpy.context.selected_objects
    obj.data.materials.append(clay)
    for polygon in obj.data.polygons:
        polygon.use_smooth = smooth
    if wire:
        modifier = obj.modifiers.new("Inspection wireframe", "WIREFRAME")
        modifier.thickness = .00055
    orientations = [(name, angle, (0, 0, 0), 1.30) for name, angle in views.items()]
    if closeup:
        orientations.append(("torso", 25, (0, 0, .19), .55))
    for name, angle, center, span in orientations:
        camera_at(camera, angle, center=center, span=span)
        scene.render.filepath = str(directory / f"{method}-{name}.png")
        bpy.ops.render.render(write_still=True)
    mesh = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.meshes.remove(mesh)


def evaluate(case, directory, scene, camera, clay, render_meshes, *,
             methods=("engine-a", "engine-b", "xp"), loader=load_mesh):
    directory.mkdir(parents=True, exist_ok=True)
    fixture = json.loads((case / "fixture.json").read_text())
    camera_matrix = np.asarray(fixture["camera_to_world"])
    yaw = fixture["yaw_deg"]
    with np.load(case / "ground_truth.npz") as reference:
        world_ref = reference["vertices"].copy()
        ref = world_ref @ camera_matrix[:3, :3]
        ref_faces = reference["faces"].copy()
    ref_norm = normalize(ref)
    ref_tree = bvh(ref_norm, ref_faces)
    ref_samples = samples(ref_norm, ref_faces, 40)
    ref_visible = visible(ref_tree, ref_samples)
    views = {"target": 0, "front": -yaw, "rear": 180 - yaw, "side": 90 - yaw, "quarter": 45 - yaw}
    # Independent held-out angles never coincide with a target angle.
    measure_views = {"target": 0, "held_out_135": 135 - yaw, "held_out_245": 245 - yaw}
    masks = {view: silhouette(bvh(ref_norm @ rotation(-angle).T, ref_faces))
             for view, angle in measure_views.items()}
    if render_meshes:
        render(scene, camera, clay, directory, "ground-truth", ref_norm, ref_faces, views,
               closeup=fixture["pose"] == "front")
    rows = {}
    for method in methods:
        try:
            points, faces, metadata = loader(case, method)
        except (OSError, ValueError, KeyError) as error:
            info_path = case / (method + ".json")
            record = json.loads(info_path.read_text()) if info_path.exists() else {}
            rows[method] = {"status": "unavailable_target_geometry", "reason": record.get("error") or str(error),
                            "application_status": record.get("status"),
                            "benchmark_wall_seconds": record.get("benchmark_wall_seconds")}
            continue
        model = normalize(points)
        tree = bvh(model, faces)
        model_samples = samples(model, faces, 41)
        model_visible = visible(tree, model_samples)
        r2p, p2r = distances(tree, ref_samples), distances(ref_tree, model_samples)
        row = {"status": "complete", "structural": structural(points, faces),
               "surface_symmetric_fraction_of_height": summary(np.r_[r2p, p2r]),
               "surface_visible_fraction_of_height": summary(np.r_[r2p[ref_visible], p2r[model_visible]]),
               "surface_unobserved_fraction_of_height": summary(np.r_[r2p[~ref_visible], p2r[~model_visible]]),
               "anatomical_landmark_reprojection": None, "absolute_metric_scale": None,
               "regional_height_bands": {}, "cross_section_perimeters_fraction_of_height": {},
               "projections": {}}
        for label, low, high in (("lower_body", -.5, .01), ("mid_body", .01, .31), ("shoulder_and_head", .31, .51)):
            a = (ref_samples[:, 1] >= low) & (ref_samples[:, 1] < high)
            b = (model_samples[:, 1] >= low) & (model_samples[:, 1] < high)
            row["regional_height_bands"][label] = summary(np.r_[r2p[a], p2r[b]])
        for label, level in (("hip_band", .02), ("waist_band", .10), ("chest_band", .22)):
            expected, actual = section(ref_norm, ref_faces, level), section(model, faces, level)
            row["cross_section_perimeters_fraction_of_height"][label] = {
                "reference": expected, "prediction": actual,
                "absolute_error": abs(expected - actual) if expected is not None and actual is not None else None,
            }
        for view, angle in measure_views.items():
            shape = silhouette(bvh(model @ rotation(-angle).T, faces))
            row["projections"][view] = projected_error(masks[view], shape, scale=1.3 / 144)
        if method == "xp":
            crop = metadata["subject_isolation"]["crop_xyxy"]
            x0, y0, x1, y1 = crop
            side = x1 - x0
            size = fixture["resolution"]
            aspect = fixture["ortho_span_m"]
            # Raw XP crop projection back into the original fixture image.
            points_px = points.copy()
            points_px[:, 0] = points[:, 0] * side / 2 + (x0 + x1) / 2
            points_px[:, 1] = points[:, 1] * side / 2 + size - (y0 + y1) / 2
            ground_px = ref.copy()
            ground_px[:, :2] = ((ref[:, :2] - camera_matrix[:3, 3] @ camera_matrix[:3, :2])
                                * size / aspect + size / 2)
            expected = silhouette(bvh(ground_px, ref_faces), center=(size / 2, size / 2), span=size)
            actual = silhouette(bvh(points_px, faces), center=(size / 2, size / 2), span=size)
            row["unaligned_target_projection_pixels"] = projected_error(expected, actual, scale=size / 144)
            row["performance"] = metadata["timings_seconds"]
            row["peak_rss_bytes"] = metadata["process_peak_rss_bytes"]
        else:
            row["benchmark_wall_seconds"] = metadata.get("benchmark_wall_seconds", metadata.get("duration_seconds"))
            row["estimated_yaw_deg"] = metadata["diagnostics"]["metrics"]["candidate_yaw_degrees"]
        if render_meshes:
            render(scene, camera, clay, directory, method, model, faces, views,
                   closeup=fixture["pose"] == "front")
        rows[method] = row
    (directory / "metrics.json").write_text(json.dumps({"fixture": fixture, "methods": rows}, indent=2))
    print("XP METRICS", case.name, {key: value["status"] for key, value in rows.items()}, flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("cases", nargs="*")
    parser.add_argument("--no-renders", action="store_true")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    if scene.world is None:
        scene.world = bpy.data.worlds.new("XP world")
    camera = configure(scene)
    scene.render.resolution_x = scene.render.resolution_y = 448
    clay = material("Uniform clay", (.62, .68, .74))
    for case in sorted(path.parent for path in args.fixtures.glob("*/fixture.json")):
        if not args.cases or case.name in args.cases:
            evaluate(case, (args.output / case.name).resolve(), scene, camera, clay, not args.no_renders)


if __name__ == "__main__":
    main()
