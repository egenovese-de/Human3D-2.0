"""Geometry processing driven exclusively by the native XP surface."""
import numpy as np
from scipy.sparse import coo_matrix, diags

from ..hybrid.geometry import component_membership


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


def quadrangulate(vertices, faces):
    """Split each triangle into three quads without moving the cleaned surface."""
    corners = faces[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    edges, inverse = np.unique(np.sort(corners, axis=1), axis=0, return_inverse=True)
    midpoints = inverse.reshape(-1, 3) + len(vertices)
    centers = np.arange(len(faces)) + len(vertices) + len(edges)
    quads = np.stack((faces, midpoints, np.broadcast_to(centers[:, None], faces.shape),
                      np.roll(midpoints, 1, axis=1)), axis=-1).reshape(-1, 4)
    points = np.vstack((vertices, vertices[edges].mean(axis=1), vertices[faces].mean(axis=1)))
    return points, quads
