"""Experimental, orthographic anterior surface reconstruction from registered normals."""
from dataclasses import dataclass, replace
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage, sparse
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import spsolve

from ..originals import OriginalStore
from ..reconstruction import write_json
from .backend import check_cancel, sha
from .highpoly import RAW, HighPolyService
from .highpoly_photo import project, rasterize
from .service import verified

LABELS = {
    "S0": "Native HighPoly torso",
    "S1": "PIFuHD normals",
    "S2": "DSINE normals",
    "S3": "Metric3D V2 normals",
}


@dataclass(frozen=True)
class PostXPSettings:
    sources: tuple[str, ...] = ("S1", "S2", "S3")
    weights: tuple[float, ...] = (25.0,)
    resolution: int = 512

    def __post_init__(self):
        if not self.sources or any(source not in ("S1", "S2", "S3") for source in self.sources):
            raise ValueError("Choose one or more sources from S1, S2 and S3.")
        if not self.weights or any(not np.isfinite(weight) or weight < 0 for weight in self.weights):
            raise ValueError("Use finite, non-negative depth-reference weights.")
        if type(self.resolution) is not int or self.resolution < 2:
            raise ValueError("Use an integer surface resolution of at least two.")


def compact(vertices, faces):
    used, remapped = np.unique(faces, return_inverse=True)
    return vertices[used], remapped.reshape(faces.shape).astype(np.int32)


def torso_domain(mask, crop, polygon, threshold, resolution):
    left, top, right, bottom = crop
    side = right - left
    with Image.open(BytesIO(mask)) as image:
        silhouette = np.asarray(image.convert("L").crop(crop).resize(
            (resolution, resolution), Image.Resampling.NEAREST)) >= threshold * 255
    region = Image.new("1", (resolution, resolution))
    ImageDraw.Draw(region).polygon(
        [(resolution * (x - left) / side - .5, resolution * (y - top) / (bottom - top) - .5)
         for x, y in polygon], fill=1)
    return silhouette & np.asarray(region)


def native_reference(vertices, faces, domain, cancel):
    size = len(domain)
    # Edge-on triangles have no projected area in either depth map.
    with np.errstate(invalid="ignore"):
        front = rasterize(vertices, faces, size, cancel)
        reversed_vertices = vertices.copy()
        reversed_vertices[:, 2] *= -1
        back = -rasterize(reversed_vertices, faces, size, cancel)
    active = domain & np.isfinite(front) & np.isfinite(back)
    if not active.any():
        raise ValueError("The torso selection does not overlap the native mesh and subject mask.")
    # Blur only the positional reference. Normalize the convolution across the
    # silhouette so the background contributes no spurious depth values.
    sigma = size * .0225
    support = active
    denominator = ndimage.gaussian_filter(support.astype(np.float32), sigma)
    low = np.full(front.shape, np.nan, np.float32)
    numerator = ndimage.gaussian_filter(np.where(support, front, 0), sigma)
    np.divide(numerator, denominator, out=low, where=denominator > 0)

    chunks = []
    for start in range(0, len(faces), 65536):
        check_cancel(cancel)
        block = faces[start:start + 65536]
        points = vertices[block].mean(axis=1)
        cols, rows = np.rint(project(points, size)).astype(np.int64).T
        inside = (rows >= 0) & (rows < size) & (cols >= 0) & (cols < size)
        rows, cols = rows[inside], cols[inside]
        selected = active[rows, cols]
        rows, cols = rows[selected], cols[selected]
        midpoint = (front[rows, cols] + back[rows, cols]) * .5
        chunks.append(block[inside][selected][points[inside][selected, 2] >= midpoint])
    torso = compact(vertices, np.concatenate(chunks))
    if not len(torso[1]):
        raise ValueError("The selected torso has no native triangles.")
    return torso, front, back, low, active


def registered_normals(normals, active):
    if normals.ndim != 3 or normals.shape[2] != 3 or min(normals.shape[:2]) < 2:
        raise ValueError("Each registered normal map must be an H×W×3 array.")
    rows, cols = np.indices(active.shape, dtype=np.float64)
    xy = [(rows + .5) * normals.shape[0] / len(active) - .5,
          (cols + .5) * normals.shape[1] / len(active) - .5]
    vectors = np.stack([ndimage.map_coordinates(channel, xy, order=1, mode="nearest")
                        for channel in np.moveaxis(normals, -1, 0)], axis=-1)
    lengths = np.linalg.norm(vectors[active], axis=1)
    if not np.all(np.isfinite(lengths) & (lengths > 0)):
        raise ValueError("The normal map has missing or invalid vectors inside the torso domain.")
    vectors[active] /= lengths[:, None]
    return vectors


def normal_system(normals, active, low, cancel):
    """Assemble two one-sided tangency observations per grid edge."""
    size = len(active)
    step = 2 / size
    ids = np.full(active.shape, -1, np.int32)
    count = int(active.sum())
    ids[active] = np.arange(count)
    # Descending image rows are negative world Y.
    edges = [(np.s_[:, :-1], np.s_[:, 1:], 0, step),
             (np.s_[:-1, :], np.s_[1:, :], 1, -step)]
    rhs = np.zeros(count)
    row_indices, column_indices, coefficients = [], [], []
    for left, right, axis, distance in edges:
        check_cancel(cancel)
        eligible = active[left] & active[right]
        first, second = ids[left][eligible], ids[right][eligible]
        reference_slope = (low[right][eligible] - low[left][eligible]) / distance
        a, b = normals[left][eligible], normals[right][eligible]
        total = np.zeros(len(first))
        for endpoint in (a, b):
            nz = endpoint[:, 2].astype(np.float64)
            # Tangency residual for the broad reference direction. Cauchy
            # weights reduce coupling where either observation disagrees.
            mismatch = endpoint[:, axis] + nz * reference_slope
            weight = 1 / (1 + mismatch ** 2)
            total += weight * nz ** 2
            target = -weight * nz * endpoint[:, axis] * distance
            np.add.at(rhs, first, -target)
            np.add.at(rhs, second, target)
        row_indices.extend((first, second, first, second))
        column_indices.extend((first, second, second, first))
        coefficients.extend((total, total, -total, -total))
    matrix = sparse.coo_matrix((np.concatenate(coefficients),
                               (np.concatenate(row_indices), np.concatenate(column_indices))),
                               shape=(count, count)).tocsc()
    matrix.eliminate_zeros()
    return matrix, rhs, ids


def integrate(matrix, rhs, low, weight, size, cancel):
    check_cancel(cancel)
    screen = weight * (2 / size) ** 2
    if screen:
        system = matrix + sparse.eye(len(rhs), format="csc") * screen
        values = spsolve(system, rhs + screen * low)
    else:
        # Gradients alone leave one unobservable depth offset per component.
        # Fix each gauge during the solve and then align its mean to the reference.
        _, components = connected_components(matrix, directed=False)
        _, anchors = np.unique(components, return_index=True)
        diagonal = np.zeros(len(rhs))
        diagonal[anchors] = 1
        values = spsolve(matrix + sparse.diags(diagonal, format="csc"), rhs)
        offset = np.bincount(components, weights=low - values) / np.bincount(components)
        values += offset[components]
    check_cancel(cancel)
    if not np.isfinite(values).all():
        raise ArithmeticError("Normal integration produced non-finite depth.")
    return values


def triangulate(ids, depth):
    size = len(ids)
    rows, cols = np.where(ids >= 0)
    vertices = np.column_stack(((cols + .5) * (2 / size) - 1,
                                 1 - (rows + .5) * (2 / size), depth))
    nw, ne, sw, se = ids[:-1, :-1], ids[:-1, 1:], ids[1:, :-1], ids[1:, 1:]
    # Use the diagonal containing valid corners whenever a boundary clips a cell.
    alternate = (nw < 0) | (se < 0)
    middle = np.where(alternate, ne, se)
    first = np.stack([nw, sw, middle], axis=-1).reshape(-1, 3)
    second = np.stack([np.where(alternate, ne, nw), np.where(alternate, sw, se),
                       np.where(alternate, se, ne)], axis=-1).reshape(-1, 3)
    faces = np.concatenate((first[(first >= 0).all(axis=1)], second[(second >= 0).all(axis=1)]))
    if not len(faces):
        raise ValueError("The selected torso domain contains no triangle cells.")
    return compact(vertices.astype(np.float32), faces)


@dataclass(frozen=True)
class PostXPService:
    highpoly: HighPolyService
    evidence: Path
    settings: PostXPSettings = PostXPSettings()

    def generate(self, target, cancel, progress):
        source = OriginalStore(self.highpoly.directory).path(target.digest)
        if sha(source, cancel) != target.digest:
            raise ValueError("The selected original failed its integrity check.")
        digest = sha(self.evidence, cancel)
        with np.load(self.evidence, allow_pickle=False) as bundle:
            return self.reconstruct(target, bundle, digest, cancel, progress)

    def reconstruct(self, target, bundle, digest, cancel, progress):
        started = perf_counter()
        manifest = json.loads(bundle["manifest"].item())
        if manifest.get("schema") != 1 or manifest.get("photo_sha256") != target.digest:
            raise ValueError("Choose a postXP evidence bundle registered to the selected photograph.")
        crop = manifest["crop_xyxy"]
        left, top, right, bottom = crop
        if right <= left or right - left != bottom - top:
            raise ValueError("The evidence must specify the original square orthographic crop.")
        mask = bundle["subject_mask_png"].tobytes()
        polygon = np.asarray(manifest["torso_polygon_xy"], dtype=float)
        if polygon.ndim != 2 or polygon.shape[1] != 2 or len(polygon) < 3 or not np.isfinite(polygon).all():
            raise ValueError("The evidence must specify a finite torso polygon in photo pixels.")
        threshold = manifest["mask_threshold"]
        if not 0 <= threshold <= 1:
            raise ValueError("The recorded segmentation threshold must lie between zero and one.")
        sampling = manifest.get("native_sampling", {})
        publisher = replace(self.highpoly, settings=replace(self.highpoly.settings, grid=manifest["native_grid"]))
        parent = None
        progress("Reading saved native HighPoly and registered normal evidence")
        for raw in publisher.results():
            info = raw.metadata
            if (info["stage"] != RAW or info["settings"]["grid"] != manifest["native_grid"]
                    or info["request"]["photos"]["photos"][0]["digest"] != target.digest
                    or any(info["settings"].get(key) != value for key, value in sampling.items())
                    or info["diagnostics"].get("backend", {}).get("subject_isolation", {}).get("crop_xyxy") != crop):
                continue
            if ("subject-mask.png" not in info["artifacts"]
                    or verified(raw, "subject-mask.png").read_bytes() != mask):
                continue
            vertices, faces = publisher.mesh(raw)
            parent = raw.id
            break
        else:
            if "native_vertices" not in bundle or "native_faces" not in bundle:
                raise ValueError("No matching saved native HighPoly was found. Use an evidence bundle containing its native mesh.")
            vertices, faces = bundle["native_vertices"], bundle["native_faces"]
        if (vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all()
                or faces.ndim != 2 or faces.shape[1] != 3 or not len(faces)
                or faces.dtype.kind not in "iu" or faces.min() < 0 or faces.max() >= len(vertices)):
            raise ValueError("The reference must contain finite vertices and valid triangular face indices.")
        size = self.settings.resolution
        domain = torso_domain(mask, crop, polygon, threshold, size)
        progress("Rasterizing the saved native torso depth reference")
        torso, front, back, low, active = native_reference(vertices, faces, domain, cancel)
        publisher.results_directory.mkdir(exist_ok=True)
        attempt = uuid4().hex
        provenance = {"experimental_method": "postXP", "evidence_sha256": digest,
                      "registration": manifest, "reference_result": parent,
                      "reference_origin": "project cache" if parent else "archived native arrays",
                      "surface_resolution": size, "native_mesh_vertices": len(vertices),
                      "native_mesh_triangles": len(faces),
                      "reference_depth_grid_area": float(active.sum() * (2 / size) ** 2),
                      "reference_torso_volume": float(np.sum(front[active] - back[active]) * (2 / size) ** 2),
                      "depth_filter_sigma_normalized": .045}
        with TemporaryDirectory(prefix=".postxp-", dir=publisher.results_directory) as work:
            folder = Path(work)
            reference = folder / "postxp-depth-reference.npz"
            mask_path = folder / "subject-mask.png"
            metadata = folder / "postxp-evidence.json"
            mask_path.write_bytes(mask)
            write_json(metadata, provenance)
            np.savez_compressed(reference, front=front, back=back, low_frequency=low, domain=active)
            result = publisher.publish(target, attempt, "postXP S0 · " + LABELS["S0"], torso,
                                       {**provenance, "configuration": "S0"}, [reference, mask_path, metadata],
                                       parent, None, started, cancel)
            progress(result)
            baseline = result.id
            failures = []
            for name in dict.fromkeys(self.settings.sources):
                check_cancel(cancel)
                try:
                    normals = registered_normals(bundle[name], active)
                    matrix, rhs, ids = normal_system(normals, active, low, cancel)
                except (KeyError, ValueError) as error:
                    failures.append(f"{name}: {error}")
                    continue
                for weight in dict.fromkeys(self.settings.weights):
                    stage_start = perf_counter()
                    progress(f"Integrating {LABELS[name]} · depth weight {weight:g}")
                    try:
                        depth = integrate(matrix, rhs, low[active], weight, size, cancel)
                        mesh = triangulate(ids, depth)
                    except (ArithmeticError, ValueError) as error:
                        failures.append(f"{name} λ={weight:g}: {error}")
                        continue
                    delta = depth - front[active]
                    details = {**provenance, "configuration": name, "depth_reference_weight": weight,
                               "integration_seconds": perf_counter() - stage_start,
                               "native_depth_rms_difference": float(np.sqrt(np.mean(delta ** 2)))}
                    result = publisher.publish(target, attempt,
                                               f"postXP {name} · {LABELS[name]} · λ={weight:g}",
                                               mesh, details, [], baseline, None, stage_start, cancel)
                    progress(result)
            if failures:
                raise ValueError("Some postXP surfaces could not be calculated. Completed surfaces remain available. "
                                 + "; ".join(failures))
        return result
