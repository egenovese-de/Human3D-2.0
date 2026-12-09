"""Local displacement reconciliation on immutable Raw HighPoly topology.

Geometry is never smoothed or remeshed. Only displacement fields near observation
interfaces and in adjacent unobserved native geometry are interpolated.
"""
from dataclasses import dataclass

import numpy as np
from scipy import sparse
from scipy.sparse.csgraph import dijkstra
from scipy.sparse.linalg import cg, LinearOperator

from .backend import check_cancel
from .highpoly_mesh import BLOCK

APPLICATION_REVISION = "native-geodesic-displacement-v2"


@dataclass(frozen=True)
class Proposal:
    group: int
    photo: str
    region: str
    target: bool
    indices: np.ndarray
    displacement: np.ndarray
    confidence: np.ndarray


def resolve_observations(proposals, count, cancel):
    """Same-photo overlap: weighted local proposal mean; other views: strongest.

    Sort by stable photo/region identity, not application order. Target evidence
    always wins. The representative group records the strongest contribution;
    each original proposed displacement remains in its per-chart provenance.
    """
    owner = np.full(count, -1, np.int32)
    target = np.zeros(count, bool)
    strength = np.zeros(count, np.float32)
    result = np.zeros((count, 3), np.float64)
    photos = {}
    for p in proposals:
        photos.setdefault(p.photo, []).append(p)
    for photo in sorted(photos):
        check_cancel(cancel)
        entries = sorted(photos[photo], key=lambda p: p.region)
        total = np.zeros(count, np.float64)
        accum = np.zeros((count, 3), np.float64)
        best = np.zeros(count, np.float32)
        groups = np.full(count, -1, np.int32)
        is_target = entries[0].target
        for p in entries:
            ids, weight = p.indices, p.confidence
            total[ids] += weight
            accum[ids] += weight[:, None] * p.displacement
            better = weight > best[ids]
            best[ids[better]] = weight[better]
            groups[ids[better]] = p.group
        valid = total > 0
        # A tie between distinct supporting photos is resolved by stable digest.
        choose = valid & ((owner < 0) | (is_target & ~target) |
                          ((target == is_target) & (best > strength)))
        result[choose] = accum[choose] / total[choose, None]
        owner[choose] = groups[choose]
        strength[choose] = best[choose]
        target[choose] = is_target
    return result, owner, target, strength


class NativeDisplacement:
    def __init__(self, vertices, faces, cancel):
        count = len(vertices)
        a, b, c = np.asarray(faces, dtype=np.int32).T
        source = np.concatenate((a, b, c, b, c, a))
        target = np.concatenate((b, c, a, a, b, c))
        adjacency = sparse.coo_matrix((np.ones(len(source), bool), (source, target)),
                                      shape=(count, count)).tocsr()
        del source, target
        adjacency.setdiag(False)
        adjacency.eliminate_zeros()
        # The graph is in XP distance units, independent of vertex density.
        self.lengths = adjacency.astype(np.float64)
        for start in range(0, count, BLOCK):
            check_cancel(cancel)
            end = min(start + BLOCK, count)
            lo, hi = adjacency.indptr[start], adjacency.indptr[end]
            rows = np.repeat(np.arange(start, end), np.diff(adjacency.indptr[start:end + 1]))
            cols = adjacency.indices[lo:hi]
            self.lengths.data[lo:hi] = np.linalg.norm(vertices[rows] - vertices[cols], axis=1)
        # Numerical protection for coincident native samples; not a geometry filter.
        np.maximum(self.lengths.data, np.finfo(np.float32).eps, out=self.lengths.data)
        degree = np.diff(adjacency.indptr)
        self.spacing = np.divide(np.asarray(self.lengths.sum(axis=1)).ravel(), degree,
                                 out=np.zeros(count), where=degree > 0)
        self.adjacency = adjacency
        self.median_edge_length = float(np.median(self.lengths.data)) if self.lengths.nnz else 0.

    def domain(self, seeds, radius, allowed, cancel, *, effective_width=None):
        """Union of variable-radius geodesic neighborhoods.

        A virtual source with offset max_radius - seed_radius obtains the exact
        union via one Dijkstra pass. Distances are on actual native mesh edges,
        never Euclidean shortcuts between separate body layers.
        """
        check_cancel(cancel)
        count = len(seeds)
        weights = np.zeros(count, np.float32)
        if not seeds.any():
            return weights
        ids = np.flatnonzero(allowed | seeds)
        local_seeds = np.flatnonzero(seeds[ids])
        radii = radius[ids[local_seeds]]
        positive = radii > 0
        local_seeds, radii = local_seeds[positive], radii[positive]
        if not len(local_seeds):
            return weights
        maximum = float(radii.max())
        graph = self.lengths[ids][:, ids]
        # Explicit positive epsilon prevents sparse-zero ambiguity at the root.
        epsilon = np.finfo(float).eps * max(1., maximum)
        offsets = sparse.csr_matrix((maximum - radii + epsilon,
                                    (np.zeros(len(local_seeds), np.int32), local_seeds)),
                                    shape=(1, len(ids)))
        augmented = sparse.bmat([[graph, None], [offsets, sparse.csr_matrix((1, 1))]],
                                 format="csr")
        distance = dijkstra(augmented, directed=True, indices=len(ids), limit=maximum + epsilon)
        del augmented, offsets
        check_cancel(cancel)
        # Both the remaining support margin and nearest-seed distance are
        # continuous on native edges. Unlike normalizing by a winning seed's
        # individual radius, this avoids a jump at variable-radius Voronoi seams.
        nearest = dijkstra(graph, directed=False, indices=local_seeds, min_only=True, limit=maximum)
        del graph
        reached = np.flatnonzero(np.isfinite(distance[:-1]) & np.isfinite(nearest))
        margin = np.maximum(0., maximum + epsilon - distance[reached])
        denominator = margin + nearest[reached]
        fraction = np.divide(margin, denominator, out=np.zeros_like(margin), where=denominator > 0)
        if effective_width is not None:
            effective_width[ids[reached]] = denominator
        weights[ids[reached]] = fraction * fraction * (3 - 2 * fraction)
        weights[seeds] = 1
        return weights

    def harmonic(self, values, editable, cancel, *, screen=None, no_flux=None):
        """Positive edge-weighted local harmonic solve, with fixed exterior.

        screen is a per-vertex fidelity term for reconciling incompatible
        observations. no_flux excludes exterior unobserved nodes for a smooth
        displacement extension before its compact-support taper is applied.
        """
        ids = np.flatnonzero(editable)
        if not len(ids):
            return values.copy()
        check_cancel(cancel)
        rows = self.lengths[ids].copy()
        rows.data = 1 / rows.data
        if no_flux is not None:
            rows.data[no_flux[rows.indices]] = 0
            rows.eliminate_zeros()
        degree = np.asarray(rows.sum(axis=1)).ravel()
        inside = rows[:, ids].tocsr()
        rhs = rows @ values - inside @ values[ids]
        diagonal = degree.copy()
        if screen is not None:
            fidelity = degree * screen[ids]
            diagonal += fidelity
            rhs += fidelity[:, None] * values[ids]
        matrix = sparse.diags(diagonal, format="csr") - inside
        inv = np.divide(1., diagonal, out=np.ones_like(diagonal), where=diagonal > 0)
        preconditioner = LinearOperator(matrix.shape, matvec=lambda x: inv * x)
        output = values.copy()
        for axis in range(3):
            check_cancel(cancel)
            solved, status = cg(matrix, rhs[:, axis], x0=values[ids, axis], M=preconditioner,
                                rtol=1e-6, atol=0., callback=lambda _: check_cancel(cancel))
            if status != 0 or not np.isfinite(solved).all():
                raise ArithmeticError(f"Local displacement linear solve did not converge (status {status}).")
            output[ids, axis] = solved
        return output

    def seam_weights(self, proposed, owner, allowed, cancel):
        """Detect boundaries between independently registered direct fields.

        Width is the larger of local two-sample support and 1.5 times the
        displacement jump (the peak derivative of smoothstep is 1.5).
        This is a geometric transition scale, not a displacement cap.
        """
        direct = owner >= 0
        count = len(owner)
        radii = np.zeros(count, np.float64)
        edges = 0
        max_jump = 0.
        for start in range(0, count, BLOCK):
            check_cancel(cancel)
            end = min(start + BLOCK, count)
            lo, hi = self.lengths.indptr[start], self.lengths.indptr[end]
            i = np.repeat(np.arange(start, end), np.diff(self.lengths.indptr[start:end + 1]))
            j = self.lengths.indices[lo:hi]
            seam = (i < j) & direct[i] & direct[j] & (owner[i] != owner[j])
            i, j = i[seam], j[seam]
            jump = np.linalg.norm(proposed[i] - proposed[j], axis=1)
            changed = jump > 0
            i, j, jump = i[changed], j[changed], jump[changed]
            if len(jump):
                edges += len(jump)
                max_jump = max(max_jump, float(jump.max()))
                width = np.maximum(1.5 * jump, 2 * np.maximum(self.spacing[i], self.spacing[j]))
                np.maximum.at(radii, i, width)
                np.maximum.at(radii, j, width)
        seeds = (radii > 0) & allowed
        width = radii.copy()
        weight = self.domain(seeds, radii, allowed, cancel, effective_width=width)
        return weight, width, dict(interface_edges=int(edges), maximum_interface_displacement_jump=max_jump)

    def reconcile(self, proposed, owner, frozen, cancel, *, fixed_displacement=None):
        """Keep measured interiors; reconcile local seams and extend displacement.

        frozen identifies already reconciled target-direct vertices. Their exact
        displacement is held fixed across subsequent supporting observations.
        """
        direct = owner >= 0
        values = proposed.copy()
        if fixed_displacement is not None:
            values[frozen] = fixed_displacement[frozen]
        allowed = direct & ~frozen
        seam_weight, seam_radius, stats = self.seam_weights(values, owner, allowed, cancel)
        seam = allowed & (seam_weight > 0)
        if seam.any():
            # Fidelity screen weakens as the geometric transition becomes wider.
            # At the outer boundary the smoothstep blend is exactly zero.
            width = np.maximum(seam_radius, 2 * self.spacing)
            # The local fidelity scale follows the geodesic support width,
            # including vertices reached from interface seeds.
            scale = np.divide(self.spacing, width, out=np.zeros_like(width), where=width > 0)
            harmonic = self.harmonic(values, seam, cancel, screen=scale ** 2,
                                     no_flux=~direct)
            values[seam] += seam_weight[seam, None] * (harmonic[seam] - values[seam])
        # Every unobserved transition is recomputed from all current direct
        # constraints. No transition owns or blocks a later valid observation.
        boundary = direct & (self.adjacency @ ~direct)
        radius = np.maximum(1.5 * np.linalg.norm(values, axis=1), 2 * self.spacing)
        seeds = boundary & (np.linalg.norm(values, axis=1) > 0)
        weights = self.domain(seeds, radius, ~direct, cancel)
        transition = ~direct & (weights > 0)
        if transition.any():
            extended = self.harmonic(values, transition, cancel, no_flux=~(direct | transition))
            values[transition] = extended[transition] * weights[transition, None]
        weights[direct] = 1
        # Identify transition provenance by nearest directly observed vertex,
        # without turning inferred ownership into a correspondence restriction.
        transition_owner = np.full(len(owner), -1, np.int32)
        if transition.any():
            ids = np.flatnonzero(direct | transition)
            sources = np.flatnonzero(direct[ids])
            _, _, nearest = dijkstra(self.lengths[ids][:, ids], directed=False, indices=sources,
                                     min_only=True, return_predecessors=True)
            selected = transition[ids]
            transition_owner[ids[selected]] = owner[ids[nearest[selected]]]
        check_cancel(cancel)
        stats.update(transition_vertices=int(transition.sum()), reconciled_direct_vertices=int(seam.sum()),
                     maximum_transition_radius=float(radius[seeds].max()) if seeds.any() else 0.,
                     maximum_seam_radius=float(seam_radius.max()) if len(seam_radius) else 0.,
                     median_native_edge_length=self.median_edge_length)
        return values, transition, weights, seam_weight, transition_owner, stats


def deformation_diagnostics(before, after, faces, cancel):
    """Local edge strain and triangle normal reversals; descriptive only."""
    stretched = []
    reversed_count = 0
    degenerate = 0
    for start in range(0, len(faces), BLOCK):
        check_cancel(cancel)
        f = faces[start:start + BLOCK]
        a, b = before[f], after[f]
        na = np.cross(a[:, 1] - a[:, 0], a[:, 2] - a[:, 0])
        nb = np.cross(b[:, 1] - b[:, 0], b[:, 2] - b[:, 0])
        reversed_count += int((np.sum(na * nb, axis=1) < 0).sum())
        degenerate += int((np.linalg.norm(nb, axis=1) == 0).sum())
        for i, j in ((0, 1), (1, 2), (2, 0)):
            length = np.linalg.norm(a[:, i] - a[:, j], axis=1)
            changed = np.linalg.norm(b[:, i] - b[:, j], axis=1)
            valid = length > 0
            if valid.any():
                stretched.append((float((changed[valid] / length[valid]).min()),
                                  float((changed[valid] / length[valid]).max())))
    return dict(minimum_edge_length_ratio=min((a for a, _ in stretched), default=None),
                maximum_edge_length_ratio=max((b for _, b in stretched), default=None),
                normal_reversal_faces=reversed_count, zero_area_faces=degenerate)
