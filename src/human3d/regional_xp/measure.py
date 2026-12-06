"""Landmark-driven source regions and actual triangle-plane measurements."""
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Region:
    name: str
    start: np.ndarray
    stop: np.ndarray
    quadrant: tuple[int, int] = (0, 0)
    torso: bool = False

    def frame(self):
        longitudinal = self.stop - self.start
        length = np.linalg.norm(longitudinal)
        if length < 1e-8:
            raise ValueError(f"{self.name}: coincident landmarks")
        longitudinal /= length
        depth = np.array([0., 0., 1.])
        depth -= depth.dot(longitudinal) * longitudinal
        if np.linalg.norm(depth) < 1e-6:
            raise ValueError(f"{self.name}: ambiguous longitudinal/depth frame")
        depth /= np.linalg.norm(depth)
        transverse = np.cross(longitudinal, depth)
        if transverse[0] < 0:
            transverse *= -1
        return np.stack((transverse, longitudinal, depth)), length


def anatomical_regions(p):
    pelvis = (p["hip.L"] + p["hip.R"]) / 2
    neck = p["neck"]
    a = neck - pelvis
    sections = {
        "pelvis": (-.15, .16), "waist": (.22, .47), "abdomen": (.08, .45),
        "rib_cage": (.42, .70), "chest": (.59, .87), "upper_torso": (.72, .98),
    }
    regions = [Region(name, pelvis + l*a, pelvis + h*a, torso=True) for name, (l, h) in sections.items()]
    regions.extend((Region("head", p["head_base"], p["head_top"]),
                    Region("neck", neck, p["head_base"])))
    for side, sign in (("L", 1), ("R", -1)):
        def pt(name):
            return p[f"{name}.{side}"]

        segments = {
            "shoulder": (neck, pt("shoulder")*.72 + pt("elbow")*.28),
            "upper_arm": (pt("shoulder"), pt("elbow")), "forearm": (pt("elbow"), pt("wrist")),
            "hand": (pt("wrist"), pt("hand")), "thigh": (pt("hip"), pt("knee")),
            "calf": (pt("knee"), pt("ankle")), "foot": (pt("ankle"), pt("toe")),
            "elbow": (.82*pt("elbow")+.18*pt("shoulder"), .84*pt("elbow")+.16*pt("wrist")),
            "wrist": (.80*pt("wrist")+.20*pt("elbow"), .79*pt("wrist")+.21*pt("hand")),
            "knee": (.82*pt("knee")+.18*pt("hip"), .83*pt("knee")+.17*pt("ankle")),
            "ankle": (.84*pt("ankle")+.16*pt("knee"), .8*pt("ankle")+.2*pt("toe")),
        }
        regions.extend(Region(f"{name}.{side}", u, v) for name, (u, v) in segments.items())
        regions.extend((Region(f"breast.{side}", pelvis+.54*a, pelvis+.86*a, (sign, 1), True),
                        Region(f"gluteal.{side}", pelvis-.18*a, pelvis+.16*a, (sign, -1), True),
                        Region(f"hip.{side}", pelvis-.12*a, pelvis+.19*a, (sign, 0), True)))
    return {region.name: region for region in regions}


def section_loops(points, faces, level, tolerance):
    """Intersect triangles with a plane. Only closed, nonbranching loops survive."""
    planes = points[:, 1] - level
    # Stable one-sided convention when a vertex is exactly coplanar.
    planes = np.where(np.abs(planes) < tolerance * .003, tolerance * .003, planes)
    crossing = planes[faces]
    active = (crossing.min(axis=1) < 0) & (crossing.max(axis=1) > 0)
    if not active.any():
        return []
    triangles = faces[active]
    pair = triangles[:, [[0, 1], [1, 2], [2, 0]]]
    cuts = pair[(planes[pair[:, :, 0]] < 0) != (planes[pair[:, :, 1]] < 0)]
    a, b = cuts.T
    fraction = planes[a] / (planes[a] - planes[b])
    xy = points[a][:, (0, 2)] + fraction[:, None] * (points[b] - points[a])[:, (0, 2)]
    keys = np.round(xy / tolerance).astype(np.int64)
    _, index, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    coordinates = xy[index]
    graph = {}
    for u, v in inverse.reshape(-1, 2):
        if u != v:
            graph.setdefault(int(u), set()).add(int(v))
            graph.setdefault(int(v), set()).add(int(u))
    loops = []
    remaining = set(graph)
    while remaining:
        seed = min(remaining)
        order, queue, group = [seed], [seed], {seed}
        while queue:
            for node in graph[queue.pop()] - group:
                group.add(node)
                queue.append(node)
        remaining.difference_update(group)
        if len(group) < 3 or any(len(graph[node]) != 2 for node in group):
            continue
        previous, current = seed, min(graph[seed])
        while current != seed and len(order) < len(group):
            order.append(current)
            previous, current = current, next(iter(graph[current] - {previous}))
        if current == seed:
            loops.append(coordinates[order])
    return loops


def area(polygon):
    if len(polygon) < 3:
        return 0.
    nxt = np.roll(polygon, -1, axis=0)
    return abs(float(np.sum(polygon[:, 0]*nxt[:, 1]-polygon[:, 1]*nxt[:, 0]))) / 2


def contains(polygon, point):
    a, b = polygon, np.roll(polygon, -1, axis=0)
    sides = (a[:, 1] > point[1]) != (b[:, 1] > point[1])
    a, b = a[sides], b[sides]
    x = a[:, 0] + (point[1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
    return bool(np.count_nonzero(x > point[0]) % 2)


def clip(polygon, axis, sign):
    if not sign or not len(polygon):
        return polygon
    clipped = []
    a = polygon[-1]
    for b in polygon:
        inside_a, inside_b = sign*a[axis] >= 0, sign*b[axis] >= 0
        if inside_a != inside_b:
            clipped.append(a - a[axis] / (b[axis] - a[axis]) * (b-a))
        if inside_b:
            clipped.append(b)
        a = b
    return np.asarray(clipped)


def measure(vertices, faces, region, *, intervals=8, details=False):
    axis, length = region.frame()
    points = (vertices - region.start) @ axis.T
    rows = []
    tolerance = max(float(np.ptp(vertices, axis=0).max())*2e-6, 1e-9)
    for fraction in np.linspace(0., 1., intervals+1):
        loops = section_loops(points, faces, fraction*length, tolerance)
        if not loops:
            rows.append(None)
            continue
        enclosing = [p for p in loops if contains(p, (0., 0.))]
        if not enclosing:
            rows.append(None)
            continue
        # The landmark centerline must enter the component. Never switch to a
        # nearby limb when a torso or limb section is absent.
        polygon = max(enclosing, key=area)
        for i, sign in enumerate(region.quadrant):
            polygon = clip(polygon, i, sign)
        if area(polygon) <= tolerance**2:
            rows.append(None)
            continue
        lower, upper = polygon.min(axis=0), polygon.max(axis=0)
        row = {"fraction": float(fraction), "area": area(polygon),
               "circumference": float(np.linalg.norm(polygon-np.roll(polygon, 1, axis=0),axis=1).sum()),
               "width_depth": (upper-lower).tolist(), "center": ((lower+upper)/2).tolist()}
        if details:
            row["contour"] = polygon.tolist()
        rows.append(row)
    volume = uncertainty = None
    if all(row is not None for row in rows):
        areas = [row["area"] for row in rows]
        volume = float(np.trapz(areas, dx=length/intervals))
        if intervals % 2 == 0:
            uncertainty = abs(volume-float(np.trapz(areas[::2], dx=length*2/intervals)))
    return {"length": float(length), "sections": rows, "volume": volume,
            "sampling_delta": uncertainty, "volume_status": "capped section integral" if volume is not None else "unavailable"}
