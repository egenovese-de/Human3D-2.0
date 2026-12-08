"""Articulated MakeHuman substrate and dense photographic surface correspondence."""
import numpy as np
from scipy import sparse
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import cg
from scipy.spatial import cKDTree

from ..alignment import LIMBS, TORSO
from ..native_rig import _swing, skin_vertices
from ..hybrid.geometry import regions_for
from ..regional_xp.surface_correspondence import vertex_observation_weights
from .backend import check_cancel
from .highpoly_photo import project, rasterize
from .postxp_fusion import pixel_depth_range
from .postxp_trim import cross2
from .postxp_views import REGIONS, UNASSIGNED, label_points


def unit(vector):
    return vector / max(np.linalg.norm(vector), np.finfo(float).tiny)


def torso_frame(markers):
    left, right, hip_l, hip_r = markers
    across = unit((left - right) + (hip_l - hip_r))
    up = unit(left + right - hip_l - hip_r)
    front = unit(np.cross(across, up))
    return np.column_stack((across, np.cross(front, across), front))


def initialize(body, raw, joints, cancel):
    """Fit one target torso frame and articulate individual observed chains."""
    mesh, rig = body["mesh"], body["rig"]
    points = np.asarray(mesh["vertices"], float)
    quads = np.asarray([[i for i, _ in face["corners"]] for face in mesh["faces"] if face["group"] == "body"])
    faces = np.vstack((quads[:, [0, 1, 2]], quads[:, [0, 2, 3]]))
    used, reindex = np.unique(faces, return_inverse=True)
    faces = reindex.reshape(faces.shape)
    low, high = raw.min(0), raw.max(0)
    rest = np.asarray([rig["joints"][rig["bones"][bone]["head"]] for bone in TORSO.values()])
    target = joints[list(TORSO)]
    scale = np.ptp(raw[:, 1]) / np.ptp(points[used, 1])
    framed = np.isfinite(target).all() and np.linalg.matrix_rank(target - target.mean(0)) >= 2
    if framed:
        rotation = torso_frame(target) @ torso_frame(rest).T
        offset = target.mean(0) - scale * (rest.mean(0) @ rotation.T)
    else:
        rotation = np.eye(3)
        offset = (high + low) / 2 - scale * (points[used].max(0) + points[used].min(0)) / 2
    seed = points @ rotation.T * scale + offset
    joint_points = {name: np.asarray(value) @ rotation.T * scale + offset
                    for name, value in rig["joints"].items()}
    bones = rig["bones"]
    transforms = {}
    orientations = {}
    observed = []
    end_bones = {
        "upperarm01": "lowerarm01", "lowerarm01": "wrist", "upperleg01": "lowerleg01",
        "lowerleg01": "foot", "wrist": "finger3-3", "foot": "toe2-3",
    }

    def transform(name):
        if name in transforms:
            return transforms[name]
        bone = bones[name]
        parent = bone["parent"]
        matrix, origin = transform(parent) if parent else (np.eye(3), np.zeros(3))
        orientation = orientations[parent] if parent else np.eye(3)
        if name in LIMBS:
            start, end = joints[list(LIMBS[name])]
            aim = end - start
            kind, side = name.split(".")
            distal = bones.get(f"{end_bones[kind]}.{side}")
            head = joint_points[bone["head"]]
            # MakeHuman represents long limbs with many short twist bones.
            # The next anatomical joint, rather than a twist bone's tail,
            # defines the scale of that entire limb segment.
            target_end = "tail" if kind in ("wrist", "foot") else "head"
            tail = joint_points[distal[target_end] if distal else bone["tail"]]
            axis = tail - head
            if np.isfinite(aim).all() and np.linalg.norm(aim) and np.linalg.norm(axis):
                orientation = _swing(orientation @ axis, aim) @ orientation
                along = unit(axis)
                stretch = np.eye(3) + (np.linalg.norm(aim) / np.linalg.norm(axis) - 1) * np.outer(along, along)
                matrix = orientation @ stretch
                origin = start - matrix @ head
                observed.append(name)
        orientations[name] = orientation
        transforms[name] = matrix, origin
        return matrix, origin

    for name in bones:
        transform(name)
    check_cancel(cancel)
    posed = skin_vertices(seed, rig["skin"], transforms)[used]
    regions = regions_for(body, points)[used]
    return posed, faces, regions, dict(torso_frame=bool(framed), posed_chains=observed,
                              rotation=rotation.tolist(), scale=float(scale), translation=offset.tolist())


def mesh_edges(faces, size, *, inverse=False):
    a, b = np.concatenate((faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]])).T
    keys = np.minimum(a, b).astype(np.int64) * size + np.maximum(a, b)
    if inverse:
        ids, lookup = np.unique(keys, return_inverse=True)
        return np.column_stack(np.divmod(ids, size)), lookup
    return np.column_stack(np.divmod(np.unique(keys), size))


def edge_graph(points, faces):
    edges = mesh_edges(faces, len(points))
    length = np.linalg.norm(points[edges[:, 1]] - points[edges[:, 0]], axis=1)
    return edges, length


def region_family(part):
    """Compare native and photographic anatomical labels at a common granularity."""
    side = part[:part.index(" ")] if part.startswith(("left ", "right ")) else ""
    if part.endswith((".L", ".R")):
        part, suffix = part.rsplit(".", 1)
        side = "left" if suffix == "L" else "right"
    elif side:
        part = part[len(side) + 1:]
    if part in ("arm", "upper_arm", "upper arm", "shoulder", "forearm", "elbow", "wrist", "hand"):
        return side + " arm"
    if part in ("thigh", "knee", "calf", "lower leg", "ankle", "foot"):
        return side + " leg"
    if part in ("head", "head/face", "neck"):
        return "head"
    if part in ("other", UNASSIGNED):
        return "unknown"
    return "trunk"


def native_prior(seed, faces, regions, raw, raw_faces, parts, cancel):
    """Coarse volumetric positioning with locally oriented native matches."""
    _, normals = vertex_observation_weights(seed, faces)
    _, reference_normals = vertex_observation_weights(raw, raw_faces)
    tree = cKDTree(raw)
    _, idx = tree.query(seed, k=min(8, len(raw)))
    idx = np.asarray(idx).reshape(len(seed), -1)
    agreement = (normals[:, None] * reference_normals[idx]).sum(axis=2)
    reference_ids, indices = np.unique(idx, return_inverse=True)
    families = np.array([region_family(name) for name in (*REGIONS, UNASSIGNED)])
    reference = families[label_points(raw[reference_ids], parts)][indices.reshape(idx.shape)]
    seed_families = np.array([region_family(name) for name in regions])[:, None]
    anatomy = (reference == seed_families) | (reference == "unknown") | (seed_families == "unknown")
    usable = (agreement > 0) & anatomy
    selected = idx[np.arange(len(seed)), usable.argmax(axis=1)]
    found = usable.any(axis=1)
    displacement = np.where(found[:, None], raw[selected] - seed, 0)
    edges, length = edge_graph(seed, faces)
    # This regularizes the low-resolution initialization. Photographic
    # positions applied after refinement are held as hard observations.
    result = propagate(seed, edges, length, displacement, found, np.median(length), cancel, hard=False)
    return result, float(np.median(length))


def refine(points, faces, pitch, cancel, progress=lambda _: None):
    """Conforming midpoint splits at the requested photographic sampling scale."""
    while True:
        check_cancel(cancel)
        n = len(faces)
        edges, lookup = mesh_edges(faces, len(points), inverse=True)
        lengths = np.linalg.norm(points[edges[:, 0]] - points[edges[:, 1]], axis=1)
        split = lengths > pitch
        if not split.any():
            return points, faces, edges, lengths
        new = np.full(len(edges), -1, np.intp)
        new[split] = len(points) + np.arange(split.sum())
        points = np.concatenate((points, points[edges[split]].mean(axis=1)))
        mid = new[lookup.reshape(3, n).T]
        count = (mid >= 0).sum(axis=1)
        pieces = [faces[count == 0]]
        for turn in range(3):
            rotated = np.roll(faces, -turn, axis=1)
            mids = np.roll(mid, -turn, axis=1)
            only = (count == 1) & (mids[:, 0] >= 0)
            a, b, c = rotated[only].T
            m = mids[only, 0]
            pieces.extend((np.column_stack((a, m, c)), np.column_stack((m, b, c))))
            pair = (count == 2) & (mids[:, 2] < 0)
            a, b, c = rotated[pair].T
            m, p = mids[pair, :2].T
            pieces.extend((np.column_stack((a, m, c)), np.column_stack((m, p, c)),
                           np.column_stack((m, b, p))))
        a, b, c = faces[count == 3].T
        m, p, q = mid[count == 3].T
        pieces.extend((np.column_stack((a, m, q)), np.column_stack((m, b, p)),
                       np.column_stack((q, p, c)), np.column_stack((m, p, q))))
        faces = np.concatenate(pieces)
        progress(f"Refined {len(points):,} anatomical vertices")


class ChartSurface:
    """Lookup the actual finite chart triangles in their camera raster."""
    def __init__(self, points, faces, size):
        self.points = points
        self.faces = faces
        self.xy = np.rint(project(points, size))
        self.size = size
        cells = self.xy[faces].min(axis=1).astype(np.intp)
        flat = cells[:, 1] * (size - 1) + cells[:, 0]
        self.cells = np.full(((size - 1) ** 2, 2), -1, np.int32)
        order = np.argsort(flat, kind="stable")
        slot = np.r_[False, flat[order[1:]] == flat[order[:-1]]].astype(np.intp)
        self.cells[flat[order], slot] = order

    def correspond(self, points, directions):
        xy = project(points, self.size)
        cell = np.floor(xy).astype(np.intp)
        ids = np.flatnonzero(((cell >= 0) & (cell < self.size - 1)).all(axis=1))
        selected = self.cells[cell[ids, 1] * (self.size - 1) + cell[ids, 0]]
        rows, columns = np.where(selected >= 0)
        ids = ids[rows]
        faces = self.faces[selected[rows, columns]]
        tri = self.xy[faces]
        sides = cross2(np.roll(tri, -1, axis=1) - tri, xy[ids, None] - tri)
        inside = (sides >= 0).all(axis=1) | (sides <= 0).all(axis=1)
        ids, faces = ids[inside], faces[inside]
        tri = self.points[faces]
        a, b, c = tri.transpose(1, 0, 2)
        u, v = b - a, c - a
        normal = np.cross(u, v)
        ray = points[ids]
        # The camera hit establishes sheet ownership. A normal ray may also
        # reach that exact face, providing a full 3D attachment.
        along = directions[ids]
        denom = (along * normal).sum(axis=1)
        numerator = ((a - ray) * normal).sum(axis=1)
        offset = np.divide(numerator, denom, out=np.zeros_like(numerator), where=denom != 0)
        aligned = ray + offset[:, None] * along
        tri_xy = self.xy[faces]
        sides = cross2(np.roll(tri_xy, -1, axis=1) - tri_xy,
                       project(aligned, self.size)[:, None] - tri_xy)
        use_normal = (denom != 0) & ((sides >= 0).all(axis=1) | (sides <= 0).all(axis=1))
        ray[:, 2] += numerator / normal[:, 2]
        ray[use_normal] = aligned[use_normal]
        _, keep = np.unique(ids, return_index=True)
        return ids[keep], ray[keep]



def visible_vertices(camera, normals, faces, size, cancel):
    with np.errstate(invalid="ignore"):
        front = rasterize(camera, faces, size, cancel)
    xy = np.rint(project(camera, size)).astype(np.intp)
    finite = ((xy >= 0) & (xy < size)).all(axis=1)
    ids = np.flatnonzero(finite & (normals[:, 2] > 0))
    x, y = xy[ids].T
    depth = front[y, x]
    tolerance = pixel_depth_range(front)[y, x]
    visible = np.zeros(len(camera), bool)
    visible[ids] = np.isfinite(depth) & (camera[ids, 2] >= depth - tolerance - np.spacing(np.abs(depth)))
    return visible


def propagate(points, edges, length, displacement, observed, scale, cancel, *, hard=True):
    """Extend displacements locally through the anatomical graph."""
    with np.errstate(divide="ignore"):
        weights = 1 / np.maximum(length, np.finfo(float).eps)
    a, b = edges.T
    adjacency = sparse.csr_matrix((np.tile(weights, 2), (np.r_[a, b], np.r_[b, a])),
                                  shape=(len(points), len(points)))
    degree = np.asarray(adjacency.sum(axis=1)).ravel()
    screen = degree * (length.mean() / scale) ** 2
    operator = sparse.diags(degree + screen) - adjacency
    if hard:
        free = ~observed
        matrix = operator[free][:, free]
        rhs = adjacency[free][:, observed] @ displacement[observed]
    else:
        # The coarse reference is screened at its own sampling scale.
        free = np.ones(len(points), bool)
        data = degree * observed
        matrix = operator + sparse.diags(data)
        rhs = data[:, None] * displacement
    if rhs.size and rhs.any():
        matrix = matrix.tocsr()
        precondition = sparse.diags(1 / matrix.diagonal())
        for axis in range(3):
            check_cancel(cancel)
            solution, info = cg(matrix, rhs[:, axis], M=precondition, rtol=np.finfo(np.float32).eps,
                                callback=lambda _: check_cancel(cancel))
            if info < 0:
                raise ArithmeticError("Anatomical displacement interpolation failed.")
            displacement[free, axis] = solution
    return points + displacement


def mesh_diagnostics(points, faces, edges):
    a, b = edges.T
    graph = sparse.csr_matrix((np.ones(len(edges), bool), (a, b)), shape=(len(points), len(points)))
    tri = points[faces]
    return dict(components=int(connected_components(graph, directed=False, return_labels=False)),
                zero_area_faces=int((~np.any(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)).sum()))
