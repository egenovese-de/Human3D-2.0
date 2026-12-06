"""Generate Experimental entry point for the Human3D reconstruction worker."""
from dataclasses import replace
from hashlib import sha256
import shutil

import numpy as np

from ..alignment import Alignment, Camera, refine_views
from ..bootstrap import ASSETS, MORPH_ASSETS, TORSO_ASSETS, freeze_project
from ..experimental import NativeBasis
from ..fitting import Fit
from ..frozen_body import load_project_body
from ..fusion import fuse_observations
from ..hybrid import geometry
from ..hybrid.engine import cached, compatible
from ..native_rig import rebind_joints, validate_rebind
from ..project import PhotoSet
from ..reconstruction import Cancelled, Progress, comparison_overlay, sha_file, write_json
from ..runtime_feedback import ResourceSampler
from ..usd_export import export_body
from ..vision import MODEL_SHA256, PoseLandmarker
from ..xp.mesh import inspect, read_native
from ..xp.service import XPService, verified
from .desktop_fit import fit_surface

ENGINE_ID = "regional-xp"
ACQUIRE = "Acquire or reuse XP"
REGISTER = "Register XP and photographic guides"
FIT = "Fit anatomy with M8-R sparse solver"
PUBLISH = "Rebind rig and store experimental assets"


class RegionalXPEngine:
    single_target = True
    preserve_experimental_artifacts = True
    revision = "m8-e-sparse-1"
    progress_stages = ("Validate project inputs", ACQUIRE, REGISTER, FIT, PUBLISH, "Verify publication inputs")

    def __init__(self, assets, provider):
        self.assets = assets
        self.provider = provider

    def reconstruct(self, session, request, output, execution):
        target = next(photo for photo in request.photos.photos if photo.id == request.photos.target)
        report = {"experimental_status":"processing","solver":"M8-R screened sparse surface anchors",
                  "mode":"single-view","target_photo_sha256":target.digest,"application_revision":request.application_revision,
                  "metric_scale":"unknown","formally_qualified":False,"analyzed_photos":1,"contributing_photos":1,
                  "configuration":{"max_iterations":6,"reverse_samples":3200,"seed":42,"cpu":True},
                  "accepted_states":[]}
        execution.diagnostics.metrics.update(report)
        service = XPService(session.store.directory,self.provider,request.application_revision)
        sampler = ResourceSampler()
        peak = 0

        def sample():
            nonlocal peak
            _, rss, _ = sampler.sample()
            peak=max(peak,rss or 0)

        with execution.stage(ACQUIRE):
            execution.photo(target.id,"Acquiring XP",completed=0,total=1)
            result=cached(service,target.digest)
            report["xp_reused"] = result is not None
            if result is None:
                def progress(message):
                    execution.checkpoint()
                    execution.notify(Progress(ACQUIRE,"detail",str(message)))
                result=service.generate(target,execution.cancel,progress)
            if not compatible(result,target.digest):
                raise ValueError("XP provenance does not match the selected photograph or runtime.")
            raw=output/"native-xp.obj"
            shutil.copyfile(verified(result,"native.obj"),raw)
            xp,faces,normals,quality=inspect(*read_native(raw))
            info=result.metadata["diagnostics"]
            report.update(xp_result_id=result.id,xp_provenance=info["backend"],xp_preprocessing=info["preprocessing"],xp_quality=quality)
            execution.diagnostics.metrics.update(report)
            execution.preview("Raw XP",xp,faces)
            execution.photo(target.id,"XP ready",completed=1,total=1,message="Verified cache" if report["xp_reused"] else "Local CPU")
            sample()

        with execution.stage(REGISTER):
            project=session.store.load()
            body=load_project_body(session.store) if project.frozen_body_digest else None
            if body is None or body["source_asset_digests"] != ASSETS | MORPH_ASSETS | TORSO_ASSETS:
                freeze_project(session.store,self.assets/"makehuman")
                body=load_project_body(session.store)
            basis=NativeBasis(self.assets,body)
            parity=basis.parity_error_mm()
            if parity>.001:
                raise ValueError("Native MakeHuman evaluator failed G1 parity.")
            current=session.read_observation(target.id)
            if current is None or current[0].model_digest != MODEL_SHA256:
                pose_model=self.assets/"pose.task"
                if sha_file(pose_model)!=MODEL_SHA256:
                    raise ValueError("The target pose model failed its integrity check.")
                detector=PoseLandmarker(pose_model,segmentation=True)
                detector.cancel_event=execution.cancel
                if session.detect_photo(target.id,detector) is None:
                    raise ValueError("The target photo changed during observation.")
            project=replace(session.store.load(),photos=PhotoSet((target,),target.id))
            evidence=fuse_observations(project,session.observations)
            if not evidence.views or evidence.views[0].mask is None or evidence.views[0].geometry_only:
                raise ValueError(f"Target registration needs usable pose and subject evidence: {evidence.unresolved}")
            view=evidence.views[0]
            nominal=basis.evaluate({})
            rebound=body | {"rig":body["rig"] | {"joints":rebind_joints(body["rig"],nominal)}}
            alignments, errors=refine_views(rebound,evidence,checkpoint=execution.checkpoint)
            align=alignments.get(target.id)
            if align is None or not align.limb_angles or abs(align.camera.yaw_degrees)>66:
                raise ValueError(f"Target articulation is too uncertain for XP transfer: {errors}")
            quads=np.asarray([[i for i,_ in face["corners"]] for face in body["mesh"]["faces"] if face["group"]=="body"])
            posed=geometry.pose(body,nominal,align,geometry.packed_skin(body))
            used=np.unique(quads)
            labels=geometry.regions_for(body,nominal)
            torso=used[np.isin(labels[used],("chest","waist","rib_cage","abdomen","upper_torso"))]
            registered,axes,registration=geometry.register_xp(xp,info["backend"],info["preprocessing"],align.camera,posed,torso)
            registered=registered @ axes
            mask=geometry.component_membership(registered,faces)
            fit_faces=faces[mask[faces].all(axis=1)]
            if len(fit_faces)<100:
                raise ValueError("The primary XP connected component is too small to fit.")
            report.update(registration=registration,target_camera="estimated weak perspective",
                          camera_model="estimated weak perspective",target_pose="estimated",
                          photo_landmarks=[{"x":x.x,"y":x.y,"observed":x.observed} for x in view.detection.visible_pose(view.candidate)],
                          alignment={"yaw":align.camera.yaw_degrees,"origin":[align.camera.origin.real,align.camera.origin.imag],
                                     "similarity":[align.camera.similarity.real,align.camera.similarity.imag],
                                     "limb_angles":align.limb_angles,"limb_depth_ratios":align.limb_depth_ratios},
                          native_initialization="default pinned MakeHuman controls",g1_parity_mm=parity,
                          fitted_xp_faces=len(fit_faces))
            np.savez_compressed(output/"registration.npz",registered=registered,xp_faces=faces,initial=nominal,
                                initial_posed=posed,raw=xp,raw_normals=normals,active_faces=fit_faces)
            execution.preview("Initial MakeHuman",nominal,quads)
            execution.preview("Registered XP",registered,faces)
            sample()

        best=None
        trace={}
        partial=None

        def accept(neutral,posed,row):
            nonlocal best
            if row["iteration"]:
                best=(neutral.copy(),posed.copy())
            sample()
            report["accepted_states"].append({"iteration":row["iteration"],"circumference_change_dm":row.get("circumference_change_dm"),"residual":row["residual_height"],
                                              "coverage":row.get("coverage"),"elapsed":execution.enriched(Progress(FIT,"detail")).elapsed,
                                              "peak_sampled_app_rss_bytes":peak})
            changes = row.get("circumference_change_dm",{})
            change = " · ".join(f"{key} {value:+.2f} template units" for key,value in changes.items() if value is not None)
            execution.notify(Progress(FIT,"fit",f"{target.name} · XP 1/1 · Full body · Iteration {row['iteration']} · residual {row['residual_height']:.4f} × body height"
                                      + (f" · coverage {row['coverage']:.0%}" if "coverage" in row else "")
                                      + " · geometry valid" + (f" · {change} relative" if change else "")))
            if row["iteration"]:
                write_json(output/"accepted-progress.json",report["accepted_states"])
                execution.preview("Best reconstruction",posed,quads)

        try:
            with execution.stage(FIT):
                neutral,posed,metrics,attachments=fit_surface(body,nominal,align,view,registered,fit_faces,quads,execution,accept,trace)
                report.update(metrics)
                np.savez_compressed(output/"correspondence.npz",**attachments)
                if best is None:
                    execution.diagnostics.metrics.update(report)
                    write_json(output/"experimental-diagnostics.json",report)
                    raise ValueError("No structurally valid sparse deformation improved XP surface agreement.")
        except (Cancelled,ValueError) as error:
            if best is None:
                raise
            neutral,posed=best
            partial=str(error)
            report.update(trace)

        def publish():
            fitted=body | {"mesh":body["mesh"] | {"vertices":neutral.tolist()}}
            joints=validate_rebind(body,neutral)
            rest=Alignment(Camera(0,1,0,1),0,{})
            export_body(output/"canonical.usd",fitted,Fit({},0.,0.),rest)
            preview={"canonical":neutral,"faces":quads,"initial":nominal,
                     "raw_xp":xp,"xp_vertices":registered,"xp_faces":faces,"best":posed}
            try:
                export_body(output/"target.usd",fitted,Fit({},0.,0.),align)
                preview["target"]=posed
            except (OSError,ValueError) as error:
                report.update(target_pose="unavailable",publication_warning=str(error))
                execution.diagnostics.warnings.append(f"Target publication limitation: {error}")
            if "target" in preview:
                try:
                    comparison_overlay(output/"overlay.png",view,align.camera,posed,quads)
                except (OSError,ValueError) as error:
                    execution.diagnostics.warnings.append(f"Photo projection unavailable: {error}")
            np.savez_compressed(output/"preview.npz",**preview)
            sample()
            report.update(experimental_status="experimental partial" if partial or "target" not in preview else "experimental available",
                          reconstruction_mode="pose-conditioned canonical transfer",failure_detail=partial,
                          rig_joints=len(joints),peak_sampled_app_rss_bytes=peak,
                          formally_qualified=False,vertex_order_preserved=True,face_uv_and_skin_indices_preserved=True)
            write_json(output/"experimental-diagnostics.json",report)
            execution.diagnostics.metrics.update(report)
            execution.diagnostics.warnings.append("Experimental surface transfer with estimated pose and unknown absolute scale.")

        try:
            with execution.stage(PUBLISH):
                publish()
        except Cancelled:
            partial = "Reconstruction cancelled."
            if not (output/"preview.npz").is_file():
                publish()
        return sha256(neutral.astype("<f8").tobytes()).hexdigest()
