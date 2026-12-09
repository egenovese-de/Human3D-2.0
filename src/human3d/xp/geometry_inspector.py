"""Read-only, full-resolution geometry diagnostics. No reconstruction policy."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from scipy import sparse
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from ..triangle_collision import _classify, _plane_section
from ..reconstruction import write_json
from .backend import Cancelled, check_cancel, sha
from .highpoly_mesh import BLOCK, mapped_mesh
from .highpoly_photo import project, rasterize
from .service import verified

REVISION = "geometry-inspector-v2-age-structural"
EVENTS = ("invalid_faces", "degenerate", "duplicate", "boundary", "nonmanifold", "winding")
CONTACT_CODES = {"crossing": 1, "coplanar_overlap": 2, "touching": 3}


def distribution(a):
    a = np.asarray(a)
    a = a[np.isfinite(a)]
    if not len(a):
        return {"count": 0}
    q = np.percentile(a, [0, 25, 50, 75, 95, 99, 100])
    return dict(zip(("min", "p25", "median", "p75", "p95", "p99", "max"), map(float, q)),
                count=len(a))


def structural(vertices, faces, cancel, progress=lambda _: None):
    n, m = len(vertices), len(faces)
    if vertices.ndim != 2 or vertices.shape[1] != 3 or faces.ndim != 2 or faces.shape[1] != 3:
        raise ValueError("Expected triangular geometry.")
    finite = np.isfinite(vertices).all(axis=1)
    index_valid = (faces >= 0).all(axis=1) & (faces < n).all(axis=1)
    valid = index_valid.copy()
    valid[valid] = finite[faces[valid]].all(axis=1)
    ids = np.flatnonzero(valid)
    f = faces[ids].astype(np.int64)
    used = np.zeros(n, bool)
    used[faces[index_valid].ravel()] = True
    component_used = np.zeros(n, bool)
    component_used[f.ravel()] = True
    arrays = dict(invalid_vertices=~finite, unreferenced_vertices=~used, invalid_faces=~valid,
                  invalid_vertex_references=~index_valid)
    area = np.full(m, np.nan, np.float64)
    aspect = area.copy()
    lengths = np.full((m, 3), np.nan, np.float64)
    normals = np.zeros((m, 3), np.float64)
    repeated = np.zeros(m, bool)
    for start in range(0, len(f), BLOCK):
        check_cancel(cancel)
        end = start + BLOCK
        ids0, face = ids[start:end], f[start:end]
        tri = vertices[face].astype(np.float64)
        edge = np.roll(tri, -1, axis=1) - tri
        le = np.linalg.norm(edge, axis=2)
        normal = np.cross(edge[:, 0], -edge[:, 2])
        twice = np.linalg.norm(normal, axis=1)
        area[ids0] = twice / 2
        lengths[ids0] = le
        aspect[ids0] = np.divide(le.max(axis=1)**2 * np.sqrt(3), 2 * twice,
                                 out=np.full(len(face), np.inf), where=twice > 0)
        normals[ids0] = np.divide(normal, twice[:, None], out=np.zeros_like(normal), where=twice[:, None] > 0)
        repeated[ids0] = (face[:, 0] == face[:, 1]) | (face[:, 1] == face[:, 2]) | (face[:, 2] == face[:, 0])
    arrays.update(area=area, aspect_ratio=aspect, edge_lengths=lengths, degenerate=valid & ((area == 0) | repeated))
    progress("Indexing full-resolution topology")
    check_cancel(cancel)
    _, inverse, counts = np.unique(np.sort(f, axis=1), axis=0, return_inverse=True, return_counts=True)
    duplicate = np.zeros(m, bool)
    duplicate[ids] = counts[inverse] > 1
    arrays["duplicate"] = duplicate
    topo_ids = ids[~repeated[ids]]
    tf = faces[topo_ids].astype(np.int64)
    # Encoded undirected edge keys preserve original vertex IDs. Signed
    # incidence records allow local winding diagnostics without modifying faces.
    first, second = tf.ravel(), np.roll(tf, -1, axis=1).ravel()
    low, high = np.minimum(first, second), np.maximum(first, second)
    if n > 3037000499:
        raise ValueError("Mesh index exceeds int64 edge encoding.")
    keys = low * n + high
    order = np.argsort(keys, kind="stable")
    unique, starts, incidence = np.unique(keys[order], return_index=True, return_counts=True)
    edge_ids = np.column_stack((unique // max(n, 1), unique % max(n, 1))).astype(np.int64)
    incident_faces = np.repeat(topo_ids, 3)[order]
    orientation = (first < second)[order]
    del first, second, low, high, keys, tf, f
    check_cancel(cancel)
    arrays.update(edges=edge_ids, edge_incidence=incidence, incident_faces=incident_faces,
                  edge_starts=starts)
    for name, mask in (("boundary", incidence == 1), ("nonmanifold", incidence > 2)):
        face_mask = np.zeros(m, bool)
        face_mask[incident_faces[np.repeat(mask, incidence)]] = True
        arrays[name] = face_mask
    two = np.flatnonzero(incidence == 2)
    a, b = incident_faces[starts[two]], incident_faces[starts[two] + 1]
    bad = orientation[starts[two]] == orientation[starts[two] + 1]
    winding = np.zeros(m, bool)
    winding[a[bad]] = winding[b[bad]] = True
    arrays["winding"] = winding
    arrays["winding_edges"] = two[bad]
    angle = np.full(len(edge_ids), np.nan, np.float64)
    good = ~(arrays["degenerate"][a] | arrays["degenerate"][b])
    angle[two[good]] = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", normals[a[good]], normals[b[good]]), -1, 1)))
    dihedral = np.zeros(m, np.float64)
    curvature = np.zeros(m, np.float64)
    edge_length = np.linalg.norm(vertices[edge_ids[:, 1]].astype(float) - vertices[edge_ids[:, 0]], axis=1)
    density = np.divide(np.radians(angle[two[good]]), edge_length[two[good]],
                        out=np.zeros(good.sum()), where=edge_length[two[good]] > 0)
    for side in (a[good], b[good]):
        np.maximum.at(dihedral, side, angle[two[good]])
        np.maximum.at(curvature, side, density)
    arrays.update(dihedral_degrees=angle, face_dihedral=dihedral, curvature_density=curvature)
    progress("Computing components and local roughness")
    check_cancel(cancel)
    graph = sparse.coo_matrix((np.ones(len(edge_ids), bool), (edge_ids[:, 0], edge_ids[:, 1])),
                              shape=(n, n)).tocsr()
    graph = graph.maximum(graph.T)
    _, labels = connected_components(graph, directed=False)
    vertex_component = np.full(n, -1, np.int32)
    _, local = np.unique(labels[component_used], return_inverse=True)
    vertex_component[component_used] = local
    face_component = np.full(m, -1, np.int32)
    face_component[ids] = vertex_component[faces[ids, 0]]
    arrays.update(vertex_component=vertex_component, face_component=face_component)
    # Scale-normalized umbrella residual is a roughness descriptor, not a defect flag.
    safe = np.where(finite[:, None], vertices, 0).astype(np.float64)
    degree = np.diff(graph.indptr)
    mean = np.divide(graph @ safe, degree[:, None], out=np.zeros_like(safe), where=degree[:, None] > 0)
    sum_length = np.zeros(n)
    for side in edge_ids.T:
        np.add.at(sum_length, side, edge_length)
    mean_length = np.divide(sum_length, degree, out=np.zeros(n), where=degree > 0)
    roughness = np.divide(np.linalg.norm(safe - mean, axis=1), mean_length,
                          out=np.full(n, np.nan), where=mean_length > 0)
    arrays["roughness"] = roughness
    face_roughness = np.full(m, np.nan)
    face_roughness[ids] = np.max(roughness[faces[ids]], axis=1)
    arrays["face_roughness"] = face_roughness
    size = np.bincount(local) if len(local) else np.array([], int)
    arrays["component_sizes"] = size
    summary = dict(vertices=n, triangles=m, referenced_vertices=int(used.sum()),
                   unreferenced_vertices=int((~used).sum()), invalid_coordinates=int((~finite).sum()),
                   invalid_vertex_references=int((~index_valid).sum()),
                   invalid_vertex_reference_or_coordinate_faces=int((~valid).sum()), components=len(size),
                   largest_component_sizes=sorted(size.tolist(), reverse=True)[:30],
                   open_boundary_edges=int((incidence == 1).sum()), nonmanifold_edges=int((incidence > 2).sum()),
                   duplicate_faces=int(duplicate.sum()), degenerate_triangles=int(arrays["degenerate"].sum()),
                   inconsistent_winding_edges=int(bad.sum()), area=distribution(area), aspect_ratio=distribution(aspect),
                   edge_length=distribution(edge_length), dihedral_degrees=distribution(angle),
                   curvature_density=distribution(curvature), roughness=distribution(roughness))
    suitable = bool(m and len(ids) == m and not any(summary[k] for k in (
        "open_boundary_edges", "nonmanifold_edges", "duplicate_faces", "degenerate_triangles", "inconsistent_winding_edges")))
    summary["closed_oriented_edge_topology"] = suitable
    if suitable:
        volume = 0.
        origin = safe[component_used].mean(axis=0)
        for start in range(0, m, BLOCK):
            check_cancel(cancel)
            tri = vertices[faces[start:start + BLOCK]].astype(float) - origin
            volume += np.einsum("ij,ij->", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6
        summary["signed_volume_unverified"] = float(volume)
        summary["volume_note"] = "Algebraic signed volume only; self-intersection and vertex manifoldness not certified."
    return arrays, summary


def shared_touch_is_ordinary(first, second, shared, normal_a, normal_b, epsilon):
    if len(shared) == 0:
        return False
    # For nonparallel planes, their line sections determine whether contact
    # extends outside the common simplex. For coplanar edge/vertex contacts,
    # nonzero-area overlap is already classified separately.
    line = np.cross(normal_a, normal_b)
    norm = np.linalg.norm(line)
    if norm <= 1e-12:
        # Coplanar zero-area contact: only call it ordinary if no non-shared
        # vertex lies on an edge of the opposite triangle.
        for source, target in ((first, second), (second, first)):
            for point in source:
                if np.any(np.linalg.norm(shared - point, axis=1) <= epsilon):
                    continue
                edge = np.roll(target, -1, axis=0) - target
                length = np.einsum("ij,ij->i", edge, edge)
                t = np.clip(np.einsum("ij,ij->i", point - target, edge) / length, 0, 1)
                if np.any(np.linalg.norm(target + t[:, None] * edge - point, axis=1) <= epsilon):
                    return False
        return True
    line /= norm
    da = (first - second[0]) @ normal_b
    db = (second - first[0]) @ normal_a
    sa, sb = _plane_section(first, da, epsilon), _plane_section(second, db, epsilon)
    if not len(sa) or not len(sb):
        return False
    origin = shared[0]
    a, b, common = (sa - origin) @ line, (sb - origin) @ line, (shared - origin) @ line
    return max(a.min(), b.min()) >= common.min() - epsilon and min(a.max(), b.max()) <= common.max() + epsilon


def self_intersections(vertices, faces, arrays, cancel, progress=lambda _: None):
    """Radius-bucket spatial index + exact triangle tests; full native IDs.

    Bucketing prevents a single very large triangle from inflating every
    query radius. Contacts are streamed in bounded batches. Cancellation
    preserves the completed structural phase and tested-prefix contacts.
    """
    ids = np.flatnonzero(~(arrays["invalid_faces"] | arrays["degenerate"]))
    f = faces[ids]
    tri = vertices[f].astype(np.float64)
    if not len(tri):
        return {"contact_pairs": np.empty((0, 2), np.int64), "contact_kind": np.empty(0, np.uint8),
                "self_intersections": np.zeros(len(faces), bool), "ambiguous_contacts": np.zeros(len(faces), bool)}, {
                    "status": "complete", "tested_faces": 0, "eligible_faces": 0}
    extent = max(float(np.ptp(tri.reshape(-1, 3), axis=0).max()), np.finfo(float).tiny)
    epsilon = extent * 1e-10
    low, high = tri.min(axis=1), tri.max(axis=1)
    center = (low + high) / 2
    radius = np.linalg.norm(high - center, axis=1)
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    buckets = []
    levels = np.floor(np.log2(np.maximum(radius, epsilon))).astype(int)
    for level in np.unique(levels):
        check_cancel(cancel)
        idx = np.flatnonzero(levels == level)
        buckets.append((idx, cKDTree(center[idx]), radius[idx].max()))
    pairs, kinds = [], []
    tested = 0
    status = "complete"
    try:
        for start in range(0, len(tri), 128):
            check_cancel(cancel)
            end = min(start + 128, len(tri))
            if start % 4096 == 0:
                progress(f"Self-intersections: {start:,} / {len(tri):,} eligible triangles")
            nearby = [[] for _ in range(end - start)]
            for idx, tree, r in buckets:
                lists = tree.query_ball_point(center[start:end], radius[start:end] + r + 2 * epsilon)
                for k, candidates in enumerate(lists):
                    if candidates:
                        nearby[k].append(idx[np.asarray(candidates, dtype=int)])
            for i, groups in enumerate(nearby, start):
                check_cancel(cancel)
                if groups:
                    j = np.concatenate(groups)
                    j = j[j > i]
                    j = j[((high[j] >= low[i] - epsilon) & (low[j] <= high[i] + epsilon)).all(axis=1)]
                    # Plane-sided rejection is vectorized before exact narrow phase.
                    da = np.einsum("ijk,ik->ij", tri[i] - tri[j, :1], normals[j])
                    db = (tri[j] - tri[i, 0]) @ normals[i]
                    reject = (da.min(axis=1) > epsilon) | (da.max(axis=1) < -epsilon) | (
                        db.min(axis=1) > epsilon) | (db.max(axis=1) < -epsilon)
                    j = j[~reject]
                    shared_count = (f[j, :, None] == f[i]).any(axis=2).sum(axis=1)
                    # Noncoplanar adjacent triangles sharing an edge can only
                    # meet on that edge. Keep coplanar neighbors for overlap tests.
                    coplanar = (np.abs(da[~reject]).max(axis=1) <= epsilon) & (
                        np.abs(db[~reject]).max(axis=1) <= epsilon)
                    j = j[(shared_count < 2) | coplanar]
                    for k in j:
                        kind = _classify(tri[i], tri[k], normals[i], normals[k], epsilon)
                        if kind is None:
                            continue
                        if kind == "touching":
                            common = np.intersect1d(f[i], f[k])
                            if shared_touch_is_ordinary(tri[i], tri[k], vertices[common], normals[i], normals[k], epsilon):
                                continue
                        pairs.append((int(ids[i]), int(ids[k])))
                        kinds.append(CONTACT_CODES[kind])
                tested = i + 1
    except Cancelled:
        status = "cancelled"
    pairs = np.asarray(pairs, np.int64).reshape(-1, 2)
    kinds = np.asarray(kinds, np.uint8)
    intersect = np.zeros(len(faces), bool)
    ambiguous = intersect.copy()
    intersect[pairs[kinds != 3].ravel()] = True
    ambiguous[pairs[kinds == 3].ravel()] = True
    return dict(contact_pairs=pairs, contact_kind=kinds, self_intersections=intersect, ambiguous_contacts=ambiguous), dict(
        status=status, tested_faces=tested, eligible_faces=len(ids), excluded_invalid_or_degenerate=len(faces)-len(ids),
        crossing_pairs=int((kinds == 1).sum()), coplanar_overlap_pairs=int((kinds == 2).sum()),
        ambiguous_contact_pairs=int((kinds == 3).sum()), numerical_epsilon=epsilon)


def compare_native(before, after, faces, arrays, cancel):
    if before.shape != after.shape:
        raise ValueError("Native vertex cardinality differs.")
    delta = after.astype(np.float64) - before
    magnitude = np.linalg.norm(delta, axis=1)
    edges = arrays["edges"]
    edge_before = np.linalg.norm(before[edges[:, 1]].astype(float) - before[edges[:, 0]], axis=1)
    edge_after = np.linalg.norm(after[edges[:, 1]].astype(float) - after[edges[:, 0]], axis=1)
    ratio = np.divide(edge_after, edge_before, out=np.full(len(edges), np.nan), where=edge_before > 0)
    gradient = np.divide(np.linalg.norm(delta[edges[:, 1]] - delta[edges[:, 0]], axis=1),
                         edge_before, out=np.full(len(edges), np.nan), where=edge_before > 0)
    m = len(faces)
    stretches = np.full((m, 2), np.nan)
    area_ratio = np.full(m, np.nan)
    rotation = area_ratio.copy()
    for start in range(0, m, BLOCK):
        check_cancel(cancel)
        end = min(start + BLOCK, m)
        ids = np.flatnonzero(~arrays["invalid_faces"][start:end]) + start
        a, b = before[faces[ids]].astype(float), after[faces[ids]].astype(float)
        u, v = a[:, 1]-a[:, 0], a[:, 2]-a[:, 0]
        x, y = b[:, 1]-b[:, 0], b[:, 2]-b[:, 0]
        na, nb = np.cross(u, v), np.cross(x, y)
        la, lb = np.linalg.norm(na, axis=1), np.linalg.norm(nb, axis=1)
        good = (la > 0) & np.isfinite(la) & np.isfinite(lb)
        area_ratio[ids[good]] = lb[good] / la[good]
        both = good & (lb > 0)
        rotation[ids[both]] = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", na[both], nb[both]) /
                                                          (la[both]*lb[both]), -1, 1)))
        # Principal stretches of the tangent-plane map; invariant to rigid
        # rotations, unlike the angle between original and modified normals.
        length = np.linalg.norm(u[good], axis=1)
        projection = np.einsum("ij,ij->i", u[good], v[good]) / length
        height = la[good] / length
        col0 = x[good] / length[:, None]
        col1 = (y[good] - projection[:, None]*col0) / height[:, None]
        metric = np.stack((col0, col1), axis=2)
        singular = np.linalg.svd(metric, compute_uv=False)
        stretches[ids[good]] = singular
    face_gradient = np.zeros(m)
    face_stretch = np.full(m, 1.)
    for start in range(0, len(edges), BLOCK):
        check_cancel(cancel)
        stop = min(start+BLOCK, len(edges))
        lo = arrays["edge_starts"][start]
        hi = arrays["edge_starts"][stop] if stop < len(edges) else len(arrays["incident_faces"])
        ids = arrays["incident_faces"][lo:hi]
        np.maximum.at(face_gradient, ids, np.repeat(np.nan_to_num(gradient[start:stop]), arrays["edge_incidence"][start:stop]))
        strain = np.maximum(ratio[start:stop], np.divide(1., ratio[start:stop], out=np.full(stop-start, np.inf), where=ratio[start:stop]>0))
        np.maximum.at(face_stretch, ids, np.repeat(np.nan_to_num(strain, nan=1.), arrays["edge_incidence"][start:stop]))
    face_displacement = np.full(m, np.nan)
    valid = ~arrays["invalid_faces"]
    face_displacement[valid] = magnitude[faces[valid]].max(axis=1)
    return dict(displacement=delta, displacement_magnitude=magnitude, face_displacement=face_displacement,
                edge_length_before=edge_before, edge_length_after=edge_after, edge_ratio=ratio, edge_displacement_gradient=gradient,
                face_gradient=face_gradient, face_stretch=face_stretch, area_ratio=area_ratio,
                principal_stretches=stretches, normal_rotation_degrees=rotation), dict(
        comparison="verified native identity", displacement=distribution(magnitude), edge_ratio=distribution(ratio),
        edge_displacement_gradient=distribution(gradient), area_ratio=distribution(area_ratio),
        principal_stretches=distribution(stretches), normal_rotation_degrees=distribution(rotation),
        orientation_note="Normal rotation is not a triangle inversion test.")


def is_native(result):
    info, d = result.metadata, result.metadata.get("diagnostics", {})
    return info.get("stage") == "Raw HighPoly" or (
        d.get("surface_application_method") in ("blender_shrinkwrap","anatomical_guidance") and d.get("processing_stage") in
        ("Final SuperMesh", "AGE volumetric field surface", "Native mesh before surface application", "Native mesh after surface application",
         "Native mesh after transition reconciliation", "Native surface after Shrinkwrap (before transitions)"))


def local_native_ids(result):
    name=next((key for key in result.metadata["artifacts"] if key=="native-vertex-proposal.npz"
               or key.startswith("age-observation-")),None)
    if name is None:
        return None
    with np.load(verified(result, name), allow_pickle=False) as data:
        return data["local_mesh_native_vertex_ids"]


def raw_ancestor(result, lookup):
    seen = set()
    while result is not None and result.id not in seen:
        seen.add(result.id)
        if result.metadata.get("stage") == "Raw HighPoly":
            return result.id
        d = result.metadata.get("diagnostics", {})
        result = lookup.get(d.get("reference_result") or result.metadata.get("parent"))
    return None


def is_chart(result):
    return result.metadata.get("diagnostics", {}).get("processing_stage") in (
        "Independent photographic surface", "Registered surface")


def chart_comparison(result, vertices, faces, reference, rv, rf, arrays, cancel):
    """Directed camera-ray depth comparison, only on absolutely placed chart samples."""
    d = result.metadata["diagnostics"]
    registration = d.get("registration")
    camera = np.asarray(vertices, float)
    native = np.asarray(rv, float)
    if isinstance(registration, dict):
        rotation, scale, offset = np.asarray(registration["rotation"]), registration["scale"], np.asarray(registration["translation"])
        native = native @ rotation.T * scale + offset
        if d["processing_stage"] == "Registered surface":
            camera = camera @ rotation.T * scale + offset
    elif registration != "target identity":
        raise ValueError("No verifiable source-camera registration for this chart.")
    size = d["surface_resolution"]
    name = d.get("evidence_cache")
    if not name or Path(name).name != name:
        return {}, {"comparison":"unavailable","reason":"No valid absolute chart sample provenance."}
    cache = result.directory.parent.parent / "postxp-cache" / name
    if not cache.is_file():
        return {}, {"comparison":"unavailable","reason":"Absolute chart sample provenance is missing."}
    with np.load(cache, allow_pickle=False) as data:
        absolute = data["absolute"]
    if absolute.shape != (size,size):
        return {}, {"comparison":"unavailable","reason":"Chart cache raster does not match artifact metadata."}
    xy = np.full((len(camera),2), -1, np.int64)
    finite = np.isfinite(camera).all(axis=1)
    xy[finite] = np.rint(project(camera[finite], size)).astype(np.int64)
    in_frame = ((xy >= 0) & (xy < size)).all(axis=1)
    sampled = np.flatnonzero(in_frame & finite & ~arrays["unreferenced_vertices"])
    x, y = xy[sampled].T
    valid_reference = (rf >= 0).all(axis=1) & (rf < len(native)).all(axis=1)
    valid_reference[valid_reference] = np.isfinite(native[rf[valid_reference]]).all(axis=(1,2))
    front = rasterize(native, rf[valid_reference], size, cancel)
    valid = absolute[y, x] & np.isfinite(front[y, x])
    ids = sampled[valid]
    depth = np.full(len(vertices), np.nan)
    depth[ids] = camera[ids, 2] - front[y[valid], x[valid]]
    face_distance = np.full(len(faces), np.nan)
    valid_faces = ~arrays["invalid_faces"]
    face_distance[valid_faces] = np.max(np.abs(depth[faces[valid_faces]]), axis=1)
    return dict(ray_depth_difference=depth, face_ray_distance=face_distance), dict(
        comparison="directed source-camera raster depth; not Euclidean nearest surface",
        observed_samples=len(ids), referenced_chart_vertices=int((~arrays["unreferenced_vertices"]).sum()),
        ray_depth_difference=distribution(depth), note="Only absolute chart samples with a native front-depth hit.")


def artifact_identity(result):
    d = result.metadata.get("diagnostics", {})
    return dict(id=result.id, attempt=result.metadata.get("attempt"), stage=d.get("processing_stage", result.metadata["stage"]),
                source_photo=d.get("source_photo", result.metadata["request"]["photos"]["photos"][0]["name"]),
                source_region=d.get("region"), geometry_frame=d.get("geometry_frame"),
                registration=d.get("registration"), evidence_cache=d.get("evidence_cache"),
                settings=result.metadata.get("settings"),
                postxp_settings=d.get("postxp_settings"), chart_settings={k:d[k] for k in (
                    "configuration","surface_resolution","depth_reference_weight","depth_filter",
                    "native_depth_interval_connectivity","surface_application_method","surface_application_revision") if k in d},
                geometry={k:result.metadata["artifacts"][k]["sha256"] for k in ("vertices.npy","faces.npy")})


def persist(folder, phase, arrays, summary, identity):
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".inspection-", dir=folder) as temp:
        path = Path(temp)
        np.savez_compressed(path / "arrays.npz", **arrays)
        write_json(path / "summary.json", dict(identity=identity, summary=summary, arrays_sha256=sha(path/"arrays.npz")))
        os.replace(path/"arrays.npz", folder/f"{phase}.npz")
        os.replace(path/"summary.json", folder/f"{phase}.json")


def load_phase(folder, phase, identity):
    report, data = folder/f"{phase}.json", folder/f"{phase}.npz"
    if not report.is_file() or not data.is_file():
        return None
    try:
        info = json.loads(report.read_text(encoding="utf-8"))
        if info["identity"] != identity or info["arrays_sha256"] != sha(data):
            return None
        with np.load(data, allow_pickle=False) as contents:
            arrays = {key: contents[key] for key in contents.files}
        return arrays, info["summary"]
    except (OSError, ValueError, KeyError):
        return None


def phase_location(result):
    identity = json.loads(json.dumps(dict(revision=REVISION, artifact=artifact_identity(result))))
    key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    return identity, result.directory / "geometry-inspector" / key


def stage_trace(result, results, structure, cancel):
    """Earliest observed presence among inspected full native stages, not causal inference."""
    lookup = {r.id:r for r in results}
    lookup[result.id] = result
    root = raw_ancestor(result, lookup)
    if not is_native(result) or root is None:
        return {}, {}
    same_faces = result.metadata["artifacts"]["faces.npy"]["sha256"]
    attempt = result.metadata.get("attempt")
    related = [r for r in lookup.values() if r.id != result.id and is_native(r)
               and (r.id == root or (r.metadata.get("attempt") == attempt
                   and r.metadata["finished_at"] <= result.metadata["finished_at"]))
               and r.metadata["artifacts"]["faces.npy"]["sha256"] == same_faces
               and raw_ancestor(r,lookup) == root]
    related.sort(key=lambda r:(r.id != root,r.metadata["finished_at"],r.id))
    seen = set()
    chain = []
    for r in related:
        key = r.metadata["artifacts"]["vertices.npy"]["sha256"]
        if key not in seen:
            chain.append(r)
            seen.add(key)
    chain.append(result)
    if len(chain) < 2:
        return {}, {}
    first = {event: np.full(len(structure[event]), -1, np.int32) for event in EVENTS}
    complete_prefix = True
    stages = []
    for i,r in enumerate(chain):
        check_cancel(cancel)
        phase_identity, folder = phase_location(r)
        masks = structure if r.id == result.id else None
        if masks is None:
            report, data = folder/"structural.json", folder/"structural.npz"
            if report.is_file() and data.is_file():
                info = json.loads(report.read_text(encoding="utf-8"))
                if info["identity"] == phase_identity and info["arrays_sha256"] == sha(data,cancel):
                    with np.load(data,allow_pickle=False) as contents:
                        masks = {event:contents[event] for event in EVENTS}
        stages.append(dict(id=r.id,stage=r.metadata["stage"],analyzed=masks is not None))
        if masks is None:
            complete_prefix = False
            continue
        for event in EVENTS:
            candidate = structure[event] & masks[event] & (first[event] < 0)
            first[event][candidate] = i
    return {"first_observed_"+event: values for event,values in first.items()}, dict(
        stages=stages, complete_analyzed_chain=complete_prefix,
        note="Earliest observed presence among inspected full native stages. Missing analyses or historical stages prevent definitive first-stage attribution.")


def inspect_artifact(result, reference, results, cancel, progress=lambda _: None, *, intersections=False):
    """Persist independently completed phases, preserving cancellation evidence."""
    identity, folder = phase_location(result)
    summaries, arrays = {}, {}
    comparison_identity = None
    comparison_folder = None
    try:
        with mapped_mesh(result) as (vertices, faces):
            progress("Inspecting full-resolution geometry")
            loaded = load_phase(folder, "structural", identity)
            if loaded is None:
                structure, summary = structural(vertices, faces, cancel, progress)
                summary["open_surface_note"] = "Open boundaries are expected for photographic charts and regional excerpts."
                persist(folder, "structural", structure, summary, identity)
            else:
                structure, summary = loaded
            arrays.update(structure)
            summaries["structural"] = summary
            check_cancel(cancel)
            provenance_name = next((name for name in result.metadata["artifacts"]
                                    if name in ("postxp-face-provenance.npz","age-volumetric-field.npz")
                                       or name.startswith("native-vertex-provenance")), None)
            if provenance_name:
                with np.load(verified(result, provenance_name), allow_pickle=False) as data:
                    for name in ("vertex_source", "vertex_kind", "direct_observation_owner", "transition_owner",
                                 "proposed_displacement", "applied_displacement", "application_weights",
                                 "anatomical_group", "observation_weight", "anatomical_displacement_components",
                                 "volumetric_displacement","residual_displacement",
                                 "anatomical_bone_support","anatomical_muscle_support"):
                        if name in data and len(data[name]) == len(vertices):
                            arrays[name] = data[name]
                    if "final_face_source" in data and len(data["final_face_source"]) == len(faces):
                        arrays["observation_owner"] = data["final_face_source"]
                    elif "vertex_source" in arrays:
                        owner = np.full(len(faces), -1, np.int32)
                        valid = ~structure["invalid_faces"]
                        owner[valid] = arrays["vertex_source"][faces[valid]].max(axis=1)
                        arrays["observation_owner"] = owner
                    if "anatomical_group" in arrays:
                        owner=np.full(len(faces),-1,np.int32)
                        valid=~structure["invalid_faces"]
                        owner[valid]=arrays["anatomical_group"][faces[valid,0]]
                        arrays["anatomical_domain"]=owner
                    if "vertex_kind" in arrays:
                        kind=np.full(len(faces),-1,np.int32)
                        valid=~structure["invalid_faces"]
                        kind[valid]=arrays["vertex_kind"][faces[valid]].max(axis=1)
                        arrays["geometry_provenance"]=kind
                    for support in ("anatomical_bone_support","anatomical_muscle_support"):
                        if support in arrays:
                            valid=~structure["invalid_faces"]
                            values=np.full(len(faces),np.nan)
                            values[valid]=arrays[support][faces[valid]].mean(axis=1)
                            arrays["face_"+support]=values
                    if "anatomical_displacement_components" in arrays:
                        valid=~structure["invalid_faces"]
                        for axis,name in enumerate(("longitudinal","radial","tangential")):
                            values=np.full(len(faces),np.nan)
                            values[valid]=arrays["anatomical_displacement_components"][faces[valid],axis].mean(axis=1)
                            arrays["age_"+name]=values
            elif "native-vertex-proposal.npz" in result.metadata["artifacts"]:
                with np.load(verified(result, "native-vertex-proposal.npz"), allow_pickle=False) as data:
                    arrays["native_vertex_ids"] = data["local_mesh_native_vertex_ids"]
                    arrays["proposed_native_ids"] = data["native_vertex_ids"]
                    arrays["proposed_displacement"] = data["proposed_displacement"]
            if reference is not None:
                comparison_identity = {**identity, "reference":artifact_identity(reference)}
                chart_cache_name = result.metadata["diagnostics"].get("evidence_cache")
                if is_chart(result) and is_native(reference) and chart_cache_name and Path(chart_cache_name).name == chart_cache_name:
                    cache = result.directory.parent.parent / "postxp-cache" / chart_cache_name
                    comparison_identity["chart_evidence_sha256"] = sha(cache, cancel) if cache.is_file() else None
                comparison_identity = json.loads(json.dumps(comparison_identity))
                comp_key = sha256(json.dumps(comparison_identity, sort_keys=True).encode()).hexdigest()[:24]
                comparison_folder = folder / comp_key
                loaded = load_phase(comparison_folder, "comparison", comparison_identity)
                if loaded is not None:
                    # Even a cached comparison depends on verified reference bytes.
                    verified(reference, "vertices.npy")
                    verified(reference, "faces.npy")
                if loaded is None:
                    progress("Comparing related geometry stages")
                    lookup = {r.id:r for r in results}
                    lookup.update({result.id:result, reference.id:reference})
                    root = raw_ancestor(result, lookup)
                    local_ids = local_native_ids(result)
                    with mapped_mesh(reference) as (rv, rf):
                        if is_native(result) and is_native(reference) and root is not None and root == raw_ancestor(reference, lookup) and vertices.shape == rv.shape and np.array_equal(faces,rf):
                            comp, report = compare_native(rv, vertices, faces, structure, cancel)
                            other, _ = structural(rv, rf, cancel, progress)
                            comp["curvature_change"] = structure["curvature_density"] - other["curvature_density"]
                            comp["dihedral_change"] = structure["face_dihedral"] - other["face_dihedral"]
                            for event in EVENTS:
                                comp["introduced_"+event] = structure[event] & ~other[event]
                                comp["resolved_"+event] = other[event] & ~structure[event]
                            report["introduced_events"] = {event:int(comp["introduced_"+event].sum()) for event in EVENTS}
                            report["attribution_note"] = "Exact face identity relative to selected reference, not necessarily first stage."
                        elif (local_ids is not None and is_native(reference)
                              and root is not None and root == raw_ancestor(reference, lookup)):
                            native_ids = local_ids
                            if len(native_ids) != len(vertices) or np.any(native_ids < 0) or np.any(native_ids >= len(rv)):
                                raise ValueError("Invalid persisted native vertex provenance.")
                            # Validate exact face identity, not only local cardinality.
                            if structure["invalid_faces"].any():
                                raise ValueError("Cannot establish exact native face identity with invalid references.")
                            native_faces = native_ids[faces]
                            # Preserve winding in the identity check, and reject
                            # unavailable or ambiguous historical associations.
                            dtype = np.dtype([("a","i8"),("b","i8"),("c","i8")])
                            full_keys = np.ascontiguousarray(rf, dtype=np.int64).view(dtype).ravel()
                            local_keys = np.ascontiguousarray(native_faces, dtype=np.int64).view(dtype).ravel()
                            order = np.argsort(full_keys)
                            pos = np.searchsorted(full_keys[order], local_keys)
                            if np.any(pos >= len(order)) or not np.array_equal(full_keys[order[pos]], local_keys):
                                raise ValueError("Local projection faces do not match reference face identity.")
                            comp, report = compare_native(rv[native_ids], vertices, faces, structure, cancel)
                            comp["reference_native_face_ids"] = order[pos]
                            comp["native_vertex_ids"] = native_ids
                            report["comparison"] = "verified local native identity; boundary events not comparable to full body"
                        elif (is_chart(result) and is_chart(reference) and root is not None
                              and root == raw_ancestor(reference,lookup)
                              and result.metadata["diagnostics"].get("evidence_cache")
                              and result.metadata["diagnostics"].get("evidence_cache") == reference.metadata["diagnostics"].get("evidence_cache")
                              and np.array_equal(faces,rf) and vertices.shape == rv.shape):
                            def target_frame(r, points):
                                info = r.metadata["diagnostics"]
                                transform = info.get("registration")
                                if isinstance(transform, dict) and info["processing_stage"] == "Independent photographic surface":
                                    return ((points - np.asarray(transform["translation"])) / transform["scale"]) @ np.asarray(transform["rotation"])
                                return points
                            difference = target_frame(result,vertices).astype(float)-target_frame(reference,rv)
                            distance = np.linalg.norm(difference,axis=1)
                            comp = dict(displacement=difference, displacement_magnitude=distance,
                                        face_displacement=distance[faces].max(axis=1))
                            report = dict(comparison="same cached photographic chart in target frame",
                                          displacement=distribution(distance),
                                          note="Coordinate consistency check, not registration accuracy.")
                        elif is_chart(result) and is_native(reference) and root is not None and root == raw_ancestor(reference,lookup):
                            comp, report = chart_comparison(result, vertices, faces, reference, rv, rf, structure, cancel)
                        else:
                            comp, report = {}, {"comparison":"unavailable", "reason":"No established shared identity or chart-to-native camera correspondence. Select a related chart as analyzed artifact."}
                    if comp:
                        persist(comparison_folder, "comparison", comp, report, comparison_identity)
                else:
                    comp, report = loaded
                arrays.update(comp)
                summaries["comparison"] = report
            trace, trace_report = stage_trace(result, results, structure, cancel)
            if trace:
                arrays.update(trace)
                summaries["stage_trace"] = trace_report
                persist(folder, "stage-trace", trace, trace_report, identity)
            if intersections:
                loaded = load_phase(folder, "intersections", identity)
                if loaded is None or loaded[1]["status"] != "complete":
                    contacts, report = self_intersections(vertices, faces, structure, cancel, progress)
                    persist(folder, "intersections", contacts, report, identity)
                else:
                    contacts, report = loaded
                arrays.update(contacts)
                summaries["intersections"] = report
                check_cancel(cancel)
                if reference is not None and summaries.get("comparison", {}).get("comparison") == "verified native identity":
                    ref_identity, ref_folder = phase_location(reference)
                    loaded = load_phase(ref_folder, "intersections", ref_identity)
                    if loaded is None or loaded[1]["status"] != "complete":
                        progress("Inspecting self-intersections in the reference artifact")
                        with mapped_mesh(reference) as (rv, rf):
                            prior = load_phase(ref_folder, "structural", ref_identity)
                            if prior is None:
                                prior = structural(rv, rf, cancel, progress)
                                persist(ref_folder, "structural", prior[0], prior[1], ref_identity)
                            old_contacts, old_report = self_intersections(rv, rf, prior[0], cancel, progress)
                            persist(ref_folder, "intersections", old_contacts, old_report, ref_identity)
                    else:
                        old_contacts, old_report = loaded
                    check_cancel(cancel)
                    current = contacts["contact_pairs"][contacts["contact_kind"] != 3]
                    previous = old_contacts["contact_pairs"][old_contacts["contact_kind"] != 3]
                    def difference(a,b):
                        dtype = np.dtype([("a","i8"),("b","i8")])
                        return ~np.isin(np.ascontiguousarray(a,dtype=np.int64).view(dtype).ravel(),
                                        np.ascontiguousarray(b,dtype=np.int64).view(dtype).ravel())
                    new = current[difference(current,previous)]
                    resolved = previous[difference(previous,current)]
                    mask = np.zeros(len(faces),bool)
                    mask[new.ravel()] = True
                    change = dict(introduced_self_intersections=mask, introduced_contact_pairs=new,
                                  resolved_contact_pairs=resolved)
                    report = dict(introduced_pairs=len(new), resolved_pairs=len(resolved),
                                  note="Exact pair changes versus selected reference; no causal claim across skipped stages.")
                    arrays.update(change)
                    summaries["intersection_comparison"] = report
                    persist(comparison_folder, "intersection-comparison", change, report, comparison_identity)
    except Cancelled:
        summaries["status"] = "cancelled"
    else:
        summaries["status"] = "complete"
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder/"last-analysis.json", dict(identity=identity, reference=comparison_identity, summary=summaries))
    return arrays, summaries, folder
