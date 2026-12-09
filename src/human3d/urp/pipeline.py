"""Independent URP orchestrator. Legacy HighPoly is only an inference and storage adapter."""
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from uuid import uuid4
import json
import os
import numpy as np

from ..originals import OriginalStore
from ..xp.backend import Cancelled, LocalPIFuHD, check_cancel, sha
from .device import DeviceProvider, choose_device
from .evidence import EvidenceStore, PhotographicEvidence, associate_target_pose
from .registration import register_views
from .visibility import build_target
from .anatomy import fit_prior, REGIONS
from .geometry import ObjectiveSettings, fuse, reconstruct_iterative
from .topology import complete
from ..xp.highpoly_mesh import mapped_mesh
from ..xp.highpoly import HighPolyService, RAW
from ..xp.highpoly_settings import HighPolySettings

NATIVE_STAGE = "URP Native Geometry"
FINAL_STAGE = "URP Unified Geometry"
PRIOR_STAGE = "URP Anatomical Scaffold"
STAGES = (
    "Input and compute initialization", "Photographic evidence extraction",
    "Native geometry reconstruction", "Spatial registration",
    "Subject-relative anatomical scaffold", "Geometric evidence fusion",
    "Unified geometry reconstruction", "Surface and topology completion",
    "Persistence and publication",
)


@dataclass(frozen=True)
class ReconstructionContext:
    run_id: str
    requested_device: str
    effective_device: str
    grid: int
    coordinate_frame: str = "PIFuHD native normalized coordinates; absolute scale unknown"


class URPNativeStore(HighPolyService):
    """Reuse the raw adapter and artifact schema, never the legacy result store."""

    @property
    def results_directory(self):
        return self.directory / "urp-native-results"

    def raw_key(self, digest, mask_digest, implementation, *, legacy_extractor=False):
        key = super().raw_key(digest, mask_digest, implementation,
                              legacy_extractor=legacy_extractor)
        identity = getattr(self.provider, "cache_identity", None)
        if identity is None:
            return key
        return sha256(json.dumps([key, identity()], sort_keys=True).encode()).hexdigest()

    def find_raw(self, *keys):
        return next((r for r in self.results()
                     if r.metadata.get("raw_cache_key") in keys
                     and r.metadata.get("stage") == NATIVE_STAGE), None)

    def publish(self, target, attempt, stage, mesh, details, files, parent,
                key, started, cancel, *, reuse=None):
        if stage != RAW:
            raise RuntimeError("URP native adapter cannot publish legacy post-processing.")
        files = list(files)
        native = next((p for p in files if p.name == "native-vertices.npy"), None)
        backend = details.get("backend", {})
        for item in backend.get("native_normals", {}).values():
            if native is None:
                raise RuntimeError("Normal predictions have no native source directory.")
            path = native.parent / item["artifact"]
            if not path.is_file():
                raise RuntimeError(f"Native normal artifact missing: {path.name}")
            files.append(path)
        return super().publish(
            target, attempt, NATIVE_STAGE, mesh,
            {**details, "pipeline": "URP", "outcome": "partial",
             "effective_device": backend.get("effective_device", "cpu"),
             "warnings": {"URP": "Raw native checkpoint; unified reconstruction follows separately."}},
            files, parent, key, started, cancel, reuse=reuse,
        )

    def publish_prior(self,target,attempt,prior,artifact,raw,started,cancel):
        return super().publish(target,attempt,PRIOR_STAGE,(prior.vertices,prior.faces),
            {"pipeline":"URP","processing_stage":PRIOR_STAGE,"reference_result":raw.id,
             "geometry_frame":"native PIFuHD normalized coordinates","anatomy":prior.metadata,
             "debug_artifact":True,"outcome":"partial",
             "warnings":{"prior":"Subject-relative scaffold, not reconstructed outer skin or measured internal anatomy."}},
            [artifact],raw.id,raw.metadata["raw_cache_key"],started,cancel)

    def publish_atlas(self,target,attempt,kind,mesh,artifact,prior,raw,started,cancel):
        stage="URP "+kind.title()+" Atlas"
        return super().publish(target,attempt,stage,mesh,
            {"pipeline":"URP","processing_stage":stage,"reference_result":raw.id,
             "geometry_frame":"native PIFuHD normalized coordinates","debug_artifact":True,
             "outcome":"partial","atlas_reference_kind":kind,
             "anatomical_atlas_revision":prior.metadata["anatomical_atlas_revision"],
             "anatomical_atlas_license":prior.metadata["anatomical_atlas_license"],
             "anatomical_atlas_attribution":prior.metadata["anatomical_atlas_attribution"],
             "warnings":{"atlas":"Attributed reference proxy, not measured individual anatomy."}},
             [artifact],raw.id,raw.metadata["raw_cache_key"],started,cancel)

    def publish_final(self, target, attempt, mesh, details, files, raw, started, cancel, *, reuse=None):
        return super().publish(target, attempt, FINAL_STAGE, mesh,
            {**details, "pipeline": "URP", "processing_stage": FINAL_STAGE,
             "reference_result": raw.id, "geometry_frame": "native PIFuHD normalized coordinates"},
            files, raw.id, raw.metadata["raw_cache_key"], started, cancel, reuse=reuse)


def resolve_device(requested):
    # The injected fixture provider has no GPU implementation.
    return choose_device(requested, False)


def write_manifest(path, record):
    """Atomic replacement: interrupted writes cannot corrupt the last checkpoint."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(record, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class URPService:
    native: URPNativeStore
    supporting: tuple = ()
    requested_device: str = "AUTO"
    objective: ObjectiveSettings = ObjectiveSettings()

    @classmethod
    def from_highpoly(cls, base, *, grid=1024, supporting=(), requested_device="AUTO",
                      objective=None):
        settings = HighPolySettings(grid=grid, repair=False, anatomy=False, refine=False)
        native = URPNativeStore(base.directory, base.provider, base.revision,
                                settings=settings, pose_model=base.pose_model)
        return cls(native, tuple(supporting), requested_device, objective or ObjectiveSettings())

    def generate(self, target, cancel, progress, *, native_only=False):
        from dataclasses import asdict
        run_id = uuid4().hex
        path = self.native.directory / "urp-runs" / run_id / "run.json"
        started = perf_counter()
        record = {
            "schema_version": 1, "pipeline": "URP", "algorithm_revision":"URP-AGE-structural-local-v1", "run_id": run_id,
            "application_revision": self.native.revision,
            "target": target.digest, "supporting": [p.digest for p in self.supporting],
            "requested_device": self.requested_device, "status": "running", "run_artifacts": {},
            "stages": [{"id": i, "name": name, "status": "not_implemented"}
                       for i, name in enumerate(STAGES, 1)],
        }

        def save():
            record["elapsed_seconds"] = perf_counter() - started
            write_manifest(path, record)

        def begin(i):
            check_cancel(cancel)
            stage = record["stages"][i - 1]
            stage["status"] = "running"
            progress(f"URP {i:02d} · {stage['name']}")
            save()
            return perf_counter()

        def end(i, tick, status="complete"):
            record["stages"][i - 1].update(status=status, seconds=perf_counter() - tick)
            save()

        def artifact(name, writer):
            check_cancel(cancel)
            path.parent.mkdir(parents=True, exist_ok=True)
            destination = path.parent / name
            temporary = destination.with_name(".pending-" + destination.name)
            try:
                writer(temporary)
                check_cancel(cancel)
                digest = sha(temporary, cancel)
                os.replace(temporary, destination)
                record["run_artifacts"][name] = {"sha256": digest, "bytes": destination.stat().st_size}
                save()
                return destination
            finally:
                temporary.unlink(missing_ok=True)

        current = 1
        try:
            tick = begin(current)
            native = self.native
            if isinstance(native.provider, LocalPIFuHD):
                provider = DeviceProvider.resolve(native.provider, self.requested_device, cancel, progress)
                native = replace(native, provider=provider)
                effective = provider.effective_device
                record["runtime"] = provider.runtime
            else:
                effective = resolve_device(self.requested_device)
            context = ReconstructionContext(run_id, self.requested_device, effective,
                                            native.settings.grid)
            record["context"] = asdict(context)
            originals = OriginalStore(self.native.directory)
            for photo in (target, *self.supporting):
                check_cancel(cancel)
                if sha(originals.path(photo.digest), cancel) != photo.digest:
                    raise ValueError(f"Original photograph failed integrity check: {photo.digest}")
            end(current, tick)
            current = 2
            tick = begin(current)
            store = EvidenceStore(native.directory)
            views = []
            target_detection = None

            def optional(operation):
                try:
                    return operation()
                except (OSError, ValueError, RuntimeError, TypeError, KeyError) as error:
                    check_cancel(cancel)
                    return {"status": "unavailable", "reason": str(error)}

            for index, photo in enumerate((target, *self.supporting)):
                check_cancel(cancel)
                view, detection = store.pose(photo, originals.path(photo.digest),
                                             native.pose_model, index != 0, cancel, progress)
                if index == 0:
                    target_detection = detection
                    view["mask"] = {"status": "deferred_to_native_inference"}
                else:
                    view["mask"] = optional(lambda: store.support_mask(view, detection, cancel))
                    view["pose_association"] = (
                        {"status": "provisional", "candidate": 0, "reason": "Cross-view identity unverified"}
                        if detection is not None and len(detection.candidates) == 1
                        else {"status": "unassociated", "reason": "No unique supporting candidate"})
                views.append(view)
            evidence = PhotographicEvidence(target.digest, tuple(p.digest for p in self.supporting),
                                            tuple(views))
            record["evidence"] = asdict(evidence)
            record["evidence"]["store"] = "urp-evidence"
            end(current, tick, "source_observations_available" if any(
                view["pose"]["status"] == "available" for view in views) else "partial_source_observations")
            current = 3
            tick = begin(current)
            result = native.generate(target, cancel, progress, raw_only=True)
            record["native_result"] = result.id
            record["native_stage"] = result.metadata["stage"]
            record["native_artifacts"] = result.metadata["artifacts"]
            record["native_diagnostics"] = result.metadata["diagnostics"]
            backend = result.metadata["diagnostics"].get("backend", {})
            record["evidence"]["native_normals"] = backend.get("native_normals", {})
            save()  # A cancellation during evidence completion must retain the native checkpoint reference.
            check_cancel(cancel)
            target_view = record["evidence"]["views"][0]
            target_view["mask"] = optional(lambda: store.native_mask(result, cancel))
            target_view["pose_association"] = associate_target_pose(
                target_detection, backend.get("subject_isolation", {}))
            target_view["native_crop_xyxy"] = backend.get("subject_isolation", {}).get("crop_xyxy")
            record["evidence"]["status"] = "source-frame observations; registration pending"
            end(current, tick)
            current = 4
            tick = begin(current)
            record["registration"] = register_views(store, record["evidence"]["views"], cancel)
            if native_only:
                end(current, tick, "provisional_registration")
                current = 9
                tick = begin(current)
                record["status"] = "partial_native_only"
                record["unimplemented"] = [5, 6, 7, 8]
                end(current, tick, "native_publication_only")
                return result

            # Native result is already immutable and available. Optional
            # evidence failures do not suppress a finite reconstruction.
            raw = result
            warnings = {}
            with mapped_mesh(raw) as (vertices, faces):
                try:
                    progress("URP target projection and front/back visibility")
                    target_evidence = build_target(raw, vertices, faces, native.settings.grid, cancel)
                    artifact("registered-target.npz", target_evidence.persist)
                    record["registration"]["visibility"] = target_evidence.summary()
                except (OSError, ValueError, RuntimeError, TypeError, KeyError, MemoryError) as error:
                    check_cancel(cancel)
                    record["registration"]["visibility"] = {"status": "unavailable", "reason": str(error)}
                    end(current, tick, "technical_partial")
                    record["status"] = "partial_native_only"
                    record["unimplemented"] = []
                    record["unavailable_stages"] = [5, 6, 7, 8]
                    record["warnings"] = {"registration": str(error)}
                    current = 9
                    tick = begin(current)
                    end(current, tick, "native_publication_only")
                    progress(f"URP registration unavailable; retained native result: {error}")
                    return raw
                end(current, tick, "target_registered_support_provisional")

                current = 5
                tick = begin(current)
                prior = None
                try:
                    prior = fit_prior(vertices,faces,record["registration"],
                                      target_evidence,cancel,progress)
                    record["anatomy"] = prior.metadata
                    prior_path=artifact("anatomical-prior.npz", prior.persist)
                    prior_result=native.publish_prior(target,run_id,prior,prior_path,raw,tick,cancel)
                    record["prior_result"]=prior_result.id
                    save()
                    progress(prior_result)
                    record["atlas_results"]={}
                    for kind,(mesh,owners) in getattr(prior,"atlas",{}).items():
                        name="atlas-"+kind.replace(" ","-")+".npz"
                        data=artifact(name,lambda path:np.savez_compressed(path,face_fma_id=owners))
                        reference=native.publish_atlas(target,run_id,kind,mesh,data,prior,raw,tick,cancel)
                        record["atlas_results"][kind]=reference.id
                        save()
                        progress(reference)
                except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError,
                        ArithmeticError, MemoryError, np.linalg.LinAlgError) as error:
                    check_cancel(cancel)
                    prior = None
                    warnings["anatomy"] = str(error)
                    record["anatomy"] = {"status": "unavailable", "reason": str(error)}
                end(current, tick, "available" if prior is not None else "partial")

                current = 6
                tick = begin(current)
                fused = fuse(vertices, faces, target_evidence, prior, cancel,local=True)
                record["fusion"] = fused.metadata
                artifact("fused-evidence.npz", fused.persist)
                end(current, tick)

                current = 7
                tick = begin(current)
                geometry, final_evidence = reconstruct_iterative(vertices, faces, target_evidence,
                    prior, fused, self.objective, cancel, progress)
                record["reconstruction"] = geometry.diagnostics
                artifact("geometry-checkpoints.npz", geometry.persist)
                artifact("final-fused-evidence.npz", final_evidence.persist)
                end(current, tick, "converged" if geometry.diagnostics["converged"] else "finite_nonconverged")

                current = 8
                tick = begin(current)
                try:
                    final_vertices, final_faces, vertex_source, face_source, topology = complete(
                        geometry.vertices, geometry.faces, cancel)
                except (OSError, ValueError, RuntimeError, MemoryError) as error:
                    check_cancel(cancel)
                    final_vertices, final_faces = geometry.vertices, geometry.faces
                    vertex_source, face_source = np.arange(len(vertices)), np.arange(len(faces))
                    topology = {"status":"partial","reason":str(error),"retained":"finite reconstructed geometry"}
                    warnings["topology"] = str(error)
                record["topology"] = topology
                from ..xp.highpoly_photo import rasterize
                projected = np.isfinite(rasterize(final_vertices, final_faces, target_evidence.size, cancel))
                if target_evidence.foreground is not None:
                    observed, mask = target_evidence.observed, target_evidence.foreground
                    def iou(projection):
                        return float((projection & mask & observed).sum()/max(1,((projection|mask)&observed).sum()))
                    record["photo_metrics"] = {"native_silhouette_iou": iou(np.isfinite(target_evidence.front)),
                                               "final_silhouette_iou": iou(projected),
                                               "scope":"target mask agreement, not anatomical fidelity"}
                if not geometry.diagnostics["converged"]:
                    warnings["solver"] = "Finite solution retained; relative residual did not reach requested tolerance."
                if geometry.diagnostics.get("outer_stop")=="iteration_budget":
                    warnings["outer_solver"]="Outer relinearization reached its experimental iteration budget; finite result retained."
                if self.supporting:
                    warnings["support"] = "Supporting photographs are retained; direct articulated transfer remains unqualified."
                if fused.metadata["photo"]["status"] != "available":
                    warnings["photographic"] = fused.metadata["photo"]["reason"]
                if prior is not None and prior.metadata.get("fallback"):
                    warnings["prior_fit"] = prior.metadata["fallback"]
                warnings["qualification"] = "Experimental reconstruction; real-photo anatomical fidelity is not qualified."
                provenance = artifact("native-vertex-provenance-urp.npz", lambda path: np.savez_compressed(path,
                    local_mesh_native_vertex_ids=vertex_source, native_face_ids=face_source,
                    anatomical_group=final_evidence.groups[vertex_source], observation_weight=final_evidence.photo_weight[vertex_source],
                    application_weights=final_evidence.anatomy_weight[vertex_source],
                    applied_displacement=geometry.final_delta[vertex_source]))
                end(current, tick, topology["status"])

                current = 9
                tick = begin(current)
                record["status"] = "experimental_partial" if len(warnings)>1 else "experimental_result"
                record["warnings"] = warnings
                record["unimplemented"] = []
                details = {"outcome": "partial" if len(warnings)>1 else "complete",
                    "effective_device": effective, "geometry_solver_device":"cpu",
                    "backend": backend, "run_id": run_id, "run_manifest": "urp-runs/"+run_id+"/run.json",
                    "warnings": warnings, "anatomy": record["anatomy"],
                    "fusion": record["fusion"], "reconstruction": record["reconstruction"],
                    "final_fusion":final_evidence.metadata,
                    "topology": topology, "photo_metrics": record.get("photo_metrics",{}),
                    "regional_names": list(REGIONS), "run_artifacts": record["run_artifacts"],
                    "total_seconds_before_publication":perf_counter()-started,
                    "algorithm_revision":record["algorithm_revision"],
                    "prior_result":record.get("prior_result"),"atlas_results":record.get("atlas_results",{})}
                same = np.array_equal(vertices, final_vertices) and np.array_equal(faces, final_faces)
                final = native.publish_final(target,run_id,(final_vertices,final_faces),details,
                                             [provenance],raw,started,cancel,reuse=raw if same else None)
                record["final_result"] = final.id
                end(current, tick, "published")
                progress(final)
                return final
        except Exception as error:
            record["status"] = "cancelled" if isinstance(error, Cancelled) else "failed"
            stage = record["stages"][current - 1]
            if stage["status"] == "running":
                stage["status"] = record["status"]
            record["error"] = {"type": type(error).__name__, "message": str(error)}
            save()
            raise
