"""Depth integration and shared-connectivity assembly of registered patches."""
import numpy as np
from scipy import ndimage

from .backend import check_cancel
from .highpoly_mesh import BLOCK
from .highpoly_photo import project, rasterize
from .postxp import integrate, normal_system, registered_normals, triangulate


def depths(vertices, faces, size, cancel):
    with np.errstate(invalid="ignore"):
        front = rasterize(vertices, faces, size, cancel)
        behind = vertices.copy()
        behind[:, 2] *= -1
        back = -rasterize(behind, faces, size, cancel)
    return front, back


def low_frequency(front, mask, scale, *, raster_size=None):
    if not scale:
        return np.where(mask, front, np.nan)
    sigma = (raster_size or len(front)) * scale / 2
    numerator = ndimage.gaussian_filter(np.where(mask, front, 0), sigma)
    denominator = ndimage.gaussian_filter(mask.astype(np.float32), sigma)
    low = np.full(front.shape, np.nan, np.float32)
    np.divide(numerator, denominator, where=denominator > 0, out=low)
    return low


def pixel_depth_range(front):
    """Depth uncertainty induced by the local raster footprint."""
    maximum = ndimage.maximum_filter(front, size=3, mode="constant", cval=-np.inf)
    minimum = ndimage.minimum_filter(np.where(np.isfinite(front), front, np.inf),
                                    size=3, mode="constant", cval=np.inf)
    return np.subtract(maximum, minimum, out=np.zeros_like(front), where=np.isfinite(minimum))


def observe(triangles, front, back, variation):
    centers = triangles.mean(axis=1)
    xy = project(centers, len(front)).T
    cols, rows = np.rint(xy).astype(np.int32)
    in_frame = (cols >= 0) & (rows >= 0) & (cols < len(front)) & (rows < len(front))
    cols = np.clip(cols, 0, len(front) - 1)
    rows = np.clip(rows, 0, len(front) - 1)
    depth = front[rows, cols]
    rear = back[rows, cols]
    with np.errstate(invalid="ignore"):
        tolerance = variation[rows, cols] + np.ptp(triangles[:, :, 2], axis=1)
        visible = (in_frame & np.isfinite(depth) & np.isfinite(rear)
                   & (centers[:, 2] >= (depth + rear) / 2)
                   & (np.abs(centers[:, 2] - depth) <= tolerance + np.spacing(np.abs(depth))))
    return centers, (rows, cols), visible, in_frame


def solve_patch(front, domain, normals, options, weight, cancel, *, rear=None, attachment=None):
    active = domain & np.isfinite(front)
    if not active.any():
        return None
    low = low_frequency(front, active, options.depth_filter)
    vectors = registered_normals(normals, active)
    intervals = (front, rear) if rear is not None else None
    matrix, rhs, ids = normal_system(vectors, active, low, cancel, depth_interval=intervals)
    seam = None
    if attachment is not None:
        # Where the native shell is retained, impose its exact depth on the
        # joining contour so the interior solve approaches it continuously.
        boundary = active & ~ndimage.binary_erosion(attachment)
        seam = np.where(boundary[active], front[active], np.nan)
    depth = integrate(matrix, rhs, low[active], weight, options.resolution, cancel, seam=seam)
    if rear is not None:
        # The reconstructed front cannot pass through the opposite native
        # surface. This bound is per ray, with no arbitrary displacement cap.
        floor = np.nextafter(rear[active], np.float32(np.inf))
        depth = np.maximum(depth, np.minimum(floor, front[active]))
    surface = np.full(front.shape, np.nan, np.float32)
    surface[active] = depth
    return surface, triangulate(ids, depth)


def seam_residual(front, field, valid):
    supported = valid & np.isfinite(field) & np.isfinite(front)
    # Interpolate the independently solved residual with a normalized stencil.
    # Fade over the raster footprint of the boundary, leaving the cut edge fixed.
    with np.errstate(invalid="ignore"):
        residual = np.where(supported, field - front, 0)
    distance = ndimage.distance_transform_edt(np.pad(supported, 1))[1:-1, 1:-1]
    feather = np.clip((distance - 1) / 2, 0, 1)
    return supported, residual * feather


def patch_displacements(triangles, front, back, variation, valid, residual, inverse=None):
    centers, (rows, cols), visible, _ = observe(triangles, front, back, variation)
    chosen = np.flatnonzero(visible & valid[rows, cols])
    shifted = centers[chosen].copy()
    xy = project(shifted, len(front))[:, ::-1].T
    samples = ndimage.map_coordinates(residual, xy, order=1, mode="nearest")
    support = ndimage.map_coordinates(valid.astype(np.float32), xy, order=1, mode="nearest")
    shifted[:, 2] += samples / support
    if inverse is not None:
        return chosen, inverse(shifted) - inverse(centers[chosen])
    return chosen, shifted - centers[chosen]


def stitch(vertices, faces, groups, displacements, cancel):
    """Replace selected native triangles with new fans at integrated sample positions.

    Old edge identities act as an exact zipper. No original edge depends on a
    nearest-neighbor weld. Vertices at source boundaries or against retained
    triangles keep their original coordinates, including disconnected structures.
    """
    replaced = groups >= 0
    chosen = faces[replaced]
    if not len(chosen):
        return vertices, faces
    counts = np.zeros(len(vertices), np.int32)
    accum = np.zeros_like(vertices)
    lower = np.full(len(vertices), np.iinfo(np.int32).max, dtype=np.int32)
    upper = np.full(len(vertices), np.iinfo(np.int32).min, dtype=np.int32)
    for start in range(0, len(faces), BLOCK):
        check_cancel(cancel)
        end = start + BLOCK
        triangles = faces[start:end]
        ids = groups[start:end]
        active = ids >= 0
        for corner in triangles.T:
            np.minimum.at(lower, corner, ids)
            np.maximum.at(upper, corner, ids)
            index = corner[active]
            np.add.at(accum, index, displacements[start:end][active])
            np.add.at(counts, index, 1)
    interior = (lower == upper) & (counts > 0)
    moved = vertices.copy()
    moved[interior] += accum[interior] / counts[interior, None]
    centers = vertices[chosen].mean(1) + displacements[replaced]
    index_type = np.result_type(faces.dtype, np.min_scalar_type(len(vertices) + len(centers)))
    center_ids = np.arange(len(centers), dtype=index_type) + len(vertices)
    a, b, c = chosen.T
    result = np.concatenate((faces[~replaced], np.column_stack((a, b, center_ids)),
                             np.column_stack((b, c, center_ids)), np.column_stack((c, a, center_ids))))
    return np.concatenate((moved, centers)), result


def sample_front_residual(points, valid, residual):
    xy = project(points, len(valid))[:, ::-1].T
    values = ndimage.map_coordinates(residual, xy, order=1, mode="constant", cval=0)
    weights = ndimage.map_coordinates(valid.astype(np.float32), xy, order=1, mode="constant", cval=0)
    return np.divide(values, weights, out=np.zeros_like(values), where=weights > 0)


def fuse_front(vertices, faces, selected, front, domain, field, cancel):
    """Project the integrated depth difference onto the shared native vertices.

    The dense reference already resolves the image lattice. Adding a center
    to every triangle produced alternating fan slopes and amplified seams.
    Only undersampled triangles receive a center to carry the independent field.
    """
    retained = np.zeros(len(vertices), bool)
    for start in range(0, len(faces), BLOCK):
        check_cancel(cancel)
        end = start + BLOCK
        retained[faces[start:end][~selected[start:end]]] = True
    candidates = np.unique(faces[selected])
    interior = candidates[~retained[candidates]]
    valid, residual = seam_residual(front, field, domain)
    moved = vertices.copy()
    moved[interior, 2] += sample_front_residual(vertices[interior], valid, residual)
    # Posterior, unresolved and silhouette vertices shared with other faces
    # retain their original coordinates and edge identities.
    fan_faces, fan_centers = [], []
    for start in range(0, len(faces), BLOCK):
        check_cancel(cancel)
        end = start + BLOCK
        indices = np.flatnonzero(selected[start:end])
        triangles = vertices[faces[start:end][indices]]
        width = np.ptp(triangles[:, :, :2], axis=1).max(axis=1)
        undersampled = width > 2 / len(front)
        if not undersampled.any():
            continue
        centers = triangles[undersampled].mean(axis=1)
        ids = indices[undersampled] + start
        centers[:, 2] += sample_front_residual(centers, valid, residual)
        necessary = centers[:, 2] != moved[faces[ids], 2].mean(axis=1)
        fan_faces.append(ids[necessary])
        fan_centers.append(centers[necessary])
    if not fan_faces:
        return moved, faces
    ids, centers = np.concatenate(fan_faces), np.concatenate(fan_centers)
    keep = np.ones(len(faces), bool)
    keep[ids] = False
    a, b, c = faces[ids].T
    index_type = np.result_type(faces.dtype, np.min_scalar_type(len(vertices) + len(centers)))
    center = np.arange(len(centers), dtype=index_type) + len(vertices)
    triangles = np.concatenate((faces[keep], np.column_stack((a, b, center)),
                                np.column_stack((b, c, center)), np.column_stack((c, a, center))))
    return np.concatenate((moved, centers)), triangles
