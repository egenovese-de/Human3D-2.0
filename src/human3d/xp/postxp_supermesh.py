"""Automatic target-frame postXP workflow and publication."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import numpy as np
from scipy import ndimage

from ..originals import OriginalStore
from ..reconstruction import write_json
from .backend import check_cancel, sha
from .highpoly import HighPolyService
from .highpoly_mesh import BLOCK
from .highpoly_photo import project
from .postxp import LABELS, PostXPSettings, triangulate
from .postxp_evidence import cached, normal_evidence
from .postxp_fusion import depths, fuse_front, observe, patch_displacements, pixel_depth_range, seam_residual, solve_patch, stitch
from .postxp_views import REGIONS, UNASSIGNED, label_points, register, segments, view_evidence, view_identity
from .service import verified

NAMES = (*REGIONS, UNASSIGNED)


def pixel_points(depth):
    rows, cols = np.where(np.isfinite(depth))
    size = len(depth)
    return rows, cols, np.column_stack(((cols + .5) * 2 / size - 1, 1 - (rows + .5) * 2 / size, depth[rows, cols]))


def region_map(front, parts):
    rows, cols, points = pixel_points(front)
    indices = np.full(front.shape, -1, np.int16)
    if parts:
        dimension = next(iter(parts.values()))[0].size
        points = points[:, :dimension]
    indices[rows, cols] = label_points(points, parts)
    return indices


def initial_attribution(vertices, faces, front, back, view, cancel, *, image_labels=False):
    foreground, skin, covered, framed = view.raster(len(front))
    rows, cols, points = pixel_points(front)
    mid = (points[:, 2] + back[rows, cols]) * .5
    finite = mid[np.isfinite(mid)]
    joints = view.joints(float(np.median(finite)) if len(finite) else 0.)
    image_parts = segments(view.crop_points())
    parts = (image_parts if image_labels else segments(joints)) or image_parts
    dimension = next(iter(parts.values()))[0].size if parts else 3
    labels = np.full(len(faces), len(REGIONS), np.int16)
    # Separate target-visible patches, possible clothing and skin-color candidates.
    observation = np.zeros(len(faces), np.uint8)
    variation = pixel_depth_range(front)
    for start in range(0, len(faces), BLOCK):
        check_cancel(cancel)
        end = start + BLOCK
        centers, (y, x), visible, in_frame = observe(vertices[faces[start:end]], front, back, variation)
        labels[start:end] = label_points(centers[:, :dimension], parts)
        recorded = observation[start:end]
        recorded[in_frame & framed[y, x]] = 1
        recorded[visible & foreground[y, x]] = 2
        recorded[visible & covered[y, x]] = 3
        recorded[visible & skin[y, x]] = 4
    return labels, observation, joints, parts


@dataclass(frozen=True)
class PostXPService:
    highpoly: HighPolyService
    settings: PostXPSettings = PostXPSettings()
    supporting: tuple = ()

    def generate(self, target, cancel, progress):
        return _Attempt(self, target, cancel, progress).run()


class _Attempt:
    def __init__(self, service, target, cancel, progress):
        self.service, self.target, self.cancel, self.progress = service, target, cancel, progress
        self.highpoly = service.highpoly
        self.settings = service.settings
        self.directory = self.highpoly.directory / "postxp-cache"
        self.originals = OriginalStore(self.highpoly.directory)
        self.attempt = uuid4().hex
        self.started = perf_counter()
        self.solver_revision = [sha(Path(__file__).with_name(module))
                                for module in ("postxp.py", "postxp_fusion.py")]
        self.warnings = {}
        self.regional = []
        self.normals = {}
        self.working_normal = None
        self.working_support = None
        self.reference_use = {"target": 0, "support": 0}

    def view(self, photo, *, isolation=None, mask=None):
        return view_evidence(self.directory, self.originals.path(photo.digest), photo, self.highpoly.settings,
                             self.highpoly.pose_model, self.cancel, isolation=isolation, mask=mask)

    def publish(self, stage, mesh, details, parent=None, files=()):
        result = self.highpoly.publish(self.target, self.attempt, stage, mesh, details, files,
                                       parent, None, self.started, self.cancel)
        self.progress(result)
        return result

    def depth_maps(self, vertices, faces, size, extra=None):
        identity = [self.mesh_identity, size, extra]
        _, data = cached(self.directory, "depth", identity, ("front", "back"),
                         lambda: dict(zip(("front", "back"), depths(vertices, faces, size, self.cancel))),
                         self.cancel)
        return data["front"], data["back"]

    def normal(self, view, name, job):
        key = view.photo.digest, name
        if key in self.normals and self.normals[key] is None:
            return None
        if self.working_normal is not None and self.working_normal[0] == key:
            return self.working_normal[1]
        try:
            if key in self.normals:
                metadata = self.normals[key]
                with np.load(self.directory / metadata["cache_asset"], allow_pickle=False) as data:
                    normal = data["normals"], metadata
            else:
                folder = job / view.photo.digest
                folder.mkdir(exist_ok=True)
                normal = normal_evidence(self.directory, view.source, view.photo, view.isolation,
                                         view.mask, folder, name, self.highpoly, self.cancel, self.progress)
                self.normals[key] = normal[1]
        except (OSError, RuntimeError, ValueError) as error:
            check_cancel(self.cancel)
            self.warnings[f"{view.photo.name} · {name}"] = str(error)
            self.normals[key] = None
            return None
        self.working_normal = key, normal
        return normal

    def patches(self, view, region, front, domain, options, job, parent, *, transform=None, rear=None, attachment=None):
        if not (domain & np.isfinite(front)).any():
            return
        selected = False
        for name in dict.fromkeys(options.sources):
            normal = self.normal(view, name, job)
            if normal is None:
                continue
            vectors, provenance = normal
            for weight in dict.fromkeys(options.weights):
                def build():
                    self.progress(f"Integrating {region} · {view.photo.name} · {LABELS[name]}")
                    solved = solve_patch(front, domain, vectors, options, weight, self.cancel,
                                         rear=rear, attachment=attachment)
                    if solved is None:
                        raise ValueError("No visible projected geometry for this region.")
                    surface, (points, faces) = solved
                    return {"field": surface, "vertices": points, "faces": faces}

                try:
                    identity = [self.mesh_identity, self.solver_revision, view_identity(view), region, provenance["cache_asset"],
                                options.resolution, options.depth_filter, weight,
                                sha256(domain.tobytes() + front.tobytes()).hexdigest(),
                                sha256(rear.tobytes()).hexdigest() if rear is not None else None,
                                sha256(attachment.tobytes()).hexdigest() if attachment is not None else None]
                    cache, data = cached(self.directory, "surface", identity, ("field", "vertices", "faces"),
                                         build, self.cancel)
                    points = data["vertices"] if transform is None else transform.inverse(data["vertices"])
                    if not np.isfinite(points).all():
                        raise ValueError("The region could not be represented in target coordinates.")
                except (ArithmeticError, OSError, RuntimeError, ValueError) as error:
                    check_cancel(self.cancel)
                    self.warnings[f"{view.photo.name} · {region} · {name}"] = str(error)
                    continue
                label = f"postXP · {region} · {name} · λ={weight:g}"
                if transform is not None:
                    label += f" · {view.photo.name}"
                details = {"experimental_method": "postXP", "region": region,
                           "surface_resolution": options.resolution, "configuration": name,
                           "depth_reference_weight": weight, "depth_filter": options.depth_filter,
                           "source_photo": view.photo.name, "source_photo_sha256": view.photo.digest,
                           "normal_prediction": provenance, "surface_cache_asset": cache.name,
                           "surface_role": "photo-visible outer surface", "target_frame": self.target.digest}
                if transform is not None:
                    details["registration"] = {"rms_in_support_crop": transform.rms, "correspondences": transform.count}
                result = self.publish(label, (points, data["faces"]), details, parent)
                self.regional.append(result.id)
                # Additional variants remain independently inspectable. The
                # first successful configured variant supplies this view.
                if not selected:
                    selected = True
                    yield result, data["field"]

    def assign(self, indices, geometry, occlusion, domain, field, group, transform=None):
        front, back = occlusion
        variation = pixel_depth_range(front)
        domain, residual = seam_residual(front, field, domain)
        count = 0
        for start in range(0, len(indices), BLOCK):
            check_cancel(self.cancel)
            rows = indices[start:start + BLOCK]
            triangles = geometry[self.faces[rows]]
            selected, delta = patch_displacements(triangles, front, back, variation, domain, residual,
                                                   transform.inverse if transform is not None else None)
            changed = np.isfinite(delta).all(1) & np.any(delta != 0, axis=1)
            chosen = rows[selected[changed]]
            self.groups[chosen] = group
            self.delta[chosen] = delta[changed]
            count += len(chosen)
        return count

    def run(self):
        self.highpoly.results_directory.mkdir(exist_ok=True)
        try:
            self.progress(f"Target · {self.target.name} · resolving Raw HighPoly")
            raw = self.highpoly.generate(self.target, self.cancel, self.progress, raw_only=True)
        except (MemoryError, OSError, RuntimeError, ValueError) as error:
            check_cancel(self.cancel)
            self.warnings["Raw HighPoly"] = str(error)
            with TemporaryDirectory(prefix=".postxp-", dir=self.highpoly.results_directory) as work:
                return self.partial(Path(work))

        self.vertices, self.faces = self.highpoly.mesh(raw)
        self.mesh_identity = [raw.metadata["artifacts"][name]["sha256"] for name in ("vertices.npy", "faces.npy")]
        isolation = raw.metadata["diagnostics"]["backend"]["subject_isolation"]
        mask = verified(raw, "subject-mask.png").read_bytes() if "subject-mask.png" in raw.metadata["artifacts"] else None
        primary = self.view(self.target, isolation=isolation, mask=mask)
        if primary.issue:
            self.warnings["Target landmarks"] = primary.issue
        secondary = []
        # Supports are only inferred in image space here. No supporting image
        # can trigger a full volumetric PIFuHD pass.
        for photo in self.service.supporting:
            if photo.digest == self.target.digest:
                continue
            self.progress(f"Support · {photo.name} · finding local observations")
            try:
                view = self.view(photo)
                if view.issue:
                    self.warnings[photo.name] = view.issue
                secondary.append(view)
            except (OSError, ValueError) as error:
                self.warnings[photo.name] = str(error)
        base = self.depth_maps(self.vertices, self.faces, self.settings.resolution)
        self.labels, observation, joints, parts = initial_attribution(
            self.vertices, self.faces, *base, primary, self.cancel, image_labels=not secondary)
        protected = (observation == 2) | (observation == 4)
        self.groups = np.full(len(self.faces), -1, np.int32)
        self.delta = np.zeros((len(self.faces), 3), dtype=self.vertices.dtype)
        self.group_info = []
        self.vertex_regions = [[] for _ in NAMES]
        vertex_labels = np.full(len(self.vertices), len(REGIONS), dtype=np.int16)
        if parts and secondary:
            dimension = next(iter(parts.values()))[0].size
            for start in range(0, len(self.vertices), BLOCK):
                check_cancel(self.cancel)
                vertex_labels[start:start + BLOCK] = label_points(
                    self.vertices[start:start + BLOCK, :dimension], parts)
            self.vertex_regions = [np.flatnonzero(vertex_labels == index) for index in range(len(NAMES))]
        support_info = {view.photo.digest: {"name": view.photo.name, "regions": {}} for view in secondary}
        if not secondary and not self.settings.regional:
            with TemporaryDirectory(prefix=".postxp-", dir=self.highpoly.results_directory) as work:
                return self.single_view(primary, raw, base, observation, parts, Path(work))
        registrations = []
        for view in secondary:
            other = view.joints()
            transforms = {name: transform for name in REGIONS if (transform := register(name, joints, other))}
            registrations.append((view, transforms))
        unresolved = {}
        with TemporaryDirectory(prefix=".postxp-", dir=self.highpoly.results_directory) as work:
            folder = Path(work)
            current_raster = None
            for index, name in enumerate(NAMES):
                check_cancel(self.cancel)
                indices = np.flatnonzero(self.labels == index)
                if not len(indices):
                    if name != UNASSIGNED:
                        unresolved[name] = "No localized native geometry or correspondence"
                    continue
                options = self.settings.for_region(name)
                if current_raster != options.resolution:
                    current_raster = options.resolution
                    front, back = base if options.resolution == self.settings.resolution else self.depth_maps(
                        self.vertices, self.faces, options.resolution)
                    projected_regions = region_map(front, parts)
                    foreground, _, covered, _ = primary.raster(options.resolution)
                focal = projected_regions == index
                # Neighboring regions overlap at the raster scale for integration
                # while a native triangle belongs to only one final replacement.
                domain = ndimage.binary_dilation(focal) & foreground
                for _, field in self.patches(primary, name, front, domain, options, folder, raw.id):
                    allowed = indices[protected[indices]]
                    group = len(self.group_info)
                    count = self.assign(allowed, self.vertices, (front, back), domain & ~covered, field, group)
                    self.group_info.append({"region": name, "source": self.target.digest, "triangles": count})
                    self.reference_use["target"] += count
                candidates = [(view, transforms) for view, transforms in registrations if name in transforms]
                candidates.sort(key=lambda item: (item[1][name].rms / item[1][name].scale, -item[1][name].count))
                for view, transforms in candidates:
                    remaining = indices[~protected[indices] & (self.groups[indices] < 0)]
                    if not len(remaining):
                        break
                    info = support_info[view.photo.digest]["regions"]
                    result = self.apply_support(view, name, transforms, options, remaining, observation,
                                                folder, raw.id)
                    info[name] = result
                inferred = int(np.count_nonzero(self.groups[indices] < 0))
                if inferred:
                    unresolved[name] = f"{inferred} original triangles retained as inferred/reference surface"
            for view, transforms in registrations:
                record = support_info[view.photo.digest]
                record["registered_regions"] = list(transforms)
                if not record["regions"]:
                    record["reason"] = "No usable regional correspondence" if not transforms else "No unresolved patch with usable coverage"
            details = self.details(unresolved, support_info)
            details["reference_result"] = raw.id
            details["native_face_observation_counts"] = {
                name: int(np.count_nonzero(observation == index)) for index, name in enumerate(
                    ("outside frame", "occluded or unresolved", "visible outer surface, material unknown", "possible clothing",
                     "visible skin-color candidate"))}
            details["fusion_key"] = sha256(json.dumps([self.mesh_identity, view_identity(primary),
                                                     [view_identity(view) for view in secondary],
                                                     asdict(self.settings), self.group_info,
                                                     sorted(normal["cache_asset"] for normal in self.normals.values()
                                                            if normal is not None), self.warnings],
                                                    sort_keys=True).encode()).hexdigest()
            fusion_identity = [details["fusion_key"], sha256(self.groups.tobytes() + self.delta.tobytes()).hexdigest()]

            def assemble():
                self.progress("Stitching the registered patches and retained native triangles")
                return dict(zip(("vertices", "faces"),
                                stitch(self.vertices, self.faces, self.groups, self.delta, self.cancel)))

            _, fused = cached(self.directory, "supermesh", fusion_identity, ("vertices", "faces"),
                              assemble, self.cancel)
            diagnostic = folder / "postxp-fusion.json"
            write_json(diagnostic, details)
            mapping = folder / "postxp-face-provenance.npz"
            np.savez_compressed(mapping, native_region=self.labels, native_observation=observation,
                                replacement_source=self.groups)
            return self.publish("Experimental postXP · SuperMesh", (fused["vertices"], fused["faces"]),
                                details, raw.id, [diagnostic, mapping])

    def single_view(self, primary, raw, base, observation, parts, folder):
        front, back = base
        foreground, _, _, _ = primary.raster(self.settings.resolution)
        domain = foreground & np.isfinite(front) & np.isfinite(back)
        # A sole target provides the visible outer surface, including clothing.
        # Material guesses remain provenance and cannot cut holes in that surface.
        protected = observation >= 2
        selected = np.flatnonzero(protected)
        unresolved = {}
        labels = region_map(front, parts)
        output = None
        for solved, field in self.patches(primary, "connected photo surface", front, domain,
                                          self.settings, folder, raw.id, rear=back, attachment=domain):
            configuration = solved.metadata["diagnostics"]
            output = self.coherent_result(primary, raw, front, back, field, domain, selected,
                                          configuration, observation, folder)
            for index, name in enumerate(NAMES):
                self.progress(f"Publishing {name} · {primary.photo.name}")
                active = (labels == index) & np.isfinite(field)
                if not active.any():
                    unresolved[name] = "No localized visible sample"
                    continue
                ids = np.full(active.shape, -1, np.int32)
                ids[active] = np.arange(np.count_nonzero(active))
                try:
                    mesh = triangulate(ids, field[active])
                except ValueError:
                    unresolved[name] = "Visible samples do not span a triangular patch"
                    continue
                details = {**configuration, "region": name, "regional_partition": "projected pose landmarks"}
                region = self.publish(f"postXP · {name} · {configuration['configuration']}", mesh, details, solved.id)
                self.regional.append(region.id)
        if output is not None:
            mesh, details, mapping = output
            return self.publish("Experimental postXP · SuperMesh", mesh,
                                {**details, "regional_results": self.regional,
                                 "unresolved": {**details["unresolved"], **unresolved},
                                 "warnings": self.warnings}, raw.id, [mapping])
        details = self.details({"body": "Selected normal prediction unavailable or unsolvable"}, {})
        details["reference_result"] = raw.id
        details["requested_normal_sources"] = list(self.settings.sources)
        return self.publish("Experimental postXP · SuperMesh (reference only)", (self.vertices, self.faces),
                            details, raw.id)

    def coherent_result(self, primary, raw, front, back, field, domain, indices, configuration, observation, folder):
        count = self.assign(indices, self.vertices, (front, back), domain, field, 0)
        self.reference_use["target"] = count
        self.group_info.append({"source": self.target.digest, "triangles": count, "region": "connected photo surface"})
        inferred = self.groups < 0
        unresolved = {name: int(np.count_nonzero(inferred & (self.labels == index)))
                      for index, name in enumerate(NAMES) if np.any(inferred & (self.labels == index))}
        details = {**self.details(unresolved, {}), "reference_result": raw.id,
                   "normal_prediction": configuration["normal_prediction"],
                   "configuration": configuration["configuration"],
                   "depth_reference_weight": configuration["depth_reference_weight"],
                   "depth_filter": configuration["depth_filter"],
                   "fusion": "connected screened depth with native attachment, shared native vertices",
                   "requested_normal_sources": list(self.settings.sources),
                   "single_photo_region_transforms": "identity"}
        selected = ~inferred
        identity = [self.mesh_identity, view_identity(primary), configuration["surface_cache_asset"],
                    sha256(selected.tobytes()).hexdigest(), *self.solver_revision]
        def assemble():
            self.progress("Applying the continuous depth field through shared mesh edges")
            return dict(zip(("vertices", "faces"),
                            fuse_front(self.vertices, self.faces, selected, front, domain, field, self.cancel)))
        _, fused = cached(self.directory, "supermesh", identity, ("vertices", "faces"), assemble, self.cancel)
        mapping = folder / "postxp-face-provenance.npz"
        np.savez_compressed(mapping, native_region=self.labels, native_observation=observation,
                            replacement_source=self.groups)
        return (fused["vertices"], fused["faces"]), details, mapping

    def support_proxy(self, view, transforms):
        if self.working_support is not None and self.working_support[0] == view.photo.digest:
            return self.working_support[1:]
        torso = transforms.get("chest") or transforms.get("pelvis/gluteal")
        common = torso or min(transforms.values(), key=lambda item: item.rms / item.scale)
        mapped = common.apply(self.vertices).astype(self.vertices.dtype)
        for name, transform in transforms.items():
            check_cancel(self.cancel)
            members = self.vertex_regions[REGIONS.index(name)]
            mapped[members] = transform.apply(self.vertices[members])
        identity = {name: [transform.rotation.tolist(), transform.scale, transform.offset.tolist()]
                    for name, transform in transforms.items()}
        self.working_support = view.photo.digest, mapped, identity
        return mapped, identity

    def apply_support(self, view, region, transforms, options, indices, observation, job, parent):
        transform = transforms[region]
        note = {"registration_rms_in_support_crop": transform.rms, "correspondences": transform.count,
                "replaced_triangles": 0}
        if view.mask is None:
            return {**note, "reason": "No localized supporting foreground for a visibility test"}
        self.progress(f"Registering {region} · {view.photo.name}")
        posed, registration_key = self.support_proxy(view, transforms)
        mapped = posed.copy()
        region_faces = self.faces[self.labels == REGIONS.index(region)]
        members = np.unique(region_faces)
        mapped[members] = transform.apply(self.vertices[members])
        transform_key = [view_identity(view), registration_key, region]
        front, back = self.depth_maps(mapped, self.faces, options.resolution, transform_key)
        patch_front, _ = self.depth_maps(mapped, region_faces, options.resolution, [*transform_key, "region only"])
        foreground, skin, covered, _ = view.raster(options.resolution)
        variation = pixel_depth_range(front)
        with np.errstate(invalid="ignore"):
            overlapped = np.isfinite(patch_front) & (np.abs(patch_front - front) <= variation)
        domain = overlapped & foreground
        if not domain.any():
            return {**note, "reason": "The registered patch is outside foreground or occluded"}
        for _, field in self.patches(view, region, front, domain, options, job, parent, transform=transform):
            group = len(self.group_info)
            count = 0
            edges = observation[indices] == 3
            if (~edges).any():
                count += self.assign(indices[~edges], mapped, (front, back), domain & ~covered, field, group, transform)
            if edges.any() and skin.any():
                count += self.assign(indices[edges], mapped, (front, back), domain & skin, field, group, transform)
            self.reference_use["support"] += count
            self.group_info.append({"region": region, "source": view.photo.digest, "triangles": count})
            note["replaced_triangles"] = count
        return note

    def details(self, unresolved, supports):
        return {"experimental_method": "postXP", "surface_resolution": self.settings.resolution,
                "outcome": "partial" if unresolved or self.warnings else "complete",
                "regional_results": self.regional, "unresolved": unresolved, "warnings": self.warnings,
                "supporting_views": supports, "replacement_counts": self.reference_use,
                "replacement_sources": self.group_info if hasattr(self, "group_info") else [],
                "target_frame": self.target.digest,
                "coverage_method": "foreground, native depth visibility and face-seeded material candidates"}

    def partial(self, job):
        primary = self.view(self.target)
        if not primary.mask:
            raise RuntimeError(f"No native volume or localized foreground for {self.target.name}. "
                               f"{self.warnings['Raw HighPoly']}")
        foreground, _, _, _ = primary.raster(self.settings.resolution)
        front = np.where(foreground, 0, np.nan).astype(np.float32)
        self.mesh_identity = ["relative-depth-partial", primary.photo.digest]
        solved = list(self.patches(primary, UNASSIGNED, front, foreground, self.settings, job, None))
        if not solved:
            raise RuntimeError("No native volume or solvable normal surface was available.")
        points, faces = self.highpoly.mesh(solved[0][0])
        details = self.details({region: "No native depth reference" for region in REGIONS}, {})
        details["surface_role"] = "relative depth only; no closed body or absolute depth"
        return self.publish("Experimental postXP · SuperMesh (partial surface)", (points, faces), details)
