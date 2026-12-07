"""Section-driven lofts on XP, with conforming native patches at branch junctions."""
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from .surface_correspondence import TriangleSurface


def _edges(face):
    return zip(face, (*face[1:], face[0]))


def _split(points, faces, distances, level):
    """Clip both sides, sharing every cut vertex across its incident faces."""
    intersections = {}

    def intersection(a, b):
        key = (min(a, b), max(a, b))
        if key not in intersections:
            fraction = (level - distances[a]) / (distances[b] - distances[a])
            intersections[key] = len(points)
            points.append(points[a] + fraction * (points[b] - points[a]))
        return intersections[key]

    below, above = [], []
    for face in faces:
        signs = [distances[index] < level for index in face]
        if all(signs):
            below.append(face)
        elif not any(signs):
            above.append(face)
        else:
            halves = ([], [])
            for (a, b), left, right in zip(_edges(face), signs, (*signs[1:], signs[0])):
                halves[int(not left)].append(a)
                if left != right:
                    cut = intersection(a, b)
                    halves[0].append(cut)
                    halves[1].append(cut)
            below.append(tuple(halves[0]))
            above.append(tuple(halves[1]))
    return below, above, set(intersections.values())


def _patches(faces):
    neighbors = defaultdict(list)
    for i, face in enumerate(faces):
        for a, b in _edges(face):
            neighbors[min(a, b), max(a, b)].append(i)
    links = [[] for _ in faces]
    for group in neighbors.values():
        for i in group[1:]:
            links[group[0]].append(i)
            links[i].append(group[0])
    visited = set()
    for i in range(len(faces)):
        if i in visited:
            continue
        queue = [i]
        visited.add(i)
        for j in queue:
            for k in links[j]:
                if k not in visited:
                    queue.append(k)
                    visited.add(k)
        yield [faces[j] for j in queue]


def _patch_boundaries(faces):
    uses = defaultdict(list)
    for face in faces:
        for a, b in _edges(face):
            uses[min(a, b), max(a, b)].append((a, b))
    boundary = [entries[0] for entries in uses.values() if len(entries) == 1]
    if any(len(entries) > 2 for entries in uses.values()):
        return [], None
    vertices = {index for edge in uses for index in edge}
    return _cycles(boundary), len(vertices) - len(uses) + len(faces)


def _cycles(boundary):
    outgoing = dict(boundary)
    if len(outgoing) != len(boundary) or set(outgoing) != set(outgoing.values()):
        return []
    loops = []
    while outgoing:
        start = next(iter(outgoing))
        ring = [start]
        current = outgoing.pop(start)
        while current != start:
            ring.append(current)
            current = outgoing.pop(current)
        if len(ring) >= 3:
            loops.append(tuple(ring))
    return loops


def _distinct_level(level, distances):
    # Avoid a plane through an existing vertex to keep intersection ownership unique.
    while np.any(distances == level):
        level = np.nextafter(level, np.inf)
    return level


@dataclass
class Section:
    region: str
    points: np.ndarray


def _bone_sections(vertices, faces, joints, checkpoint):
    if not joints:
        return []
    sections = []
    for name in joints:
        if name == "root":
            continue
        checkpoint()
        start, end = joints[name]
        direction = end - start
        if not np.any(direction):
            continue
        axis = direction / np.linalg.norm(direction)
        distances = vertices @ axis
        at = distances[faces]
        level = _distinct_level(((start + end) / 2) @ axis, distances)
        crossing = faces[(at.min(axis=1) < level) & (at.max(axis=1) > level)]
        points = list(vertices)
        below, _, lower = _split(points, crossing.tolist(), distances, level)
        rings = _cycles([(a, b) for face in below for a, b in _edges(face) if a in lower and b in lower])
        # An oblique section may cut several body parts. Select the local
        # component closest to this bone's own midpoint.
        if rings:
            mid = (start + end) / 2
            ring = min(rings, key=lambda ids: np.linalg.norm(np.asarray([points[i] for i in ids]).mean(0) - mid))
            sections.append(Section(name, np.asarray([points[i] for i in ring])))
    return sections


def extract_sections(vertices, faces, joints, checkpoint, *, slices=36):
    """Extract native XP contour loops and classify the intervening surface patches."""
    axis = np.array([0., 1., 0.])
    if joints:
        torso = joints["spine01"][1] - joints["spine05"][0]
        if np.any(torso):
            axis = torso / np.linalg.norm(torso)
    values = vertices @ axis
    levels = list(np.linspace(values.min(), values.max(), slices + 2)[1:-1])
    if joints:
        # Keep distinct torso/neck/cranial and pelvic cross sections even
        # when these fall between the regular sampling stations.
        for name in ("spine05", "spine04", "spine03", "spine02", "spine01", "neck02", "head"):
            for endpoint in joints[name]:
                level = float(endpoint @ axis)
                if values.min() < level < values.max():
                    levels.append(level)
    spacing = (values.max() - values.min()) / (slices + 1)
    selected = []
    for level in sorted(levels):
        if not selected or level - selected[-1] > spacing / 4:
            selected.append(level)
    points = list(vertices)
    remaining = list(map(tuple, faces.tolist()))
    previous = set()
    patches, sections = [], []
    for level in (*selected, np.inf):
        checkpoint()
        if np.isfinite(level):
            distances = np.asarray(points) @ axis
            below, remaining, cuts = _split(points, remaining, distances, _distinct_level(level, distances))
        else:
            below, cuts = remaining, set()
        for patch in _patches(below):
            loops, euler = _patch_boundaries(patch)
            if cuts:
                sections.extend(Section("body sweep", np.asarray([points[i] for i in loop]))
                                for loop in loops if set(loop) <= cuts)
            lower = [loop for loop in loops if set(loop) <= previous]
            upper = [loop for loop in loops if set(loop) <= cuts]
            annulus = euler == 0 and len(loops) == 2 and len(lower) == len(upper) == 1
            patches.append((patch, (lower[0], upper[0]) if annulus else None))
        previous = cuts
    sections.extend(_bone_sections(vertices, faces, joints, checkpoint))
    return points, patches, sections


def _resample(points, ring, count):
    contour = np.asarray([points[i] for i in (*ring, ring[0])])
    arc = np.r_[0., np.linalg.norm(np.diff(contour, axis=0), axis=1).cumsum()]
    at = np.linspace(0, arc[-1], count, endpoint=False)
    return np.column_stack([np.interp(at, arc, column) for column in contour.T])


def _bridge(first, second):
    """Connect ordered loops with quads and close resolution differences with triangles."""
    i = j = 0
    while i < len(first) or j < len(second):
        a, b = first[i % len(first)], second[j % len(second)]
        next_a, next_b = (i + 1) * len(second), (j + 1) * len(first)
        if next_a == next_b:
            i += 1
            j += 1
            yield a, first[i % len(first)], second[j % len(second)], b
        elif next_a < next_b:
            i += 1
            yield a, first[i % len(first)], b
        else:
            j += 1
            yield a, second[j % len(second)], b


def _junction_polygons(points, patch):
    """Pair compatible neighboring triangles inside the native branching patch."""
    faces = [face for face in patch if len(face) == 4]
    triangles = [(face[0], face[i], face[i + 1])
                 for face in patch if len(face) != 4 for i in range(1, len(face) - 1)]
    shared = {}
    candidates = []
    for i, face in enumerate(triangles):
        for a, b in _edges(face):
            previous = shared.get((b, a))
            if previous is None:
                shared[a, b] = i
                continue
            c = next(k for k in triangles[previous] if k not in (a, b))
            d = next(k for k in face if k not in (a, b))
            if c != d:
                candidates.append((i, previous, (a, c, b, d)))
    if candidates:
        corners = np.asarray([[points[k] for k in quad] for _, _, quad in candidates])
        edges = np.roll(corners, -1, axis=1) - corners
        normals = np.cross(edges, np.roll(edges, -1, axis=1))
        direction = normals.sum(axis=1)
        convex = np.all(np.einsum("ijk,ik->ij", normals, direction) > 0, axis=1)
        lengths = np.linalg.norm(normals, axis=2)
        normalized = normals / np.maximum(lengths[..., None], np.finfo(float).tiny)
        agreement = np.einsum("ij,ij->i", normalized[:, 0], normalized[:, 2])
        regularity = lengths.min(axis=1) / np.maximum(lengths.max(axis=1), np.finfo(float).tiny)
        consumed = set()
        for index in np.argsort(-(agreement + regularity), kind="stable"):
            i, j, quad = candidates[index]
            if convex[index] and i not in consumed and j not in consumed:
                faces.append(quad)
                consumed.update((i, j))
        faces.extend(face for i, face in enumerate(triangles) if i not in consumed)
    else:
        faces.extend(triangles)
    return faces


def build_lofts(points, patches, checkpoint, *, ring_vertices=24):
    """Replace annular patches by measured lofts; preserve XP branching connectivity."""
    points = points.copy()
    rings = defaultdict(list)
    for _, pair in patches:
        if pair:
            for ring in pair:
                rings[frozenset(ring)].append(ring)
    sampled = {}
    for key, loops in rings.items():
        if len(loops) != 2 or len(key) <= ring_vertices:
            continue
        original = loops[0]
        coordinates = _resample(points, original, ring_vertices)
        sampled[key] = original, tuple(range(len(points), len(points) + len(coordinates)))
        points.extend(coordinates)

    def use(ring):
        value = sampled.get(frozenset(ring))
        if not value:
            return ring
        original, indices = value
        pivot = ring.index(original[0])
        direction = 1 if ring[(pivot + 1) % len(ring)] == original[1] else -1
        return indices if direction == 1 else (indices[0], *indices[:0:-1])

    faces = []
    lofts = 0
    for patch, pair in patches:
        checkpoint()
        if not pair:
            faces.extend(_junction_polygons(points, patch))
            continue
        first, second = use(pair[0]), use(tuple(reversed(pair[1])))
        a, b = np.asarray([points[i] for i in first]), np.asarray([points[i] for i in second])
        if len(first) == len(second):
            shift = min(range(len(b)), key=lambda i: np.sum((a - a.mean(0) - np.roll(b - b.mean(0), -i, axis=0)) ** 2))
        else:
            shift = np.argmin(np.linalg.norm((b - b.mean(0)) - (a[0] - a.mean(0)), axis=1))
        second = second[shift:] + second[:shift]
        if len(first) == len(second):
            # Refine the interior of a loft only against its own XP patch.
            # The two seam loops stay fixed and cannot crack during projection.
            triangles = [(face[0], face[i], face[i + 1]) for face in patch for i in range(1, len(face) - 1)]
            patch_ids, remapped = np.unique(triangles, return_inverse=True)
            surface = TriangleSurface(np.asarray([points[i] for i in patch_ids]), remapped.reshape(-1, 3))
            mid, _, _, _ = surface.closest((a + np.roll(b, -shift, axis=0)) / 2)
            center = tuple(range(len(points), len(points) + len(mid)))
            points.extend(mid)
            faces.extend(_bridge(first, center))
            faces.extend(_bridge(center, second))
        else:
            faces.extend(_bridge(first, second))
        lofts += 1
    # The preview uses a repeated final corner for a triangle. Export strips it.
    padded = [(*face, face[-1]) if len(face) == 3 else face for face in faces]
    used, remapped = np.unique(padded, return_inverse=True)
    return np.asarray([points[i] for i in used]), remapped.reshape(-1, 4), lofts, sum(1 for _ in _patches(faces))


def section_preview(sections):
    points, lines = [], []
    for section in sections:
        ring = list(range(len(points), len(points) + len(section.points)))
        points.extend(section.points)
        lines.extend(_edges(ring))
    return np.asarray(points), np.asarray(lines, dtype=int)
