"""Experimental fixed-connectivity transfer in registered XP coordinates."""
import numpy as np
from scipy.sparse import csr_matrix, eye, vstack

from .recovery import DisplacementSolver
from .surface_correspondence import TriangleSurface, vertex_observation_weights


def fit_surface(initial, source, source_faces, quads, execution, publish_step):
    triangles = quads[:, [[0, 1, 2], [0, 2, 3]]].reshape(-1, 3)
    ids = np.unique(triangles)
    reference = TriangleSurface(source, source_faces)
    areas, _ = vertex_observation_weights(initial, triangles)
    vertex_weights = areas[ids] / areas[ids].mean()
    a, b, c = source[source_faces].transpose(1, 0, 2)
    source_areas = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    rng = np.random.default_rng(42)
    picked = rng.choice(len(source_faces), size=3200, p=source_areas/source_areas.sum())
    uv = rng.random((len(picked), 2))
    uv = np.where(uv.sum(axis=1, keepdims=True) > 1, 1 - uv, uv)
    samples = np.einsum("ni,nij->nj", np.c_[1 - uv.sum(axis=1), uv], source[source_faces[picked]])

    solver = DisplacementSolver(triangles, len(initial))
    forward_design = eye(len(initial), format="csr")[ids]
    reverse_weights = np.full(len(samples), len(ids)/len(samples))
    current = initial.copy()
    for iteration in range(1, 7):
        execution.checkpoint()
        target, _, _, _ = reference.closest(current[ids])
        receiver, receiver_faces, bary, _ = TriangleSurface(current, triangles).closest(samples)
        rid = triangles[receiver_faces]
        reverse_design = csr_matrix((bary.ravel(), (np.repeat(np.arange(len(samples)), 3), rid.ravel())),
                                    shape=(len(samples), len(initial)))
        field = solver.fit_surface_anchors(vstack((forward_design, reverse_design)),
                                          np.r_[target - current[ids], samples - receiver],
                                          np.r_[vertex_weights, reverse_weights], smoothness=.02)
        current = current + field
        if not np.isfinite(current).all():
            raise ValueError(f"Sparse deformation produced non-finite coordinates at iteration {iteration}.")
        distance = reference.closest(current[ids])[-1]
        publish_step(current, iteration, float(np.average(distance, weights=vertex_weights)))
    return current
