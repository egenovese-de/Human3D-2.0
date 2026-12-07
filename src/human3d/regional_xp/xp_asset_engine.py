"""Desktop reconstruction from native XP geometry with an adapted skeleton."""
from hashlib import sha256
import os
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
from .xp_surface import clean_surface
from .xp_sections import build_lofts, extract_sections, section_preview


ENGINE_ID = "experimental-xp"
CLEAN = "Clean XP surface"
SECTIONS = "Extract anatomical contours from XP"
PROCEDURAL = "Construct and refine procedural XP surface"
SKELETON = "Estimate skeleton from XP and photographic landmarks"
RIG = "Bind new skin weights"
LEGACY_STAGE_NAMES = ("Raw XP", "Cleaned XP", "Retopologized XP", "Rigged XP")
STAGE_NAMES = ("Raw XP", "Cleaned XP", "Anatomical Sections", "Procedural XP", "Rigged XP")


class ExperimentalXPEngine:
    single_target = True
    preserve_experimental_artifacts = True
    revision = "xp-procedural-sections-v1"
    progress_stages = ("Validate project inputs", ACQUIRE, CLEAN, SKELETON, SECTIONS, PROCEDURAL, RIG,
                       "Verify publication inputs")

    def __init__(self, assets, provider, *, slices=None, ring_vertices=None):
        self.assets = assets
        self.provider = provider
        self.slices = slices
        self.ring_vertices = ring_vertices

    def reconstruct(self, session, request, output, execution):
        target = next(photo for photo in request.photos.photos if photo.id == request.photos.target)
        report = execution.diagnostics.metrics
        report.update(analyzed_photos=1, contributing_photos=1, metric_scale="unknown",
                      target_pose="native XP coordinates", target_photo_sha256=target.digest)
        stages = {"stage_names": np.asarray(STAGE_NAMES)}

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

        joints = None
        with execution.stage(SKELETON, optional=True):
            bones, joints, fallback = fit_skeleton(self.assets, session, target, info, xp, xp_faces, execution)
            stages["rig_segments"] = np.asarray(list(joints.values()))
            report["low_confidence_rig_landmarks"] = fallback

        with execution.stage(SECTIONS):
            slices = self.slices if self.slices is not None else int(os.environ.get("HUMAN3D_XP_SLICES", "36"))
            rings = (self.ring_vertices if self.ring_vertices is not None else
                     int(os.environ.get("HUMAN3D_XP_RING_VERTICES", "24")))
            if slices < 2 or rings < 3:
                raise ValueError("Procedural XP needs at least two section planes and three ring vertices.")
            source_points, patches, sections = extract_sections(xp, xp_faces, joints, execution.checkpoint,
                                                               slices=slices)
            contour_points, lines = section_preview(sections)
            if len(lines):
                preview(2, contour_points, lines)
            report.update(anatomical_section_count=len(sections),
                          anatomical_section_regions=sorted({section.region for section in sections}))

        with execution.stage(PROCEDURAL):
            points, faces, lofts, components = build_lofts(source_points, patches, execution.checkpoint,
                                                           ring_vertices=rings)
            if not lofts:
                raise ValueError("XP has no section-connected surface patches to loft.")
            preview(3, points, faces)
            triangles = int(np.count_nonzero(faces[:, 2] == faces[:, 3]))
            report.update(retopologized_vertices=len(points), triangle_count=triangles,
                          quad_count=len(faces) - triangles, loft_patch_count=lofts,
                          junction_patch_count=len(patches) - lofts, connected_components=components,
                          topology_density={"slices": slices, "ring_vertices": rings})
            export_xp_surface(output / "canonical.usd", points, faces)
            np.savez_compressed(output / "preview.npz", canonical=points, faces=faces)

        digest = sha256(points.astype("<f8").tobytes() + faces.astype("<i4").tobytes()).hexdigest()
        if joints is None:
            report["experimental_status"] = "Procedural XP available · skeleton unavailable"
            return digest

        with execution.stage(RIG, optional=True):
            rig_path = output / "rigged.usd"
            try:
                weights = bind_weights(points, faces, joints)
                export_xp_surface(rig_path, points, faces, bones=bones, segments=joints, skin=weights)
                rig_path.replace(output / "canonical.usd")
                preview(4, points, faces)
            except Exception as error:
                rig_path.unlink(missing_ok=True)
                report["failure_detail"] = {"type": type(error).__name__, "message": str(error),
                                            "traceback": format_exc()}
                raise
            report["rig_joints"] = len(joints)

        report["experimental_status"] = ("Rigged XP available" if "rig_joints" in report
                                         else "Procedural XP available · rigging incomplete")
        return digest
