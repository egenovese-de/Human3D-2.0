"""Desktop reconstruction from native XP geometry with an adapted skeleton."""
from hashlib import sha256
import shutil
from traceback import format_exc

import numpy as np

from ..hybrid.engine import cached, compatible
from ..reconstruction import Progress
from ..usd_export import export_xp_surface
from ..xp.mesh import inspect, read_native
from ..xp.service import XPService, verified
from .desktop_engine import ACQUIRE
from .xp_rig import fit_skeleton, bind_weights
from .xp_surface import clean_surface, quadrangulate


ENGINE_ID = "experimental-xp"
CLEAN = "Clean XP surface"
QUADS = "Quadrangulate the cleaned XP surface"
RIG = "Adapt skeleton and bind new skin weights"
STAGE_NAMES = ("Raw XP", "Cleaned XP", "Retopologized XP", "Rigged XP")


class ExperimentalXPEngine:
    single_target = True
    preserve_experimental_artifacts = True
    revision = "xp-direct-quad-v1"
    progress_stages = ("Validate project inputs", ACQUIRE, CLEAN, QUADS, RIG,
                       "Verify publication inputs")

    def __init__(self, assets, provider):
        self.assets = assets
        self.provider = provider

    def reconstruct(self, session, request, output, execution):
        target = next(photo for photo in request.photos.photos if photo.id == request.photos.target)
        report = execution.diagnostics.metrics
        report.update(analyzed_photos=1, contributing_photos=1, metric_scale="unknown",
                      target_pose="native XP coordinates", target_photo_sha256=target.digest)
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

        with execution.stage(QUADS):
            points, quads = quadrangulate(xp, xp_faces)
            preview(2, points, quads)
            report.update(retopologized_vertices=len(points), retopologized_faces=len(quads),
                          retopology="conforming triangle-to-quad split on the cleaned XP surface")
            export_xp_surface(output / "canonical.usd", points, quads)
            np.savez_compressed(output / "preview.npz", canonical=points, faces=quads)

        with execution.stage(RIG, optional=True):
            rig_path = output / "rigged.usd"
            try:
                bones, joints, fallback = fit_skeleton(self.assets, session, target, info, xp, xp_faces, execution)
                weights = bind_weights(points, quads, joints)
                export_xp_surface(rig_path, points, quads, bones=bones, segments=joints, skin=weights)
                rig_path.replace(output / "canonical.usd")
                stages["rig_segments"] = np.asarray(list(joints.values()))
                preview(3, points, quads)
            except Exception as error:
                rig_path.unlink(missing_ok=True)
                report["failure_detail"] = {"type": type(error).__name__, "message": str(error),
                                            "traceback": format_exc()}
                raise
            report.update(rig_joints=len(joints), low_confidence_rig_landmarks=fallback)

        report["experimental_status"] = ("Rigged XP available" if "rig_joints" in report
                                         else "Retopologized XP available · rigging incomplete")
        return sha256(points.astype("<f8").tobytes()).hexdigest()
