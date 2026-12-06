"""G6 spline lattice with analytic cell sampling and backtracking guards."""
import numpy as np
from scipy.interpolate import BSpline
from scipy.sparse import csr_matrix

G6_REVISION = "13dad4972f30ffe2424ed2f4591735a58fef1113"


class Lattice:
    """Tensor-product basis and neighbor penalty adapted from G6 deformation.py."""

    def __init__(self, vertices, dimensions):
        self.lower = vertices.min(axis=0)
        self.span = vertices.max(axis=0) - self.lower
        if np.any(self.span <= 1e-8):
            raise ValueError("Degenerate FFD bounds.")
        self.dimensions = dimensions
        self.splines = []
        for count in dimensions:
            degree = min(3, count - 1)
            knots = np.r_[np.zeros(degree), np.linspace(0, 1, count - degree + 1), np.ones(degree)]
            self.splines.append(BSpline(knots, np.eye(count), degree))
        index = np.arange(np.prod(dimensions)).reshape(dimensions)
        neighbors = []
        for axis in range(3):
            values = np.swapaxes(index, axis, 0)
            neighbors.extend(zip(values[:-1].ravel(), values[1:].ravel()))
        a, b = np.asarray(neighbors).T
        rows = np.arange(len(a))
        self.smooth = csr_matrix((np.r_[np.ones(len(a)), -np.ones(len(a))],
                                  (np.r_[rows, rows], np.r_[a, b])), shape=(len(a), index.size))
        self.basis = self.matrix(vertices)
        # Sample vertices and lattice cell interiors. This is a sampled guard.
        grid = np.stack(np.meshgrid(*[np.linspace(0, 1, n * 2 + 1) for n in dimensions], indexing="ij"), -1)
        probes = np.concatenate((grid.reshape(-1, 3), (vertices - self.lower) / self.span))
        self.derivatives = [self._design(probes, axis) / self.span[axis] for axis in range(3)]

    def _design(self, uvw, derivative=None):
        axes = [spline(uvw[:, i], nu=int(i == derivative)) for i, spline in enumerate(self.splines)]
        return np.einsum("ni,nj,nk->nijk", *axes).reshape(len(uvw), -1)

    def matrix(self, points):
        return csr_matrix(self._design(np.clip((points - self.lower) / self.span, 0, 1)))

    def min_determinant(self, controls):
        gradients = np.stack([matrix @ controls for matrix in self.derivatives], axis=-1)
        return float(np.linalg.det(gradients + np.eye(3)).min())

    def solve(self, indices, vectors, weights):
        basis = self.basis[indices].multiply(np.sqrt(weights)[:, None])
        penalty = self.smooth.T @ self.smooth
        system = (basis.T @ basis + 1.8 * penalty).toarray()
        system.flat[::len(system) + 1] += .35
        return np.linalg.solve(system, basis.T @ (vectors * np.sqrt(weights)[:, None]))
