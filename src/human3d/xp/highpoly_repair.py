"""Conservative connectivity repair and local denoising of XP triangles."""
from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .backend import check_cancel
from .highpoly_mesh import BLOCK, stable_step


def unit(vectors):
    norm = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.maximum(norm, np.finfo(np.float32).tiny)


@dataclass
class Surface:
    adjacency: object
    degree: np.ndarray
    normals: np.ndarray
    spacing: np.ndarray
    feature: np.ndarray
    protected: np.ndarray
    diagnostics: dict

    def mean(self, values):
        return (self.adjacency @ values) / self.degree.reshape((-1,) + (1,) * (values.ndim - 1))


def surface(vertices, faces, cancel):
    count = len(vertices)
    normals = np.zeros((count, 3), np.float32)
    edges = np.empty((len(faces), 3, 2), np.int32)
    for start in range(0, len(faces), BLOCK):
        check_cancel(cancel)
        selected = faces[start:start + BLOCK]
        tri = vertices[selected]
        normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        for column in range(3):
            np.add.at(normals, selected[:, column], normal)
            first, second = selected[:, column], selected[:, (column + 1) % 3]
            edges[start:start + len(selected), column, 0] = np.minimum(first, second)
            edges[start:start + len(selected), column, 1] = np.maximum(first, second)
    normals = unit(normals)
    row, col = edges.reshape(-1, 2).T
    upper = coo_matrix((np.ones(len(row), np.int32), (row, col)), shape=(count, count)).tocsr()
    del row, col, edges
    protected = np.zeros(count, bool)
    unusual = upper.tocoo(copy=False)
    boundary = unusual.data == 1
    nonmanifold = unusual.data > 2
    for where in (boundary, nonmanifold):
        protected[unusual.row[where]] = protected[unusual.col[where]] = True
    boundary_count, nonmanifold_count = int(boundary.sum()), int(nonmanifold.sum())
    del boundary, nonmanifold, unusual, where
    upper.data[:] = 1
    graph = (upper + upper.T).astype(np.float32)
    del upper
    degree = np.maximum(1, graph.getnnz(axis=1)).astype(np.float32)
    groups, labels = connected_components(graph, directed=False)
    sizes = np.bincount(labels, minlength=groups)
    boundary_vertices = int(protected.sum())
    normal_mean = (graph @ normals) / degree[:, None]
    feature = np.clip(np.sum(normals * normal_mean, axis=1), 0, 1)
    spacing = np.zeros(count, np.float32)
    for first in range(0, count, BLOCK):
        check_cancel(cancel)
        last = min(count, first + BLOCK)
        offsets = graph.indptr[first:last + 1]
        rows = np.repeat(np.arange(first, last), np.diff(offsets))
        columns = graph.indices[offsets[0]:offsets[-1]]
        length = np.linalg.norm(vertices[rows] - vertices[columns], axis=1)
        np.add.at(spacing, rows, length)
    spacing /= degree
    return Surface(graph, degree, normals, spacing, feature, protected, {
        "components": int(groups), "largest_component_vertices": int(sizes.max(initial=0)),
        "small_component_count": int(np.count_nonzero(sizes < 16)),
        "boundary_edges": boundary_count, "nonmanifold_edges": nonmanifold_count,
        "protected_boundary_or_junction_vertices": boundary_vertices,
        "possible_fused_regions": "nonmanifold edges flagged; anatomical contacts require inspection",
        "self_intersections": "not tested by local connectivity analysis",
    })


def duplicates_and_degenerate(vertices, faces, cancel):
    # Repair duplicate connectivity without welding coincident but independent surfaces.
    keep = np.ones(len(faces), bool)
    for start in range(0, len(faces), BLOCK):
        check_cancel(cancel)
        tri = vertices[faces[start:start + BLOCK]].astype(np.float64)
        cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        keep[start:start + len(tri)] = np.any(cross != 0, axis=1)
    surviving = faces[keep]
    _, first = np.unique(np.sort(surviving, axis=1), return_index=True, axis=0)
    return surviving[np.sort(first)], int((~keep).sum()), int(len(surviving) - len(first))


def displacement_summary(before, after):
    movement = np.linalg.norm(after - before, axis=1)
    return {"moved_vertices": int(np.count_nonzero(movement)), "max_displacement": float(movement.max(initial=0)),
            "rms_displacement": float(np.sqrt(np.mean(movement ** 2))) if len(movement) else 0.0}


def repair(vertices, faces, strength, cancel, *, connectivity=True, denoise=True,
           intersections=False, sweeps=8):
    original = np.asarray(vertices, np.float64)
    if connectivity:
        faces, zero_area, duplicate = duplicates_and_degenerate(original, faces, cancel)
    else:
        zero_area = duplicate = 0
    info = surface(original, faces, cancel)
    delta = info.mean(original) - original
    residual = np.sum(delta * info.normals, axis=1)
    roughness = abs(residual) / np.maximum(info.spacing, np.finfo(np.float32).tiny)
    # A vertex on an edge, at a junction or along a sharp persistent crease has
    # low or zero influence. Flat, coherent regions are essentially unchanged.
    noise = np.clip(roughness * 4, 0, 1)
    continuity = np.sqrt(info.feature)
    weight = (0.25 + 0.75 * continuity) * noise * (~info.protected)
    step = residual * weight * strength if denoise else np.zeros(len(original), np.float32)
    refined, numerical = stable_step(original, faces, original + step[:, None] * info.normals, cancel, sweeps)
    if intersections:
        info.diagnostics["self_intersections"] = self_intersections(refined, faces, cancel)
    return refined, faces, {**info.diagnostics, **numerical, **displacement_summary(original, refined),
                            "zero_area_faces_removed": zero_area, "duplicate_faces_removed": duplicate,
                            "local_high_curvature_vertices": int(np.count_nonzero(roughness > 0.25)),
                            "holes": "boundary edges retained",
                            "operation": "single local normal-direction correction with crease and boundary weights"}


def self_intersections(vertices, faces, cancel):
    from ..triangle_collision import triangle_contact_pairs

    triangles = vertices[faces]
    edges = triangles - np.roll(triangles, -1, axis=1)
    epsilon = float(max(1, np.ptp(vertices, axis=0).max(initial=0))) * 16 * np.finfo(float).eps
    twice_area = np.linalg.norm(np.cross(edges[:, 0], edges[:, 1]), axis=1)
    usable = twice_area > epsilon * np.linalg.norm(edges, axis=2).max(axis=1)
    counts = dict(crossing=0, coplanar_overlap=0, touching=0)
    tested = triangles[usable]
    for _, _, kind in triangle_contact_pairs(tested, tested, epsilon=epsilon,
                                              self_query=True, vertex_ids=faces[usable],
                                              checkpoint=lambda: check_cancel(cancel)):
        counts[kind] += 1
    return {**counts, "skipped_numerically_degenerate_faces": int((~usable).sum())}
