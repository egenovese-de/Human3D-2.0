"""Single-target experimental engine with established Human3D rig and USD export."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import shutil

import numpy as np
from PIL import Image

from ..alignment import Alignment, Camera, refine_views
from ..bootstrap import ASSETS, MORPH_ASSETS, TORSO_ASSETS, freeze_project
from ..experimental import NativeBasis, ContourLoss, raster, G4_REVISION
from ..fitting import Fit
from ..frozen_body import load_project_body
from ..fusion import fuse_observations
from ..native_rig import pose_transforms, rebind_joints, skin_vertices, validate_pose, validate_rebind
from ..project import PhotoSet
from ..reconstruction import comparison_overlay, write_json
from ..usd_export import export_body
from ..vision import MODEL_SHA256, PoseLandmarker
from ..xp.backend import ASSETS as XP_ASSETS
from ..xp.mesh import inspect, read_native
from ..xp.pifuhd import COMMIT, GRID, SEED
from ..xp.service import XPService, verified
from . import geometry
from .ffd import G6_REVISION

ENGINE_ID = "hybrid"


def compatible(result, digest):
    try:
        diagnostic = result.metadata["diagnostics"]
        backend = diagnostic["backend"]
        return (diagnostic["preprocessing"]["input_sha256"] == digest
                and result.metadata["request"]["photos"]["photos"][0]["digest"] == digest
                and backend["backend"] == "PIFuHD" and backend["execution_mode"] == "local CPU"
                and backend["model_revision"] == COMMIT
                and backend["weights"] == {name: entry[1] for name, entry in XP_ASSETS.items()}
                and backend["grid_resolution"] == GRID and backend["seed"] == SEED and backend["iso_level"] == .5
                and backend["native_axes"] == "+X image right, +Y image up, +Z toward camera")
    except (KeyError, TypeError, IndexError):
        return False


def cached(service, digest):
    for result in service.results():
        if compatible(result, digest):
            try:
                verified(result, "native.obj")
            except (OSError, ValueError, KeyError):
                continue
            return result
    return None


class HybridEngine:
    single_target = True
    revision = "xp.1-" + G6_REVISION[:12]
    progress_stages = ("Validate project inputs", "Acquire target XP geometry", "Initialize and register anatomy",
                       "Fit native modifiers and guarded FFD", "Validate rig and publish canonical and target",
                       "Verify publication inputs")

    def __init__(self, assets, provider):
        self.assets = assets
        self.provider = provider
        self.confidence = True
        self.volume_weight = .30
        self.canonical_proxy = False
        self.control_reference = None

    def reconstruct(self, session, request, output, execution):
        target = next(photo for photo in request.photos.photos if photo.id == request.photos.target)
        xp_service = XPService(session.store.directory, self.provider, request.application_revision)
        with execution.stage("Acquire target XP geometry"):
            result = cached(xp_service, target.digest)
            reused = result is not None
            if result is None:
                result = xp_service.generate(target, execution.cancel, lambda stage: execution.checkpoint())
                if not compatible(result, target.digest):
                    raise ValueError("The newly generated XP mesh provenance is incompatible.")
            native = output / "native-xp.obj"
            shutil.copyfile(verified(result, "native.obj"), native)
            ref, ref_faces, normals, mesh_report = inspect(*read_native(native))
            info = result.metadata["diagnostics"]
        with execution.stage("Initialize and register anatomy"):
            project = session.store.load()
            body = load_project_body(session.store) if project.frozen_body_digest else None
            if body is None or body["source_asset_digests"] != ASSETS | MORPH_ASSETS | TORSO_ASSETS:
                freeze_project(session.store, self.assets / "makehuman")
                body = load_project_body(session.store)
            basis = NativeBasis(self.assets, body)
            if basis.parity_error_mm() > .001:
                raise ValueError("Native MakeHuman evaluator failed G1 parity.")
            current = session.read_observation(target.id)
            if current is None or current[0].model_digest != MODEL_SHA256:
                pose_model = self.assets / "pose.task"
                from ..reconstruction import sha_file

                if sha_file(pose_model) != MODEL_SHA256:
                    raise ValueError("The target pose model failed its integrity check.")
                detector = PoseLandmarker(pose_model, segmentation=True)
                detector.cancel_event = execution.cancel
                if session.detect_photo(target.id, detector) is None:
                    raise ValueError("The target photo changed during observation.")
            project = replace(session.store.load(), photos=PhotoSet((target,), target.id))
            evidence = fuse_observations(project, session.observations)
            if not evidence.views or evidence.views[0].mask is None or evidence.views[0].geometry_only:
                raise ValueError("Hybrid needs a usable single-person photographic pose and mask.")
            view = evidence.views[0]
            nominal = basis.evaluate({})
            rebind = body | {"rig": body["rig"] | {"joints": rebind_joints(body["rig"], nominal)}}
            alignments, errors = refine_views(rebind, evidence, checkpoint=execution.checkpoint)
            align = alignments.get(target.id)
            if align is None or not align.limb_angles or abs(align.camera.yaw_degrees) > 66:
                raise ValueError("Hybrid target registration is unsupported or ambiguous: " + str(errors))
            quads = np.asarray([[i for i, _ in face["corners"]] for face in body["mesh"]["faces"]
                                if face["group"] == "body"], dtype=np.int32)
            execution.preview("Initial MakeHuman template", nominal, quads)
            with Image.open(BytesIO(view.mask.png)) as frame:
                w, h = frame.size
                side = max(w, h)
                padded = Image.new("L", (side, side))
                padded.paste(frame.convert("L"), (0, 0))
            size = 96
            image_score = ContourLoss(np.asarray(padded) > 0, size, 10)
            def project(points, resolution):
                camera = align.camera
                rotated = points @ geometry.rotation(camera.yaw_degrees).T
                pixel = camera.similarity * (rotated[:, 0] * camera.horizontal_sign - 1j * rotated[:, 1]) + camera.origin
                return np.column_stack((pixel.real, pixel.imag)) * (resolution / side)

            def silhouette(points):
                return image_score(raster(project, points, quads, size))

            def register(points, posed, torso):
                return geometry.register_xp(points, info["backend"], info["preprocessing"], align.camera, posed, torso)

        with execution.stage("Fit native modifiers and guarded FFD"):
            points, triangles = self.control_reference or (ref, ref_faces)
            final, posed, stages, registered, admitted, report, axes = geometry.fit(
                body, basis, align, points, triangles, register, quads, silhouette, execution.checkpoint,
                confidence=self.confidence, volume_weight=self.volume_weight, canonical_proxy=self.canonical_proxy)
            report["geometry_reference"] = "independent synthetic ground-truth control" if self.control_reference else "native XP"
            execution.preview("Hybrid fitted anatomy", final, quads)
        with execution.stage("Validate rig and publish canonical and target"):
            joints = validate_rebind(body, final)
            transforms = pose_transforms(body["rig"], joints, align)
            replay = skin_vertices(final, body["rig"]["skin"], transforms)
            validate_pose(body, final, replay)
            difference = float(np.max(np.abs(replay - posed)))
            if difference > 1e-9:
                raise ValueError("Hybrid pose replay diverged from the fitted target.")
            fitted = body | {"mesh": body["mesh"] | {"vertices": final.tolist()}}
            rest = Alignment(Camera(0, 1, 0, 1), 0, {})
            content = Fit({}, report["objective"]["initial"]["photo_iou"],
                          report["objective"]["local"]["photo_iou"])
            export_body(output / "canonical.usd", fitted, content, rest)
            export_body(output / "target.usd", fitted, content, align)
            packed = geometry.packed_skin(body)
            stage_poses = {name + "_posed": geometry.pose(body, vertices, align, packed) for name, vertices in stages.items()}
            np.savez_compressed(output / "hybrid-stages.npz", **stages, **stage_poses,
                                faces=quads, final=final, target=posed,
                                yaw=align.camera.yaw_degrees)
            np.savez_compressed(output / "evidence.npz", registered=registered, admitted=admitted,
                                native_normals=normals, camera_rotation=axes)
            np.savez_compressed(output / "preview.npz", canonical=final, target=posed, faces=quads,
                                initial=stages["initial"], native_fit=stages["native"],
                                xp_vertices=registered @ axes, xp_faces=ref_faces)
            comparison_overlay(output / "overlay.png", view, align.camera, posed, quads)
            report.update(xp_reused=reused, xp_result_id=result.id, xp_mesh=mesh_report,
                          xp_provenance=info["backend"], xp_preprocessing=info["preprocessing"],
                          camera_model="estimated weak perspective", metric_scale="unknown",
                          target_pose="estimated", candidate_yaw_degrees=align.camera.yaw_degrees,
                          UV_coordinates=len(body["mesh"]["texcoords"]), joints=len(joints),
                          bones=len(body["rig"]["bones"]), maximum_pose_replay_error=difference,
                          vertex_order_preserved=True, face_and_uv_indices_preserved=True,
                          contributing_photos=1, analyzed_photos=1,
                          g6_revision=G6_REVISION, g4_revision=G4_REVISION, g1_parity_mm=basis.parity_error_mm())
            write_json(output / "hybrid-diagnostics.json", report)
            execution.diagnostics.metrics.update(report)
            execution.diagnostics.warnings.append("Absolute scale is unknown. Unobserved XP samples are downweighted. "
                                                  "The Hybrid result is experimental.")
        return sha256(final.astype("<f8").tobytes()).hexdigest()
