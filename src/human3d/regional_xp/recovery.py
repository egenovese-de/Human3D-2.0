"""Sparse displacement fitting for canonical-transfer recovery experiments."""
import numpy as np
from scipy.sparse import coo_matrix, diags, eye
from scipy.sparse.linalg import spsolve


class DisplacementSolver:
    """Screened edge differences keep a continuous field on fixed topology."""

    def __init__(self, triangles, vertex_count, *, reference=None):
        edges = np.unique(np.sort(triangles[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1), axis=0)
        left, right = edges.T
        weights = np.ones(len(edges))
        if reference is not None:
            lengths = np.linalg.norm(reference[left] - reference[right], axis=1)
            scale = np.median(lengths[lengths > 0])
            weights = (scale / np.maximum(lengths, .2 * scale))**2
        adjacency = coo_matrix((np.tile(weights, 2), (np.r_[left, right], np.r_[right, left])),
                               shape=(vertex_count, vertex_count)).tocsr()
        degree = np.asarray(adjacency.sum(axis=1)).ravel()
        self.laplacian = diags(degree) - adjacency
        self.identity = eye(vertex_count, format="csr")

    def fit(self, displacement, weights, *, smoothness):
        if not np.isfinite(displacement).all() or not np.isfinite(weights).all() or np.any(weights < 0):
            raise ValueError("Invalid displacement or observation weights")
        if smoothness < 0 or not np.isfinite(smoothness):
            raise ValueError("Invalid displacement regularization")
        # A weak zero-displacement prior anchors unobserved, disconnected vertices.
        system = diags(weights) + smoothness * self.laplacian + 1e-8 * self.identity
        return spsolve(system.tocsc(), weights[:, None] * displacement)

    def fit_surface_anchors(self, design, displacement, weights, *, smoothness):
        """Fit weighted barycentric observations at interior surface points."""
        weighted = design.multiply(weights[:,None])
        system = design.T @ weighted + smoothness*self.laplacian + 1e-8*self.identity
        return spsolve(system.tocsc(),design.T @ (weights[:,None]*displacement))
