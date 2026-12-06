"""Experimental single-target XP transfer using the M8-R sparse solver."""
import numpy as np
from scipy.sparse import csr_matrix, eye, vstack
from scipy.spatial import cKDTree

from ..hybrid import geometry
from ..native_rig import validate_pose, validate_rebind
from .measure import anatomical_regions, measure
from .recovery import DisplacementSolver
from .recovery_measure import pelvic_compartments
from .surface_correspondence import TriangleSurface, extend_to_locators, vertex_observation_weights
from .transfer import groups, native_guides


def domains(points, frames, height):
    broad, membership = groups(points, frames, height)
    names = ("chest", "rib_cage", "waist", "abdomen", "pelvis", "shoulder.L", "shoulder.R",
             "breast.L", "breast.R", "gluteal.L", "gluteal.R")
    patches = []
    for name in names:
        region = frames[name]
        axes, length = region.frame()
        x, y, z = ((points - region.start) @ axes.T).T
        side, depth = region.quadrant
        accepted = ((y >= -.02*height) & (y <= length+.02*height) & (np.abs(x) < .16*height))
        if not region.torso:
            accepted &= np.hypot(x, z) < .085*height
        accepted &= (x*side >= 0) & (z*depth >= 0)
        patches.append(accepted & (membership[:, 0] > .25))
    return broad + names, np.c_[membership, np.stack(patches, axis=1)]


def source_guides(view, alignment, posed_guides, source):
    """Lift visible landmarks through the photo camera with XP-derived depth support."""
    camera = alignment.camera
    axes = geometry.rotation(camera.yaw_degrees)
    size = view.detection.image_size
    landmarks = view.detection.visible_pose(view.candidate)
    camera_points = source @ axes.T
    projected = cKDTree(camera_points[:, :2])
    guides = dict(posed_guides)
    confidence = {}
    mapping = ("shoulder", "elbow", "wrist", "hand", "hip", "knee", "ankle", "toe")
    for side, indices in (("L", (11,13,15,19,23,25,27,31)), ("R", (12,14,16,20,24,26,28,32))):
        for name, index in zip(mapping, indices):
            key = f"{name}.{side}"
            mark = landmarks[index]
            confidence[key] = "posed guide depth prior"
            if not mark.observed:
                confidence[key] = "unobserved; template guide"
                continue
            xy = (complex(mark.x*size[0], mark.y*size[1])-camera.origin)/camera.similarity
            xy = np.array((xy.real*camera.horizontal_sign, -xy.imag))
            _, ids = projected.query(xy, k=min(32, len(source)))
            # The median is a depth prior from the XP neighborhood, not an observed joint.
            depth = .65*(posed_guides[key] @ axes.T)[2] + .35*np.median(camera_points[np.atleast_1d(ids),2])
            guides[key] = np.r_[xy, depth] @ axes
            confidence[key] = "photo landmark + XP/pose depth prior"
    shoulder = (guides["shoulder.L"] + guides["shoulder.R"])/2
    for name in ("neck", "head_base", "head_top"):
        guides[name] = shoulder + posed_guides[name] - (posed_guides["shoulder.L"] + posed_guides["shoulder.R"])/2
        confidence[name] = "shoulder-relative prior"
    return guides, confidence


def reversed_faces(reference, candidate, triangles):
    def normals(points):
        a,b,c = points[triangles].transpose(1,0,2)
        return np.cross(b-a,c-a)
    before, after = normals(reference), normals(candidate)
    return np.flatnonzero((np.linalg.norm(before,axis=1)>1e-6) &
                          (np.einsum("ij,ij->i",before,after)<=0))


def profiles(points, faces, guides):
    frames = anatomical_regions(guides)
    keys = ("shoulder.L","shoulder.R","chest","rib_cage","breast.L","breast.R","abdomen","waist",
            "upper_arm.L","upper_arm.R","forearm.L","forearm.R","thigh.L","thigh.R","calf.L","calf.R")
    data = {key:measure(points,faces,frames[key],intervals=4) for key in keys}
    data.update(pelvic_compartments(points,faces,guides,intervals=16,depth_divider="section_midrange"))
    return data


def fit_surface(body, nominal, alignment, view, source, source_faces, quads, execution, accepted, trace):
    triangles = quads[:,[[0,1,2],[0,2,3]]].reshape(-1,3)
    ids = np.unique(triangles)
    locators = np.unique([idx for row in body["rig"]["joint_vertices"].values() for idx in row])
    packed = geometry.packed_skin(body)
    base_pose = geometry.pose(body,nominal,alignment,packed)
    height = float(np.ptp(nominal[ids,1]))
    guides, confidence = source_guides(view, alignment, native_guides(body,base_pose,ids), source)
    source_frames = anatomical_regions(guides)
    tree = TriangleSurface(source,source_faces)
    names, source_labels = domains(tree.centers,source_frames,height)
    macro = (source_labels[:,0] + source_labels[:,3:7].sum(1) + source_labels[:,9:13].sum(1)) > .28
    areas = np.linalg.norm(np.cross(tree.triangles[:,1]-tree.triangles[:,0],tree.triangles[:,2]-tree.triangles[:,0]),axis=1)
    rng = np.random.default_rng(42)
    weight = areas * macro
    if not weight.any():
        raise ValueError("No reliable XP torso or limb surface was identified.")
    picked = rng.choice(len(weight),size=3200,p=weight/weight.sum())
    uv = rng.random((len(picked),2))
    uv = np.where(uv.sum(1,keepdims=True)>1,1-uv,uv)
    samples = np.einsum("ni,nij->nj",np.c_[1-uv.sum(1),uv],tree.triangles[picked])
    solver = DisplacementSolver(triangles,len(nominal))
    design = eye(len(nominal),format="csr")[ids]
    base_cross = geometry.transverse_crossings(nominal,triangles,execution.checkpoint)
    pose_cross = geometry.transverse_crossings(base_pose,triangles,execution.checkpoint)
    area, _ = vertex_observation_weights(base_pose,triangles)
    _, base_labels = domains(base_pose[ids],anatomical_regions(native_guides(body,base_pose,ids)),height)
    mobility = np.clip(1.-base_labels[:,[1,2,7,8,13,14]].sum(1),0,1)
    weight_f = area[ids] / area[ids].mean() * mobility
    inherited_faces = np.asarray(sorted(base_cross|pose_cross),dtype=int).ravel()
    if len(inherited_faces):
        inherited_vertices=np.unique(triangles[inherited_faces])
        clearance=cKDTree(nominal[inherited_vertices]).query(nominal[ids])[0]
        mobility*=np.clip(clearance/(.012*height),0,1)
    history = []
    trace.update(iterations=history,inherited_neutral_crossings=sorted(base_cross),inherited_target_crossings=sorted(pose_cross))
    correspondences = {}

    def residual(posed):
        f = tree.closest(posed[ids])[-1]
        r = TriangleSurface(posed,triangles).closest(samples)[-1]
        return float((np.average(np.minimum(f,.14*height), weights=weight_f)+
                      np.mean(np.minimum(r,.14*height)))/2/height)

    def geometry_check(candidate):
        flipped = reversed_faces(nominal,candidate,triangles)
        if len(flipped):
            return "canonical triangle reversal", candidate, {(int(i),int(i)) for i in flipped}
        try:
            validate_rebind(body,candidate)
            crossed = geometry.transverse_crossings(candidate,triangles,execution.checkpoint)-base_cross
            if crossed:
                return "new canonical transverse crossing", candidate, crossed
            posed = geometry.pose(body,candidate,alignment,packed)
            validate_pose(body,candidate,posed)
            flipped = reversed_faces(base_pose,posed,triangles)
            if len(flipped):
                return "posed triangle reversal", posed, {(int(i),int(i)) for i in flipped}
            crossed = geometry.transverse_crossings(posed,triangles,execution.checkpoint)-pose_cross
            return ("new posed transverse crossing" if crossed else None), posed, crossed
        except ValueError as error:
            return str(error), candidate, set()

    def circumference_summary(points):
        frames = anatomical_regions(native_guides(body,points,ids))
        result = {}
        for label in ("chest","waist","pelvis"):
            section = measure(points,triangles,frames[label],intervals=2)["sections"][1]
            result[label] = None if section is None else section["circumference"]
        return result

    current = nominal.copy()
    initial_sections = circumference_summary(base_pose)
    initial_score = score = residual(base_pose)
    accepted(current,base_pose,{"iteration":0,"residual_height":score,"validated":True})
    for iteration in range(1,7):
        execution.checkpoint()
        posed, linear = geometry.pose(body,current,alignment,packed,rotations=True)
        guide = native_guides(body,posed,ids)
        _, labels = domains(posed[ids],anatomical_regions(guide),height)
        point, face, bary, distance = tree.closest(posed[ids])
        _, normals = vertex_observation_weights(posed,triangles)
        dot = np.einsum("ij,ij->i",normals[ids],tree.normals[face])
        # Region membership comes from independent source guides and current destination frames.
        matches = ((labels>.22)&(source_labels[face]>.22)).any(1)
        reverse_near = cKDTree(posed[ids]).query(point)[1]
        reciprocal = np.linalg.norm(posed[ids][reverse_near]-posed[ids],axis=1) < .032*height
        compatible = matches & (np.abs(dot)>.20)
        forward_w = weight_f * compatible * np.where(reciprocal,1.,.35) * np.minimum(1,.025*height/np.maximum(distance,1e-10))
        invertible = np.abs(np.linalg.det(linear[ids])) > .3
        forward_w *= invertible
        delta = np.zeros_like(point)
        delta[invertible] = np.linalg.solve(linear[ids][invertible],(point-posed[ids])[invertible,:,None])[...,0]
        receiver, receiver_faces, receiver_bary, reverse_distance = TriangleSurface(posed,triangles).closest(samples)
        rid = triangles[receiver_faces]
        blend = np.einsum("ij,ijmn->imn",receiver_bary,linear[rid])
        valid = np.abs(np.linalg.det(blend))>.3
        _, receiver_labels = domains(receiver,anatomical_regions(guide),height)
        reverse_w = .6*len(ids)/len(samples) * valid * np.minimum(1,.025*height/np.maximum(reverse_distance,1e-10))
        reverse_w *= ((receiver_labels>.22)&(source_labels[picked]>.22)).any(1)
        reverse_w *= np.sum(receiver_bary * mobility[np.searchsorted(ids,rid)],axis=1)
        reverse_delta = np.zeros_like(samples)
        reverse_delta[valid] = np.linalg.solve(blend[valid],(samples-receiver)[valid,:,None])[...,0]
        reverse_design = csr_matrix((receiver_bary.ravel(),(np.repeat(np.arange(len(samples)),3),rid.ravel())),
                                    shape=(len(samples),len(nominal)))
        field = solver.fit_surface_anchors(vstack((design,reverse_design)),np.r_[delta,reverse_delta],
                                          np.r_[forward_w,reverse_w],smoothness=max(.20,.9*.67**(iteration-1)))
        field[ids] *= mobility[:,None]
        row = {"iteration":iteration,"coverage":float(np.mean(forward_w>0)),
               "regional_coverage":{name:float(np.mean((forward_w>0)[labels[:,i]>.3])) if np.any(labels[:,i]>.3) else None
                                    for i,name in enumerate(names)},
               "accepted":False,"trials":[]}
        history.append(row)
        for step in (1.,.5,.25,.125,.0625,.03125):
            execution.checkpoint()
            candidate = extend_to_locators(nominal,current+step*field,ids,locators,bound_to_observed=True)
            reason, trial, crossings = geometry_check(candidate)
            for repair in range(3 if step in (1.,.5,.25,.125) else 0):
                if not crossings:
                    break
                implicated = np.unique(triangles[np.asarray(sorted(crossings)).ravel()])
                taper = np.clip(cKDTree(current[implicated]).query(current)[0]/((.016+.006*repair)*height),0,1)
                row["trials"].append({"step":step,"repair":repair+1,"rejection":reason,"pairs":sorted(crossings),
                                      "centers":trial[triangles[np.asarray(sorted(crossings))]].mean((1,2)).tolist()})
                candidate = extend_to_locators(nominal,current+(candidate-current)*taper[:,None]**2,ids,locators,bound_to_observed=True)
                reason, trial, crossings = geometry_check(candidate)
            updated = residual(trial) if reason is None else None
            if reason is None and (updated is None or score-updated<2e-5):
                reason = "insufficient fixed-sample residual improvement"
            row["trials"].append({"step":step,"residual_height":updated,"rejection":reason,"pairs":sorted(crossings)})
            if reason is not None:
                continue
            current, score = candidate, updated
            sections = circumference_summary(trial)
            row.update(accepted=True,residual_height=score,circumference_change_dm={
                name: value-initial_sections[name] if value is not None and initial_sections[name] is not None else None
                for name,value in sections.items()})
            correspondences = {"destination_ids":ids,"source_triangle":face,"source_barycentric":bary,
                               "weights":forward_w,"source_sample_triangles":picked,
                               "reverse_triangles":receiver_faces,"reverse_barycentric":receiver_bary,
                               "reverse_weights":reverse_w,"region_compatible":matches,"normal_dot":dot,
                               "reciprocal":reciprocal,"invertible":invertible}
            accepted(current,trial,row)
            break
        if not row["accepted"]:
            break
    posed = geometry.pose(body,current,alignment,packed)
    final_neutral = geometry.transverse_crossings(current,triangles,execution.checkpoint)
    final_target = geometry.transverse_crossings(posed,triangles,execution.checkpoint)
    return current,posed,{"initial_residual_height":initial_score,"final_residual_height":score,
                         "iterations":history,"source_guides":{k:x.tolist() for k,x in guides.items()},
                         "source_guide_confidence":confidence,
                         "source_frames":{k:{"origin":r.start.tolist(),"axes":r.frame()[0].tolist(),
                                             "length":r.frame()[1]} for k,r in source_frames.items()},
                         "domains":names,"inherited_neutral_crossings":sorted(base_cross),
                         "inherited_target_crossings":sorted(pose_cross),
                         "structural_validation":{"new_neutral_crossings":len(final_neutral-base_cross),
                                                  "new_target_crossings":len(final_target-pose_cross),
                                                  "retained_neutral_crossings":len(final_neutral&base_cross),
                                                  "retained_target_crossings":len(final_target&pose_cross),
                                                  "new_neutral_reversals":len(reversed_faces(nominal,current,triangles)),
                                                  "new_target_reversals":len(reversed_faces(base_pose,posed,triangles))},
                         "source_profiles":profiles(source,source_faces,guides),
                         "target_profiles":profiles(posed,triangles,native_guides(body,posed,ids))}, {
                         **correspondences,"source_region_membership":source_labels,
                         "source_samples":samples}
