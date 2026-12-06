"""Surface cleanup, topology wrapping and joint transport for the XP asset."""
import numpy as np
from scipy.sparse import coo_matrix, csr_matrix, diags, eye, vstack
from scipy.spatial import cKDTree

from ..hybrid.geometry import component_membership
from .desktop_fit import anatomical_domains, normal_weights
from .recovery import DisplacementSolver
from .surface_correspondence import TriangleSurface, vertex_observation_weights


def clean_surface(vertices, faces):
    """Remove detached fragments and relax the remaining surface without shrink smoothing."""
    mask = component_membership(vertices, faces)
    faces = faces[mask[faces].all(axis=1)]
    used, inverse = np.unique(faces, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    current = vertices[used].copy()
    edges = np.unique(np.sort(faces[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2), axis=1), axis=0)
    a, b = edges.T
    adjacency = coo_matrix((np.ones(2 * len(edges)), (np.r_[a, b], np.r_[b, a])),
                           shape=(len(used), len(used))).tocsr()
    average = diags(1 / np.asarray(adjacency.sum(axis=1)).ravel()) @ adjacency
    for _ in range(4):
        for factor in (.45, -.47):
            current += factor * (average @ current - current)
    return current, faces


def wrap_surface(seed, quads, labels, xp, xp_faces, checkpoint):
    """Wrap the posed topology on XP using triangle projection and soft edge preservation."""
    triangles = quads[:, [[0, 1, 2], [0, 2, 3]]].reshape(-1, 3)
    used = np.unique(triangles)
    domains = anatomical_domains(labels)
    template = TriangleSurface(seed, triangles)
    source = TriangleSurface(xp, xp_faces)
    _, owner, bary, _ = template.closest(source.centers)
    surface_domains = domains[triangles[owner, bary.argmax(axis=1)]]
    x, y, z = source.triangles.transpose(1, 0, 2)
    cumulative_area = np.cumsum(np.linalg.norm(np.cross(y - x, z - x), axis=1))
    count = min(len(xp_faces), 4000)
    # Area-stratified coverage keeps dense triangulation from dominating the wrap.
    probes = np.searchsorted(cumulative_area, cumulative_area[-1] * (np.arange(count) + .5) / count)
    patches = []
    for name in np.unique(domains[used]):
        region = xp_faces[surface_domains == name]
        if len(region):
            indices = used[domains[used] == name]
            receivers = triangles[np.any(domains[triangles] == name, axis=1)]
            samples = probes[surface_domains[probes] == name]
            patches.append((indices, TriangleSurface(xp, region), receivers, samples))
    area, normals = vertex_observation_weights(seed, triangles)
    area /= area[used].mean()
    solver = DisplacementSolver(triangles, len(seed), reference=seed)
    identity = eye(len(seed), format="csr")
    current = seed.copy()
    for smoothness in (8., 5., 3., 2., 2., 2.):
        designs, offsets, weights = [], [], []
        for indices, patch, receivers, samples in patches:
            checkpoint()
            points, hits, _, _ = patch.closest(current[indices])
            designs.append(identity[indices])
            offsets.append(points - seed[indices])
            weights.append(area[indices] * normal_weights(normals[indices], patch.normals[hits]))
            if len(samples):
                # The reverse observations pull the mesh across the entire XP
                # patch, including surfaces missed by closest points from the seed.
                receiver = TriangleSurface(current, receivers)
                _, hits, bary, _ = receiver.closest(source.centers[samples])
                corners = receivers[hits]
                designs.append(csr_matrix((bary.ravel(), (
                    np.repeat(np.arange(len(samples)), 3), corners.ravel())),
                    shape=(len(samples), len(seed))))
                offsets.append(source.centers[samples] - np.einsum("ni,nij->nj", bary, seed[corners]))
                weights.append(len(used) / count * normal_weights(source.normals[samples], receiver.normals[hits]))
        motion = solver.fit_surface_anchors(vstack(designs, format="csr"), np.concatenate(offsets),
                                            np.concatenate(weights), smoothness=smoothness)
        current = .5 * (current + seed + motion)
        if not np.isfinite(current).all():
            raise ValueError("XP wrap produced non-finite vertex coordinates.")
    return current


def transport_segments(seed, wrapped, quads, segments):
    """Move articulated joints with the surrounding wrapped body surface."""
    ids = np.unique(quads)
    keys = list(segments)
    locations = np.array([segments[key] for key in keys]).reshape(-1, 3)
    distance, neighbors = cKDTree(seed[ids]).query(locations, k=min(24, len(ids)))
    weights = 1 / np.maximum(distance, np.finfo(float).eps)
    offsets = wrapped[ids] - seed[ids]
    adjusted = locations + np.einsum("ij,ijk->ik", weights, offsets[neighbors]) / weights.sum(axis=1)[:, None]
    return dict(zip(keys, adjusted.reshape(-1, 2, 3)))
