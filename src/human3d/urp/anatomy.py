"""Independent MakeHuman prior, adapted to photographs using the existing rig.

The prior is not an estimate of individual internal tissue. Its source mesh,
joint definitions and morph basis are independent of PIFuHD. The native
surface is used only to set the unobserved translation along camera depth.
"""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import json
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from ..alignment import initialize_alignment
from ..bootstrap import freeze_neutral
from ..frozen_body import load_frozen_body, deform_vertices
from ..fusion import REGIONS as POSE_REGIONS, SharedEvidence, ViewEvidence
from ..mask_review import SubjectMask
from ..native_rig import pose_transforms, rebind_joints, skin_vertices
from ..observations import ObservationRef
from ..xp.backend import check_cancel
from ..xp.service import verified
from .registration import to_native_xy
from .visibility import sample


REGIONS = ("head/face", "neck", "thorax", "abdomen", "pelvis",
           "left upper arm", "right upper arm", "left forearm/hand", "right forearm/hand",
           "left thigh", "right thigh", "left calf/foot", "right calf/foot", "unassigned")


def bone_region(name):
    key = name.lower().split(".")[0]
    side = "left" if name.endswith(".L") else "right" if name.endswith(".R") else None
    if any(s in key for s in ("head", "jaw", "eye", "tongue", "face")):
        return "head/face"
    if "neck" in key:
        return "neck"
    if side:
        if key.startswith(("upperarm", "clavicle", "shoulder")):
            return side + " upper arm"
        if key.startswith(("lowerarm", "wrist", "finger", "hand")):
            return side + " forearm/hand"
        if key.startswith("upperleg"):
            return side + " thigh"
        if key.startswith(("lowerleg", "foot", "toe")):
            return side + " calf/foot"
    if key.startswith(("spine01", "breast", "chest", "rib")):
        return "thorax"
    if key.startswith(("spine02", "spine03")):
        return "abdomen"
    if key.startswith(("spine04", "spine05", "root", "pelvis", "hip")):
        return "pelvis"
    return "unassigned"


def vertex_normals(vertices, faces):
    normals = np.zeros_like(vertices, dtype=float)
    for start in range(0, len(faces), 65536):
        f = faces[start:start+65536]
        a, b, c = vertices[f].transpose(1, 0, 2)
        n = np.cross(b-a, c-a)
        for col in f.T:
            np.add.at(normals, col, n)
    length = np.linalg.norm(normals, axis=1)
    return normals / np.maximum(length[:, None], 1e-15)


def camera_matrix(camera, crop):
    yaw = np.deg2rad(camera.yaw_degrees)
    right = camera.horizontal_sign * np.array([np.cos(yaw), 0., np.sin(yaw)])
    down = np.array([0., -1., 0.])
    a, b = camera.similarity.real, camera.similarity.imag
    scale = abs(camera.similarity)
    first, second = (a*right-b*down)/scale, -(b*right+a*down)/scale
    rotation = np.vstack((first, second, np.cross(first, second)))
    return rotation, 2*scale/(crop[2]-crop[0]), np.r_[to_native_xy(
        [[camera.origin.real, camera.origin.imag]], crop)[0], 0.]


@dataclass
class AnatomicalRepresentation:
    vertices: np.ndarray
    faces: np.ndarray
    membership: np.ndarray
    segments: tuple
    metadata: dict

    def persist(self, path):
        np.savez_compressed(path, vertices=self.vertices, faces=self.faces, membership=self.membership)


def make_views(store, views, raw, cancel):
    output = []
    for view in views:
        check_cancel(cancel)
        association = view.get("pose_association", {})
        if association.get("status") not in ("associated", "provisional"):
            continue
        ref = ObservationRef(view["photo_id"], view["photo_digest"], view["pose"]["observation"])
        detection = store.observations.read_detection(ref)
        candidate = association["candidate"]
        pose = detection.visible_pose(candidate)
        mask = None
        if view["role"] == "target" and "subject-mask.png" in raw.metadata["artifacts"]:
            threshold = raw.metadata["diagnostics"]["backend"]["subject_isolation"].get("mask_threshold", .5)
            with Image.open(verified(raw, "subject-mask.png")) as image:
                binary = (np.asarray(image.convert("L")) >= threshold*255).astype(np.uint8)*255
            if binary.any() and not binary.all():
                stream = BytesIO()
                Image.fromarray(binary).save(stream, format="PNG")
                mask = SubjectMask(ref.photo_digest, candidate, stream.getvalue())
        elif candidate < len(detection.masks) and detection.masks[candidate]:
            mask = SubjectMask(ref.photo_digest, candidate, detection.masks[candidate])
        regions = tuple(name for name, ids in POSE_REGIONS.items()
                        if all(i < len(pose) and pose[i].observed for i in ids))
        output.append(ViewEvidence(ref, detection, candidate, mask, regions))
    return output


def fit_prior(assets, store, views, raw, evidence, cancel, progress):
    if assets is None or not Path(assets).is_dir():
        raise ValueError("Verified MakeHuman assets unavailable; run desktop asset setup.")
    assets = Path(assets)
    progress("Loading independent MakeHuman neutral rig and morph assets")
    digest = freeze_neutral(assets, store.directory / "anatomy", with_morphs=True)
    body = load_frozen_body(store.directory / "anatomy" / (digest + ".json"))
    usable = make_views(store, views, raw, cancel)
    target = next((v for v in usable if v.ref.photo_id == views[0]["photo_id"]), None)
    if target is None:
        raise ValueError("No associated target pose for anatomical prior.")
    # Existing shared fit uses the canonical rig and one articulated pose per view.
    # It does not consume any PIFuHD surface vertices.
    from ..fitting import fit_shared
    check = lambda: check_cancel(cancel)
    controls, scores, alignments = {}, {}, {}
    note = None
    try:
        progress("Adapting independent canonical body to available photographs")
        fitted = fit_shared(body, SharedEvidence(digest, tuple(usable), ()), checkpoint=check)
        controls, scores, alignments = fitted.fit.controls, fitted.scores, fitted.alignments
    except (ValueError, RuntimeError, OSError, np.linalg.LinAlgError) as error:
        check_cancel(cancel)
        note = str(error)
    alignment = alignments.get(target.ref.photo_id)
    if alignment is None:
        alignment = initialize_alignment(body, target.detection, target.candidate, refine=True)
    canonical = np.asarray(deform_vertices(body, controls), dtype=float)
    rig = body["rig"]
    joints = rebind_joints(rig, canonical)
    transforms = pose_transforms(rig, joints, alignment)
    posed = skin_vertices(canonical, rig["skin"], transforms)
    rot, scale, shift = camera_matrix(alignment.camera, evidence.crop)
    points = posed @ rot.T * scale + shift
    placed = {}
    for name, bone in rig["bones"].items():
        r, t = transforms[name]
        placed[name] = np.array([(r @ joints[bone[k]] + t) @ rot.T * scale + shift for k in ("head", "tail")])
    # Depth is not measured. Estimate only the common translation gauge from
    # native front/back intervals under independently posed torso joints.
    samples = []
    for name in ("spine01", "spine02", "spine03", "spine04", "spine05"):
        if name not in placed:
            continue
        joint = placed[name].mean(0)
        xy = (joint[:2] * [.5,-.5] + .5)*evidence.size - .5
        i = np.rint(xy).astype(int)
        if (i >= 0).all() and (i < evidence.size).all():
            f, b = evidence.front[i[1], i[0]], evidence.back[i[1], i[0]]
            if np.isfinite(f) and np.isfinite(b) and f >= b:
                samples.append(float((f+b)/2-joint[2]))
    if not samples:
        raise ValueError("Unable to resolve common prior/native depth translation from supported torso intervals.")
    z = float(np.median(samples))
    points[:, 2] += z
    for segment in placed.values():
        segment[:, 2] += z
    faces = np.array([[face["corners"][0][0], face["corners"][i][0], face["corners"][i+1][0]]
                      for face in body["mesh"]["faces"] if face["group"] == "body"
                      for i in range(1,len(face["corners"])-1)], dtype=np.int32)
    used, remapped = np.unique(faces, return_inverse=True)
    membership = np.zeros((len(used), len(REGIONS)), dtype=np.float32)
    for i, index in enumerate(used):
        for name, weight in rig["skin"][index].items():
            membership[i, REGIONS.index(bone_region(name))] += weight
    membership[:, -1] += np.maximum(0, 1-membership.sum(1))
    segments = tuple((REGIONS.index(bone_region(name)), pair) for name, pair in placed.items()
                     if bone_region(name) != "unassigned")
    cameras = {}
    for key, aligned in alignments.items():
        camera = aligned.camera
        cameras[key] = {"yaw": camera.yaw_degrees, "similarity": [camera.similarity.real,camera.similarity.imag],
                        "origin": [camera.origin.real,camera.origin.imag], "horizontal_sign": camera.horizontal_sign,
                        "limb_angles": aligned.limb_angles, "limb_depth_ratios": aligned.limb_depth_ratios,
                        "torso_rms_pixels": aligned.torso_rms_pixels}
    return AnatomicalRepresentation(points[used], remapped.reshape(-1,3), membership, segments,
        {"status": "available", "source": "verified MakeHuman neutral mesh, rig and native morph basis",
         "frozen_body_digest": digest, "source_asset_digests": body["source_asset_digests"],
         "controls": controls, "canonical_fit_scores": scores, "articulated_cameras": cameras,
         "target_camera": {"rotation": rot.tolist(), "scale": scale, "translation": (shift+[0,0,z]).tolist()},
         "depth_gauge": {"method": "median native torso interval midpoint minus independent prior joint",
                         "translation": z, "samples": samples},
         "correlation": "prior adapted to the same photographs; not independent measured anatomy",
         "fallback": note, "unobserved_internal_anatomy": "not reconstructed"})


def correspondence(vertices, faces, prior, cancel):
    """Match within anatomically plausible regions with orientation support.

    Region attribution uses fitted rig segment distance, normalized by the
    prior region's skin-surface radius; no independent region transform.
    Ambiguous or opposing surfaces have continuously reduced influence.
    """
    normals = vertex_normals(vertices, faces)
    pn = vertex_normals(prior.vertices, prior.faces)
    n = len(vertices)
    best = np.full(n, np.inf)
    second = np.full(n, np.inf)
    groups = np.full(n, len(REGIONS)-1, dtype=np.int16)
    dominant = prior.membership.argmax(1)
    segment_groups = sorted({group for group, _ in prior.segments})
    def distance(points, pair):
        a,b = pair
        axis = b-a
        d = points-a
        fraction = np.clip(d @ axis / max(axis@axis, 1e-15), 0, 1)
        return np.linalg.norm(d-fraction[:,None]*axis, axis=1)
    for group in segment_groups:
        check_cancel(cancel)
        segments = [pair for index,pair in prior.segments if index==group]
        samples = prior.vertices[dominant==group]
        if len(samples) < 3:
            continue
        scale = np.median(np.minimum.reduce([distance(samples,p) for p in segments]))
        scale = max(float(scale), 1e-4)
        scores = np.full(n,np.inf)
        for pair in segments:
            scores = np.minimum(scores, distance(vertices,pair)/scale)
        better = scores < best
        second = np.where(better,best,np.minimum(second,scores))
        best = np.minimum(best,scores)
        groups[better] = group
    points = vertices.copy()
    directions = np.zeros_like(vertices)
    confidence = np.zeros(n)
    membership = np.zeros((n,len(REGIONS)),np.float32)
    membership[:,-1]=1.
    for group in segment_groups:
        check_cancel(cancel)
        ids = np.flatnonzero(groups==group)
        candidates = np.flatnonzero(prior.membership[:,group] > .25)
        if not len(ids) or not len(candidates):
            continue
        # The orientation feature distinguishes facing surfaces, e.g. front
        # vs posterior and contacting limbs; a spatial nearest point alone is insufficient.
        extent = max(float(np.ptp(prior.vertices[candidates],axis=0).max()),1e-6)
        orient_scale = extent*.15
        tree = cKDTree(np.column_stack((prior.vertices[candidates], pn[candidates]*orient_scale)))
        for start in range(0,len(ids),65536):
            check_cancel(cancel)
            select = ids[start:start+65536]
            _, which = tree.query(np.column_stack((vertices[select],normals[select]*orient_scale)))
            match = candidates[which]
            points[select], directions[select] = prior.vertices[match], pn[match]
            gap = np.linalg.norm(points[select]-vertices[select],axis=1)
            facing = np.clip(np.sum(normals[select]*directions[select],axis=1),0,1)
            margin = np.ones(len(select))
            finite = np.isfinite(second[select])
            margin[finite] = np.clip((second[select][finite]-best[select][finite]) /
                                     np.maximum(second[select][finite],1e-8),0,1)
            confidence[select] = facing**2 * margin * np.exp(-.5*(gap/max(extent*.2,1e-6))**2)
            membership[select] = prior.membership[match]
    return points, directions, confidence, membership, groups
