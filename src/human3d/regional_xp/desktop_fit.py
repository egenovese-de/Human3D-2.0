"""Experimental fixed-connectivity transfer in registered XP coordinates."""
import numpy as np
from scipy.sparse import csr_matrix, eye, vstack

from .recovery import DisplacementSolver
from .surface_correspondence import TriangleSurface, vertex_observation_weights


def anatomical_domains(labels):
    """Keep limbs and sides separate while sharing support within each limb."""
    domains = np.full(len(labels), "torso", dtype="<U8")
    domains[np.isin(labels, ("head", "neck"))] = "head"
    for side in ("L", "R"):
        for domain, parts in (("arm", ("upper_arm", "forearm", "hand")),
                              ("leg", ("thigh", "knee", "calf", "ankle", "foot"))):
            domains[np.isin(labels, [f"{part}.{side}" for part in parts])] = f"{domain}.{side}"
    return domains


def robust_weights(displacement, spacing):
    """Softly downweight the tail of each region's correspondence distances."""
    distance = np.linalg.norm(displacement, axis=1)
    median = np.median(distance)
    spread = 1.4826 * np.median(np.abs(distance - median))
    scale = median + 3 * max(spread, spacing)
    return 1 / (1 + (distance / scale)**2)


def normal_weights(a, b):
    # Weak support remains at noisy or opposite-facing triangles, allowing
    # neighboring coherent matches to drive displacement in those areas.
    agreement = np.einsum("ij,ij->i", a, b).clip(0, 1)
    return .02 + .98 * agreement**2


def fit_surface(initial, source, source_faces, quads, labels, execution, publish_step):
    triangles = quads[:, [[0, 1, 2], [0, 2, 3]]].reshape(-1, 3)
    ids = np.unique(triangles)
    domains = anatomical_domains(labels)
    template = TriangleSurface(initial, triangles)
    source_triangles = source[source_faces]
    # Label the XP triangles once in the registered starting frame. Updating
    # these labels with the fit would allow a drifting limb to capture its neighbor.
    _, owner, bary, _ = template.closest(source_triangles.mean(axis=1))
    source_domains = domains[triangles[owner, bary.argmax(axis=1)]]
    areas, normals = vertex_observation_weights(initial, triangles)
    vertex_weights = areas / areas[ids].mean()
    a, b, c = source_triangles.transpose(1, 0, 2)
    source_areas = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    rng = np.random.default_rng(42)
    picked = rng.choice(len(source_faces), size=3200, p=source_areas/source_areas.sum())
    uv = rng.random((len(picked), 2))
    uv = np.where(uv.sum(axis=1, keepdims=True) > 1, 1 - uv, uv)
    samples = np.einsum("ni,nij->nj", np.c_[1 - uv.sum(axis=1), uv], source_triangles[picked])
    sample_domains = source_domains[picked]
    xp_surface = TriangleSurface(source, source_faces)

    regions = []
    for group in np.unique(domains[ids]):
        mask = source_domains == group
        if mask.any():
            region_ids = ids[domains[ids] == group]
            # Neighboring regions share triangles at their seams.
            faces = triangles[np.any(domains[triangles] == group, axis=1)]
            regions.append((region_ids, faces, TriangleSurface(source, source_faces[mask]),
                            samples[sample_domains == group], xp_surface.normals[picked[sample_domains == group]]))

    # The edge term acts on total displacement so six individually smooth
    # updates cannot accumulate an unchecked deformation gradient.
    solver = DisplacementSolver(triangles, len(initial), reference=initial)
    spacing = float(np.sqrt(np.median(areas[ids])))
    identity = eye(len(initial), format="csr")
    current = initial.copy()
    for iteration in range(1, 7):
        designs, offsets, weights = [], [], []
        for region_ids, faces, surface, region_samples, sample_normals in regions:
            execution.checkpoint()
            target, source_ids, _, _ = surface.closest(current[region_ids])
            designs.append(identity[region_ids])
            offsets.append(target - initial[region_ids])
            weights.append(vertex_weights[region_ids] * robust_weights(target - current[region_ids], spacing)
                           * normal_weights(normals[region_ids], surface.normals[source_ids]))
            if len(region_samples):
                receiver, face_ids, bary, _ = TriangleSurface(current, faces).closest(region_samples)
                rid = faces[face_ids]
                design = csr_matrix((bary.ravel(), (np.repeat(np.arange(len(rid)), 3), rid.ravel())),
                                    shape=(len(rid), len(initial)))
                designs.append(design)
                offsets.append(region_samples - design @ initial)
                anchor_normals = np.einsum("ij,ijk->ik", bary, normals[rid])
                weights.append(.35 * len(ids)/len(samples) * robust_weights(region_samples - receiver, spacing)
                               * normal_weights(anchor_normals, sample_normals))
        displacement = solver.fit_surface_anchors(vstack(designs), np.concatenate(offsets),
                                                   np.concatenate(weights), smoothness=12.)
        current = .5 * current + .5 * (initial + displacement)
        if not np.isfinite(current).all():
            raise ValueError(f"Sparse deformation produced non-finite coordinates at iteration {iteration}.")
        distance = xp_surface.closest(current[ids])[-1]
        publish_step(current, iteration, float(np.average(distance, weights=vertex_weights[ids])))
    return current
