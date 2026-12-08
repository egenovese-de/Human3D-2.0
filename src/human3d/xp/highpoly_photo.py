"""Single-view photo refinement in the native PIFuHD crop camera."""
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage, sparse
from scipy.sparse.linalg import cg
from scipy.spatial import cKDTree

from .backend import check_cancel
from .highpoly_mesh import stable_step
from .highpoly_repair import displacement_summary, unit
from .highpoly_settings import logical_cpus


def prediction(kind, job, provider, settings, cancel):
    root = getattr(provider, "root", None)
    if root is None:
        return None, {"reason": "No local G5 runtime configured"}
    root = Path(root)
    from .highpoly_predict import PREDICTOR_FILES

    required = PREDICTOR_FILES[kind]
    if not all((root / name).is_file() for name in required):
        return None, {"reason": f"Missing XP model assets: {', '.join(required)}. Run XP runtime setup."}
    python = sys.executable if kind == "depth" else str(provider.python)
    output = job / f"photo-{kind}.npy"
    log = job / f"photo-{kind}.log"
    command = [python, str(Path(__file__).with_name("highpoly_predict.py")), kind, str(root),
               str(job / ("pifu-crop.png" if kind == "pifu" else "photo-crop.png")), str(output), str(settings.threads or logical_cpus()), str(settings.normal_fov)]
    with log.open("wb") as stream, subprocess.Popen(
            command, stdout=stream, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cwd=job) as process:
        try:
            while process.poll() is None:
                cancel.wait(0.1)
                check_cancel(cancel)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    summary = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    if process.returncode:
        return None, {"reason": (summary[-1] if summary else f"CPU process exited {process.returncode}")}
    return np.load(output, allow_pickle=False), json.loads(summary[-1])


def crop_evidence(source, mask_path, isolation, destination, maximum):
    with Image.open(source) as image:
        # Keep the source unmasked for depth/normal prediction. The selected
        # person mask is a separate observation and gates all 3D residuals.
        source_rgba = ImageOps.exif_transpose(image).convert("RGBA")
        frame = Image.new("RGB", source_rgba.size, (127,) * 3)
        frame.paste(source_rgba, mask=source_rgba.getchannel("A"))
    x, y, right, bottom = isolation["crop_xyxy"]
    side = right - x
    size = min(maximum, side)
    source_box = (max(0, x), max(0, y), min(right, frame.width), min(bottom, frame.height))
    square = Image.new("RGB", (side, side), (127,) * 3)
    square.paste(frame.crop(source_box), (source_box[0] - x, source_box[1] - y))
    square.resize((size, size), Image.Resampling.LANCZOS).save(destination)
    if mask_path is None:
        return size, None, None
    with Image.open(mask_path) as image:
        selected = np.asarray(image.convert("L").crop((x, y, right, bottom)).resize(
            (size, size), Image.Resampling.BILINEAR), dtype=np.float32) / 255
    rows, cols = np.ogrid[:size, :size]
    source_y = y + (rows + 0.5) * (side / size)
    source_x = x + (cols + 0.5) * (side / size)
    observed = ((source_x >= 0) & (source_x < frame.width)
                & (source_y >= 0) & (source_y < frame.height))
    return size, selected, observed


def project(vertices, size):
    return (vertices[:, :2] * [0.5, -0.5] + 0.5) * size - 0.5


def rasterize(vertices, faces, size, cancel, *, below=None):
    """Orthographic triangle depth at pixel centers, +Z wins the visibility test."""
    positions = np.column_stack((project(vertices, size), vertices[:, 2]))
    depth = np.full(size * size, -np.inf, np.float32)

    ceiling = below.ravel() if below is not None else None

    def splat(tri, xs, ys):
        a, b, c = np.moveaxis(tri, -2, 0)
        ux, uy = (b - a)[..., :2].T
        vx, vy = (c - a)[..., :2].T
        dx, dy = xs - a[..., 0], ys - a[..., 1]
        det = ux * vy - uy * vx
        with np.errstate(divide="ignore", invalid="ignore"):
            s = (dx * vy - dy * vx) / det
            t = (ux * dy - uy * dx) / det
        inside = (s >= -1e-8) & (t >= -1e-8) & (s + t <= 1 + 1e-8)
        with np.errstate(invalid="ignore"):
            z = a[..., 2] + s * (b[..., 2] - a[..., 2]) + t * (c[..., 2] - a[..., 2])
        ids = ys[inside] * size + xs[inside]
        values = z[inside].astype(np.float32)
        if ceiling is not None:
            valid = values < np.nextafter(ceiling[ids], np.float32(-np.inf))
            ids, values = ids[valid], values[valid]
        np.maximum.at(depth, ids, values)

    for offset in range(0, len(faces), 16384):
        check_cancel(cancel)
        tri = positions[faces[offset:offset + 16384]]
        lower = np.maximum(0, np.ceil(tri[..., :2].min(axis=1))).astype(np.int32)
        upper = np.minimum(size - 1, np.floor(tri[..., :2].max(axis=1))).astype(np.int32)
        widths, heights = np.maximum(0, upper - lower + 1).T
        areas = widths * heights
        # Bound candidate pixels independently of triangle count.
        for index in np.flatnonzero(areas > 64):
            check_cancel(cancel)
            left, top = lower[index]
            right, bottom = upper[index]
            for row in range(top, bottom + 1, 16):
                ys, xs = np.mgrid[row:min(row + 16, bottom + 1), left:right + 1]
                splat(tri[index], xs, ys)
        areas[areas > 64] = 0
        count = int(areas.sum())
        if not count:
            continue
        indices = np.repeat(np.arange(len(tri)), areas)
        ranges = np.arange(count) - np.repeat(np.cumsum(areas) - areas, areas)
        xs = lower[indices, 0] + ranges % widths[indices]
        ys = lower[indices, 1] + ranges // widths[indices]
        splat(tri[indices], xs, ys)
    return depth.reshape(size, size)


def sdf(mask):
    """G2 signed distance convention. Internal background gaps stay negative space."""
    return ndimage.distance_transform_edt(~mask) - ndimage.distance_transform_edt(mask)


def sample(image, xy):
    return ndimage.map_coordinates(image, xy[:, ::-1].T, order=1, mode="nearest")


def resized(data, size):
    def channel(values):
        return np.asarray(Image.fromarray(values).resize((size, size), Image.Resampling.BILINEAR))
    return channel(data) if data.ndim == 2 else np.stack([channel(data[..., i]) for i in range(3)], axis=-1)


def robust_affine(prediction, reference):
    # G5 aligns inverse depth by a positive affine fit. In XP's normalized
    # orthographic frame the fitted target is relative +Z, in mesh units.
    x = prediction.astype(np.float64)
    y = reference.astype(np.float64)
    weights = np.ones_like(x)
    slope = offset = sigma = 0.
    for _ in range(5):
        cx, cy = np.average(x, weights=weights), np.average(y, weights=weights)
        slope = max(0., float(np.dot(weights * (x - cx), y - cy) /
                              max(np.dot(weights, (x - cx) ** 2), 1e-12)))
        offset = cy - slope * cx
        residual = slope * x + offset - y
        sigma = max(1e-6, float(1.4826 * np.median(np.abs(residual - np.median(residual)))))
        weights = 1 / np.maximum(1, abs(residual) / (1.5 * sigma))
    return slope, offset, sigma


def photo_depth_update(z, active, prediction, normals, probability, settings, cancel):
    shape = z.shape
    scale = 2 / len(z)
    update = np.zeros(shape, np.float32)
    diagnostics = {}
    if not active.any() or (prediction is None and normals is None):
        return update, diagnostics
    count = int(active.sum())
    ids = np.full(shape, -1, np.int32)
    ids[active] = np.arange(count)
    diagonal = np.ones(count, np.float32)
    rhs = np.zeros(count, np.float32)
    if prediction is not None:
        depth = resized(prediction, len(z))
        slope, offset, sigma = robust_affine(depth[active], z[active])
        residual = slope * depth[active] + offset - z[active]
        weight = (probability[active] ** 2) / (1 + (residual / (3 * sigma)) ** 2)
        # A constant prediction has no depth evidence.
        if slope > 0:
            rhs += weight * residual
            diagonal += weight
        diagnostics["depth_fit"] = {"slope": slope, "offset": float(offset), "mad_scale": sigma,
                                    "rms_residual": float(np.sqrt(np.mean(residual ** 2))),
                                    "used": bool(slope > 0)}
    normals = unit(resized(normals, len(z))) if normals is not None else None
    edge_rows, edge_cols, edge_values = [], [], []
    normal_count, normal_square = 0, 0.
    for axis, first, second, sign in ((0, np.s_[:-1, :], np.s_[1:, :], 1),
                                       (1, np.s_[:, :-1], np.s_[:, 1:], -1)):
        mask = active[first] & active[second]
        a, b = ids[first][mask], ids[second][mask]
        difference = z[second][mask] - z[first][mask]
        # Smooth corrections within continuous visible patches. A rapid
        # change in depth attenuates propagation across an occlusion.
        smoothing = 0.8 / (1 + (difference / (3 * scale)) ** 2)
        coupling = smoothing.copy()
        if normals is not None:
            directions = unit(normals[first][mask] + normals[second][mask])
            front = np.clip(directions[:, 2], 0, 1)
            desired = sign * scale * directions[:, 1 - axis] / np.maximum(front, 0.15)
            residual = desired - difference
            weight = 1.5 * front ** 2 * smoothing * probability[first][mask] * probability[second][mask]
            weight /= 1 + (residual / (3 * scale)) ** 2
            normal_count += int(np.count_nonzero(weight))
            normal_square += float(np.sum(weight * residual ** 2))
            rhs[a] -= weight * residual
            rhs[b] += weight * residual
            coupling += weight
        diagonal[a] += coupling
        diagonal[b] += coupling
        edge_rows.extend((a, b))
        edge_cols.extend((b, a))
        edge_values.extend((-coupling, -coupling))
    edge_rows.append(np.arange(count))
    edge_cols.append(np.arange(count))
    edge_values.append(diagonal)
    matrix = sparse.coo_matrix((np.concatenate(edge_values),
                                (np.concatenate(edge_rows), np.concatenate(edge_cols))),
                               shape=(count, count)).tocsr()
    iterations = 0

    def observe(_):
        nonlocal iterations
        iterations += 1
        check_cancel(cancel)

    fitted, status = cg(matrix, rhs, rtol=settings.photo_solver_tolerance,
                        maxiter=settings.photo_solver_iterations, callback=observe)
    if not np.isfinite(fitted).all():
        raise ValueError("The photographic depth/normal solver produced nonfinite values.")
    update[active] = fitted
    diagnostics["depth_normal_solver"] = {"iterations": iterations, "solver_status": int(status),
                                          "visible_pixels": count, "normal_edges": normal_count,
                                          "weighted_normal_squared_residual": normal_square,
                                          "residual_l2": float(np.linalg.norm(matrix @ fitted - rhs))}
    return update, diagnostics


def landmarks_delta(xy, visible, joints, size):
    indices = np.flatnonzero(visible > 0)
    offset = np.zeros_like(xy)
    if not joints or not len(indices):
        return offset, []
    tree = cKDTree(xy[indices])
    radius = max(2, size * 0.025)
    reports = []
    weight_sum = np.ones(len(xy))
    for index in sorted(joints):
        if index not in (0, 11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28, 31, 32):
            continue
        x, y, weight = joints[index]
        point = np.array([(x + 1) * size / 2 - 0.5, (1 - y) * size / 2 - 0.5])
        neighbors = indices[np.array(tree.query_ball_point(point, radius), dtype=int)]
        if not len(neighbors):
            reports.append({"joint": index, "reason": "no visible local mesh correspondence"})
            continue
        profile = np.exp(-2 * np.sum(((xy[neighbors] - point) / radius) ** 2, axis=1))
        mass = profile * visible[neighbors]
        center = np.average(xy[neighbors], weights=mass, axis=0)
        delta = point - center
        factor = weight * mass
        offset[neighbors] += factor[:, None] * delta
        weight_sum[neighbors] += factor
        reports.append({"joint": index, "screen_residual_px": float(np.linalg.norm(delta)),
                        "photo_confidence": float(weight), "support": len(neighbors)})
    return offset / weight_sum[:, None], reports


def negative_space(observed, known):
    return (np.maximum.accumulate(observed, axis=1)
            & np.maximum.accumulate(observed[:, ::-1], axis=1) & ~observed & known)


def profile_metrics(predicted, observed, known):
    overlap = predicted & observed & known
    union = (predicted | observed) & known
    gaps = negative_space(observed, known)
    return {"silhouette_iou": float(overlap.sum() / max(1, union.sum())),
            "negative_space_false_foreground_pixels": int((gaps & predicted).sum()),
            "known_overlap_pixels": int(overlap.sum())}


def projected_gap_diagnostics(vertices, faces, size, probability, observed, threshold, cancel):
    if probability is None:
        return {"reason": "No selected subject mask for projected contact diagnostics"}
    gaps = negative_space((probability >= threshold) & observed, observed)
    projected = np.isfinite(rasterize(vertices, faces, size, cancel))
    labels, count = ndimage.label(gaps & projected)
    populations = np.bincount(labels.ravel(), minlength=count + 1)
    if count:
        bounds = ndimage.find_objects(labels)
        largest = np.argsort(populations[1:])[-12:][::-1]
        regions = [{"crop_raster_xyxy": [bounds[i][1].start, bounds[i][0].start,
                                         bounds[i][1].stop, bounds[i][0].stop],
                    "pixels": int(populations[i + 1])} for i in largest]
    else:
        regions = []
    return {"raster_size": size, "region_count": count, "largest_regions": regions,
            "interpretation": "Possible bridges or silhouette mismatch; depth fusion cannot be inferred"}


def refine(vertices, faces, source, mask_path, isolation, joints, provider, settings, job, cancel, progress):
    size, probability, observed = crop_evidence(source, mask_path, isolation, job / "photo-crop.png",
                                                settings.photo_raster)
    details = {"registration": {"camera": "native XP orthographic crop, normalized units",
                               "transform_source_to_crop_xyxy": isolation["crop_xyxy"], "raster_size": size,
                               "image_axis_notes": "+X right, +Y up, +Z toward camera"},
               "single_view": True}
    if probability is None:
        return vertices, {**details, "outcome": "partial",
                          "reason": "No selected subject mask; visibility-conditioned refinement unavailable"}, ()
    truth = (probability >= settings.mask_threshold) & observed
    if not truth.any() or not (observed & ~truth).any():
        return vertices, {**details, "outcome": "partial",
                          "reason": "Selected mask has insufficient observed foreground/background support"}, ()
    channels = {}
    for kind in ("depth", "normal"):
        progress(f"Running optional G5 {kind} model on the CPU")
        try:
            channels[kind], details[kind] = prediction(kind, job, provider, settings, cancel)
        except (OSError, RuntimeError, ValueError) as error:
            check_cancel(cancel)
            channels[kind], details[kind] = None, {"reason": str(error)}
    progress("Registering photographic contours and visible surface depth")
    points = np.asarray(vertices, np.float64)
    z = rasterize(points, faces, size, cancel)
    predicted = np.isfinite(z)
    if not predicted.any():
        return vertices, {**details, "outcome": "partial", "reason": "No registered mesh pixels"}, ()
    details["before"] = profile_metrics(predicted, truth, observed)
    nearest = ndimage.distance_transform_edt(~predicted, return_distances=False, return_indices=True)
    visible_z = z[tuple(nearest)]
    xy = project(points, size)
    rim_distance = sdf(predicted)
    reach = np.clip(1 - abs(sample(rim_distance, xy)) / 5, 0, 1)
    world_px = 2 / size
    depth_error = np.maximum(0, sample(visible_z, xy) - points[:, 2])
    visibility = np.clip(1 - depth_error / (5 * world_px), 0, 1)
    visible = visibility ** 2 * (3 - 2 * visibility)
    visible *= sample(observed.astype(np.float32), xy)
    active = ndimage.binary_erosion(predicted & truth & observed)
    update_z, solver = photo_depth_update(z, active, channels["depth"], channels["normal"],
                                          probability, settings, cancel)
    details.update(solver)
    field = ndimage.gaussian_filter(sdf(truth), 0.75)
    gy, gx = np.gradient(field)
    gradient = unit(np.stack([sample(gx, xy), sample(gy, xy)], axis=1))
    signed = sample(field, xy)
    # Robust loss attenuates mismatches far from registered rims, where a
    # corresponding contour cannot be assumed. No minimum improvement gate.
    contour = -signed / np.sqrt(1 + (signed / 6) ** 2)
    offset = gradient * (reach * contour)[:, None]
    landmark_offset, reports = landmarks_delta(xy, visible, joints, size)
    # The silhouette constraint dominates at the rim; landmark support is
    # comparatively useful in interior patches.
    offset += 0.35 * (1 - reach[:, None]) * landmark_offset
    delta = np.column_stack((offset * [world_px, -world_px], sample(update_z, xy)))
    updated, numerical = stable_step(points, faces, points + settings.photo_strength * visible[:, None] * delta,
                                     cancel, settings.deformation_sweeps)
    details.update(numerical)
    after = np.isfinite(rasterize(updated, faces, size, cancel))
    details.update(outcome="complete", after=profile_metrics(after, truth, observed),
                   landmark_residuals=reports, visible_vertex_support=int(np.count_nonzero(visible > 0.05)),
                   **displacement_summary(points, updated))
    intermediates = job / "photo-residuals.npz"
    np.savez_compressed(intermediates, observed=observed, subject_probability=probability,
                        before=predicted, after=after, contour_signed_px=field,
                        front_z=z, correction_z=update_z)
    return updated, details, (intermediates, *job.glob("photo-*.npy"), *job.glob("photo-*.log"))
