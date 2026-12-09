"""Surface chart integration and local boundary replacement."""
from time import perf_counter

import numpy as np
from scipy import ndimage, sparse
from scipy.sparse.csgraph import connected_components
from scipy.spatial import Delaunay, QhullError, cKDTree

from .backend import check_cancel
from .highpoly_photo import project, rasterize
from .postxp import integrate, normal_system, registered_normals, triangulate
from .postxp_fusion import low_frequency, observe, pixel_depth_range


def layers(vertices, faces, size, cancel):
    with np.errstate(invalid="ignore"):
        front = rasterize(vertices, faces, size, cancel)
        behind = rasterize(vertices, faces, size, cancel, below=front)
    return front, behind


def normal_domain(normals, size):
    length = np.linalg.norm(normals, axis=2)
    normals = normals.copy()
    normals[~(np.isfinite(length) & (length > 0))] = 0
    # Resample separately from validation so invalid pixels remain inspectable
    # as missing evidence instead of invalidating an otherwise useful chart.
    from .highpoly_photo import resized
    normals = resized(normals, size)
    return normals, np.linalg.norm(normals, axis=2) > 0


def solve_chart(front, behind, foreground, normals, options, cancel, *, diagnostics=None, trace=None):
    """Integrate one independent chart; optional trace is reserved for the integrity audit."""
    started = perf_counter()
    size = options.resolution
    normals, valid = normal_domain(normals, size)
    active = foreground & valid
    if not active.any():
        raise ValueError("No valid normal observations in this chart.")
    vectors = registered_normals(normals, active)
    observed = active & np.isfinite(front)
    # The native depth reference remains soft positional evidence in both modes.
    # Recompute components and their local reference filtering from the selected graph.
    filled = np.zeros_like(front)
    if observed.any():
        nearest = ndimage.distance_transform_edt(~observed, return_distances=False, return_indices=True)
        filled[:] = front[tuple(nearest)]
        del nearest
    interval = None
    if options.native_depth_interval_connectivity:
        interval = (np.where(observed, front, np.inf), np.where(observed, behind, -np.inf))
    matrix, rhs, ids = normal_system(vectors, active, filled, cancel, depth_interval=interval,
                                     prior_compatibility=False, diagnostics=diagnostics)
    del vectors, filled, interval, normals
    count, groups = connected_components(matrix, directed=False)
    if diagnostics is not None:
        sizes = np.bincount(groups)
        diagnostics.update(active_samples=int(active.sum()), integration_graph_components=int(count),
                           largest_integration_component_sizes=np.sort(sizes)[-20:][::-1].tolist(),
                           native_depth_interval_connectivity=options.native_depth_interval_connectivity)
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
    vertices, faces = triangulate(ids, depth, adjacency=matrix, diagnostics=diagnostics)
    field = np.full(front.shape, np.nan, np.float32)
    field[active] = depth
    if diagnostics is not None:
        diagnostics.update(discarded_samples=int(active.sum()) - len(vertices),
                           surface_processing_seconds=perf_counter() - started)
    if trace is not None:
        trace(matrix=matrix, ids=ids, active=active, valid=valid, observed=observed,
              groups=groups, labels=labels, prior=prior, confidence=confidence, depth=depth)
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


def cross2(a, b):
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def crosses_boundary(triangles, segments, cancel):
    """Reject Delaunay cells cut by a source boundary absent from the triangulation."""
    centers = triangles.mean(axis=1)
    radius = np.linalg.norm(triangles - centers[:, None], axis=2).max(axis=1)
    halves = np.linalg.norm(segments[:, 0] - segments[:, 1], axis=1) / 2
    tree = cKDTree(segments.mean(axis=1))
    crosses = np.zeros(len(triangles), bool)
    for start in range(0, len(triangles), 2048):
        check_cancel(cancel)
        end = start + 2048
        neighbors = tree.query_ball_point(centers[start:end], radius[start:end] + halves.max())
        rows = np.repeat(np.arange(start, min(end, len(triangles))), [len(ids) for ids in neighbors])
        if not len(rows):
            continue
        a, b = np.concatenate(neighbors).astype(np.intp), rows
        edge = segments[a]
        t = triangles[b]
        u = cross2(edge[:, 1, None] - edge[:, 0, None], t - edge[:, 0, None])
        v = np.roll(t, -1, axis=1) - t
        p = cross2(v, edge[:, 0, None] - t)
        q = cross2(v, edge[:, 1, None] - t)
        crosses[b[np.any((u * np.roll(u, -1, axis=1) < 0) & (p * q < 0), axis=1)]] = True
    return crosses


def covers_background(triangles, supported):
    """Check all raster sample centers in these local projected triangles."""
    floor = np.ceil(triangles.min(axis=1)).astype(int)
    # Every mixed triangle fits in a two-pixel box because both of its
    # cross-surface links are within one chart grid step in each axis.
    offsets = np.indices((3, 3)).reshape(2, -1).T
    xy = floor[:, None] + offsets
    delta = np.roll(triangles, -1, axis=1) - triangles
    side = cross2(delta[:, None], xy[:, :, None] - triangles[:, None])
    inside = (side > 0).all(axis=2) | (side < 0).all(axis=2)
    cols, rows = xy.transpose(2, 0, 1)
    valid = (cols >= 0) & (cols < len(supported)) & (rows >= 0) & (rows < len(supported))
    clipped = xy.clip(0, len(supported) - 1)
    evidence = supported[clipped[:, :, 1], clipped[:, :, 0]]
    return (inside & ~(valid & evidence)).any(axis=1)


def covers_chart(centers, chart, size):
    """Test the projected interior against the actual independent triangles."""
    # The independent triangulation uses three corners of a single chart
    # cell. Encode each present triangle by the corner it omits.
    ij = np.rint(chart).astype(np.intp)
    cells = ij.min(axis=1)
    missing = 6 - ((ij - cells[:, None]) @ np.array([1, 2])).sum(axis=1)
    occupied = np.zeros((size - 1, size - 1), np.uint8)
    np.bitwise_or.at(occupied, (cells[:, 1], cells[:, 0]), (1 << missing).astype(np.uint8))
    cell = np.floor(centers).astype(np.intp)
    x, y = (centers - cell).T
    options = ((x + y > 1).astype(np.uint8) | ((x < y).astype(np.uint8) << 1)
               | ((x > y).astype(np.uint8) << 2) | ((x + y < 1).astype(np.uint8) << 3))
    valid = ((cell >= 0) & (cell < size - 1)).all(axis=1)
    cell = cell[valid]
    overlap = np.zeros(len(centers), bool)
    overlap[valid] = (occupied[cell[:, 1], cell[:, 0]] & options[valid]) != 0
    return overlap


def stitch_boundaries(xy, native, patch, chart, supported, cancel):
    """Triangulate actual local boundary neighbors in the chart camera."""
    empty = np.empty((0, 3), np.intp)
    if not len(native) or not len(patch):
        return empty
    # Open arcs, touching loops, and unequal boundary sampling need no loop
    # pairing or shared traversal phase. The measured edges supply winding.
    ids = np.unique(np.concatenate((native, patch)))
    # Coincident projected vertices may belong to separate depth layers.
    # Their ordering alone cannot establish a correspondence.
    _, inverse, counts = np.unique(xy[ids], axis=0, return_inverse=True, return_counts=True)
    ids = ids[counts[inverse] == 1]
    if len(ids) < 3:
        return empty
    native_limit = int(patch.min())
    boundary = {(int(b), int(a)) for a, b in np.concatenate((native, patch))}
    check_cancel(cancel)
    try:
        cells = ids[Delaunay(xy[ids]).simplices]
    except QhullError:
        # A coincident or collinear projection cannot resolve a planar seam.
        return empty
    other = cells >= native_limit
    cells = cells[other.any(axis=1) & ~other.all(axis=1)]
    points = xy[cells]
    cross_links = (cells >= native_limit) != (np.roll(cells, -1, axis=1) >= native_limit)
    span = np.max(np.abs(points - np.roll(points, -1, axis=1)), axis=2)
    # Correspondence belongs to the same chart sampling neighborhood.
    # A chart cell is one pixel wide. Only floating point roundoff is added.
    local = np.all(~cross_links | (span <= 1 + np.spacing(float(len(supported)))), axis=1)
    cells, points = cells[local], points[local]
    # Keep only cells that use a genuine oriented edge of an existing
    # surface. Mixed cells have exactly one same-surface edge.
    oriented = []
    for face in cells:
        a, b, c = map(int, face)
        if (a, b) in boundary or (b, c) in boundary or (c, a) in boundary:
            oriented.append((a, b, c))
        elif (b, a) in boundary or (c, b) in boundary or (a, c) in boundary:
            oriented.append((a, c, b))
    if not oriented:
        return empty
    cells = np.asarray(oriented, dtype=np.intp)
    points = xy[cells]
    good = ~(covers_background(points, supported)
             | covers_chart(points.mean(axis=1), xy[chart], len(supported)))
    cells, points = cells[good], points[good]
    if not len(cells):
        return empty
    good = ~crosses_boundary(points, xy[np.concatenate((native, patch))], cancel)
    # Adjacent selected cells must oppose each other's directed edge.
    # Drop both sides of any incompatible connection, leaving it explicit.
    cells = cells[good]
    edges = np.stack((cells, np.roll(cells, -1, axis=1)), axis=-1).reshape(-1, 2)
    _, index, multiplicity = np.unique(edges, axis=0, return_inverse=True, return_counts=True)
    return cells[(multiplicity[index].reshape(-1, 3) == 1).all(axis=1)]


def replace_surface(vertices, faces, patch_vertices, patch_faces, selected, cancel,
                    *, camera_vertices, chart_vertices, supported):
    """Remove superseded faces and attach intact chart faces along local cut edges."""
    if not selected.any():
        return vertices, faces, np.full(len(faces), 0, np.uint8), 0
    removed = boundary_edges(faces[selected])
    retained = faces[~selected]
    native = boundary_edges(retained)
    # Only new cut edges are eligible, never pre-existing open native edges.
    cut = set(map(tuple, np.sort(removed, axis=1)))
    native = np.asarray([e for e in native if tuple(sorted(e)) in cut], dtype=np.int64).reshape(-1, 2)
    patch = patch_faces.astype(np.int64) + len(vertices)
    patch_boundary = boundary_edges(patch)
    points = np.concatenate((vertices, patch_vertices))
    size = len(supported)
    # The chart lives on integer raster samples before registration.
    xy = np.concatenate((project(camera_vertices, size), np.rint(project(chart_vertices, size))))
    seam = stitch_boundaries(xy, native, patch_boundary, patch, supported, cancel)
    combined = np.concatenate((retained, patch, seam))
    tags = np.repeat(np.arange(3, dtype=np.uint8), [len(retained), len(patch), len(seam)])
    return points, combined, tags, len(native) + len(patch_boundary) - len(seam)
