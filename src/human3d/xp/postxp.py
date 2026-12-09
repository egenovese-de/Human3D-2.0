"""Experimental, orthographic anterior surface reconstruction from registered normals."""
from dataclasses import dataclass, field, replace

import numpy as np
from scipy import ndimage, sparse
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import spsolve

from .backend import check_cancel

LABELS = {
    "S0": "Native HighPoly torso",
    "S1": "PIFuHD normals",
    "S2": "DSINE normals",
    "S3": "Metric3D V2 normals",
}


@dataclass(frozen=True)
class PostXPSettings:
    sources: tuple[str, ...] = ("S1",)
    weights: tuple[float, ...] = (400.0,)
    resolution: int = 512
    depth_filter: float = .015
    regional: dict = field(default_factory=dict)
    native_depth_interval_connectivity: bool = False

    def __post_init__(self):
        if not self.sources or any(source not in ("S1", "S2", "S3") for source in self.sources):
            raise ValueError("Choose one or more sources from S1, S2 and S3.")
        if not self.weights or any(not np.isfinite(weight) or weight < 0 for weight in self.weights):
            raise ValueError("Use finite, non-negative depth-reference weights.")
        if type(self.resolution) is not int or self.resolution < 2:
            raise ValueError("Use an integer surface resolution of at least two.")
        if not np.isfinite(self.depth_filter) or self.depth_filter < 0:
            raise ValueError("Use a finite, non-negative depth-reference filter scale.")
        if type(self.native_depth_interval_connectivity) is not bool:
            raise ValueError("Native depth interval connectivity must be a boolean.")
        for options in self.regional.values():
            if not isinstance(options, dict) or set(options) - {
                    "sources", "weights", "resolution", "depth_filter", "native_depth_interval_connectivity"}:
                raise ValueError("Unknown postXP regional surface parameter.")
            replace(self, regional={}, **options)

    def for_region(self, name):
        return replace(self, regional={}, **self.regional.get(name, {}))



def compact(vertices, faces):
    used, remapped = np.unique(faces, return_inverse=True)
    return vertices[used], remapped.reshape(faces.shape).astype(np.int32)


def registered_normals(normals, active):
    if normals.ndim != 3 or normals.shape[2] != 3 or min(normals.shape[:2]) < 2:
        raise ValueError("Each registered normal map must be an H×W×3 array.")
    rows, cols = np.indices(active.shape, dtype=np.float64)
    xy = [(rows + .5) * normals.shape[0] / len(active) - .5,
          (cols + .5) * normals.shape[1] / len(active) - .5]
    vectors = np.stack([ndimage.map_coordinates(channel, xy, order=1, mode="nearest")
                        for channel in np.moveaxis(normals, -1, 0)], axis=-1)
    lengths = np.linalg.norm(vectors[active], axis=1)
    if not np.all(np.isfinite(lengths) & (lengths > 0)):
        raise ValueError("The normal map has missing or invalid vectors inside the visible surface domain.")
    vectors[active] /= lengths[:, None]
    return vectors


def normal_system(normals, active, low, cancel, *, depth_interval=None, prior_compatibility=True, diagnostics=None):
    """Assemble two one-sided tangency observations per grid edge."""
    size = len(active)
    step = 2 / size
    ids = np.full(active.shape, -1, np.int32)
    count = int(active.sum())
    ids[active] = np.arange(count)
    # Descending image rows are negative world Y.
    edges = [(np.s_[:, :-1], np.s_[:, 1:], 0, step),
             (np.s_[:-1, :], np.s_[1:, :], 1, -step)]
    rhs = np.zeros(count)
    row_indices, column_indices, coefficients = [], [], []
    if diagnostics is not None:
        diagnostics["native_interval_rejections"] = None if depth_interval is None else {}
    for left, right, axis, distance in edges:
        check_cancel(cancel)
        eligible = active[left] & active[right]
        if depth_interval is not None:
            front, rear = depth_interval
            # Optional legacy hard restriction; native second intersections
            # need not describe the opposite anatomical surface.
            before = int(eligible.sum()) if diagnostics is not None else None
            eligible &= (front[left] >= rear[right]) & (front[right] >= rear[left])
            if diagnostics is not None:
                diagnostics["native_interval_rejections"][("horizontal", "vertical")[axis]] = before - int(eligible.sum())
        first, second = ids[left][eligible], ids[right][eligible]
        reference_slope = (low[right][eligible] - low[left][eligible]) / distance
        a, b = normals[left][eligible], normals[right][eligible]
        total = np.zeros(len(first))
        for endpoint in (a, b):
            nz = endpoint[:, 2].astype(np.float64)
            # Tangency residual for the broad reference direction. Cauchy
            # weights reduce coupling where either observation disagrees.
            mismatch = endpoint[:, axis] + nz * reference_slope
            weight = 1 / (1 + mismatch ** 2) if prior_compatibility else 1.0
            total += weight * nz ** 2
            target = -weight * nz * endpoint[:, axis] * distance
            np.add.at(rhs, first, -target)
            np.add.at(rhs, second, target)
        row_indices.extend((first, second, first, second))
        column_indices.extend((first, second, second, first))
        coefficients.extend((total, total, -total, -total))
    matrix = sparse.coo_matrix((np.concatenate(coefficients),
                               (np.concatenate(row_indices), np.concatenate(column_indices))),
                               shape=(count, count)).tocsc()
    matrix.eliminate_zeros()
    return matrix, rhs, ids


def integrate(matrix, rhs, low, weight, size, cancel, *, seam=None, reference_weight=None):
    check_cancel(cancel)
    screen = weight * (2 / size) ** 2
    if reference_weight is not None:
        _, components = connected_components(matrix, directed=False)
        _, anchors = np.unique(components, return_index=True)
        measured = np.bincount(components, weights=reference_weight)
        diagonal = screen * reference_weight
        floating = (measured == 0) | (screen == 0)
        diagonal[anchors[floating]] += 1
        values = spsolve(matrix + sparse.diags(diagonal, format="csc"),
                         rhs + screen * reference_weight * low)
        if not screen:
            bias = np.bincount(components, weights=reference_weight * (low - values))
            offsets = np.divide(bias, measured, out=np.zeros_like(bias), where=measured > 0)
            values += offsets[components]
        check_cancel(cancel)
        if not np.isfinite(values).all():
            raise ArithmeticError("Chart integration produced non-finite depth.")
        return values
    fixed = np.isfinite(seam) if seam is not None else np.zeros(len(rhs), dtype=bool)
    free = ~fixed
    values = np.empty(len(rhs))
    if seam is not None:
        values[fixed] = seam[fixed]
    if screen:
        system = matrix + sparse.eye(len(rhs), format="csc") * screen
        force = rhs + screen * low
    else:
        # Gradients leave one unobservable depth offset in each connected
        # component that has no seam data.
        _, components = connected_components(matrix, directed=False)
        _, anchors = np.unique(components, return_index=True)
        floating = ~np.isin(components[anchors], components[fixed])
        diagonal = np.zeros(len(rhs))
        diagonal[anchors[floating]] = 1
        system = matrix + sparse.diags(diagonal, format="csc")
        force = rhs
    if free.any():
        values[free] = spsolve(system[free][:, free].tocsc(),
                               force[free] - system[free][:, fixed] @ values[fixed])
    if not screen:
        offset = np.bincount(components, weights=low - values) / np.bincount(components)
        values += (offset * floating)[components]
    check_cancel(cancel)
    if not np.isfinite(values).all():
        raise ArithmeticError("Normal integration produced non-finite depth.")
    return values


def triangulate(ids, depth, *, adjacency=None, diagnostics=None):
    size = len(ids)
    rows, cols = np.where(ids >= 0)
    vertices = np.column_stack(((cols + .5) * (2 / size) - 1,
                                 1 - (rows + .5) * (2 / size), depth))
    nw, ne, sw, se = ids[:-1, :-1], ids[:-1, 1:], ids[1:, :-1], ids[1:, 1:]
    # Use the diagonal containing valid corners whenever a boundary clips a cell.
    alternate = (nw < 0) | (se < 0)
    middle = np.where(alternate, ne, se)
    first = np.stack([nw, sw, middle], axis=-1).reshape(-1, 3)
    second = np.stack([np.where(alternate, ne, nw), np.where(alternate, sw, se),
                       np.where(alternate, se, ne)], axis=-1).reshape(-1, 3)
    faces = np.concatenate((first[(first >= 0).all(axis=1)], second[(second >= 0).all(axis=1)]))
    candidates = len(faces)
    if adjacency is not None and len(faces):
        # The right-angle corner of each grid triangle must be connected to
        # both axis-aligned neighbors in the integration graph.
        grid_rows, grid_cols = rows[faces], cols[faces]
        allowed = np.ones(len(faces), bool)
        for a,b in ((0,1),(1,2),(2,0)):
            cardinal = (grid_rows[:,a] == grid_rows[:,b]) | (grid_cols[:,a] == grid_cols[:,b])
            allowed[cardinal] &= np.asarray(adjacency[faces[cardinal,a],faces[cardinal,b]]).ravel() < 0
        faces = faces[allowed]
    if diagnostics is not None:
        diagnostics["triangles_rejected_cardinal"] = candidates - len(faces)
    if not len(faces):
        raise ValueError("The selected surface domain contains no triangle cells.")
    return compact(vertices.astype(np.float32), faces)
