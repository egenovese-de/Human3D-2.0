"""Refine photographic articulation against the registered XP surface."""
from dataclasses import replace
from math import atan2

import numpy as np

from ..alignment import LIMBS, TORSO
from ..hybrid import geometry
from ..native_rig import _swing, posed_segments, rebind_joints


def section_depth(triangles, point):
    """Find the depth center of the XP interval nearest the estimated joint."""
    a, b, c = triangles.transpose(1, 0, 2)
    u, v, w = b - a, c - a, point - a
    det = u[:, 0]*v[:, 1] - u[:, 1]*v[:, 0]
    valid = np.abs(det) > np.finfo(float).eps
    denominator = np.where(valid, det, 1.)
    s = (w[:, 0]*v[:, 1] - w[:, 1]*v[:, 0])/denominator
    t = (u[:, 0]*w[:, 1] - u[:, 1]*w[:, 0])/denominator
    hit = valid & (s >= 0) & (t >= 0) & (s+t <= 1)
    depths = np.unique(np.round((a[:, 2]+s*u[:, 2]+t*v[:, 2])[hit], 8))
    if len(depths) < 2:
        return None
    # An open XP patch can leave an unmatched ray crossing. Retain the
    # photographic estimate instead of treating a lone surface as a joint.
    if len(depths) % 2:
        return None
    pairs = depths.reshape(-1, 2)
    nearest = np.maximum(0., np.maximum(pairs[:, 0]-point[2], point[2]-pairs[:, 1]))
    return float(pairs[nearest.argmin()].mean())


def adapt_pose(body, nominal, alignment, view, xp, faces, *, checkpoint, segments_out=None):
    """Apply the skeleton once before establishing morphological matches."""
    camera = alignment.camera
    axes = geometry.rotation(camera.yaw_degrees)
    rig = body["rig"]
    joints = rebind_joints(rig, nominal)
    segments = posed_segments(rig, joints, alignment)
    triangles = (xp @ axes.T)[faces]
    markers = dict(TORSO)
    endpoints = {}
    for bone, (start, end) in LIMBS.items():
        if bone in segments:
            markers.setdefault(start, bone)
            endpoints.setdefault(end, bone)
    prior = {index: segments[bone][0] @ axes.T for index, bone in markers.items()}
    for index, bone in endpoints.items():
        prior.setdefault(index, segments[bone][1] @ axes.T)
    photo = view.detection.visible_pose(view.candidate) if view is not None else ()
    size = view.detection.image_size if view is not None else None
    lifted, supported = {}, set()
    for index, original in prior.items():
        checkpoint()
        point = original.copy()
        if photo and photo[index].observed:
            landmark = photo[index]
            uv = (complex(landmark.x*size[0], landmark.y*size[1]) - camera.origin) / camera.similarity
            point[:2] = uv.real*camera.horizontal_sign, -uv.imag
        depth = section_depth(triangles, point)
        if depth is not None:
            point[2] = .35*original[2] + .65*depth
            supported.add(index)
        lifted[index] = point

    def axis_between(points, pair):
        a, b = pair
        return points[b]-points[a]

    def midpoint(points, pair):
        a, b = pair
        return (points[a]+points[b])/2

    angles, depths = dict(alignment.limb_angles), dict(alignment.limb_depth_ratios)

    def set_direction(name, vector):
        z = vector[2]
        image = camera.similarity * complex(vector[0]*camera.horizontal_sign, -vector[1])
        planar = np.linalg.norm(vector[:2])
        if planar > np.finfo(float).eps:
            angles[name] = atan2(image.imag, image.real)
            depths[name] = float(z/planar)

    for bone, pair in LIMBS.items():
        # A mixed pair would turn a one-sided depth correction into an
        # apparent bend. Preserve the existing photo direction in that case.
        if all(index in supported for index in pair):
            set_direction(bone, axis_between(lifted, pair))

    hips = (23, 24)
    shoulders = (11, 12)
    start_hips, target_hips = midpoint(prior, hips), midpoint(lifted, hips)
    pelvis = _swing(axis_between(prior, hips), axis_between(lifted, hips))
    # Rotate the seed and its joint locators together around the hips.
    rooted = ((nominal @ axes.T - start_hips) @ pelvis.T + target_hips) @ axes
    torso = _swing(midpoint(prior, shoulders)-start_hips, midpoint(lifted, shoulders)-target_hips)
    shoulder = _swing(axis_between(prior, shoulders), axis_between(lifted, shoulders))
    for bone, turn in (("spine05", torso), ("clavicle.L", shoulder), ("clavicle.R", shoulder)):
        if bone in segments:
            a, b = segments[bone]
            set_direction(bone, turn @ ((b-a) @ axes.T))

    refined = replace(alignment, limb_angles=angles, limb_depth_ratios=depths)
    posed = geometry.pose(body, rooted, refined, geometry.packed_skin(body))
    if segments_out is not None:
        segments_out.update(posed_segments(rig, rebind_joints(rig, rooted), refined))
    return posed, {"method": "photo landmarks and registered XP depth" if photo else "registered XP depth",
                   "xp_depth_supported_landmarks": sorted(supported),
                   "landmarks_camera_space": {str(i): value.tolist() for i, value in lifted.items()}}
