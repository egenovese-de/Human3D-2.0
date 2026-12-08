"""Surface chart integration and native cut-and-zipper geometry replacement."""
import numpy as np
from scipy import ndimage, sparse
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from .backend import check_cancel
from .highpoly_photo import project, rasterize
from .postxp import integrate, normal_system, registered_normals, triangulate
from .postxp_fusion import low_frequency, observe, pixel_depth_range


def layers(vertices, faces, size, cancel):
    with np.errstate(invalid="ignore"):
        front = rasterize(vertices, faces, size, cancel)
        behind = rasterize(vertices, faces, size, cancel, below=front)
    return front, behind


def solve_chart(front, behind, foreground, normals, options, cancel):
    length = np.linalg.norm(normals, axis=2)
    normals = normals.copy()
    normals[~(np.isfinite(length) & (length > 0))] = 0
    size = options.resolution
    # Resample separately from validation so invalid pixels remain inspectable
    # as missing evidence instead of invalidating an otherwise useful chart.
    from .highpoly_photo import resized
    normals = resized(normals, size)
    active = foreground & (np.linalg.norm(normals, axis=2) > 0)
    if not active.any():
        raise ValueError("No valid normal observations in this chart.")
    vectors = registered_normals(normals, active)
    observed = active & np.isfinite(front)
    # Label supported foreground with the same depth-edge rule used by integration.
    # Filtering is done within chart components, with native depth as soft data.
    filled = np.zeros_like(front)
    if observed.any():
        nearest = ndimage.distance_transform_edt(~observed, return_distances=False, return_indices=True)
        filled[:] = front[tuple(nearest)]
    first = np.where(observed, front, np.inf)
    second = np.where(observed, behind, -np.inf)
    matrix, rhs, ids = normal_system(vectors, active, filled, cancel, depth_interval=(first, second),
                                     prior_compatibility=False)
    _, groups = connected_components(matrix, directed=False)
    labels = np.full(active.shape, -1, np.int32)
    labels[active] = groups
    prior = np.zeros_like(front)
    absolute = np.zeros_like(active)
    for group, box in enumerate(ndimage.find_objects(labels + 1)):
        check_cancel(cancel)
        if box is None:
            continue
        members = labels[box] == group
        known = members & observed[box]
        if not known.any():
            continue
        absolute[box] |= members
        depths = front[box]
        filtered = low_frequency(depths, known, options.depth_filter, raster_size=size)
        usable = known & np.isfinite(filtered)
        # Preserve the measured mean of each local layer prior. This is a soft
        # positional reference, not a constraint on recovered anatomical volume.
        filtered[usable] += np.mean(depths[usable] - filtered[usable])
        prior[box][usable] = filtered[usable]
    confidence = observed[active].astype(float)
    depth = integrate(matrix, rhs, prior[active], options.weights[0], size, cancel,
                      reference_weight=confidence)
    vertices, faces = triangulate(ids, depth, adjacency=matrix)
    field = np.full(front.shape, np.nan, np.float32)
    field[active] = depth
    return vertices, faces, field, absolute


def footprint(vertices, faces, front, behind, field, eligible, cancel):
    """Select the first observed native sheet, respecting original face ownership."""
    valid = np.isfinite(field)
    variation = pixel_depth_range(front)
    chosen = np.zeros(len(faces), bool)
    for start in range(0, len(faces), 65536):
        check_cancel(cancel)
        end = start + 65536
        _, (y, x), visible, _ = observe(vertices[faces[start:end]], front, behind, variation)
        chosen[start:end] = eligible[start:end] & visible & valid[y, x]
    return chosen


def boundary_edges(faces):
    a, b, c = faces.T
    edges = np.concatenate((np.column_stack((a,b)), np.column_stack((b,c)), np.column_stack((c,a))))
    _, ids, counts = np.unique(np.sort(edges, axis=1), axis=0, return_index=True, return_counts=True)
    return edges[ids[counts == 1]]


def rings(edges, cancel):
    """Decompose oriented boundary arcs, including loops that touch at vertices."""
    following = {}
    for a,b in edges:
        following.setdefault(int(a), []).append(int(b))
    result = []
    for start in sorted(following):
        while following[start]:
            check_cancel(cancel)
            walk, position = [], {}
            point = start
            while True:
                if point in position:
                    cut = position[point]
                    loop = walk[cut:]
                    if len(loop) >= 3:
                        result.append(np.asarray(loop))
                    for key in loop:
                        del position[key]
                    del walk[cut:]
                neighbors = following.get(point)
                if not neighbors:
                    break
                position[point] = len(walk)
                walk.append(point)
                point = neighbors.pop()
    return result


def zip_rings(vertices, left, right, cancel):
    # The strip must oppose each existing oriented boundary. Traverse the
    # second loop in reverse and choose a shared phase by closest samples.
    a = left[::-1]
    b = right
    distances, index = cKDTree(vertices[b]).query(vertices[a])
    start = int(distances.argmin())
    a, b = np.roll(a, -start), np.roll(b, -index[start])
    def fractions(loop):
        lengths = np.linalg.norm(vertices[np.roll(loop, -1)] - vertices[loop], axis=1)
        return np.cumsum(lengths) / lengths.sum() if lengths.sum() else np.arange(1, len(loop)+1)/len(loop)
    pa,pb = fractions(a),fractions(b)
    i = j = 0
    result = []
    while i < len(a) or j < len(b):
        check_cancel(cancel)
        ia, jb = a[i % len(a)], b[j % len(b)]
        if i < len(a) and (j == len(b) or pa[i] <= pb[j]):
            result.append((ia, a[(i+1) % len(a)], jb))
            i += 1
        else:
            result.append((ia, b[(j+1) % len(b)], jb))
            j += 1
    return np.asarray(result)


def replace_surface(vertices, faces, patch_vertices, patch_faces, selected, cancel):
    """Remove superseded faces and weld actual independent faces with a seam strip."""
    if not selected.any():
        return vertices, faces, np.full(len(faces), 0, np.uint8), 0
    removed = boundary_edges(faces[selected])
    retained = faces[~selected]
    native = boundary_edges(retained)
    # Only new cut edges are eligible, never pre-existing open native edges.
    cut = set(map(tuple, np.sort(removed, axis=1)))
    native = np.asarray([e for e in native if tuple(sorted(e)) in cut], dtype=np.int64).reshape(-1,2)
    patch = patch_faces.astype(np.int64) + len(vertices)
    points = np.concatenate((vertices, patch_vertices))
    a, b = rings(native, cancel), rings(boundary_edges(patch), cancel)
    seams = []
    if a and b:
        # Match loops mutually by symmetric point-to-curve distance so small
        # holes do not all attach to the same dominant anatomical boundary.
        bt = [cKDTree(points[ring]) for ring in b]
        at = [cKDTree(points[ring]) for ring in a]
        costs = np.asarray([[np.mean(tree.query(points[ring])[0]) +
                             np.mean(other.query(points[opp])[0])
                             for opp, tree in zip(b,bt)] for ring,other in zip(a,at)])
        for i,j in enumerate(costs.argmin(axis=1)):
            if costs[:,j].argmin() == i:
                seams.append(zip_rings(points,a[i],b[j],cancel))
    seam = np.concatenate(seams) if seams else np.empty((0,3), np.int64)
    combined = np.concatenate((retained, patch, seam))
    tags = np.repeat(np.arange(3,dtype=np.uint8), [len(retained),len(patch),len(seam)])
    return points, combined, tags, len(native) + len(boundary_edges(patch)) - len(seam)
