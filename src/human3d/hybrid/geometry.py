"""Target-pose registration and bounded anatomical transfer of XP evidence."""
from dataclasses import dataclass
from time import perf_counter

import numpy as np
from scipy.sparse import coo_matrix, diags
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import spsolve
from scipy.spatial import cKDTree

from ..experimental import bounded_parameter_sweep
from ..native_rig import pose_transforms, rebind_joints, validate_pose, validate_rebind
from ..triangle_collision import triangle_contact_pairs
from .ffd import Lattice


def rotation(yaw):
    c, s = np.cos(np.deg2rad(yaw)), np.sin(np.deg2rad(yaw))
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def register_xp(points, backend, preparation, camera, posed, torso):
    # PIFuHD crop pixels -> original oriented photo -> estimated camera coordinates.
    x0, y0, x1, y1 = backend["subject_isolation"]["crop_xyxy"]
    source = np.asarray(backend["subject_isolation"]["source_wh"])
    if not np.array_equal(source, preparation["processed_wh"]) or x1 - x0 != y1 - y0 or x1 <= x0:
        raise ValueError("XP crop provenance is incompatible with the photographic registration.")
    sw, sh = np.asarray(preparation["oriented_wh"]) / source
    image_xy = ((x0 + x1) / 2 + points[:, 0] * (x1 - x0) / 2) * sw + 1j * (
        ((y0 + y1) / 2 - points[:, 1] * (y1 - y0) / 2) * sh)
    xy = (image_xy - camera.origin) / camera.similarity
    scale = (x1 - x0) * (sw + sh) / (4 * abs(camera.similarity))
    camera_space = np.column_stack((xy.real * camera.horizontal_sign, -xy.imag, points[:, 2] * scale))
    axes = rotation(camera.yaw_degrees)
    anchor = posed[torso] @ axes.T
    low, high = np.quantile(anchor[:, :2], [.20, .80], axis=0)
    core = ((camera_space[:, :2] >= low) & (camera_space[:, :2] <= high)).all(axis=1)
    if core.sum() < 12:
        raise ValueError("The estimated camera does not overlap enough of the XP torso.")
    depth = np.median(anchor[:, 2]) - np.median(camera_space[core, 2])
    camera_space[:, 2] += depth
    return camera_space, axes, {"relative_units_per_xp_unit": float(scale),
                               "unknown_depth_anchor": float(depth), "yaw_degrees": camera.yaw_degrees}


def component_membership(points, faces):
    edges = np.vstack((faces[:, :2], faces[:, 1:], faces[:, [0, 2]]))
    graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(len(points),) * 2)
    _, labels = connected_components(graph, directed=False)
    return labels == np.bincount(labels).argmax()


def regions_for(body, neutral):
    """Fixed vertex labels from native skin associations and rest-space torso bands."""
    names = []
    rig = body["rig"]
    y = neutral[:, 1]
    lo, hi = np.quantile(y, [.005, .995])
    levels = (y - lo) / (hi - lo)
    for vertex, influences in enumerate(rig["skin"]):
        bone = max(influences, key=influences.get) if influences else ""
        side = bone[-1:] if bone.endswith((".L", ".R")) else ""
        name = "other"
        for prefix, region in (
            ("lowerarm", "forearm"), ("upperarm", "upper_arm"), ("wrist", "hand"),
            ("metacarpal", "hand"), ("finger", "hand"), ("thumb", "hand"),
            ("lowerleg", "calf"), ("upperleg", "thigh"), ("foot", "foot"), ("toe", "foot"),
            ("neck", "neck"), ("head", "head"), ("jaw", "head"), ("eye", "head"),
            ("clavicle", "shoulder"), ("breast", "breast"),
        ):
            if bone.startswith(prefix):
                name = region
                break
        if name == "other" and bone.startswith(("spine", "pelvis", "root")):
            level = levels[vertex]
            if level < .50:
                name = "pelvis"
            elif level < .58:
                name = "hips" if neutral[vertex, 2] > 0 else "gluteal"
            elif level < .64:
                name = "abdomen"
            elif level < .69:
                name = "waist"
            elif level < .75:
                name = "rib_cage"
            elif level < .81:
                name = "chest"
            else:
                name = "upper_torso"
        if name == "calf":
            if levels[vertex] > .27:
                name = "knee"
            elif levels[vertex] < .10:
                name = "ankle"
        names.append(f"{name}.{side}" if side and name not in ("head", "neck") else name)
    return np.asarray(names)


def packed_skin(body):
    groups = {}
    for vertex, weights in enumerate(body["rig"]["skin"]):
        for name, weight in weights.items():
            groups.setdefault(name, ([], []))[0].append(vertex)
            groups[name][1].append(weight)
    return {name: (np.asarray(ids), np.asarray(weights)) for name, (ids, weights) in groups.items()}


def pose(body, neutral, alignment, packed, *, rotations=False):
    rig = body["rig"]
    transforms = pose_transforms(rig, rebind_joints(rig, neutral), alignment)
    result = np.zeros_like(neutral)
    linear = np.zeros((len(neutral), 3, 3)) if rotations else None
    covered = np.zeros(len(neutral), dtype=bool)
    for name, (ids, weights) in packed.items():
        matrix, offset = transforms[name]
        result[ids] += (neutral[ids] @ matrix.T + offset) * weights[:, None]
        covered[ids] = True
        if rotations:
            linear[ids] += matrix * weights[:, None, None]
    result[~covered] = neutral[~covered]
    return (result, linear) if rotations else result


@dataclass
class Region:
    name: str
    ids: np.ndarray
    samples: np.ndarray
    weights: np.ndarray
    tree: cKDTree
    frame: np.ndarray
    center: np.ndarray
    sections: list


def front_envelope(points, bin_size):
    cells = np.floor(points[:, :2] / bin_size).astype(np.int32)
    _, indices = np.unique(cells, axis=0, return_inverse=True)
    near = np.full(indices.max() + 1, -np.inf)
    np.maximum.at(near, indices, points[:, 2])
    return points[:, 2] >= near[indices] - bin_size


def profile_sections(local, edges):
    result = []
    for a, b in zip(edges, edges[1:]):
        subset = local[(a <= local[:, 0]) & (local[:, 0] <= b)]
        if len(subset) >= 8:
            low, high = np.quantile(subset[:, 1:], [.10, .90], axis=0)
            breadth = high - low
            result.append((a, b, breadth, (low + high) / 2))
    return result


def build_regions(labels, used, template, samples, faces, height, *, confidence=True):
    main = component_membership(samples, faces)
    ids = np.asarray(used)
    xp = samples[main]
    if len(xp) < 20:
        raise ValueError("Too few XP vertices in the primary component.")
    tree = cKDTree(template[ids])
    distance, nearest = tree.query(xp, k=min(10, len(ids)))
    owner = labels[ids[nearest[:, 0]]]
    competitors = labels[ids[nearest]] != owner[:, None]
    other = np.where(competitors, distance, np.inf).min(axis=1)
    admissible = (distance[:, 0] < .095 * height) & (other - distance[:, 0] > .0015 * height)
    if not confidence:
        admissible = np.ones(len(xp), dtype=bool)
    apparent_front = front_envelope(xp, .018 * height)
    output = []
    documentation = {}
    for name in sorted(set(labels[ids])):
        members = ids[labels[ids] == name]
        take = (owner == name) & admissible
        foreground = int((take & apparent_front).sum())
        posterior = int((take & ~apparent_front).sum())
        protected = name.split(".")[0] in {"head", "hand", "foot", "ankle", "other"}
        documentation[name] = {
            "vertices": len(members), "front_envelope_samples": foreground, "inferred_or_occluded_samples": posterior,
            "rejected_near_template": int(((owner == name) & ~admissible).sum()),
            "decision": "protected prior" if protected else "insufficient support",
        }
        if protected or min(take.sum(), len(members)) < 18 or foreground < 8:
            continue
        coords = xp[take]
        center = np.median(template[members], axis=0)
        _, _, axes = np.linalg.svd(template[members] - center, full_matrices=False)
        # Limb cross sections use their local longitudinal PCA axis. Torso uses camera up.
        if name.split(".")[0] not in {"thigh", "calf", "knee", "upper_arm", "forearm"}:
            axes = np.eye(3)[[1, 0, 2]]
        template_local = (template[members] - center) @ axes.T
        low, high = np.quantile(template_local[:, 0], [.05, .95])
        sections = profile_sections((coords - center) @ axes.T, np.linspace(low, high, 4))
        weights = np.where(apparent_front[take], 1., .22) if confidence else np.ones(take.sum())
        documentation[name].update(decision="admitted", section_count=len(sections))
        output.append(Region(name, members, coords, weights, cKDTree(coords), axes, center, sections))
    if not output:
        raise ValueError("No reliable anatomical correspondence could be established.")
    return output, documentation


def matches(regions, points, height):
    ids, shifts, weights = [], [], []
    for region in regions:
        distance, matches_ = region.tree.query(points[region.ids], k=4)
        neighborhoods = region.samples[matches_]
        hit = np.median(neighborhoods, axis=1)
        w = np.mean(region.weights[matches_], axis=1)
        jump = np.linalg.norm(hit - points[region.ids], axis=1)
        valid = (jump < height * .070) & (distance[:, 0] < height * .065)
        ids.extend(region.ids[valid])
        shifts.extend((hit - points[region.ids])[valid])
        weights.extend(w[valid] / np.sqrt(len(region.ids)))
    return np.asarray(ids, dtype=np.int64), np.asarray(shifts).reshape(-1, 3), np.asarray(weights)


def loss(regions, points, height):
    per_region = {}
    for region in regions:
        subset = points[region.ids]
        dist, near = region.tree.query(subset)
        reverse = cKDTree(subset).query(region.samples)[0]
        robust = lambda d: np.sqrt((np.asarray(d) / (.025 * height)) ** 2 + 1) - 1
        surface = .45 * np.average(robust(dist), weights=region.weights[near]) + .55 * np.average(
            robust(reverse), weights=region.weights)
        local = (subset - region.center) @ region.frame.T
        errors = []
        rows = []
        for a, b, target, center in region.sections:
            calculated = profile_sections(local, [a, b])
            if not calculated:
                continue
            _, _, width, xy = calculated[0]
            error = (width - target) / (.045 * height)
            # Width and depth have different observability under a single view.
            penalty = float(np.mean(robust((width - target) * np.array([1., .40]))))
            errors.append(penalty)
            rows.append({"span": [a / height, b / height], "width_depth_error": ((width - target)/height).tolist(),
                         "area_proxy_error": float(np.pi / 4 * (np.prod(width) - np.prod(target)) / height**2),
                         "center_error": ((xy - center)/height).tolist(),
                         "target_extents": (target/height).tolist(), "fitted_extents": (width/height).tolist()})
        volume = float(np.mean(errors)) if errors else 0.
        per_region[region.name] = {"surface": float(surface), "sections": volume, "profiles": rows,
                                   "mean_matched_distance_over_height": float(np.average(dist, weights=region.weights[near]) / height)}
    return {key: float(np.mean([row[key] for row in per_region.values()])) for key in ("surface", "sections")}, per_region


def transverse_crossings(vertices, triangles, checkpoint):
    points = vertices[triangles]
    areas = np.linalg.norm(np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0]), axis=1)
    keep = areas > 1e-9
    indices = np.flatnonzero(keep)
    geometry = points[keep]
    checkpoint()
    pairs = triangle_contact_pairs(geometry, geometry, self_query=True, epsilon=1e-9,
                                   vertex_ids=triangles[keep])
    crossings = {(int(indices[a]), int(indices[b])) for a, b, contact in pairs if contact == "crossing"}
    checkpoint()
    return crossings


def quality(vertices, triangles):
    edges = np.stack((vertices[triangles[:, 1]] - vertices[triangles[:, 0]],
                      vertices[triangles[:, 2]] - vertices[triangles[:, 0]]), axis=1)
    normals = np.cross(edges[:, 0], edges[:, 1])
    area = np.linalg.norm(normals, axis=1)
    normals /= np.maximum(area[:, None], 1e-12)
    edges = np.sort(triangles[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    _, inv, counts = np.unique(edges, axis=0, return_inverse=True, return_counts=True)
    faces = np.repeat(np.arange(len(triangles)), 3)[np.argsort(inv, kind="stable")]
    starts = np.cumsum(counts) - counts
    shared = starts[counts == 2]
    variation = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", normals[faces[shared]],
                                                       normals[faces[shared + 1]]), -1, 1)))
    return {"edge_normal_angle_median_deg": float(np.median(variation)),
            "edge_normal_angle_p95_deg": float(np.quantile(variation, .95)),
            "nonmanifold_edge_count": int((counts > 2).sum()), "degenerate_faces": int((area < 1e-12).sum())}


def local_displacement(triangles, size, ids, residual, weights):
    """Screened Laplacian on displacement, with a fixed unobserved region."""
    edges = np.unique(np.sort(triangles[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1), axis=0)
    # Hold the unobserved vertices fixed, including transition boundaries.
    i, j = edges.T
    adjacency = coo_matrix((np.ones(len(i) * 2), (np.r_[i, j], np.r_[j, i])), shape=(size, size)).tocsr()
    degree = np.asarray(adjacency.sum(axis=1)).ravel()[ids]
    system = diags(degree + 3 + weights) - adjacency[ids][:, ids]
    return spsolve(system.tocsc(), residual * weights[:, None])


def fit(body, basis, alignment, reference, ref_faces, registration, quads, silhouette, checkpoint,
        *, confidence=True, volume_weight=.30, canonical_proxy=False):
    """Fit native controls then test guarded coarse and fine G6 fields."""
    stage_started = perf_counter()
    rig_skin = packed_skin(body)
    neutral = basis.evaluate({})
    ids = np.unique(quads)
    height = float(np.ptp(neutral[ids, 1]))
    triangles = np.concatenate((quads[:, [0, 1, 2]], quads[:, [0, 2, 3]]))
    labels = regions_for(body, neutral)
    torso = np.flatnonzero(np.isin(labels, ("chest", "waist", "rib_cage", "abdomen", "upper_torso")))
    if len(torso) < 30:
        raise ValueError("MakeHuman torso markers are unavailable.")
    posed = pose(body, neutral, alignment, rig_skin)
    samples, axes, registration_info = registration(reference, posed, torso)
    field_samples, field_pose = samples, posed @ axes.T
    if canonical_proxy:
        # Alternative B for the ablation only. Assign each raw sample to a
        # nearby posed template anchor, then unfold it through that skin map.
        distance, nearest = cKDTree(field_pose[ids]).query(samples)
        anchors = ids[nearest]
        _, linear = pose(body, neutral, alignment, rig_skin, rotations=True)
        acceptable = (np.linalg.det(linear[anchors]) > .30) & (distance < .11 * height)
        matrices = linear[anchors].copy()
        matrices[~acceptable] = np.eye(3)
        delta = (samples - field_pose[anchors]) @ axes
        field_samples = neutral[anchors] + np.linalg.solve(matrices, delta[..., None])[..., 0]
        field_samples[~acceptable] = neutral[anchors[~acceptable]] + 3 * height
        field_pose = neutral
    regions, coverage = build_regions(labels, ids, field_pose, field_samples, ref_faces, height, confidence=confidence)

    timing = {"regional_registration_and_evidence": perf_counter() - stage_started}
    stage_started = perf_counter()

    def geometry(points):
        return pose(body, points, alignment, rig_skin)

    def objective(points, parameters):
        checkpoint()
        posed_ = geometry(points)
        scores, details = loss(regions, points if canonical_proxy else posed_ @ axes.T, height)
        outline, iou = silhouette(posed_)
        prior = float(np.mean([(value - basis.initial[key])**2 for key, value in parameters.items()]))
        scores.update(silhouette=float(outline), photo_iou=float(iou), prior=prior)
        scores["total"] = scores["surface"] + volume_weight * scores["sections"] + .17 * outline + .04 * prior
        return float(scores["total"]), scores, details, posed_

    def transfer_score(points, parameters):
        return objective(points, parameters)[0]

    seed = basis.initial.copy()
    initial_score = objective(neutral, seed)
    globals_ = [key for key in basis.globals if key != "Height"]
    candidates = [seed | {"Gender": x, "Age": .50} for x in (.25, .75)]
    def score(p):
        return transfer_score(basis.evaluate(p), p)

    candidates = [bounded_parameter_sweep(basis, p, globals_, (.20,), score) for p in candidates]
    parameters = min(candidates, key=score)
    parameters = bounded_parameter_sweep(basis, parameters, basis.regional, (.20, .09), score)
    native = basis.evaluate(parameters)
    validate_rebind(body, native)
    highest = objective(native, parameters)
    timing["native_modifier_search"] = perf_counter() - stage_started
    stage_started = perf_counter()
    selected, selected_score = native, highest
    # Retain contacts that predate FFD as diagnostics and forbid new transverse
    # crossing pairs during accepted deformation. Existing pose contact is not edited.
    neutral_contacts = transverse_crossings(native, triangles, checkpoint)
    posed_contacts = transverse_crossings(highest[3], triangles, checkpoint)
    initial_crossing_count = [len(neutral_contacts), len(posed_contacts)]
    stages = {"initial": neutral, "native": native}
    reports = {"initial": initial_score[1], "native": highest[1]}
    fields = []
    for dims in ((4, 5, 3), (6, 8, 4)):
        lattice = Lattice(selected, dims)
        posed, linear = pose(body, selected, alignment, rig_skin, rotations=True)
        indices, residual, weights = matches(regions, selected if canonical_proxy else posed @ axes.T, height)
        safe = np.linalg.det(linear[indices]) > .30
        indices, residual, weights = indices[safe], residual[safe], weights[safe]
        report = {"dimensions": list(dims), "correspondences": len(indices), "selected_step": 0.,
                  "rejected_crossing_steps": []}
        if len(indices):
            # Undo camera yaw and locally invert blend rotation. Rebind and re-pose
            # every candidate before evaluating it, so this is a search direction only.
            if not canonical_proxy:
                residual = np.linalg.solve(linear[indices], (residual @ axes)[..., None])[..., 0]
            controls = lattice.solve(indices, residual, weights * 55)
            widest = np.linalg.norm(controls, axis=1).max()
            controls *= min(1., height * .028 / max(widest, 1e-8))
            for step in (1., .5, .25, .125):
                determinant = lattice.min_determinant(controls * step)
                if determinant < .45:
                    continue
                candidate = selected + lattice.basis @ (controls * step)
                try:
                    validate_rebind(body, candidate)
                    validate_pose(body, candidate, geometry(candidate))
                except ValueError:
                    continue
                trial = objective(candidate, parameters)
                if trial[0] < selected_score[0] - 1e-5 and trial[1]["photo_iou"] >= highest[1]["photo_iou"] - .035:
                    neutral_trial = transverse_crossings(candidate, triangles, checkpoint)
                    posed_trial = transverse_crossings(trial[3], triangles, checkpoint)
                    if neutral_trial - neutral_contacts or posed_trial - posed_contacts:
                        report["rejected_crossing_steps"].append(step)
                        continue
                    neutral_contacts, posed_contacts = neutral_trial, posed_trial
                    selected, selected_score = candidate, trial
                    report.update(selected_step=step, minimum_sampled_jacobian=determinant)
                    break
        fields.append(report)
        stages[f"ffd_{dims[0]}"] = selected
        reports[f"ffd_{dims[0]}"] = selected_score[1]
    timing["guarded_volumetric_ffd"] = perf_counter() - stage_started
    stage_started = perf_counter()
    posed, linear = pose(body, selected, alignment, rig_skin, rotations=True)
    indices, residual, weights = matches(regions, selected if canonical_proxy else posed @ axes.T, height)
    safe = np.linalg.det(linear[indices]) > .30
    indices, residual, weights = indices[safe], residual[safe], weights[safe]
    refinement = {"admitted": False, "reason": "insufficient local support"}
    if len(indices):
        if not canonical_proxy:
            residual = np.linalg.solve(linear[indices], (residual @ axes)[..., None])[..., 0]
        proposal = local_displacement(triangles, len(selected), indices, residual, weights * 20)
        magnitude = np.linalg.norm(proposal, axis=1)
        proposal *= min(1., height * .004 / max(float(magnitude.max()), 1e-8))
        candidate = selected.copy()
        candidate[indices] += proposal
        trial = objective(candidate, parameters)
        refinement["reason"] = "objective, volume or roughness gate"
        old_roughness = quality(selected, triangles)["edge_normal_angle_p95_deg"]
        new_roughness = quality(candidate, triangles)["edge_normal_angle_p95_deg"]
        if (trial[0] < selected_score[0] - 1e-5
                and trial[1]["sections"] <= selected_score[1]["sections"] + .01
                and trial[1]["photo_iou"] >= selected_score[1]["photo_iou"] - .005
                and new_roughness <= old_roughness + .20):
            refinement["reason"] = "structural or crossing gate"
            try:
                validate_rebind(body, candidate)
                validate_pose(body, candidate, trial[3])
                neutral_trial = transverse_crossings(candidate, triangles, checkpoint)
                posed_trial = transverse_crossings(trial[3], triangles, checkpoint)
                if not (neutral_trial - neutral_contacts or posed_trial - posed_contacts):
                    neutral_contacts, posed_contacts = neutral_trial, posed_trial
                    selected, selected_score = candidate, trial
                    refinement = {"admitted": True, "max_displacement_over_height": float(
                        np.linalg.norm(proposal, axis=1).max() / height)}
            except ValueError:
                pass
    stages["local"] = selected
    reports["local"] = selected_score[1]
    result = objective(selected, parameters)
    timing["local_refinement"] = perf_counter() - stage_started
    diagnostics = {"phase_seconds": timing, "pose_transfer_lane": "canonical proxy" if canonical_proxy else "pose template before fitting",
                   "registration": registration_info, "coverage": coverage, "objective": reports,
                   "regions": result[2], "ffd": fields, "local_refinement": refinement, "anatomical_controls": parameters,
                   "transverse_crossings": {"native_canonical": initial_crossing_count[0], "native_target": initial_crossing_count[1],
                                             "final_canonical": len(neutral_contacts), "final_target": len(posed_contacts)},
                   "saturated_controls": [key for key, value in parameters.items()
                                          if key in basis.regional and abs(value) >= .65 - 1e-7
                                          or key in globals_ and (value <= .10 + 1e-7 or value >= .90 - 1e-7)],
                   "final_surface_quality": quality(selected, triangles),
                   "native_surface_quality": quality(reference, ref_faces)}
    return selected, result[3], stages, samples, np.concatenate([r.samples for r in regions]), diagnostics, axes
