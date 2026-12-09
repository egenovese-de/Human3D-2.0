"""Opt-in, cache-only Architecture C independent-chart integrity audit.

Uses production integration and triangulation primitives; never calls inference,
registration, trimming, stitching, or the production reconstruction entry point.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter
from uuid import uuid4

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage, sparse
from scipy.sparse.csgraph import connected_components

from ..originals import OriginalStore
from ..project import Photo
from ..reconstruction import write_json
from .backend import check_cancel, sha
from .highpoly import HighPolyService, RAW as RAW_STAGE
from .highpoly_mesh import mapped_mesh
from .highpoly_photo import project, resized
from .highpoly_settings import HighPolySettings
from .postxp import PostXPSettings, integrate, normal_system, registered_normals, triangulate
from .postxp_artifacts import ArtifactCatalog, FULL, RAW
from .postxp_evidence import CACHE_VERSION
from .postxp_fusion import low_frequency
from .postxp_replace import layers
from .service import verified

A_STAGE = "Integrity audit A - current connectivity"
B_STAGE = "Integrity audit B - interval restriction disabled"
# Rejection codes are independent of the explanatory depth flags.
EDGE_CODES = {"outside_domain": 1, "invalid_normal": 2, "interval_disjoint": 4,
              "zero_coupling": 8, "missing_front": 16, "missing_secondary": 32,
              "nonfinite_comparison": 64, "reversed_interval": 128, "degenerate_interval": 256}
TRIANGLE_CODES = {"missing_corner": 1, "rejected_cardinal_edge": 2}


def normal_domain(normals, size):
    length = np.linalg.norm(normals, axis=2)
    normals = normals.copy()
    normals[~(np.isfinite(length) & (length > 0))] = 0
    normals = resized(normals, size)
    return normals, np.linalg.norm(normals, axis=2) > 0


def edge_maps(matrix, ids, domain, valid, front, rear, observed, use_intervals):
    result = {}
    first = np.where(observed, front, np.inf)
    second = np.where(observed, rear, -np.inf)
    for direction, l, r in (("horizontal", np.s_[:, :-1], np.s_[:, 1:]),
                            ("vertical", np.s_[:-1, :], np.s_[1:, :])):
        possible = (ids[l] >= 0) & (ids[r] >= 0)
        overlap = (first[l] >= second[r]) & (first[r] >= second[l])
        allowed = np.zeros(possible.shape, bool)
        if possible.any():
            allowed[possible] = np.asarray(matrix[ids[l][possible], ids[r][possible]]).ravel() < 0
        reasons = np.zeros(possible.shape, np.uint16)
        reasons[~(domain[l] & domain[r])] |= EDGE_CODES["outside_domain"]
        reasons[domain[l] & domain[r] & ~(valid[l] & valid[r])] |= EDGE_CODES["invalid_normal"]
        if use_intervals:
            reasons[possible & ~overlap] |= EDGE_CODES["interval_disjoint"]
        reasons[possible & ((not use_intervals) | overlap) & ~allowed] |= EDGE_CODES["zero_coupling"]
        reasons[possible & ~(np.isfinite(front[l]) & np.isfinite(front[r]))] |= EDGE_CODES["missing_front"]
        reasons[possible & ~(np.isfinite(rear[l]) & np.isfinite(rear[r]))] |= EDGE_CODES["missing_secondary"]
        finite = np.isfinite(first[l]) & np.isfinite(first[r]) & np.isfinite(second[l]) & np.isfinite(second[r])
        reasons[possible & ~finite] |= EDGE_CODES["nonfinite_comparison"]
        reasons[possible & ((front[l] < rear[l]) | (front[r] < rear[r]))] |= EDGE_CODES["reversed_interval"]
        degenerate = ((np.isfinite(front[l]) & (front[l] == rear[l])) |
                      (np.isfinite(front[r]) & (front[r] == rear[r])))
        reasons[possible & degenerate] |= EDGE_CODES["degenerate_interval"]
        gap = np.full(possible.shape, np.nan, np.float32)
        known = possible & finite
        gap[known] = np.maximum(0, np.maximum(second[l][known] - first[r][known],
                                               second[r][known] - first[l][known]))
        result[direction + "_eligible"] = allowed
        result[direction + "_reasons"] = reasons
        result[direction + "_native_interval_gap"] = gap
    return result


def triangle_maps(ids, horizontal, vertical):
    nw, ne, sw, se = ids[:-1, :-1], ids[:-1, 1:], ids[1:, :-1], ids[1:, 1:]
    alternate = (nw < 0) | (se < 0)
    missing1 = (nw < 0) | (sw < 0) | (np.where(alternate, ne, se) < 0)
    missing2 = ((np.where(alternate, ne, nw) < 0) |
                (np.where(alternate, sw, se) < 0) | (np.where(alternate, se, ne) < 0))
    allowed1 = vertical[:, :-1] & np.where(alternate, horizontal[:-1], horizontal[1:])
    allowed2 = vertical[:, 1:] & np.where(alternate, horizontal[1:], horizontal[:-1])
    reasons = np.stack((np.where(missing1, 1, np.where(allowed1, 0, 2)),
                        np.where(missing2, 1, np.where(allowed2, 0, 2)))).astype(np.uint8)
    return reasons, alternate


def component_summary(labels):
    counts = np.bincount(labels) if len(labels) else np.array([], dtype=int)
    return dict(count=len(counts), largest_sizes=sorted(counts.tolist(), reverse=True)[:20],
                isolated=int((counts == 1).sum())), counts


def mesh_components(vertices, faces):
    # Count only vertices referenced by triangles, including on display proxies.
    used = np.zeros(len(vertices), bool)
    used[faces.ravel()] = True
    pairs = faces[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    graph = sparse.coo_matrix((np.ones(len(pairs), bool), (pairs[:, 0], pairs[:, 1])),
                              shape=(len(vertices), len(vertices))).tocsr()
    _, labels = connected_components(graph, directed=False)
    _, remapped = np.unique(labels[used], return_inverse=True)
    stats, counts = component_summary(remapped)
    result = np.full(len(vertices), -1, np.int32)
    result[used] = remapped
    stats["unreferenced_vertices"] = int((~used).sum())
    return result, stats, counts


def solve_diagnostic(front, rear, domain, normals, options, cancel, *, use_intervals):
    """Mirror solve_chart's orchestration; A/B differ only at normal_system."""
    normals, valid = normal_domain(normals, options.resolution)
    active = domain & valid
    vectors = registered_normals(normals, active)
    observed = active & np.isfinite(front)
    filled = np.zeros_like(front)
    if observed.any():
        nearest = ndimage.distance_transform_edt(~observed, return_distances=False, return_indices=True)
        filled[:] = front[tuple(nearest)]
        del nearest
    interval = (np.where(observed, front, np.inf), np.where(observed, rear, -np.inf))
    matrix, rhs, ids = normal_system(vectors, active, filled, cancel,
                                    depth_interval=interval if use_intervals else None,
                                    prior_compatibility=False)
    del vectors, filled, interval, normals
    maps = edge_maps(matrix, ids, domain, valid, front, rear, observed, use_intervals)
    _, groups = connected_components(matrix, directed=False)
    labels = np.full(active.shape, -1, np.int32)
    labels[active] = groups
    prior = np.zeros_like(front)
    absolute = np.zeros_like(active)
    for group, box in enumerate(ndimage.find_objects(labels + 1)):
        check_cancel(cancel)
        if box is None:
            continue
        members = labels[box] == group
        known = members & observed[box]
        if not known.any():
            continue
        absolute[box] |= members
        depths = front[box]
        filtered = low_frequency(depths, known, options.depth_filter, raster_size=options.resolution)
        usable = known & np.isfinite(filtered)
        filtered[usable] += np.mean(depths[usable] - filtered[usable])
        prior[box][usable] = filtered[usable]
    confidence = observed[active].astype(float)
    depth = integrate(matrix, rhs, prior[active], options.weights[0], options.resolution, cancel,
                      reference_weight=confidence)
    vertices, faces = triangulate(ids, depth, adjacency=matrix)
    del matrix, rhs
    field = np.full(front.shape, np.nan, np.float32)
    field[active] = depth
    triangle_reasons, alternate = triangle_maps(ids, maps["horizontal_eligible"], maps["vertical_eligible"])
    mesh_labels, mesh_stats, mesh_sizes = mesh_components(vertices, faces)
    cols, rows = np.rint(project(vertices, len(front))).astype(int).T
    mesh_raster = np.full(front.shape, -1, np.int32)
    mesh_raster[rows, cols] = mesh_labels
    graph_stats, counts = component_summary(groups)
    supported = np.bincount(groups, weights=confidence)
    sums = np.bincount(groups, weights=depth)
    prior_sums = np.bincount(groups, weights=prior[active] * confidence)
    reference_means = np.divide(prior_sums, supported, out=np.full_like(supported, np.nan), where=supported > 0)
    graph_stats["unsupported_components"] = int((supported == 0).sum())
    graph_stats["unsupported_samples"] = int(counts[supported == 0].sum())
    stats = dict(graph=graph_stats, mesh=mesh_stats, vertices=len(vertices), triangles=len(faces),
                 active_samples=int(active.sum()), discarded_samples=int((active & (mesh_raster < 0)).sum()),
                 triangles_rejected_missing_corner=int((triangle_reasons == 1).sum()),
                 triangles_rejected_cardinal=int((triangle_reasons == 2).sum()),
                 triangle_map_matches_mesh=bool((triangle_reasons == 0).sum() == len(faces)),
                 edges={})
    for direction, l, r in (("horizontal", np.s_[:, :-1], np.s_[:, 1:]),
                            ("vertical", np.s_[:-1, :], np.s_[1:, :])):
        reasons = maps[direction + "_reasons"]
        stats["edges"][direction] = {
            "eligible": int(maps[direction + "_eligible"].sum()),
            **{name: int(((reasons & bit) != 0).sum()) for name, bit in EDGE_CODES.items()}}
        jump = np.full(reasons.shape, np.nan, np.float32)
        possible = active[l] & active[r]
        jump[possible] = np.abs(field[l][possible] - field[r][possible])
        maps[direction + "_depth_jump"] = jump
    maps.update(active=active, valid_normal=valid, observed=observed, absolute=absolute,
                graph_labels=labels, graph_sizes=counts, graph_reference_counts=supported,
                graph_mean_depth=sums / counts, graph_mean_reference=reference_means,
                integrated_depth=field, filtered_reference=prior, triangle_rejection=triangle_reasons,
                alternate_diagonal=alternate, mesh_labels=mesh_raster, mesh_vertex_labels=mesh_labels,
                mesh_sizes=mesh_sizes, unused_samples=active & (mesh_raster < 0))
    return (vertices, faces), maps, stats


def cache_file(directory, name):
    if Path(name).name != name or not name.endswith(".npz"):
        raise ValueError("Invalid cache asset name")
    path = directory / name
    if not path.is_file():
        raise FileNotFoundError(f"Required cached evidence is unavailable: {path}")
    return path


def foreground_mask(source, raw, size):
    isolation = raw.metadata["diagnostics"]["backend"]["subject_isolation"]
    with Image.open(source) as image:
        dimensions = ImageOps.exif_transpose(image).size
    if "subject-mask.png" in raw.metadata["artifacts"]:
        with Image.open(verified(raw, "subject-mask.png")) as image:
            mask = image.convert("L")
    else:
        mask = Image.new("L", dimensions, 255)
    raster = np.asarray(mask.crop(isolation["crop_xyxy"]).resize((size, size), Image.Resampling.NEAREST))
    return (raster != 0) & (raster >= isolation["mask_threshold"] * 255)


def choose_result(results, photo, result_id=None, vertices=None, triangles=None):
    candidates = []
    for result in results:
        info = result.metadata["diagnostics"]
        if (info.get("architecture") == "C" and info.get("source_photo") == photo
                and info.get("region") == "Target visible surface"
                and info.get("registration") == "target identity"
                and "evidence_cache" in info and not info.get("debug_artifact")
                and not info.get("integrity_audit")
                and (result_id is None or result.id == result_id)
                and (vertices is None or info["vertices"] == vertices)
                and (triangles is None or info["triangles"] == triangles)):
            candidates.append(result)
    if not candidates or (result_id is None and len(candidates) != 1):
        raise ValueError("Select exactly one original target chart with --result. Matching IDs: " +
                         ", ".join(r.id for r in candidates))
    return candidates[0]


def run_project(directory, photo, result_id=None, vertices=None, triangles=None, cancel=None, progress=print):
    cancel = cancel if cancel is not None else Event()
    directory = Path(directory)
    service = HighPolyService(directory, None, "Architecture C integrity audit")
    results = service.results()
    original = choose_result(results, photo, result_id, vertices, triangles)
    info = original.metadata["diagnostics"]
    raw = next((r for r in results if r.id == original.metadata["parent"]
                and r.metadata["stage"] == RAW_STAGE), None)
    if raw is None:
        raise ValueError("The exact Raw HighPoly parent of this target chart is unavailable.")
    target = Photo(**original.metadata["request"]["photos"]["photos"][0])
    if target.digest != info["source_photo_sha256"]:
        raise ValueError("This audit requires a target-identity chart, not a supporting chart.")
    service = HighPolyService(directory, None, service.revision, HighPolySettings(**raw.metadata["settings"]))
    cache = directory / "postxp-cache"
    options = PostXPSettings(sources=(info["configuration"],), weights=(info["depth_reference_weight"],),
                             resolution=info["surface_resolution"], depth_filter=info["depth_filter"])
    normal_path = cache_file(cache, info["normal_prediction"]["cache_asset"])
    chart_path = cache_file(cache, info["evidence_cache"])
    with np.load(normal_path, allow_pickle=False) as data:
        normals = data["normals"]
    with np.load(chart_path, allow_pickle=False) as data:
        original_field = data["field"]
        original_absolute = data["absolute"]
    foreground = foreground_mask(OriginalStore(directory).verify(target.digest), raw, options.resolution)
    _, valid = normal_domain(normals, options.resolution)
    active = np.isfinite(original_field)
    # Older chart caches did not store their pre-normal domain. Recover the exact
    # integration samples from the finite cached field, and distinguish unknown
    # domain exclusions from known invalid normal observations.
    if active.shape != foreground.shape or np.any(active & ~(foreground & valid)):
        raise ValueError("Cached chart samples do not agree with the original foreground/normal raster.")
    full_domain = np.array_equal(active, foreground & valid)
    domain = foreground if full_domain else active
    identity = [raw.metadata["artifacts"][name]["sha256"] for name in ("vertices.npy", "faces.npy")]
    layer_revision = sha(Path(__file__).with_name("highpoly_photo.py"))
    key = sha256(json.dumps([CACHE_VERSION, "surface-layers",
                            [options.resolution, identity, layer_revision]], sort_keys=True).encode()).hexdigest()
    layer_path = cache / f"surface-layers-{key}.npz"
    with mapped_mesh(raw) as native:
        if layer_path.is_file():
            with np.load(layer_path, allow_pickle=False) as data:
                front, rear = data["front"], data["behind"]
            layer_source = layer_path.name
        else:
            progress("Exact layer cache unavailable; rasterizing existing raw mesh once (no inference)")
            front, rear = layers(*native, options.resolution, cancel)
            layer_source = "recomputed from verified Raw HighPoly"
    attempt, started = uuid4().hex, perf_counter()
    catalog = ArtifactCatalog(directory, attempt, results)
    catalog.record(raw, target.digest, target.name, FULL, RAW)
    common = dict(info, integrity_audit=True, original_surface=original.id, reference_result=raw.id,
                  original_attempt=original.metadata["attempt"], native_layer_source=layer_source,
                  raw_settings=raw.metadata["settings"],
                  raw_vertices=raw.metadata["diagnostics"]["vertices"],
                  raw_triangles=raw.metadata["diagnostics"]["triangles"],
                  original_application_revision=original.metadata["request"]["application_revision"],
                  normal_cache_sha256=sha(normal_path), chart_cache_sha256=sha(chart_path),
                  domain_provenance=("foreground reproduces cached active samples" if full_domain else
                                     "exact active samples recovered; pre-normal regional exclusions unknown"),
                  foreground_samples=int(foreground.sum()), normal_invalid_foreground=int((foreground & ~valid).sum()),
                  excluded_valid_foreground=int((foreground & valid & ~active).sum()),
                  edge_codes=EDGE_CODES, triangle_codes=TRIANGLE_CODES)
    a_labels = None
    a_edges = {}
    a_depth = {}
    published = {}
    with TemporaryDirectory(prefix=".integrity-", dir=service.results_directory) as work:
        work = Path(work)
        for tag, stage, restricted in (("A", A_STAGE, True), ("B", B_STAGE, False)):
            check_cancel(cancel)
            progress(f"Integrating diagnostic surface {tag} at {options.resolution}")
            mesh, maps, stats = solve_diagnostic(front, rear, domain, normals, options, cancel,
                                                 use_intervals=restricted)
            if restricted:
                with mapped_mesh(original) as baseline:
                    identical = all(np.array_equal(x, y) for x, y in zip(mesh, baseline))
                    same_faces = np.array_equal(mesh[1], baseline[1])
                    same_shape = mesh[0].shape == baseline[0].shape
                    max_delta = float(np.max(np.abs(mesh[0] - baseline[0]))) if same_shape else None
                    native_labels, native_stats, _ = mesh_components(*baseline)
                    x, y = np.rint(project(baseline[0], options.resolution)).astype(int).T
                    native_raster = np.full(front.shape, -1, np.int32)
                    native_raster[y, x] = native_labels
                with np.load(verified(original, "preview.npz"), allow_pickle=False) as preview:
                    proxy_labels, proxy_stats, _ = mesh_components(preview["vertices"], preview["faces"])
                    x, y = np.rint(project(preview["vertices"], options.resolution)).astype(int).T
                    proxy_native = native_raster[y, x]
                    used = proxy_labels >= 0
                    represented = used & (proxy_native >= 0)
                    pairs = np.unique(np.column_stack((proxy_labels[represented], proxy_native[represented])), axis=0)
                    _, counts = np.unique(pairs[:, 0], return_counts=True)
                    proxy_stats["components_merging_native_components"] = int((counts > 1).sum())
                    proxy_stats["native_components_without_referenced_proxy_vertex"] = (
                        native_stats["count"] - len(np.unique(proxy_native[represented])))
                    proxy_stats["referenced_vertices_without_native_label"] = int((used & (proxy_native < 0)).sum())
                stats["baseline"] = dict(identical_geometry=identical, identical_faces=same_faces,
                                         maximum_coordinate_delta=max_delta, persisted_mesh=native_stats,
                                         persisted_proxy=proxy_stats, identical_active=bool(np.array_equal(maps["active"], active)),
                                         identical_absolute=bool(np.array_equal(maps["absolute"], original_absolute)),
                                         maximum_depth_delta=float(np.max(np.abs(maps["integrated_depth"][active] -
                                                                                original_field[active]))))
                a_labels = maps["graph_labels"]
                a_edges = {d: maps[d + "_eligible"] for d in ("horizontal", "vertical")}
                a_depth = {d: maps[d + "_depth_jump"] for d in ("horizontal", "vertical")}
                maps.update(foreground=foreground, domain=domain, original_integrated_depth=original_field,
                            foreground_invalid_normals=foreground & ~valid,
                            foreground_excluded_valid=foreground & valid & ~active,
                            domain_unknown=foreground & ~valid & (not full_domain),
                            native_front=front, native_secondary=rear, original_proxy_vertex_labels=proxy_labels,
                            original_mesh_labels=native_raster, original_proxy_native_labels=proxy_native)
            else:
                identical = False
                stats["new_connections"] = {}
                for d, l, r in (("horizontal", np.s_[:, :-1], np.s_[:, 1:]),
                                ("vertical", np.s_[:-1, :], np.s_[1:, :])):
                    added = maps[d + "_eligible"] & ~a_edges[d]
                    joined = added & (a_labels[l] != a_labels[r])
                    maps[d + "_new_edges"] = added
                    maps[d + "_new_cross_component_edges"] = joined
                    before = a_depth[d][joined]
                    after = maps[d + "_depth_jump"][joined]
                    stats["new_connections"][d] = dict(edges=int(added.sum()),
                                                        cross_component_edges=int(joined.sum()),
                                                        mean_depth_jump_A=float(before.mean()) if len(before) else None,
                                                        mean_depth_jump_B=float(after.mean()) if len(after) else None)
            map_path = work / f"integrity-{tag}.npz"
            report_path = work / f"integrity-{tag}.json"
            np.savez_compressed(map_path, **maps)
            details = {**common, "processing_stage": stage, "audit_variant": tag,
                       "native_interval_overlap_enabled": restricted, "integrity_statistics": stats}
            write_json(report_path, details)
            result = service.publish(target, attempt, stage, mesh, details, [map_path, report_path],
                                     original.id, None, started, cancel, reuse=original if identical else None)
            catalog.record(result, target.digest, target.name, FULL, stage, mesh)
            published[tag] = dict(result=result.id, statistics=stats)
            progress(json.dumps(published[tag], indent=2))
            del mesh, maps
    return published


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Existing local Human3D project directory")
    parser.add_argument("--photo", default="07_braccia_alzate.png")
    parser.add_argument("--result", help="Exact persisted independent target chart result ID")
    parser.add_argument("--vertices", type=int)
    parser.add_argument("--triangles", type=int)
    args = parser.parse_args()
    run_project(args.project, args.photo, args.result, args.vertices, args.triangles)


if __name__ == "__main__":
    main()
