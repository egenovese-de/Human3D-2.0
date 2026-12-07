"""Full-resolution triangle storage, inspection and export for HighPoly."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

BLOCK = 65536


def usable(vertices, faces):
    finite = np.isfinite(vertices).all(axis=1)
    valid = (faces >= 0).all(axis=1) & (faces < len(vertices)).all(axis=1)
    if finite.all() and valid.all():
        return vertices, faces, {"excluded_vertices": 0, "excluded_invalid_faces": 0}
    valid[valid] = finite[faces[valid]].all(axis=1)
    remap = np.cumsum(finite, dtype=np.int64) - 1
    return vertices[finite], remap[faces[valid]].astype(faces.dtype), {
        "excluded_vertices": int((~finite).sum()), "excluded_invalid_faces": int((~valid).sum()),
    }


def preview(vertices, faces, target=50_000):
    """Spatial clustering for interactive display only."""
    if len(faces) <= target or not len(vertices):
        return vertices, faces
    low = vertices.min(axis=0)
    extent = max(float(np.ptp(vertices, axis=0).max()), np.finfo(np.float32).eps)
    cells = max(8, round(np.sqrt(target / 5)))
    while True:
        bins = np.minimum(cells - 1, ((vertices - low) * (cells / extent)).astype(np.int32))
        ids = (bins[:, 0] * cells + bins[:, 1]) * cells + bins[:, 2]
        _, chosen, remap = np.unique(ids, return_index=True, return_inverse=True)
        triangles = remap[faces]
        a, b, c = triangles.T
        triangles = triangles[(a != b) & (a != c) & (b != c)]
        _, first = np.unique(np.sort(triangles, axis=1), return_index=True, axis=0)
        if len(first) <= target or cells <= 8:
            if len(first):
                return vertices[chosen], triangles[first].astype(np.int32)
            return vertices, faces[::(len(faces) + target - 1) // target]
        cells = max(8, int(cells * 0.75))


def write_obj(path, vertices, faces):
    with path.open("w", encoding="ascii", newline="\n") as out:
        out.write("# Human3D HighPoly, native XP coordinates\n")
        for start in range(0, len(vertices), BLOCK):
            np.savetxt(out, vertices[start:start + BLOCK], fmt="v %.17g %.17g %.17g")
        for start in range(0, len(faces), BLOCK):
            np.savetxt(out, faces[start:start + BLOCK] + 1, fmt="f %d %d %d")


def write_usd(path, vertices, faces):
    from pxr import Sdf, Usd, UsdGeom, Vt

    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    # PIFuHD has normalized coordinates and no observed physical scale.
    stage.SetMetadata("comment", "Human3D HighPoly; native pose and normalized coordinates; absolute scale unknown")
    mesh = UsdGeom.Mesh.Define(stage, Sdf.Path("/HighPoly"))
    stage.SetDefaultPrim(mesh.GetPrim())
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    mesh.CreateDoubleSidedAttr(True)
    mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(np.ascontiguousarray(vertices, dtype=np.float32)))
    mesh.CreateFaceVertexCountsAttr(Vt.IntArray.FromNumpy(np.full(len(faces), 3, np.int32)))
    mesh.CreateFaceVertexIndicesAttr(Vt.IntArray.FromNumpy(np.ascontiguousarray(faces, dtype=np.int32).ravel()))
    stage.GetRootLayer().Save()


def export(result, destination):
    from .service import verified

    suffix = destination.suffix.lower()
    if suffix not in (".obj", ".usd", ".usda", ".usdc"):
        raise ValueError("Use a Wavefront OBJ or OpenUSD file extension.")
    vertices = np.load(verified(result, "vertices.npy"), mmap_mode="r", allow_pickle=False)
    faces = np.load(verified(result, "faces.npy"), mmap_mode="r", allow_pickle=False)
    with TemporaryDirectory(prefix=".highpoly-export-", dir=destination.parent) as temp:
        path = Path(temp) / ("mesh" + suffix)
        writer = write_obj if suffix == ".obj" else write_usd
        writer(path, vertices, faces)
        with path.open("rb+") as stream:
            os.fsync(stream.fileno())
        os.replace(path, destination)


def stable_step(vertices, faces, proposed, cancel, sweeps):
    """Damp differential steps near triangles that would reverse orientation."""
    from .backend import check_cancel

    points = np.asarray(vertices, dtype=np.float64)
    delta = np.asarray(proposed, dtype=np.float64) - points
    amount = np.ones(len(points), np.float64)

    def inversions():
        changed = np.zeros(len(points), bool)
        count = 0
        updated = points + amount[:, None] * delta
        for start in range(0, len(faces), BLOCK):
            check_cancel(cancel)
            selected = faces[start:start + BLOCK]
            a, b = points[selected], updated[selected]
            normal_a = np.cross(a[:, 1] - a[:, 0], a[:, 2] - a[:, 0])
            normal_b = np.cross(b[:, 1] - b[:, 0], b[:, 2] - b[:, 0])
            flipped = (np.einsum("ij,ij->i", normal_a, normal_b) <= 0) & np.any(normal_a != 0, axis=1)
            changed[selected[flipped]] = True
            count += int(np.count_nonzero(flipped))
        return updated, changed, count

    original_count = None
    iterations = 0
    for _ in range(sweeps + 1):
        updated, affected, count = inversions()
        if original_count is None:
            original_count = count
        if not count or iterations == sweeps:
            break
        amount[affected] *= 0.5
        iterations += 1
    return updated, {"proposed_face_orientation_reversals": original_count,
                     "remaining_face_orientation_reversals": count, "step_damping_iterations": iterations,
                     "locally_damped_vertices": int(np.count_nonzero(amount < 1))}
