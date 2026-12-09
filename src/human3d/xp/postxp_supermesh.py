"""Automatic target-frame postXP workflow and publication."""
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from threading import Event
from uuid import uuid4

import numpy as np

from ..originals import OriginalStore
from .backend import check_cancel, sha
from .highpoly import HighPolyService
from .highpoly_mesh import BLOCK, mapped_mesh
from .highpoly_photo import project, rasterize
from .postxp import LABELS, PostXPSettings, compact
from .postxp_evidence import cached, normal_evidence
from .postxp_fusion import observe, pixel_depth_range
from .postxp_replace import layers, solve_chart
from .postxp_trim import clip_and_replace
from .postxp_artifacts import ArtifactCatalog, RAW, INDEPENDENT, REGISTERED, FINAL, FULL, subset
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


def initial_attribution(vertices, faces, front, back, view, cancel, *, image_labels=False, evidence=None):
    foreground, skin, covered, framed = evidence if evidence is not None else view.raster(len(front))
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
        self.catalog = ArtifactCatalog(self.highpoly.directory, self.attempt, self.highpoly.results())
        self.started = perf_counter()
        self.solver_revision = [sha(Path(__file__).with_name(module))
                                for module in ("postxp.py", "postxp_fusion.py", "postxp_replace.py")]
        self.layer_revision = sha(Path(__file__).with_name("highpoly_photo.py"))
        self.warnings = {}
        self.regional = []
        self.normals = {}
        self.working_normal = None
        self.projected_evidence = {}
        self.reference_use = {"target": 0, "support": 0}

    def view(self, photo, *, isolation=None, mask=None):
        return view_evidence(self.directory, self.originals.path(photo.digest), photo, self.highpoly.settings,
                             self.highpoly.pose_model, self.cancel, isolation=isolation, mask=mask)

    def raster(self, view, size):
        key = view.photo.digest, size
        if key not in self.projected_evidence:
            self.projected_evidence[key] = view.raster(size)
        return self.projected_evidence[key]

    def record(self, result, details, stage, mesh=None):
        region = details.get("region", FULL)
        self.catalog.record(result, details.get("source_photo_sha256", self.target.digest),
                            details.get("source_photo", self.target.name),
                            FULL if region == "Target visible surface" else region, stage, mesh)

    def publish(self, stage, mesh, details, parent=None, files=(), *, processing_stage=REGISTERED):
        details = {**details, "processing_stage": processing_stage}
        # Persist an already completed surface even if cancellation has just been requested.
        reuse = self.catalog.find(mesh)
        result = self.highpoly.publish(self.target, self.attempt, stage, mesh, details, files,
                                       parent, None, self.started, Event(),
                                       **({"reuse": reuse} if reuse is not None else {}))
        self.record(result, details, processing_stage, mesh)
        self.progress(result)
        return result

    def debug(self, stage, vertices, faces, details, parent, *, compact_mesh=True):
        if not len(faces):
            return
        mesh = subset(vertices, faces) if compact_mesh else (vertices, faces)
        existing = self.catalog.find(mesh)
        if (existing is not None and self.catalog.contains(existing)
                and all(existing.metadata["diagnostics"].get(key) == details.get(key)
                        for key in ("source_photo_sha256", "region", "native_depth_interval_connectivity"))):
            self.record(existing, details, stage)
            return
        metadata = {**details, "debug_artifact": True}
        self.publish(f"postXP C · {details['region']} · {stage}", mesh, metadata, parent,
                     processing_stage=stage)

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

    def chart(self, view, name, domain, front, behind, options, job, parent, transform=None):
        source = options.sources[0]
        if len(options.sources) > 1 or len(options.weights) > 1:
            self.warnings["Legacy variants"] = "Only the first explicitly saved source and weight are used."
        prediction = self.normal(view, source, job)
        if prediction is None:
            return None
        vectors, provenance = prediction
        status = "hit"
        def build():
            nonlocal status
            status = "miss"
            self.progress(f"Integrating {name} · {view.photo.name} · {LABELS[source]}")
            statistics = {}
            points, triangles, field, absolute = solve_chart(front, behind, domain, vectors, options, self.cancel,
                                                            diagnostics=statistics)
            return dict(vertices=points, faces=triangles, field=field, absolute=absolute,
                        statistics=np.asarray(json.dumps(statistics)))

        try:
            # The effective per-chart policy is part of the geometry key; upstream
            # view, layer, normal and raw-reference cache identities are unchanged.
            identity = [self.solver_revision, view_identity(view), provenance["cache_asset"],
                        asdict(replace(options, regional={})),
                        sha256(domain.tobytes() + front.tobytes() + behind.tobytes()).hexdigest()]
            asset, data = cached(self.directory, "replacement-chart", identity,
                                 ("vertices", "faces", "field", "absolute", "statistics"), build, self.cancel)
        except (ValueError, ArithmeticError, RuntimeError, OSError) as error:
            check_cancel(self.cancel)
            self.warnings[f"{view.photo.name} · {name}"] = str(error)
            return None
        self.progress(f"Chart {status} · {name} · {view.photo.name}")
        points, triangles = data["vertices"], data["faces"]
        aligned = points if transform is None else transform.inverse(points)
        details = dict(experimental_method="postXP", architecture="C", region=name,
                       source_photo=view.photo.name, source_photo_sha256=view.photo.digest,
                       configuration=source, depth_reference_weight=options.weights[0],
                       depth_filter=options.depth_filter, surface_resolution=options.resolution,
                       native_depth_interval_connectivity=options.native_depth_interval_connectivity,
                       chart_statistics=json.loads(data["statistics"].item()),
                       normal_prediction={**provenance, "output_dimensions": list(vectors.shape)},
                       evidence_cache=asset.name, chart_cache=status, absolute_samples=int(data["absolute"].sum()),
                       relative_only_samples=int(np.isfinite(data["field"]).sum()-data["absolute"].sum()),
                       outcome="partial" if not data["absolute"].any() else "complete",
                       registration="target identity" if transform is None else {
                           "rotation": transform.rotation.tolist(), "scale": transform.scale,
                           "translation": transform.offset.tolist(), "landmark_rms": transform.rms,
                           "correspondences": transform.count, "camera": "crop-relative orthographic"})
        if transform is not None:
            self.debug(INDEPENDENT, points, triangles, details, parent, compact_mesh=False)
        result = self.publish(f"postXP C · {name} · {LABELS[source]}", (aligned, triangles), details, parent)
        if transform is None:
            self.record(result, details, INDEPENDENT)
        self.regional.append(result.id)
        return points, aligned, triangles, data["field"], data["absolute"], details, result.id

    def apply_chart(self, chart, candidate, front, behind, camera_vertices, side):
        points, aligned, triangles, field, absolute, details, artifact = chart
        yx = np.rint(project(points, len(field))).astype(int)
        placed = absolute[yx[:,1], yx[:,0]]
        use = placed[triangles].all(axis=1)
        if not use.any():
            return
        self.debug("Native geometry before trimming", self.vertices, self.faces[candidate], details, artifact)
        self.debug("Clipped photographic surface", aligned, triangles[use], details, artifact)
        check_cancel(self.cancel)
        self.progress(f"Clipping and joining native shell · {details['region']} · {details['source_photo']}")
        result = clip_and_replace(self.vertices, self.faces, camera_vertices, aligned, points,
                                  triangles[use], candidate, front, behind, self.cancel,
                                  artifact=lambda stage, vertices, faces: self.debug(
                                      stage, vertices, faces, details, artifact))
        if result is None:
            self.warnings[artifact] = "Independent chart retained separately. No corresponding visible shell cut."
            return
        self.debug("Regional replacement result", result.vertices, result.faces, details, artifact)
        group = len(self.group_info)
        native_ids = self.native_ids[result.affected]
        self.groups[native_ids] = group
        self.vertices, self.faces = result.vertices, result.faces
        parents = result.owners
        inherited = self.face_kind[parents].copy()
        inherited[result.clipped & (self.native_ids[parents] >= 0)] = 1
        self.native_ids = np.concatenate((self.native_ids[parents],
                                          np.full(result.chart_faces + result.transitions, -1)))
        self.face_sources = np.concatenate((self.face_sources[parents], np.full(result.chart_faces, group),
                                            np.full(result.transitions, -2)))
        edits = self.face_edit_source[parents].copy()
        edits[result.clipped] = group
        self.face_edit_source = np.concatenate((edits, np.full(result.chart_faces + result.transitions, group)))
        self.face_kind = np.concatenate((inherited, np.repeat([2, 3], [result.chart_faces, result.transitions])))
        self.reference_use[side] += int(result.affected.sum())
        self.group_info.append({**details, "source": details["source_photo_sha256"], "surface_artifact": artifact,
                                "native_faces_removed": int(result.removed.sum()),
                                "native_faces_partially_clipped": int((result.affected & ~result.removed).sum()),
                                "retained_native_fragments": int((result.clipped & (self.native_ids[:len(parents)] >= 0)).sum()),
                                "independent_faces": result.chart_faces, "transition_faces": result.transitions,
                                "unmatched_boundary_edges": result.unmatched})
        if result.unmatched:
            self.warnings[artifact] = f"{result.unmatched} cut/chart boundary edges remain open without geometric correspondence."

    def layer_maps(self, vertices, faces, size, identity):
        key = [size, identity, self.layer_revision]
        _, data = cached(self.directory, "surface-layers", key, ("front", "behind"),
                         lambda: dict(zip(("front","behind"), layers(vertices,faces,size,self.cancel))), self.cancel)
        return data["front"],data["behind"]

    def run(self):
        self.highpoly.results_directory.mkdir(exist_ok=True)
        self.progress(f"Resolving Raw HighPoly · {self.target.name}")
        raw = self.highpoly.generate(self.target, self.cancel, self.progress, raw_only=True)
        with mapped_mesh(raw) as (raw_points, raw_faces):
            try:
                return self.run_geometry(raw, raw_points, raw_faces)
            finally:
                # The attempt and traceback can outlive a cancelled worker.
                self.vertices = self.faces = None

    def run_geometry(self, raw, raw_points, raw_faces):
        self.record(raw, {}, RAW, (raw_points, raw_faces))
        self.vertices,self.faces = raw_points,raw_faces
        self.native_ids = np.arange(len(raw_faces))
        self.face_sources = np.full(len(raw_faces),-1)
        self.face_kind = np.zeros(len(raw_faces), np.uint8)
        self.face_edit_source = np.full(len(raw_faces), -1)
        self.groups = np.full(len(raw_faces),-1)
        self.group_info = []
        identity = [raw.metadata["artifacts"][name]["sha256"] for name in ("vertices.npy","faces.npy")]
        isolation = raw.metadata["diagnostics"]["backend"]["subject_isolation"]
        mask = verified(raw,"subject-mask.png").read_bytes() if "subject-mask.png" in raw.metadata["artifacts"] else None
        primary = self.view(self.target,isolation=isolation,mask=mask)
        if primary.issue:
            self.warnings["Target landmarks"] = primary.issue
        size = self.settings.resolution
        front,behind = self.layer_maps(raw_points,raw_faces,size,identity)
        back = np.where(np.isfinite(behind),behind,front)
        labels,observation,joints,_ = initial_attribution(raw_points,raw_faces,front,back,primary,self.cancel,evidence=self.raster(primary,size))
        self.progress(f"Assigning observed surface domains · {self.target.name}")
        partitions = segments(primary.crop_points())
        overrides = {name: self.settings.for_region(name) for name in self.settings.regional if name in NAMES}
        with TemporaryDirectory(prefix=".postxp-",dir=self.highpoly.results_directory) as work:
            folder = Path(work)
            atlases = {}
            for name,options in [*overrides.items(), ("Target visible surface",self.settings)]:
                check_cancel(self.cancel)
                n = options.resolution
                f,b = (front,behind) if n==size else self.layer_maps(raw_points,raw_faces,n,identity)
                fg = self.raster(primary,n)[0]
                if n not in atlases:
                    atlases[n] = region_map(np.where(fg,0,np.nan),partitions)
                atlas = atlases[n]
                domain = fg & (atlas == NAMES.index(name)) if name in overrides else fg & ~np.isin(
                    atlas,[NAMES.index(key) for key in overrides])
                if not domain.any():
                    continue
                result = self.chart(primary,name,domain,f,b,options,folder,raw.id)
                if result:
                    if name == "Target visible surface":
                        points, _, triangles, _, _, details, artifact = result
                        cols, rows = np.rint(project(points[triangles].mean(axis=1), n)).astype(int).T
                        owners = atlas[rows, cols]
                        for index, region_name in enumerate(REGIONS):
                            selected = triangles[owners == index]
                            if len(selected):
                                region = self.publish(f"postXP C · {region_name}", compact(points, selected),
                                                      {**details, "region": region_name, "chart_artifact": artifact},
                                                      artifact, processing_stage="Individual anatomical region")
                                self.regional.append(region.id)
                    check_cancel(self.cancel)
                    self.apply_chart(result,self.native_ids>=0,f,np.where(np.isfinite(b),b,f),
                                     self.vertices,"target")
            for photo in dict.fromkeys(p.digest for p in self.service.supporting if p.digest != self.target.digest):
                support = next(p for p in self.service.supporting if p.digest == photo)
                self.progress(f"Acquiring complementary evidence · {support.name}")
                try:
                    view = self.view(support)
                except (OSError,ValueError,RuntimeError) as error:
                    check_cancel(self.cancel)
                    self.warnings[support.name] = str(error)
                    continue
                registered = False
                raster = {}
                support_joints = view.joints()
                for index,name in enumerate(REGIONS):
                    retained = self.native_ids >= 0
                    candidate = retained.copy()
                    candidate[retained] = (observation[self.native_ids[retained]] < 2) & (labels[self.native_ids[retained]] == index)
                    if not candidate.any():
                        continue
                    transform = register(name,joints,support_joints)
                    if transform is None or view.mask is None:
                        continue
                    registered = True
                    options = self.settings.for_region(name)
                    n = options.resolution
                    if n not in raster:
                        raster[n] = self.raster(view,n)[0]
                    self.progress(f"Registering {name} · {support.name}")
                    mapped = transform.apply(raw_points)
                    spec = [identity, transform.rotation.tolist(),transform.scale,transform.offset.tolist()]
                    f,b = self.layer_maps(mapped,raw_faces,n,spec)
                    ownership = self.native_ids[candidate]
                    with np.errstate(invalid="ignore"):
                        region_front = rasterize(mapped,raw_faces[ownership],n,self.cancel)
                        overlap = np.isfinite(region_front) & (np.abs(region_front-f) <= pixel_depth_range(f))
                    domain = raster[n] & overlap
                    if not domain.any():
                        continue
                    result = self.chart(view,name,domain,f,b,options,folder,raw.id,transform)
                    if result:
                        result[5]["registration"]["foreground_proxy_overlap_samples"] = int(domain.sum())
                        self.apply_chart(result,candidate,f,np.where(np.isfinite(b),b,f),
                                         transform.apply(self.vertices),"support")
                if not registered:
                    self.warnings[support.name] = view.issue or "No observable complementary region with solvable registration."
            if not self.group_info:
                stage = "Experimental postXP · SuperMesh (reference only)"
            elif self.warnings:
                stage = "Experimental postXP · SuperMesh C (partial)"
            else:
                stage = "Experimental postXP · SuperMesh C"
            provenance = folder / "postxp-face-provenance.npz"
            np.savez_compressed(provenance,native_region=labels,native_observation=observation,
                                replacement_source=self.groups,final_face_source=self.face_sources,
                                final_native_face=self.native_ids, final_face_kind=self.face_kind.astype(np.uint8),
                                final_face_edit_source=self.face_edit_source,
                                final_face_kind_labels=np.array(["native", "clipped_native", "independent", "transition"]))
            used, reindex = np.unique(self.faces,return_inverse=True)
            mesh = self.vertices[used], reindex.reshape(self.faces.shape)
            return self.publish(stage,mesh,dict(experimental_method="postXP",architecture="C",
                                surface_resolution=size,reference_result=raw.id, target_frame=self.target.digest,
                                regional_results=self.regional,replacement_counts=self.reference_use,
                                replacement_sources=self.group_info,warnings=self.warnings,
                                requested_normal_sources=list(self.settings.sources),
                                native_depth_interval_connectivity=self.settings.native_depth_interval_connectivity,
                                postxp_settings=asdict(self.settings),
                                supporting_photos=[photo.digest for photo in self.service.supporting],
                                outcome="partial" if self.warnings or not self.group_info else "complete"),
                                raw.id,[provenance], processing_stage=FINAL)
