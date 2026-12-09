"""Clip the visible native sheet against the actual chart triangulation."""
from collections import Counter
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from .backend import check_cancel
from .highpoly_photo import project
from .postxp_fusion import observe, pixel_depth_range
from .postxp_replace import boundary_edges, cross2


# Roundoff for interpolation parameters, not a geometric matching radius.
ROUND = 64 * np.finfo(float).eps


class ChartDomain:
    def __init__(self, xy, faces, size):
        corners = np.rint(xy[faces]).astype(np.intp)
        cell = corners.min(axis=1)
        missing = 6 - ((corners - cell[:, None]) @ np.array([1, 2])).sum(axis=1)
        self.cells = np.zeros((size - 1, size - 1), np.uint8)
        np.bitwise_or.at(self.cells, (cell[:, 1], cell[:, 0]), (1 << missing).astype(np.uint8))

    def contains(self, points):
        cell = np.floor(points).astype(np.intp)
        x, y = (points - cell).T
        bits = ((x + y >= 1).astype(np.uint8) | ((x <= y).astype(np.uint8) << 1)
                | ((x >= y).astype(np.uint8) << 2) | ((x + y <= 1).astype(np.uint8) << 3))
        valid = ((cell >= 0) & (cell < len(self.cells))).all(axis=1)
        i, j = cell[valid].T
        result = np.zeros(len(points), bool)
        result[valid] = (self.cells[j, i] & bits[valid]) != 0
        return result


class Vertices:
    def __init__(self, xyz, xy):
        self.xyz = list(xyz)
        self.xy = list(xy)
        self.splits = {}
        self.locations = {}

    def add(self, xyz, xy):
        idx = len(self.xyz)
        self.xyz.append(xyz)
        self.xy.append(xy)
        return idx

    def along(self, a, b, t):
        if t <= ROUND:
            return a
        if t >= 1 - ROUND:
            return b
        if a > b:
            a, b, t = b, a, 1 - t
        edge = (a, b)
        points = self.splits.setdefault(edge, [])
        for previous, idx in points:
            if abs(previous - t) <= ROUND:
                return idx
        idx = self.add(self.xyz[a] + t * (self.xyz[b] - self.xyz[a]),
                       self.xy[a] + t * (self.xy[b] - self.xy[a]))
        points.append((t, idx))
        self.locations[idx] = edge, t
        return idx

    def face_points(self, face, polys):
        interior = []
        output = []
        xyz = np.asarray([self.xyz[i] for i in face])
        xy = np.asarray([self.xy[i] for i in face])
        for poly in polys:
            ring = []
            for weights in poly:
                ids = np.flatnonzero(weights > ROUND)
                if len(ids) == 1:
                    idx = int(face[ids[0]])
                elif len(ids) == 2:
                    a, b = ids
                    idx = self.along(int(face[a]), int(face[b]), weights[b])
                else:
                    idx = next((idx for old, idx in interior if np.max(np.abs(old - weights)) <= ROUND), None)
                    if idx is None:
                        idx = self.add(weights @ xyz, weights @ xy)
                        interior.append((weights, idx))
                if not ring or ring[-1] != idx:
                    ring.append(idx)
            if ring and ring[-1] == ring[0]:
                ring.pop()
            output.append(ring)
        return output

    def expand(self, poly, *, original=False):
        result = []
        for a, b in zip(poly, (*poly[1:], poly[0])):
            result.append(a)
            if original:
                # Clipping neighboring parents may have added vertices on
                # an original edge represented here by a smaller interval.
                e_a, t_a = self.locations.get(a, (None, None))
                e_b, t_b = self.locations.get(b, (None, None))
                edge = e_a or e_b
                if edge is not None and (e_a is None or e_a == edge) and (e_b is None or e_b == edge):
                    if (e_a is not None or a in edge) and (e_b is not None or b in edge):
                        u = t_a if e_a else float(a == edge[1])
                        v = t_b if e_b else float(b == edge[1])
                        result.extend(self.between(edge, u, v))
                        continue
            edge = (min(a, b), max(a, b))
            result.extend(self.between(edge, float(a > b), float(a < b)))
        return result

    def between(self, edge, a, b):
        low, high = sorted((a, b))
        return [i for t, i in sorted(self.splits.get(edge, ()), reverse=b < a)
                if low + ROUND < t < high - ROUND]


def triangles(poly, vertices):
    """Triangulate a convex clipped polygon, retaining collinear edge splits."""
    result = []
    poly = list(poly)
    if len(poly) < 3:
        return result
    coordinates = np.asarray([vertices.xyz[i] for i in poly])
    origin = coordinates[0]
    normals = np.cross(coordinates - origin, np.roll(coordinates, -1, axis=0) - origin)
    axis = int(np.argmax(np.abs(normals.sum(axis=0))))
    plane = np.delete(coordinates - origin, axis, axis=1)
    scale = np.max(np.abs(plane))
    epsilon = ROUND * scale * scale
    orientation = np.sign(cross2(plane, np.roll(plane, -1, axis=0)).sum())
    if not orientation:
        return result
    remaining = list(range(len(poly)))
    while len(remaining) > 3:
        path = plane[remaining]
        area = orientation * cross2(path, np.roll(path, -1, axis=0)).sum()
        corners = orientation * cross2(path - np.roll(path, 1, axis=0),
                                       np.roll(path, -1, axis=0) - path)
        usable = np.flatnonzero((corners > epsilon) & (area - corners > epsilon))
        if not len(usable):
            break
        j = int(usable[0])
        idx = [remaining[j - 1], remaining[j], remaining[(j + 1) % len(remaining)]]
        result.append(tuple(poly[i] for i in idx))
        remaining.pop(j)
    if len(remaining) == 3:
        result.append(tuple(poly[i] for i in remaining))
    return result


def segment_hits(tri, segment, eps):
    """Intersect the finite chart boundary segment with the native triangle."""
    a, b = segment
    border = np.roll(tri, -1, axis=0) - tri
    sign = np.sign(cross2(tri[1] - tri[0], tri[2] - tri[0]))
    da = sign * cross2(border, a - tri)
    db = sign * cross2(border, b - tri)
    lower, upper = 0., 1.
    for u, v in zip(da, db):
        if u < -eps and v < -eps:
            return False
        if u < -eps:
            lower = max(lower, u / (u - v))
        elif v < -eps:
            upper = min(upper, u / (u - v))
    return lower <= upper


def partition(xy, segments, eps):
    """Split in face barycentric coordinates so every new position lies on its parent."""
    parts = [np.eye(3)]
    for seg in segments:
        if not segment_hits(xy, seg, eps):
            continue
        distances = cross2(seg[1] - seg[0], xy - seg[0])
        divided = []
        for poly in parts:
            d = poly @ distances
            if not ((d < -eps).any() and (d > eps).any()):
                divided.append(poly)
                continue
            left, right = [], []
            for i, a in enumerate(poly):
                j = (i + 1) % len(poly)
                u, v = d[i], d[j]
                if u >= -eps:
                    left.append(a)
                if u <= eps:
                    right.append(a)
                if (u < -eps and v > eps) or (u > eps and v < -eps):
                    at = a + (poly[j] - a) * (u / (u - v))
                    left.append(at)
                    right.append(at)
            divided.extend((np.array(left), np.array(right)))
        parts = divided
    return parts


def edge_rows(faces, splits, point_count):
    """Select faces potentially incident to an edge that gained a vertex."""
    if not splits:
        return np.empty(0, np.intp)
    touched = np.zeros(point_count, bool)
    touched[np.array(list(splits)).ravel()] = True
    return np.flatnonzero(touched[faces].sum(axis=1) >= 2)


def split_triangle(face, vertices):
    """Subdivide the parent along its edges without changing its surface."""
    parts = [tuple(face)]
    for a, b in zip(face, (*face[1:], face[0])):
        edge = tuple(sorted((a, b)))
        for point in vertices.between(edge, float(a > b), float(a < b)):
            for j, part in enumerate(parts):
                if a in part and b in part:
                    k = part.index(a)
                    opposite = part[k - 1]
                    parts[j] = (a, point, opposite)
                    parts.append((point, b, opposite))
                    break
            a = point
    return parts


def subdivide(faces, vertices, parents, cancel):
    affected = edge_rows(faces, vertices.splits, len(vertices.xyz))
    changed = np.zeros(len(faces), bool)
    extra, origin = [], []
    for n, index in enumerate(affected):
        if n % 2048 == 0:
            check_cancel(cancel)
        ring = list(map(int, faces[index]))
        fragment = split_triangle(ring, vertices)
        if len(fragment) > 1:
            changed[index] = True
            extra.extend(fragment)
            origin.extend([parents[index]] * len(fragment))
    return (np.concatenate((faces[~changed], np.asarray(extra, dtype=np.intp).reshape(-1, 3))),
            np.concatenate((parents[~changed], np.asarray(origin, dtype=np.intp))),
            np.repeat([False, True], [np.count_nonzero(~changed), len(extra)]))


def cut_faces(vertices, faces, camera, front, behind, eligible, domain, segments, cancel):
    xy = np.asarray(vertices.xy)[:len(camera)]
    tree = cKDTree(segments.mean(axis=1))
    half = np.linalg.norm(segments[:, 0] - segments[:, 1], axis=1).max() / 2
    variance = pixel_depth_range(front)
    eps = ROUND * len(front)
    removed = np.zeros(len(faces), bool)
    mixed = {}
    for start in range(0, len(faces), 65536):
        check_cancel(cancel)
        ids = start + np.flatnonzero(eligible[start:start + 65536])
        block = faces[ids]
        _, _, visible, _ = observe(camera[block], front, behind, variance)
        ids, block = ids[visible], block[visible]
        samples = xy[block]
        centers = samples.mean(axis=1)
        inside = domain.contains(centers)
        area = np.abs(cross2(samples[:, 1] - samples[:, 0], samples[:, 2] - samples[:, 0]))
        removed[ids] = inside & (area > eps)
        radius = np.linalg.norm(samples - centers[:, None], axis=2).max(axis=1)
        near = tree.query_ball_point(centers, radius + half + eps, return_length=True) > 0
        rows = np.flatnonzero(near)
        neighbors = tree.query_ball_point(centers[rows], radius[rows] + half + eps)
        for offset, (row, group) in enumerate(zip(rows, neighbors)):
            if offset % 2048 == 0:
                check_cancel(cancel)
            tri = samples[row]
            if area[row] <= eps:
                continue
            parts = partition(tri, segments[group], eps)
            if len(parts) == 1:
                continue
            cut = domain.contains(np.array([part.mean(axis=0) @ tri for part in parts]))
            index = ids[row]
            removed[index] = cut.all()
            if cut.any() and not cut.all():
                mixed[index] = (vertices.face_points(block[row], parts), cut)
    return removed, mixed


def native_fragments(vertices, faces, removed, mixed, cancel):
    edited = np.zeros(len(faces), bool)
    edited[list(mixed)] = True
    # Propagate each split original edge to both incident faces, including
    # faces whose own projection is outside the chart or on a deeper sheet.
    for n, index in enumerate(edge_rows(faces, vertices.splits, len(vertices.xyz))):
        if n % 2048 == 0:
            check_cancel(cancel)
        if index not in mixed:
            ring = list(map(int, faces[index]))
            if len(vertices.expand(ring, original=True)) > 3:
                mixed[index] = ([ring], [removed[index]])
    kept_parts, cut_parts, owners = [], [], []
    changed = np.zeros(len(faces), bool)
    for n, (index, (rings, selected)) in enumerate(mixed.items()):
        if n % 2048 == 0:
            check_cancel(cancel)
        changed[index] = True
        for ring, cut in zip(rings, selected):
            if len(ring) < 3:
                continue
            parts = triangles(vertices.expand(ring, original=True), vertices)
            if cut:
                cut_parts.extend(parts)
            else:
                kept_parts.extend(parts)
                owners.extend([index] * len(parts))
    keep = ~changed & ~removed
    retained = np.concatenate((faces[keep], np.asarray(kept_parts, dtype=np.intp).reshape(-1, 3)))
    discarded = np.concatenate((faces[removed & ~changed], np.asarray(cut_parts, dtype=np.intp).reshape(-1, 3)))
    owners = np.concatenate((np.flatnonzero(keep), np.asarray(owners, dtype=np.intp)))
    return retained, discarded, owners, edited, changed


def native_cut(retained, discarded):
    inside = {tuple(sorted(edge)) for edge in boundary_edges(discarded)}
    return np.asarray([e for e in boundary_edges(retained) if tuple(sorted(e)) in inside], dtype=np.intp).reshape(-1, 2)


def seam_intervals(native, chart, vertices, size, cancel):
    """Pair only coincident intervals on the very chart edge that cut the shell."""
    xy = np.asarray(vertices.xy)
    chart_xy = xy[chart]
    if not len(native) or not len(chart):
        return {}
    cc = chart_xy.mean(axis=1)
    tree = cKDTree(cc)
    eps = ROUND * size
    half = np.linalg.norm(chart_xy[:, 0] - chart_xy[:, 1], axis=1).max() / 2
    endpoints = xy[native]
    span = endpoints[:, 1] - endpoints[:, 0]
    near = tree.query_ball_point(endpoints.mean(axis=1), np.linalg.norm(span, axis=1) / 2 + half + eps)
    by_chart = {}
    for n, group in enumerate(near):
        if n % 2048 == 0:
            check_cancel(cancel)
        for j in group:
            start, end = chart_xy[j]
            direction = end - start
            if span[n] @ direction >= 0:
                continue
            if np.max(np.abs(cross2(direction, endpoints[n] - start))) > eps:
                continue
            uv = (endpoints[n] - start) @ direction / (direction @ direction)
            low, high = max(0., uv[1]), min(1., uv[0])
            if high - low > eps:
                by_chart.setdefault(j, []).append((low, high, n, uv))
    return by_chart


def attach(native, chart, vertices, size, cancel):
    intervals = seam_intervals(native, chart, vertices, size, cancel)
    ribbons = []
    contacts = {}
    eps = ROUND * size
    for j, entries in intervals.items():
        check_cancel(cancel)
        a, b = map(int, chart[j])
        knots = [0.]
        for value in sorted([1., *(x for low, high, _, _ in entries for x in (low, high))]):
            if value - knots[-1] > eps:
                knots.append(value)
        for low, high in zip(knots, knots[1:]):
            middle = (low + high) / 2
            matches = [(n, uv) for left, right, n, uv in entries if left < middle < right]
            if len(matches) != 1:
                continue
            n, (u, v) = matches[0]
            c, d = map(int, native[n])
            low_pair = (vertices.along(a, b, low), vertices.along(c, d, (low - u) / (v - u)))
            high_pair = (vertices.along(a, b, high), vertices.along(c, d, (high - u) / (v - u)))
            first = vertices.xyz[low_pair[0]] - vertices.xyz[low_pair[1]]
            last = vertices.xyz[high_pair[0]] - vertices.xyz[high_pair[1]]
            axis = int(np.argmax(np.abs(first) + np.abs(last)))
            pairs = [low_pair]
            if first[axis] * last[axis] < 0:
                # The two depth segments cross. Split at contact instead
                # of creating a ruled quad that folds back over itself.
                t = low + (high - low) * first[axis] / (first[axis] - last[axis])
                pairs.append((vertices.along(a, b, t), vertices.along(c, d, (t - u) / (v - u))))
            pairs.append(high_pair)
            for x, y in pairs:
                if np.max(np.abs(vertices.xyz[x] - vertices.xyz[y])) <= eps:
                    contacts.setdefault(x, set()).add(y)
            ribbons.extend(zip(pairs, pairs[1:]))

    weld = {x: next(iter(ids)) for x, ids in contacts.items() if len(ids) == 1}
    ambiguous = contacts.keys() - weld.keys()
    # At a touching chart corner, multiple arcs can otherwise share the
    # same depth connector. A connector can have one face on each side.
    starts = Counter(low for low, _ in ribbons if weld.get(low[0]) != low[1])
    ends = Counter(high for _, high in ribbons if weld.get(high[0]) != high[1])
    branched = {pair for counts in (starts, ends) for pair, count in counts.items() if count > 1}
    result = []
    used_native = set()
    used_chart = set()
    for low_pair, high_pair in ribbons:
        cl, nl = low_pair
        ch, nh = high_pair
        if cl in ambiguous or ch in ambiguous or low_pair in branched or high_pair in branched:
            continue
        low, high = weld.get(cl, cl), weld.get(ch, ch)
        for face in ((high, low, nl), (high, nl, nh)):
            if len(set(face)) == 3:
                result.append(face)
        used_native.add(tuple(sorted((nl, nh))))
        used_chart.add(tuple(sorted((cl, ch))))
    return np.asarray(result, dtype=np.intp).reshape(-1, 3), weld, used_native, used_chart


@dataclass
class Replacement:
    vertices: np.ndarray
    faces: np.ndarray
    owners: np.ndarray
    clipped: np.ndarray
    affected: np.ndarray
    removed: np.ndarray
    chart_faces: int
    transitions: int
    unmatched: int


def clip_and_replace(points, faces, camera, patch, chart_camera, chart_faces, eligible, front, behind, cancel,
                     *, artifact=None):
    size = len(front)
    native_xy = project(camera, size)
    chart_xy = np.rint(project(chart_camera, size))
    domain = ChartDomain(chart_xy, chart_faces, size)
    chart_edges = boundary_edges(chart_faces)
    vertices = Vertices(np.concatenate((points, patch)), np.concatenate((native_xy, chart_xy)))
    removed, mixed = cut_faces(vertices, faces, camera, front, behind, eligible, domain, chart_xy[chart_edges], cancel)
    retained, discarded, owners, edited, changed = native_fragments(vertices, faces, removed, mixed, cancel)
    if artifact is not None:
        xyz = np.asarray(vertices.xyz)
        artifact("Retained native geometry", xyz, retained)
        artifact("Removed native geometry", xyz, discarded)
        artifact("Clipped native fragments", xyz, retained[changed[owners]])
        del xyz
    if not len(discarded):
        return None
    cut = native_cut(retained, discarded)
    added = chart_faces + len(points)
    chart_boundary = chart_edges + len(points)
    # New seam subdivisions operate on the already clipped boundary edges.
    vertices.splits.clear()
    seam, weld, native_used, chart_used = attach(cut, chart_boundary, vertices, size, cancel)
    if artifact is not None:
        artifact("Transition and stitching geometry", np.asarray(vertices.xyz), seam)
    kept, ancestry, seam_split = subdivide(retained, vertices, np.arange(len(retained)), cancel)
    inserted, _, _ = subdivide(added, vertices, np.arange(len(added)), cancel)
    clipped = changed[owners[ancestry]] | seam_split
    # An authored mesh may have a coincident boundary. Only its genuinely
    # uncovered edge segments count as unresolved.
    def missing(edges, used):
        total = 0
        for edge in edges:
            a, b = map(int, edge)
            walk = [a, *vertices.between(tuple(sorted((a, b))), float(a > b), float(a < b)), b]
            total += sum(tuple(sorted((a, b))) not in used for a, b in zip(walk, walk[1:]))
        return total
    unmatched = missing(cut, native_used) + missing(chart_boundary, chart_used)
    if weld:
        remap = np.arange(len(vertices.xyz))
        for a, b in weld.items():
            remap[a] = b
        inserted = remap[inserted]
    if artifact is not None:
        xyz = np.asarray(vertices.xyz)
        artifact("Stitched photographic surface", xyz, inserted)
        artifact("Clipped and seam-subdivided native fragments", xyz, kept[clipped])
        del xyz
    return Replacement(np.asarray(vertices.xyz), np.concatenate((kept, inserted, seam)),
                       owners[ancestry], clipped, removed | edited, removed, len(inserted), len(seam), unmatched)
