"""Generate Experimental entry point for the Human3D reconstruction worker."""
from dataclasses import replace
from hashlib import sha256
from traceback import format_exc
import shutil

import numpy as np

from ..alignment import Alignment, Camera, refine_views
from ..bootstrap import ASSETS, MORPH_ASSETS, TORSO_ASSETS, freeze_project
from ..experimental import NativeBasis
from ..frozen_body import load_project_body
from ..fusion import fuse_observations
from ..hybrid import geometry
from ..hybrid.engine import cached, compatible
from ..native_rig import rebind_joints
from ..project import PhotoSet
from ..reconstruction import Cancelled, Progress, sha_file, write_json
from ..runtime_feedback import ResourceSampler
from ..usd_export import export_experimental_mesh
from ..vision import MODEL_SHA256, PoseLandmarker
from ..xp.mesh import inspect, read_native
from ..xp.service import XPService, verified
from .desktop_fit import fit_surface
from .desktop_pose import adapt_pose

ENGINE_ID = "regional-xp"
ACQUIRE = "Acquire or reuse XP"
REGISTER = "Register XP and photographic guides"
POSE = "Adapt MakeHuman pose to registered XP"
FIT = "Fit anatomy with M8-R sparse solver"
PUBLISH = "Store experimental mesh"


def register_surface(session, target, assets, body, nominal, used, labels, xp, info, execution):
    view = None
    try:
        current = session.read_observation(target.id)
        if current is None or current[0].model_digest != MODEL_SHA256:
            pose_model = assets / "pose.task"
            if sha_file(pose_model) != MODEL_SHA256:
                raise ValueError("The target pose model failed its integrity check.")
            detector = PoseLandmarker(pose_model, segmentation=True)
            detector.cancel_event = execution.cancel
            if session.detect_photo(target.id, detector) is None:
                execution.checkpoint()
                raise ValueError("The target photo changed during observation.")
        project = session.store.load()
        observation = project.observation(target.id)
        selected = replace(project, photos=PhotoSet((target,), target.id),
                           observations=(observation,) if observation is not None else ())
        evidence = fuse_observations(selected, session.observations)
        rebound = body | {"rig": body["rig"] | {"joints": rebind_joints(body["rig"], nominal)}}
        alignments, errors = refine_views(rebound, evidence, checkpoint=execution.checkpoint)
        align = alignments.get(target.id)
        if align is None:
            raise ValueError(f"Photographic alignment unavailable: {errors}")
        posed = geometry.pose(body, nominal, align, geometry.packed_skin(body))
        torso = used[np.isin(labels[used], ("chest", "waist", "rib_cage", "abdomen", "upper_torso"))]
        registered, axes, registration = geometry.register_xp(
            xp, info["backend"], info["preprocessing"], align.camera, posed, torso)
        registered = registered @ axes
        view = next(item for item in evidence.views if item.ref.photo_id == target.id)
        registration["method"] = "photo camera and XP crop"
        registration["reflected"] = align.camera.horizontal_sign < 0
    except ValueError as error:
        # The XP source can still be transferred when photo landmarks
        # or previously cached observations cannot supply a camera.
        source_low, source_high = np.min(xp, axis=0), np.max(xp, axis=0)
        body_low, body_high = np.min(nominal[used], axis=0), np.max(nominal[used], axis=0)
        source_height = source_high[1] - source_low[1]
        if not source_height:
            raise ValueError("XP has no height for registration.") from error
        scale = (body_high[1] - body_low[1]) / source_height
        oriented = xp * [-1, 1, 1]  # XP image right to frontal MakeHuman
        registered = (oriented - (oriented.min(0) + oriented.max(0))/2) * scale + (body_low + body_high)/2
        registration = {"method": "frontal bounding-box alignment", "relative_scale": float(scale), "reflected": True,
                        "photographic_alignment_error": str(error), "traceback": format_exc()}
        execution.diagnostics.warnings.append(f"Using XP bounds for registration: {error}")
        align = Alignment(Camera(0, 1, 0, 1), 0, {})
    return registered, align, view, registration


class RegionalXPEngine:
    single_target = True
    preserve_experimental_artifacts = True
    revision = "m8-e-pose-first"
    progress_stages = ("Validate project inputs", ACQUIRE, REGISTER, POSE, FIT, PUBLISH, "Verify publication inputs")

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
            nominal = basis.evaluate({})
            quads = np.asarray([[i for i, _ in face["corners"]] for face in body["mesh"]["faces"]
                                if face["group"] == "body"])
            used = np.unique(quads)
            labels = geometry.regions_for(body, nominal)
            execution.preview("Initial MakeHuman", nominal, quads)
            registered, align, view, registration = register_surface(
                session, target, self.assets, body, nominal, used, labels, xp, info, execution)
            report.update(registration=registration, target_camera=registration["method"],
                          target_pose="registered XP coordinates", fitted_xp_faces=len(faces))
            execution.diagnostics.metrics.update(report)
            execution.preview("Registered XP", registered, faces)

        with execution.stage(POSE):
            initial, pose_info = adapt_pose(body, nominal, align, view, registered, faces,
                                            checkpoint=execution.checkpoint)
            report["pose_adaptation"] = pose_info
            execution.diagnostics.metrics.update(report)
            np.savez_compressed(output / "registration.npz", registered=registered, xp_faces=faces,
                                initial=nominal, initial_posed=initial, raw=xp, raw_normals=normals,
                                active_faces=faces)
            execution.preview("Posed MakeHuman before deformation", initial, quads)
            sample()

        steps = []

        def accept(vertices, iteration, distance):
            steps.append(vertices.copy())
            sample()
            report["accepted_states"].append({"iteration": iteration, "surface_distance_template_units": distance})
            execution.notify(Progress(FIT, "fit", f"{target.name} · Iteration {iteration} · XP distance {distance:.4f}"))
            execution.preview(f"Deformation {iteration}", vertices, quads)

        partial = None
        try:
            with execution.stage(FIT):
                fit_surface(initial, registered, faces, quads, labels, execution, accept)
        except (Cancelled, ValueError, np.linalg.LinAlgError) as error:
            if not steps:
                raise
            partial = {"type": type(error).__name__, "message": str(error), "traceback": format_exc()}
        vertices = steps[-1]

        def publish():
            export_experimental_mesh(output / "canonical.usd", body, vertices)
            np.savez_compressed(output / "preview.npz", canonical=vertices, faces=quads, initial=nominal,
                                initial_posed=initial, raw_xp=xp, xp_vertices=registered, xp_faces=faces,
                                deformation_steps=np.stack(steps))
            sample()
            report.update(experimental_status="experimental partial" if partial else "experimental available",
                          reconstruction_mode="unrigged surface transfer in registered XP coordinates",
                          failure_detail=partial, peak_sampled_app_rss_bytes=peak,
                          vertex_order_preserved=True, face_indices_preserved=True)
            write_json(output / "experimental-diagnostics.json", report)
            execution.diagnostics.metrics.update(report)

        try:
            with execution.stage(PUBLISH):
                publish()
        except Cancelled:
            if not (output / "preview.npz").is_file():
                publish()
        return sha256(vertices.astype("<f8").tobytes()).hexdigest()
