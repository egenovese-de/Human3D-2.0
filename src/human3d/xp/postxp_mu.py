"""Experimental MakeHuman transfer of independent, registered postXP charts."""
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import numpy as np

from ..bootstrap import load_neutral
from ..native_rig import _swing
from ..regional_xp.surface_correspondence import vertex_observation_weights
from .backend import check_cancel
from .highpoly_photo import project, rasterize
from .postxp_mu_mesh import (ChartSurface, initialize, mesh_diagnostics, native_prior,
                             propagate, refine, visible_vertices)
from .postxp_supermesh import PostXPService, _Attempt
from .postxp_replace import boundary_edges
from .postxp_views import REGIONS, UNASSIGNED, Similarity, register, segments, label_points


ACTION = "Experimental postXP_MU"


@dataclass(frozen=True)
class PostXPMUService(PostXPService):
    makehuman: Path | None = None

    def generate(self, target, cancel, progress):
        return _Transfer(self, target, cancel, progress).run()


class _Transfer(_Attempt):
    def __init__(self, service, target, cancel, progress):
        super().__init__(service, target, cancel, progress)
        self.charts = []

    def support_registration(self, region, target, support):
        camera = register("chest", target, support)
        left, right = segments(target), segments(support)
        if camera is None or region not in left or region not in right:
            return register(region, target, support)
        a, b = np.asarray(left[region]), np.asarray(right[region])
        # Preserve the shared camera orientation. Articulated regions only
        # swing their measured axis, so a separate fit cannot roll the limb.
        direction = a[1] - a[0]
        aim = b[1] - b[0]
        turn = _swing(camera.rotation @ direction, aim)
        rotation = turn @ camera.rotation
        offset = b.mean(0) - (a.mean(0) @ rotation.T) * camera.scale
        rms = float(np.sqrt(np.mean(np.sum((a @ rotation.T * camera.scale + offset - b) ** 2, axis=1))))
        return Similarity(rotation, camera.scale, offset, rms, camera.count)

    def apply_chart(self, chart, candidate, front, behind, camera_vertices, side):
        points, aligned, triangles, field, absolute, details, artifact = chart
        x, y = np.rint(project(points, len(field))).astype(np.intp).T
        use = absolute[y, x][triangles].all(axis=1)
        if use.any():
            details = {**details, "surface_artifact": artifact, "role": side}
            pose = details["registration"]
            transform = None
            if isinstance(pose, dict):
                offset = np.asarray(pose["translation"])
                # Match the chart's depth gauge at its observed attachment
                # contour. Interior depth and curvature are preserved.
                border = np.unique(boundary_edges(triangles[use]))
                native_depth = front[y[border], x[border]]
                known = np.isfinite(native_depth)
                shift = float(np.median(points[border[known], 2] - native_depth[known])) if known.any() else 0.
                offset[2] += shift
                transform = Similarity(np.asarray(pose["rotation"]), pose["scale"], offset,
                                       pose["landmark_rms"], pose["correspondences"])
                details["registration"] = {**pose, "translation": offset.tolist(), "boundary_depth_offset": shift,
                                           "boundary_depth_samples": int(known.sum())}
            self.charts.append((points, triangles[use], len(field), transform, details))
        else:
            self.warnings[artifact] = "Photographic chart has no absolute placement in the target frame."

    def pose_joints(self, raw, raw_faces, primary, size):
        self.progress("Initializing target pose from landmarks and XP depth")
        front, _ = self.layer_maps(raw, raw_faces, size, self.reference_identity)
        with np.errstate(invalid="ignore"):
            rear = -rasterize(raw * [1, 1, -1], raw_faces, size, self.cancel)
        joints = primary.joints(float(np.median(raw[:, 2])))
        ids = np.flatnonzero(np.isfinite(joints[:, :2]).all(axis=1))
        x, y = np.rint(project(joints[ids], size)).astype(np.intp).T
        valid = (x >= 0) & (x < size) & (y >= 0) & (y < size)
        ids, x, y = ids[valid], x[valid], y[valid]
        supported = np.isfinite(front[y, x]) & np.isfinite(rear[y, x])
        joints[ids[supported], 2] = .5 * front[y[supported], x[supported]] + .5 * rear[y[supported], x[supported]]
        return joints

    def finish(self, raw, raw_points, raw_faces, primary, joints, labels, observation, folder):
        started = perf_counter()
        stages = {"photographic_evidence": started - self.started}
        if self.service.makehuman is None:
            raise ValueError("The verified MakeHuman runtime assets are unavailable. Run desktop setup.")
        self.progress("Initializing the verified MakeHuman body topology")
        body = load_neutral(self.service.makehuman)
        self.reference_identity = [raw.metadata["artifacts"][name]["sha256"] for name in ("vertices.npy", "faces.npy")]
        target_joints = self.pose_joints(raw_points, raw_faces, primary, self.settings.resolution)
        seed, faces, substrate_regions, pose = initialize(body, raw_points, target_joints, self.cancel)
        target_parts = segments(target_joints)
        if not pose["torso_frame"]:
            self.warnings["Target pose"] = "Incomplete torso landmarks; the target XP bounds initialized the body frame."
        base_count = len(seed)
        self.progress("Aligning the posed substrate to target XP volume")
        seed, scale = native_prior(seed, faces, substrate_regions, raw_points, raw_faces, target_parts, self.cancel)
        stages["initialization"] = perf_counter() - started
        started = perf_counter()
        largest = max((row[2] for row in self.charts), default=self.settings.resolution)
        self.progress(f"Refining the anatomical mesh for raster {largest}")
        points, faces, edges, lengths = refine(seed, faces, np.sqrt(8) / largest, self.cancel, self.progress)
        _, normals = vertex_observation_weights(points, faces)
        stages["refinement"] = perf_counter() - started

        started = perf_counter()
        source = np.full(len(points), -1, np.int32)
        target_visible = np.zeros(len(points), bool)
        positions = points.copy()
        scores = np.full(len(points), np.inf)
        evidence = []
        region_labels = label_points(points, target_parts)
        current_view = None
        for index, (vertices, triangles, size, transform, details) in enumerate(self.charts):
            check_cancel(self.cancel)
            self.progress(f"Applying {details['region']} · {details['source_photo']}")
            key = (size, None if transform is None else (transform.rotation.tobytes(), transform.scale,
                                                          transform.offset.tobytes()))
            if current_view is None or current_view[0] != key:
                camera = points if transform is None else transform.apply(points)
                direction = normals if transform is None else normals @ transform.rotation.T
                visible = visible_vertices(camera, direction, faces, size, self.cancel)
                current_view = key, camera, direction, visible
            _, camera, direction, visible = current_view
            eligible = visible & (~target_visible if transform is not None else True)
            name = details["region"]
            if transform is not None and name in REGIONS:
                # The chart was already cropped to a registered anatomical
                # region; also preserve side and anatomy on the substrate.
                region = REGIONS.index(name)
                eligible &= (region_labels == region) | (region_labels == len(REGIONS))
            ids = np.flatnonzero(eligible)
            matches, projected = ChartSurface(vertices, triangles, size).correspond(camera[ids], direction[ids])
            ids = ids[matches]
            destination = projected if transform is None else transform.inverse(projected)
            residual = np.sum((destination - points[ids]) ** 2, axis=1)
            take = residual < scores[ids]
            ids = ids[take]
            positions[ids] = destination[take]
            source[ids] = index
            scores[ids] = residual[take]
            if transform is None:
                target_visible[ids] = True
            evidence.append(details)
        stages["photographic_transfer"] = perf_counter() - started

        started = perf_counter()
        self.progress("Reconstructing continuous transitions on the anatomical mesh")
        observed = source >= 0
        displacement = positions - points
        final = propagate(points, edges, lengths, displacement, observed, scale, self.cancel)
        # Exact observation samples are supplied to the output, independently
        # of the numerical solve used for unobserved anatomy.
        final[observed] = positions[observed]
        stages["transitions"] = perf_counter() - started
        survived = np.bincount(source[observed], minlength=len(evidence))
        for index, count in enumerate(survived):
            evidence[index]["transferred_vertices"] = int(count)
        if not observed.any():
            self.warnings["Photographic transfer"] = "No independent chart had a compatible visible correspondence."
        inferred = ~observed & (np.linalg.norm(final - points, axis=1) > 0)
        kinds = np.where(observed, np.where(target_visible, 0, 1), np.where(inferred, 2, 3)).astype(np.uint8)
        provenance = folder / "postxp-mu-provenance.npz"
        np.savez_compressed(provenance, vertex_source=source, vertex_region=region_labels, vertex_kind=kinds,
                            kind_labels=np.array(["target", "complementary", "transition", "substrate"]),
                            region_labels=np.array((*REGIONS, UNASSIGNED)))
        stats = mesh_diagnostics(final, faces, edges)
        stats.update(makehuman_body_vertices=base_count, working_vertices=len(points),
                     target_vertices=int(np.count_nonzero(kinds == 0)), support_vertices=int(np.count_nonzero(kinds == 1)),
                     transition_vertices=int(np.count_nonzero(kinds == 2)),
                     inferred_vertices=int(np.count_nonzero(kinds >= 2)),
                     direct_displacement_rms=float(np.linalg.norm(final[observed] - points[observed]) /
                                                   np.sqrt(observed.sum())) if observed.any() else 0.)
        outcome = "partial" if self.warnings else "complete"
        self.progress("Publishing the continuous postXP_MU surface")
        return self.publish(ACTION if observed.any() else ACTION + " · inferred substrate", (final, faces),
                            dict(experimental_method="postXP_MU", reference_result=raw.id, target_frame=self.target.digest,
                                 regional_results=self.regional, surface_contributions=evidence, warnings=self.warnings,
                                 processing_times=stages, pose=pose, geometry=stats, outcome=outcome,
                                 surface_resolution=self.settings.resolution,
                                 requested_normal_sources=list(self.settings.sources),
                                 supporting_photos=[photo.digest for photo in self.service.supporting]),
                            raw.id, [provenance])
