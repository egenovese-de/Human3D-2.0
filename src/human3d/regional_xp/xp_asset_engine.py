"""Desktop reconstruction from an XP surface with MakeHuman topology and skin."""
from hashlib import sha256
import shutil
from traceback import format_exc

import numpy as np

from ..bootstrap import ASSETS, MORPH_ASSETS, TORSO_ASSETS, freeze_project
from ..frozen_body import load_project_body
from ..hybrid import geometry
from ..hybrid.engine import cached, compatible
from ..reconstruction import Progress
from ..usd_export import export_experimental_mesh, export_wrapped_xp
from ..xp.mesh import inspect, read_native
from ..xp.service import XPService, verified
from .desktop_engine import ACQUIRE, REGISTER, register_surface
from .desktop_pose import adapt_pose
from .xp_wrap import clean_surface, transport_segments, wrap_surface


ENGINE_ID = "experimental-xp"
CLEAN = "Clean XP surface"
WRAP = "Wrap MakeHuman topology onto XP"
RIG = "Bind adapted MakeHuman skeleton"
STAGE_NAMES = ("Raw XP", "Cleaned XP", "Retopologized XP", "Rigged XP")


class ExperimentalXPEngine:
    single_target = True
    preserve_experimental_artifacts = True
    revision = "xp-surface-wrap-v2"
    progress_stages = ("Validate project inputs", ACQUIRE, CLEAN, REGISTER, WRAP, RIG,
                       "Verify publication inputs")

    def __init__(self, assets, provider):
        self.assets = assets
        self.provider = provider

    def reconstruct(self, session, request, output, execution):
        target = next(photo for photo in request.photos.photos if photo.id == request.photos.target)
        report = execution.diagnostics.metrics
        report.update(analyzed_photos=1, contributing_photos=1, metric_scale="unknown",
                      target_pose="registered XP coordinates", target_photo_sha256=target.digest)
        stages = {}

        def preview(index, vertices, faces):
            stages[f"vertices_{index}"] = vertices
            stages[f"faces_{index}"] = faces
            temp = output / "writing-stages.npz"
            try:
                np.savez_compressed(temp, **stages)
                temp.replace(output / "xp-stages.npz")
            finally:
                temp.unlink(missing_ok=True)
            execution.preview(STAGE_NAMES[index], vertices, faces)

        with execution.stage(ACQUIRE):
            service = XPService(session.store.directory, self.provider, request.application_revision)
            result = cached(service, target.digest)
            report["xp_reused"] = result is not None
            if result is None:
                def progress(message):
                    execution.checkpoint()
                    execution.notify(Progress(ACQUIRE, "detail", str(message)))
                result = service.generate(target, execution.cancel, progress)
            if not compatible(result, target.digest):
                raise ValueError("XP provenance does not match the selected photograph or runtime.")
            raw = output / "native-xp.obj"
            shutil.copyfile(verified(result, "native.obj"), raw)
            vertices, faces, _, quality = inspect(*read_native(raw))
            info = result.metadata["diagnostics"]
            report.update(xp_result_id=result.id, xp_provenance=info["backend"],
                          xp_preprocessing=info["preprocessing"], raw_mesh=quality)
            preview(0, vertices, faces)

        with execution.stage(CLEAN):
            xp, xp_faces = clean_surface(vertices, faces)
            report.update(cleaned_vertices=len(xp), cleaned_faces=len(xp_faces),
                          cleanup="retain largest component and apply four Taubin relaxation passes")
            preview(1, xp, xp_faces)

        with execution.stage(REGISTER):
            project = session.store.load()
            body = load_project_body(session.store) if project.frozen_body_digest else None
            if body is None or body["source_asset_digests"] != ASSETS | MORPH_ASSETS | TORSO_ASSETS:
                freeze_project(session.store, self.assets / "makehuman")
                body = load_project_body(session.store)
            nominal = np.asarray(body["mesh"]["vertices"], dtype=float)
            quads = np.asarray([[i for i, _ in face["corners"]] for face in body["mesh"]["faces"]
                                if face["group"] == "body"])
            labels = geometry.regions_for(body, nominal)
            xp, align, view, registration = register_surface(
                session, target, self.assets, body, nominal, np.unique(quads), labels, xp, info, execution)
            # A reflected vertex transform also needs reversed winding so the
            # wrap compares outward-facing normals on both meshes.
            if registration["reflected"]:
                xp_faces = xp_faces[:, [0, 2, 1]]
            report.update(registration=registration, target_camera=registration["method"])
            segments = {}
            seed, pose_info = adapt_pose(body, nominal, align, view, xp, xp_faces,
                                         checkpoint=execution.checkpoint, segments_out=segments)
            report["pose_adaptation"] = pose_info

        with execution.stage(WRAP):
            wrapped = wrap_surface(seed, quads, labels, xp, xp_faces, execution.checkpoint)
            preview(2, wrapped, quads)
            report.update(retopologized_vertices=len(np.unique(quads)), retopologized_faces=len(quads))
            export_experimental_mesh(output / "canonical.usd", body, wrapped)
            np.savez_compressed(output / "preview.npz", canonical=wrapped, faces=quads)

        with execution.stage(RIG, optional=True):
            rig_path = output / "rigged.usd"
            try:
                joints = transport_segments(seed, wrapped, quads, segments)
                export_wrapped_xp(rig_path, body, wrapped, joints)
                rig_path.replace(output / "canonical.usd")
                stages["rig_segments"] = np.asarray(list(joints.values()))
                preview(3, wrapped, quads)
            except Exception as error:
                rig_path.unlink(missing_ok=True)
                report["failure_detail"] = {"type": type(error).__name__, "message": str(error),
                                            "traceback": format_exc()}
                raise
            report["rig_joints"] = len(joints)

        report["experimental_status"] = ("Rigged XP available" if "rig_joints" in report
                                         else "Retopologized XP available · rigging incomplete")
        return sha256(wrapped.astype("<f8").tobytes()).hexdigest()
