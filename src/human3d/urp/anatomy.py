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
    """Complete semantic mapping for the pinned default MakeHuman rig.

    Facial auxiliaries, metacarpals and breast attachments must not silently
    fall into torso or unassigned domains. Clavicles belong to thorax.
    """
    key = name.lower().split(".")[0]
    side = "left" if name.endswith(".L") else "right" if name.endswith(".R") else None
    if key.startswith(("head","jaw","eye","tongue","face","levator","oculi",
                       "orbicularis","oris","risorius","special","temporalis")):
        return "head/face"
    if key.startswith("neck"):
        return "neck"
    if key.startswith(("spine01","spine02","breast","chest","rib","clavicle")):
        return "thorax"
    if key.startswith("spine03"):
        return "abdomen"
    if key.startswith(("spine04","spine05","root","pelvis","hip")):
        return "pelvis"
    if side:
        if key.startswith(("upperarm","shoulder")):
            return side+" upper arm"
        if key.startswith(("lowerarm","wrist","finger","hand","metacarpal")):
            return side+" forearm/hand"
        if key.startswith("upperleg"):
            return side+" thigh"
        if key.startswith(("lowerleg","foot","toe")):
            return side+" calf/foot"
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
        np.savez_compressed(path, vertices=self.vertices, faces=self.faces, membership=self.membership,
                            segment_groups=np.asarray([g for g,_ in self.segments],dtype=np.int16),
                            segments=np.asarray([s for _,s in self.segments],dtype=float).reshape(-1,2,3))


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
    fit_scores={}
    try:
        progress("Adapting independent canonical body to available photographs")
        fitted = fit_shared(body, SharedEvidence(digest, tuple(usable), ()), checkpoint=check,
                            control_limit=1.)
        controls, scores, alignments = fitted.fit.controls, fitted.scores, fitted.alignments
        fit_scores={"bootstrap_iou":fitted.fit.bootstrap_iou,"fitted_iou":fitted.fit.fitted_iou}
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
         "fit_summary":fit_scores,"control_limit":1.,
         "saturated_controls":[name for name,value in controls.items() if abs(value)>=.999],
         "controls_beyond_legacy_limit":[name for name,value in controls.items() if abs(value)>.5],
         "unmapped_bones": sorted(name for name in rig["bones"] if bone_region(name)=="unassigned"),
         "prior_region_vertices": {name:int((membership.argmax(1)==i).sum()) for i,name in enumerate(REGIONS)},
         "target_camera": {"rotation": rot.tolist(), "scale": scale, "translation": (shift+[0,0,z]).tolist()},
         "depth_gauge": {"method": "median native torso interval midpoint minus independent prior joint",
                         "translation": z, "samples": samples},
         "correlation": "prior adapted to the same photographs; not independent measured anatomy",
         "fallback": note, "unobserved_internal_anatomy": "not reconstructed"})


def surface_samples(prior):
    """Use actual posed skin surface, not region-normalized skeleton distance."""
    v,f=prior.vertices,prior.faces
    n=vertex_normals(v,f)
    a,b,c=v[f].transpose(1,0,2)
    cross=np.cross(b-a,c-a)
    lengths=np.linalg.norm(cross,axis=1)
    good=lengths>1e-12
    # Centroids and edge midpoints reduce tessellation-density bias.
    face=f[good]
    edge=np.unique(np.sort(np.concatenate((face[:,[0,1]],face[:,[1,2]],face[:,[2,0]])),axis=1),axis=0)
    points=np.vstack((v,v[face].mean(1),v[edge].mean(1)))
    normals=np.vstack((n,cross[good]/lengths[good,None],n[edge].mean(1)))
    normals/=np.maximum(np.linalg.norm(normals,axis=1)[:,None],1e-12)
    weights=np.vstack((prior.membership,prior.membership[face].mean(1),prior.membership[edge].mean(1)))
    return points,normals,weights


def correspondence(vertices, faces, prior, cancel):
    """Soft semantic transfer from one globally posed anatomical surface.

    Candidate selection uses absolute physical distance on the surface.
    Orientation only ranks nearby samples; it cannot attract a hand into
    a large, distant torso region. Labels are continuous skin memberships.
    """
    normals=vertex_normals(vertices,faces)
    p,pn,pm=surface_samples(prior)
    tree=cKDTree(p)
    height=max(float(np.ptp(prior.vertices,axis=0).max()),1e-8)
    n=len(vertices)
    points=np.empty_like(vertices,dtype=float)
    directions=np.empty_like(vertices,dtype=float)
    confidence=np.zeros(n)
    membership=np.zeros((n,len(REGIONS)),np.float32)
    k=min(12,len(p))
    for start in range(0,n,32768):
        check_cancel(cancel)
        sl=slice(start,min(start+32768,n))
        q=vertices[sl]
        distance,ids=tree.query(q,k=k)
        distance=distance.reshape(len(q),k)
        ids=ids.reshape(len(q),k)
        alignment=np.clip(np.einsum("ijk,ik->ij",pn[ids],normals[sl]),-1,1)
        # Softmin in physical units: distance dominates; orientation resolves
        # nearby facing surfaces without allowing distant semantic matches.
        scale=np.maximum(distance[:,0],height*.006)
        cost=(distance-distance[:,0,None])/scale[:,None]+.6*(1-alignment)
        w=np.exp(-3*(cost-cost.min(1)[:,None]))
        w/=w.sum(1)[:,None]
        mix=np.einsum("ij,ijk->ik",w,pm[ids])
        group=mix.argmax(1)
        # Geometry attraction comes from a single coherent region (with
        # overlapping soft skin weights), not an average of opposing limbs.
        gw=w*pm[ids,group[:,None]]
        gw=np.where(gw.sum(1)[:,None]>1e-12,gw,w)
        gw/=gw.sum(1)[:,None]
        points[sl]=np.einsum("ij,ijk->ik",gw,p[ids])
        direction=np.einsum("ij,ijk->ik",gw,pn[ids])
        norm=np.linalg.norm(direction,axis=1)
        directions[sl]=direction/np.maximum(norm[:,None],1e-12)
        membership[sl]=mix
        top=np.sort(mix,axis=1)
        ambiguity=top[:,-1]-top[:,-2]
        gap=np.linalg.norm(points[sl]-q,axis=1)
        facing=np.clip(np.einsum("ij,ij->i",normals[sl],directions[sl]),0,1)
        confidence[sl]=facing**2*(.25+.75*ambiguity)*np.exp(-.5*(gap/(height*.045))**2)
    groups=membership.argmax(1).astype(np.int16)
    return points,directions,confidence,membership,groups


def volumetric_constraints(vertices,prior,groups,cancel):
    """Independent posed prior's radial section envelopes.

    Each major region uses a continuous principal skeleton/surface axis
    and a local angular/axial radial neighborhood. These are constructive
    radial distance targets, not claims about measured internal tissue.
    Limbs, thorax, abdomen and pelvis only: hands/head/neck need a different
    representation. No independent mesh or region stitching.
    """
    n=len(vertices)
    directions=np.zeros((n,3))
    offsets=np.zeros(n)
    weights=np.zeros(n)
    summaries={}
    height=max(float(np.ptp(prior.vertices,axis=0).max()),1e-8)
    for group,name in enumerate(REGIONS):
        if name in ("head/face","neck","unassigned"):
            continue
        check_cancel(cancel)
        ids=np.flatnonzero(groups==group)
        p=prior.vertices[prior.membership[:,group]>.5]
        pairs=[pair for g,pair in prior.segments if g==group]
        if len(p)<12 or not len(ids) or not pairs:
            continue
        # Restrict combined forearm/hand and calf/foot to the long-bone
        # shaft support; small articulated extremities are not tubes.
        shaft="hand" in name or "foot" in name
        if shaft:
            lengths=np.asarray([np.linalg.norm(pair[1]-pair[0]) for pair in pairs])
            pairs=[pair for pair,length in zip(pairs,lengths) if length>=.65*lengths.max()]
        skeleton=np.asarray(pairs).reshape(-1,3)
        center=skeleton.mean(0)
        if name in ("thorax","abdomen","pelvis"):
            axis=np.array([0.,1.,0.])
        else:
            _,_,vt=np.linalg.svd(skeleton-center,full_matrices=False)
            axis=vt[0]
        u=np.cross(axis,np.eye(3)[np.argmin(np.abs(axis))])
        u/=np.linalg.norm(u)
        w=np.cross(axis,u)
        def local(q):
            q=q-center
            t=q@axis
            radial=q-t[:,None]*axis
            radius=np.linalg.norm(radial,axis=1)
            angle=np.column_stack((radial@u,radial@w))/np.maximum(radius[:,None],1e-12)
            return t,radial,radius,angle
        t,_,r,angle=local(p)
        if shaft:
            shaft_t=(skeleton-center)@axis
            known=(t>=shaft_t.min())&(t<=shaft_t.max())
            t,r,angle=t[known],r[known],angle[known]
            p=p[known]
            if len(p)<12:
                continue
        radius=max(float(np.median(r)),height*.005)
        # Same physical axial and angular distances. Match radial envelope
        # independently of the current native radius.
        tree=cKDTree(np.column_stack((t,angle*radius)))
        count=0
        for start in range(0,len(ids),32768):
            check_cancel(cancel)
            select=ids[start:start+32768]
            qt,rad,qr,qa=local(vertices[select])
            distance,which=tree.query(np.column_stack((qt,qa*radius)),k=min(8,len(p)))
            distance=distance.reshape(len(select),-1)
            which=which.reshape(len(select),-1)
            bandwidth=max(height*.012,radius*.18)
            kernel=np.exp(-.5*(distance/bandwidth)**2)
            total=kernel.sum(1)
            target=np.divide((kernel*r[which]).sum(1),total,out=qr.copy(),where=total>1e-12)
            error=target-qr
            valid=(qr>height*1e-5)&(qt>=t.min()-bandwidth)&(qt<=t.max()+bandwidth)
            confidence=valid*np.exp(-.5*(distance[:,0]/bandwidth)**2)
            directions[select]=rad/np.maximum(qr[:,None],1e-12)
            offsets[select]=error
            weights[select]=confidence
            count+=int((confidence>.05).sum())
        summaries[name]={"supported_vertices":count,"prior_radius":radius,
                         "axial_extent":float(np.ptp(t))}
    return directions,offsets,weights,summaries
